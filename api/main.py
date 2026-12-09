"""FastAPI Control & Webhook API for VoiceRoute.

Provides:
- LiveKit WebRTC token minting with dynamic agent & pipeline overrides
- Agent YAML discovery API
- Outbound SIP dial trigger with Twilio/Telnyx failover
- Call history & diagnostics replay API (PostgreSQL + graceful in-memory fallback)
- Real-time SSE telemetry relay (Redis Pub/Sub + in-process broadcast bus)
- Built-in Calendar/CRM sandbox endpoints for zero-setup demos
- Interactive live call simulator endpoint so the Latency Waterfall & Cost Ticker can be
  tested instantly even before live LiveKit/Deepgram/OpenAI/Cartesia API keys are added
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from api.calendar_provider import CalendarService
from api.db import DatabaseStore
from api.rate_limit import UsageLimiter
from api.sip_admin import SIPAdminClient
from worker.config import discover_agents, resolve_agent_config
from worker.telemetry import CostMeter
from worker.tools.mock_crm import MockCRMStore

load_dotenv()
logger = logging.getLogger("voiceroute.api")


class LocalEventBus:
    """In-process pub/sub fanout used alongside Redis Pub/Sub for zero-dependency SSE."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[str]]] = {}

    def subscribe(self, channel: str) -> asyncio.Queue[str]:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=200)
        self._subscribers.setdefault(channel, set()).add(q)
        return q

    def unsubscribe(self, channel: str, q: asyncio.Queue[str]) -> None:
        subs = self._subscribers.get(channel)
        if subs:
            subs.discard(q)
            if not subs:
                self._subscribers.pop(channel, None)

    async def publish(self, channel: str, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload)
        for key in (channel, "all"):
            for q in list(self._subscribers.get(key, ())):
                with suppress(asyncio.QueueFull):
                    q.put_nowait(encoded)


db = DatabaseStore()
crm = MockCRMStore()
calendar_service = CalendarService(sandbox=crm)
usage_limiter = UsageLimiter()
event_bus = LocalEventBus()
sip_admin = SIPAdminClient()
redis_client: Any | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    global redis_client
    await db.init()
    redis_url = os.environ.get("REDIS_URL", "").strip()
    if redis_url:
        try:
            from redis import asyncio as aioredis

            client = aioredis.from_url(redis_url, decode_responses=True)
            await client.ping()
            redis_client = client
            usage_limiter.attach_redis(redis_client)
            logger.info("Connected to Redis at %s", redis_url)
        except Exception as exc:
            logger.warning("Redis unavailable (%s); SSE will use in-process event bus", exc)
            redis_client = None
            usage_limiter.attach_redis(None)
    yield
    await db.close()
    if redis_client is not None:
        await redis_client.aclose()


app = FastAPI(
    title="VoiceRoute Control & Telemetry API",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class TokenRequest(BaseModel):
    agent_id: str = "acme-dental-receptionist"
    participant_name: str = "Studio Caller"
    overrides: dict[str, Any] = Field(default_factory=dict)


class OutboundDialRequest(BaseModel):
    agent_id: str = "apex-outbound-qualifier"
    to_number: str
    overrides: dict[str, Any] = Field(default_factory=dict)


class SIPProvisionRequest(BaseModel):
    agent_id: str = "acme-dental-receptionist"
    dry_run: bool = True


class SimulateCallRequest(BaseModel):
    agent_id: str = "acme-dental-receptionist"
    room_name: str | None = None
    mode: str = "cascade"
    tts_provider: str = "cartesia"
    llm_model: str = "gpt-4o-mini"
    include_barge_in: bool = True
    include_booking: bool = True
    include_warm_transfer: bool = False


class MockCRMSlotsRequest(BaseModel):
    args: dict[str, Any] = Field(default_factory=dict)
    date: str | None = None
    service: str | None = None


class MockCRMBookRequest(BaseModel):
    call_id: str = "demo-call"
    idempotency_key: str = ""
    args: dict[str, Any] = Field(default_factory=dict)


class ConnectCalcomRequest(BaseModel):
    api_key: str
    event_type_id: int | None = None
    timezone: str | None = None
    default_email: str | None = None


@app.get("/health")
async def health() -> dict[str, Any]:
    agents = discover_agents(os.environ.get("VOICEROUTE_AGENTS_DIR", "agents"))
    return {
        "status": "ok",
        "db_backend": db.backend,
        "redis_connected": redis_client is not None,
        "livekit_configured": sip_admin.is_configured,
        "agents_loaded": len(agents),
    }


@app.get("/api/agents")
async def list_agents() -> dict[str, Any]:
    agents = discover_agents(os.environ.get("VOICEROUTE_AGENTS_DIR", "agents"))
    return {"agents": [a.model_dump() for a in agents]}


@app.get("/api/limits")
async def get_usage_limits(request: Request) -> dict[str, Any]:
    return await usage_limiter.inspect_status(request)


@app.post("/api/token")
async def create_token(req: TokenRequest, request: Request) -> dict[str, Any]:
    try:
        base_cfg = resolve_agent_config(agent_id=req.agent_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    cfg = base_cfg.with_overrides(req.overrides)
    call_id = f"call-{uuid.uuid4().hex[:10]}"
    limits = await usage_limiter.enforce_live_call(request, call_id)
    room_name = f"vr-{cfg.agent_id}-{uuid.uuid4().hex[:6]}"
    metadata = json.dumps(
        {
            "call_id": call_id,
            "agent_id": cfg.agent_id,
            "telephony_channel": "webrtc",
            "overrides": req.overrides,
            "max_duration_sec": limits["max_call_duration_sec"],
            "max_idle_sec": limits["max_call_idle_sec"],
        }
    )

    livekit_url = os.environ.get("LIVEKIT_URL", "").strip()
    api_key = os.environ.get("LIVEKIT_API_KEY", "").strip()
    api_secret = os.environ.get("LIVEKIT_API_SECRET", "").strip()
    livekit_ready = bool(
        livekit_url and api_key and api_secret and "your-project" not in livekit_url
    )

    token_jwt = ""
    if livekit_ready:
        from livekit import api as lkapi

        # Ensure room metadata is attached so the worker resolves the selected YAML + overrides
        try:
            lk_http_url = livekit_url.replace("wss://", "https://").replace("ws://", "http://")
            lk = lkapi.LiveKitAPI(lk_http_url, api_key, api_secret)
            try:
                await lk.room.create_room(
                    lkapi.CreateRoomRequest(
                        name=room_name,
                        metadata=metadata,
                        empty_timeout=60,
                        departure_timeout=20,
                    )
                )
            finally:
                await lk.aclose()
        except Exception as exc:
            logger.warning("Pre-creating LiveKit room failed (%s); participant JWT metadata will be used", exc)

        grant = lkapi.VideoGrants(
            room_join=True,
            room=room_name,
            can_publish=True,
            can_subscribe=True,
            can_publish_data=True,
        )
        token_jwt = (
            lkapi.AccessToken(api_key, api_secret)
            .with_identity(f"caller-{uuid.uuid4().hex[:6]}")
            .with_name(req.participant_name)
            .with_metadata(metadata)
            .with_ttl(timedelta(seconds=limits["max_call_duration_sec"] + 120))
            .with_grants(grant)
            .to_jwt()
        )

    return {
        "call_id": call_id,
        "room_name": room_name,
        "livekit_url": livekit_url if livekit_ready else "",
        "livekit_configured": livekit_ready,
        "token": token_jwt,
        "agent": cfg.model_dump(),
        "limits": limits,
    }


@app.post("/api/outbound/dial")
async def trigger_outbound_dial(req: OutboundDialRequest, request: Request) -> dict[str, Any]:
    cfg = resolve_agent_config(agent_id=req.agent_id).with_overrides(req.overrides)
    call_id = f"out-{uuid.uuid4().hex[:10]}"
    await usage_limiter.enforce_live_call(request, call_id)
    room_name = f"vr-out-{cfg.agent_id}-{uuid.uuid4().hex[:6]}"
    result = await sip_admin.dial_outbound(
        to_number=req.to_number,
        room_name=room_name,
        config=cfg,
        call_id=call_id,
    )
    return result


@app.post("/api/sip/provision")
async def provision_sip(req: SIPProvisionRequest) -> dict[str, Any]:
    cfg = resolve_agent_config(agent_id=req.agent_id)
    return await sip_admin.provision_agent_sip(cfg, dry_run=req.dry_run)


@app.get("/api/calls")
async def get_calls(limit: int = 50) -> dict[str, Any]:
    calls = await db.list_calls(limit=limit)
    all_turn_totals = [
        float(t.get("total_turn_ms", 0))
        for c in calls
        for t in (c.get("turns") or [])
        if float(t.get("total_turn_ms", 0)) > 0
    ]
    all_turn_totals.sort()
    p50 = all_turn_totals[len(all_turn_totals) // 2] if all_turn_totals else 0.0
    p95 = (
        all_turn_totals[min(len(all_turn_totals) - 1, int(len(all_turn_totals) * 0.95))]
        if all_turn_totals
        else 0.0
    )
    avg_savings = (
        round(
            sum(float((c.get("cost") or {}).get("savings_pct", 0.0)) for c in calls)
            / len(calls),
            1,
        )
        if calls
        else 0.0
    )
    return {
        "calls": calls,
        "summary": {
            "total_calls": len(calls),
            "p50_turn_ms": round(p50, 1),
            "p95_turn_ms": round(p95, 1),
            "avg_savings_pct": avg_savings,
        },
    }


@app.get("/api/calls/{call_id}")
async def get_call_detail(call_id: str) -> dict[str, Any]:
    call = await db.get_call(call_id)
    if call is None:
        raise HTTPException(status_code=404, detail=f"Call not found: {call_id}")
    return call


@app.post("/api/internal/calls")
async def ingest_call_record(payload: dict[str, Any]) -> dict[str, Any]:
    if "call_id" not in payload:
        raise HTTPException(status_code=400, detail="Missing call_id")
    usage_limiter.release_call(str(payload["call_id"]))
    saved = await db.save_call(payload)
    return {"status": "saved", "call_id": saved["call_id"]}


@app.get("/api/telemetry/stream/{room_name}")
async def telemetry_sse(room_name: str, request: Request) -> StreamingResponse:
    """Server-Sent Events stream for live millisecond waterfall & cost updates."""

    async def event_generator() -> AsyncGenerator[str, None]:
        yield f"data: {json.dumps({'type': 'connected', 'room_name': room_name})}\n\n"

        # Prefer Redis Pub/Sub if connected, plus local in-process queue for simulator events
        local_q = event_bus.subscribe(room_name)
        pubsub = None
        redis_task: asyncio.Task[Any] | None = None

        if redis_client is not None:
            pubsub = redis_client.pubsub()
            channel = (
                "voiceroute:telemetry:all"
                if room_name == "all"
                else f"voiceroute:telemetry:{room_name}"
            )
            await pubsub.subscribe(channel)

            async def _pump_redis() -> None:
                assert pubsub is not None
                async for message in pubsub.listen():
                    if message.get("type") == "message":
                        data = message.get("data")
                        if isinstance(data, bytes):
                            data = data.decode("utf-8")
                        await local_q.put(str(data))

            redis_task = asyncio.create_task(_pump_redis())

        try:
            while not await request.is_disconnected():
                try:
                    item = await asyncio.wait_for(local_q.get(), timeout=15.0)
                    yield f"data: {item}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            event_bus.unsubscribe(room_name, local_q)
            if redis_task is not None:
                redis_task.cancel()
            if pubsub is not None:
                await pubsub.close()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Calendar Integration & CRM Endpoints (Cal.com / Google Calendar / Sandbox)
# ---------------------------------------------------------------------------


@app.get("/api/calendar/status")
async def calendar_status() -> dict[str, Any]:
    return {
        **calendar_service.status(),
        "bookings": calendar_service.list_bookings()[:20],
    }


@app.post("/api/calendar/connect/calcom")
async def calendar_connect_calcom(req: ConnectCalcomRequest) -> dict[str, Any]:
    try:
        status = await calendar_service.connect_calcom(
            api_key=req.api_key,
            event_type_id=req.event_type_id,
            timezone=req.timezone,
            default_email=req.default_email,
        )
        return {**status, "bookings": calendar_service.list_bookings()[:20]}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Cal.com connection error: {exc}") from exc


@app.post("/api/calendar/disconnect")
async def calendar_disconnect() -> dict[str, Any]:
    status = calendar_service.disconnect()
    return {**status, "bookings": calendar_service.list_bookings()[:20]}


@app.get("/api/calendar/google/auth-url")
async def calendar_google_auth_url(request: Request) -> dict[str, str]:
    api_base = os.environ.get("API_BASE_URL", str(request.base_url).rstrip("/")).rstrip("/")
    redirect_uri = f"{api_base}/api/calendar/google/callback"
    try:
        url = calendar_service.build_google_auth_url(redirect_uri=redirect_uri)
        return {"auth_url": url, "redirect_uri": redirect_uri}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/calendar/google/callback", response_class=HTMLResponse)
async def calendar_google_callback(request: Request, code: str = "", error: str = "") -> str:
    if error or not code:
        return f"<h3>Google Calendar connection cancelled ({error or 'missing code'}).</h3>"
    api_base = os.environ.get("API_BASE_URL", str(request.base_url).rstrip("/")).rstrip("/")
    redirect_uri = f"{api_base}/api/calendar/google/callback"
    try:
        await calendar_service.exchange_google_code(code=code, redirect_uri=redirect_uri)
        return (
            "<html><body style='font-family:sans-serif;padding:40px;text-align:center;'>"
            "<h2>Google Calendar Connected</h2>"
            "<p>VoiceRoute can now check availability and book appointments directly onto your calendar.</p>"
            "<p><a href='http://localhost:3000/calls'>Return to VoiceRoute</a></p>"
            "</body></html>"
        )
    except Exception as exc:
        return f"<h3>Failed to connect Google Calendar: {exc}</h3>"


@app.post("/api/mock-crm/slots")
async def mock_crm_slots(req: MockCRMSlotsRequest) -> dict[str, Any]:
    requested_date = req.args.get("date") or req.date
    service = req.args.get("service") or req.service or "General Consultation"
    return await calendar_service.check_availability(
        requested_date=requested_date,
        service=service,
    )


@app.post("/api/mock-crm/book")
async def mock_crm_book(req: MockCRMBookRequest, request: Request) -> dict[str, Any]:
    args = req.args
    idem = req.idempotency_key or f"manual-{uuid.uuid4().hex[:8]}"
    # Allow idempotent retries without double-counting against the booking quota
    if idem not in calendar_service._idempotency_cache:
        await usage_limiter.enforce_booking(request, call_id=req.call_id)
    return await calendar_service.book_appointment(
        call_id=req.call_id,
        idempotency_key=idem,
        date_str=str(args.get("date", (datetime.now(UTC) + timedelta(days=1)).date().isoformat())),
        time_str=str(args.get("time", "02:30 PM")),
        caller_name=str(args.get("caller_name", "Caller")),
        caller_phone=str(args.get("caller_phone", "+15550192")),
        caller_email=str(args.get("caller_email", "")),
        service=str(args.get("service", "General Appointment")),
    )


@app.get("/api/mock-crm/bookings")
async def mock_crm_list_bookings() -> dict[str, Any]:
    return {
        "provider": calendar_service.active_provider,
        "bookings": calendar_service.list_bookings(),
        "dispositions": crm.dispositions,
    }


@app.post("/api/mock-crm/disposition")
async def mock_crm_disposition(payload: dict[str, Any]) -> dict[str, Any]:
    return crm.log_disposition(payload)


# ---------------------------------------------------------------------------
# Live Demo Call Simulator (streams realistic millisecond telemetry over SSE)
# ---------------------------------------------------------------------------


@app.post("/api/demo/simulate")
async def simulate_live_call(req: SimulateCallRequest, request: Request) -> dict[str, Any]:
    """Stream a realistic multi-turn call into the Studio SSE channel and persist it."""
    await usage_limiter.enforce_simulation(request)
    cfg = resolve_agent_config(agent_id=req.agent_id)
    call_id = f"sim-{uuid.uuid4().hex[:8]}"
    room_name = req.room_name or f"sim-{cfg.agent_id}-{uuid.uuid4().hex[:5]}"

    tts_base = {"deepgram": 92.0, "cartesia": 98.0, "elevenlabs": 182.0, "openai": 215.0}.get(
        req.tts_provider, 105.0
    )
    if "llama" in req.llm_model:
        llm_base = 115.0
    elif "mini" in req.llm_model or "flash" in req.llm_model:
        llm_base = 175.0
    else:
        llm_base = 285.0
    if req.mode == "openai_realtime":
        tts_base = 65.0
        llm_base = 140.0

    async def _run_simulation() -> None:
        meter = CostMeter(
            mode=req.mode,
            telephony_channel="twilio_sip",
            transport="livekit_cloud",
            stt_key=f"{cfg.pipeline.stt.provider}/{cfg.pipeline.stt.model}",
            llm_key=f"{cfg.pipeline.llm.provider}/{req.llm_model}",
            tts_provider=req.tts_provider,
            baseline_wrapper=cfg.pricing_comparison.baseline_wrapper,
            baseline_per_min_usd=cfg.pricing_comparison.baseline_per_min_usd,
            manual_duration_seconds=0.0,
        )

        await event_bus.publish(
            room_name,
            {
                "type": "session_started",
                "call_id": call_id,
                "room_name": room_name,
                "agent_id": cfg.agent_id,
                "display_name": cfg.display_name,
                "simulated": True,
                "pipeline": {
                    "mode": req.mode,
                    "stt_provider": cfg.pipeline.stt.provider,
                    "stt_model": cfg.pipeline.stt.model,
                    "llm_provider": cfg.pipeline.llm.provider,
                    "llm_model": req.llm_model,
                    "tts_provider": req.tts_provider,
                },
            },
        )

        scripted_turns = [
            {
                "user": "Hi! Do you have any openings tomorrow afternoon for a consultation?",
                "agent": "I have 1:00 PM, 2:30 PM, and 4:00 PM open tomorrow. Which works best?",
                "tool": "check_availability",
                "idem": "executed",
                "tool_ms": 88.0,
                "barge_in": False,
                "sec": 26.0,
            },
            {
                "user": "Actually 2:30 PM is perfect — book it under Sarah Chen, 555-0192.",
                "agent": "Just to confirm: tomorrow at 2:30 PM for Sarah Chen at 555-0192. Should I book that?",
                "tool": "book_appointment",
                "idem": "blocked_unconfirmed",
                "tool_ms": 4.2,
                "barge_in": req.include_barge_in,
                "sec": 54.0,
            },
            {
                "user": "Yes, go ahead and confirm it please!",
                "agent": "Booked! Confirmation code BK-7A41C9E2. Can I help with anything else?",
                "tool": "book_appointment",
                "idem": "executed",
                "tool_ms": 114.0,
                "barge_in": False,
                "sec": 86.0,
            },
        ]

        recorded_turns: list[dict[str, Any]] = []
        for idx, step in enumerate(scripted_turns, start=1):
            await asyncio.sleep(0.65)
            ep = round(random.uniform(145, 195), 1)
            stt = 0.0 if req.mode == "openai_realtime" else round(random.uniform(95, 130), 1)
            llm = round(llm_base + random.uniform(-22, 28), 1)
            tool_ms = step["tool_ms"] if req.include_booking else 0.0
            tts = round(tts_base + random.uniform(-14, 18), 1)
            barge_ms = round(random.uniform(118, 178), 1) if step["barge_in"] else None
            total = round(ep + stt + llm + tool_ms + tts, 1)

            meter.manual_duration_seconds = step["sec"]
            meter.record_stt_audio(24.0)
            meter.record_llm_usage(prompt_tokens=980, cached_tokens=620, completion_tokens=72)
            meter.record_tts_characters(step["agent"])

            await event_bus.publish(
                room_name,
                {
                    "type": "audio_health",
                    "call_id": call_id,
                    "rms": round(random.uniform(0.06, 0.19), 4),
                    "dbfs": round(random.uniform(-22.0, -14.0), 1),
                    "silent_duration_sec": 0.0,
                    "silent_leg_alert": False,
                    "one_way_audio_suspected": False,
                    "frames_processed": idx * 140,
                    "total_speech_frames": idx * 96,
                },
            )

            turn_payload = {
                "type": "turn_metrics",
                "call_id": call_id,
                "turn_index": idx,
                "timestamp": datetime.now(UTC).isoformat(),
                "endpointing_ms": ep,
                "stt_ms": stt,
                "llm_ttft_ms": llm,
                "tool_call_ms": tool_ms,
                "tts_ttfb_ms": tts,
                "barge_in_ms": barge_ms,
                "total_turn_ms": total,
                "target_met": total < 800.0,
                "tool_name": step["tool"] if req.include_booking else None,
                "tool_idempotency_status": step["idem"] if req.include_booking else None,
                "user_transcript": step["user"],
                "agent_transcript": step["agent"],
                "interrupted": step["barge_in"],
            }
            recorded_turns.append(turn_payload)
            await event_bus.publish(room_name, turn_payload)
            await event_bus.publish(
                room_name, {"type": "cost_update", "call_id": call_id, **meter.breakdown()}
            )

        if req.include_warm_transfer:
            for st, detail in [
                ("holding_caller", "Caller placed on hold with hold music."),
                ("dialing_target", f"Dialing consult SIP leg to {cfg.telephony.warm_transfer_target}..."),
                (
                    "whispering_context",
                    "Whisper: Incoming transfer for Sarah Chen (2:30 PM slot booked, billing question). Press 1 to bridge.",
                ),
                ("bridged", "Target pressed DTMF 1 — caller bridged to human receptionist."),
            ]:
                await asyncio.sleep(0.45)
                await event_bus.publish(
                    room_name,
                    {
                        "type": "transfer_state",
                        "call_id": call_id,
                        "state": st,
                        "target_number": cfg.telephony.warm_transfer_target,
                        "detail": detail,
                    },
                )

        final_cost = meter.breakdown()
        await db.save_call(
            {
                "call_id": call_id,
                "room_name": room_name,
                "agent_id": cfg.agent_id,
                "display_name": cfg.display_name,
                "mode": req.mode,
                "disposition": "warm_transfer_bridged" if req.include_warm_transfer else "appointment_booked",
                "silent_leg_alert": False,
                "pipeline": {
                    "mode": req.mode,
                    "stt_provider": cfg.pipeline.stt.provider,
                    "stt_model": cfg.pipeline.stt.model,
                    "llm_provider": cfg.pipeline.llm.provider,
                    "llm_model": req.llm_model,
                    "tts_provider": req.tts_provider,
                },
                "cost": final_cost,
                "turns": recorded_turns,
            }
        )
        await event_bus.publish(
            room_name,
            {
                "type": "session_ended",
                "call_id": call_id,
                "disposition": "warm_transfer_bridged" if req.include_warm_transfer else "appointment_booked",
                "cost": final_cost,
                "turn_count": len(recorded_turns),
            },
        )

    asyncio.create_task(_run_simulation())
    return {
        "status": "started",
        "call_id": call_id,
        "room_name": room_name,
        "sse_url": f"/api/telemetry/stream/{room_name}",
    }
