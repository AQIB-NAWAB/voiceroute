"""LiveKit Agents v1.x voice worker entrypoint for VoiceRoute.

Loads single-file YAML agent configs (`agents/*.yaml`), wires swappable Cascade or
OpenAI Realtime pipelines, captures millisecond turn telemetry & live cost-per-minute,
monitors inbound audio health, enforces deterministic confirmed/idempotent tool calls,
and handles SIP warm transfer, DTMF routing, and outbound AMD.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from livekit import api as lk_api
from livekit import rtc
from livekit.agents import Agent, AgentSession, JobContext, JobProcess, WorkerOptions, cli
from livekit.agents.llm import function_tool
from redis import asyncio as aioredis

from worker.audio_health import AudioHealthMonitor
from worker.call_control import AMDDetector, CallTransferController, DTMFRouter
from worker.config import AgentConfig, resolve_agent_config
from worker.pipeline_factory import build_pipeline
from worker.telemetry import (
    CallTelemetryPublisher,
    CostMeter,
    TurnTimingState,
    init_otel_tracer,
)
from worker.tools.dispatcher import ConfirmationGuard, ToolDispatcher, ToolSpec

load_dotenv()

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("voiceroute.worker")

_USER_HANGUP_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Explicit commands to stop/end/hang up the call (English + Roman Urdu/Hindi)
    re.compile(
        r"\b(stop|end|disconnect|terminate|cut|finish|close)\s+(the\s+|this\s+|my\s+)?(call|phone|line)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bplease\s+(stop|end|hang\s*up|disconnect)\b", re.IGNORECASE),
    re.compile(r"\bhang\s*up(\s+(the\s+call|now|please))?\b", re.IGNORECASE),
    re.compile(r"\bcall\s+(band|khatam|stop|end|kaat)\b", re.IGNORECASE),
    re.compile(r"\bphone\s+(rakh|band|kaat)\b", re.IGNORECASE),
    # Clear "I'm done / it's done / that's all" closing phrases (avoid "get scaling done")
    re.compile(
        r"\b(i'?m|i\s+am|it'?s|it\s+is|its|we'?re|we\s+are|that'?s|thats|everything'?s|everything\s+is)\s+(all\s+)?done\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(all\s+done|done\s+now|done\s+here|done\s+with\s+(the\s+|this\s+)?call)\b", re.IGNORECASE),
    re.compile(r"^\s*(okay|ok|alright|yeah|yes|great|thanks|thank\s+you)?[,.!\s]*done[.!\s]*$", re.IGNORECASE),
    re.compile(
        r"\b(that'?s|thats|that\s+is)\s+(all|it)(\s+(for\s+(now|today)|thank\s*you|thanks))?\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(nothing\s+else|no\s+more\s+questions|bas\s+itna\s+hi|bas\s+shukriya)\b", re.IGNORECASE),
    # Explicit goodbyes
    re.compile(
        r"\b(good\s*bye|bye\s*bye|bye|see\s+you(\s+later)?|allah\s+hafiz|khuda\s+hafiz)\b",
        re.IGNORECASE,
    ),
)

_ASSISTANT_FAREWELL_PATTERN = re.compile(
    r"\b(good\s*bye|bye\s*bye|have\s+a\s+(great|wonderful|nice|good)\s+(day|evening|week|one)|take\s+care|allah\s+hafiz|khuda\s+hafiz)\b",
    re.IGNORECASE,
)


def detect_user_hangup_intent(text: str) -> bool:
    """Return True if a caller's spoken utterance clearly asks to end/stop the call."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    return any(p.search(cleaned) for p in _USER_HANGUP_PATTERNS)


def detect_assistant_farewell(text: str) -> bool:
    """Return True if the assistant clearly delivered a closing goodbye."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    return bool(_ASSISTANT_FAREWELL_PATTERN.search(cleaned))


def prewarm(proc: JobProcess) -> None:
    """Preload Silero VAD and provider SDKs once per worker process to avoid first-call stalls."""
    from livekit.plugins import deepgram, google, openai, silero

    proc.userdata["vad"] = silero.VAD.load(
        min_speech_duration=0.12,
        min_silence_duration=0.32,
        activation_threshold=0.60,
    )
    # Touch plugin modules during warm-up so first call never blocks the asyncio event loop
    _ = (deepgram.STT, deepgram.TTS, openai.LLM, google.realtime.RealtimeModel)
    logger.info("Prewarmed Silero VAD and Deepgram/OpenAI/Google Gemini 4 Live plugins")


class VoiceRouteAgent(Agent):
    """Config-driven LiveKit v1.x Agent exposing deterministic CRM & transfer tools."""

    def __init__(
        self,
        *,
        config: AgentConfig,
        call_id: str,
        dispatcher: ToolDispatcher,
        transfer_controller: CallTransferController,
        telemetry: CallTelemetryPublisher,
        get_current_turn: Any,
        on_end_call: Any,
    ) -> None:
        tz_name = os.environ.get("CALENDAR_TIMEZONE", "Asia/Karachi").strip() or "Asia/Karachi"
        try:
            now_local = datetime.now(ZoneInfo(tz_name))
        except Exception:
            now_local = datetime.now()
        date_context = (
            f"\n\nCurrent Date & Time Context:\n"
            f"Today is {now_local.strftime('%A, %B %d, %Y')} ({now_local.strftime('%Y-%m-%d')}), "
            f"local time {now_local.strftime('%I:%M %p')} ({tz_name}). "
            f"Always pass exact YYYY-MM-DD dates using year {now_local.year} when checking availability or booking."
        )
        hangup_instruction = (
            "\n\nCall Ending Rule (MANDATORY):\n"
            "Whenever the caller indicates they are finished or asks to stop the call — e.g. "
            "'it's done', 'I'm done', 'stop the call', 'end the call', 'please stop', 'hang up', "
            "'that's all', 'bye', 'goodbye', 'call band kar dein', or 'Allah Hafiz' — you MUST "
            "IMMEDIATELY call the `end_call` tool and say a brief, warm one-sentence goodbye."
        )
        super().__init__(instructions=config.system_prompt + date_context + hangup_instruction)
        self.config = config
        self.call_id = call_id
        self.dispatcher = dispatcher
        self.transfer_controller = transfer_controller
        self.telemetry = telemetry
        self._get_current_turn = get_current_turn
        self._on_end_call = on_end_call

    @function_tool(
        description="Check open appointment slots for a given date (YYYY-MM-DD) and service type."
    )
    async def check_availability(
        self,
        date: str,
        service: str = "General Consultation",
    ) -> str:
        tool_cfg = self.config.get_tool("check_availability")
        webhook_url = (
            tool_cfg.webhook_url
            if tool_cfg
            else f"{os.environ.get('CALENDAR_API_URL', 'http://localhost:8000/api/mock-crm')}/slots"
        )
        spec = ToolSpec(
            name="check_availability",
            webhook_url=webhook_url,
            timeout_ms=max(tool_cfg.timeout_ms if tool_cfg else 2500, 8000),
            require_explicit_confirmation=False,
            idempotent=False,
        )
        turn: TurnTimingState | None = self._get_current_turn()
        if turn:
            turn.tool_start_ns = time.monotonic_ns()
            turn.tool_name = "check_availability"

        result = await self.dispatcher.execute(
            call_id=self.call_id,
            spec=spec,
            args={"date": date, "service": service},
        )
        if turn:
            turn.tool_end_ns = time.monotonic_ns()
            turn.tool_idempotency_status = result.idempotency_status

        await self.telemetry.publish({"type": "tool_call", **result.to_dict()})
        return json.dumps(result.to_dict())

    @function_tool(
        description=(
            "Book an appointment ONLY after collecting date, time_slot, caller_name, caller_phone, "
            "and caller_email (ask for their email so we can send the calendar invite; optional if "
            "they prefer to skip), reading all details back, and receiving explicit 'yes' "
            "confirmation from the caller (confirmed_by_caller=true)."
        )
    )
    async def book_appointment(
        self,
        date: str,
        time_slot: str,
        caller_name: str,
        caller_phone: str,
        caller_email: str = "",
        service: str = "General Appointment",
        confirmed_by_caller: bool = False,
    ) -> str:
        tool_cfg = self.config.get_tool("book_appointment")
        webhook_url = (
            tool_cfg.webhook_url
            if tool_cfg
            else f"{os.environ.get('CALENDAR_API_URL', 'http://localhost:8000/api/mock-crm')}/book"
        )
        spec = ToolSpec(
            name="book_appointment",
            webhook_url=webhook_url,
            timeout_ms=max(tool_cfg.timeout_ms if tool_cfg else 3000, 9000),
            require_explicit_confirmation=(
                tool_cfg.require_explicit_confirmation if tool_cfg else True
            ),
            idempotent=tool_cfg.idempotent if tool_cfg else True,
        )
        turn: TurnTimingState | None = self._get_current_turn()
        if turn:
            turn.tool_start_ns = time.monotonic_ns()
            turn.tool_name = "book_appointment"

        result = await self.dispatcher.execute(
            call_id=self.call_id,
            spec=spec,
            args={
                "date": date,
                "time": time_slot,
                "caller_name": caller_name,
                "caller_phone": caller_phone,
                "caller_email": caller_email,
                "service": service,
                "confirmed_by_caller": confirmed_by_caller,
            },
        )
        if turn:
            turn.tool_end_ns = time.monotonic_ns()
            turn.tool_idempotency_status = result.idempotency_status

        await self.telemetry.publish({"type": "tool_call", **result.to_dict()})
        return json.dumps(result.to_dict())

    @function_tool(
        description=(
            "Initiate a warm (attended) transfer to a human receptionist or specialist with a "
            "spoken context whisper summarizing why the caller is calling."
        )
    )
    async def warm_transfer(
        self,
        whisper_summary: str,
        target_number: str = "",
    ) -> str:
        outcome = await self.transfer_controller.execute_warm_transfer(
            whisper_summary=whisper_summary,
            target_number=target_number or self.config.telephony.warm_transfer_target,
        )
        return json.dumps(outcome.to_dict())

    @function_tool(
        description=(
            "End and hang up the phone call cleanly once the caller says they are done, "
            "says it's done, says goodbye, or asks to stop/end the call."
        )
    )
    async def end_call(self, reason: str = "caller_completed") -> str:
        logger.info("end_call tool invoked call_id=%s reason=%s", self.call_id, reason)
        await self._on_end_call(reason)
        return json.dumps({"status": "ending_call", "reason": reason})


async def _create_redis_client() -> Any | None:
    redis_url = os.environ.get("REDIS_URL", "").strip()
    if not redis_url:
        return None
    try:
        client = aioredis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=0.25,
            socket_timeout=0.25,
        )
        await client.ping()
        return client
    except Exception:
        logger.warning("Redis unavailable at %s; using in-memory fallback", redis_url)
        return None


async def _persist_call_record(api_base_url: str, payload: dict[str, Any]) -> None:
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            await client.post(f"{api_base_url.rstrip('/')}/api/internal/calls", json=payload)
    except Exception:
        logger.debug("Call persistence post to API skipped/failed", exc_info=True)


async def _monitor_inbound_audio(
    track: rtc.RemoteAudioTrack,
    monitor: AudioHealthMonitor,
    amd: AMDDetector,
    telemetry: CallTelemetryPublisher,
    on_voicemail_detected: Any,
) -> None:
    """Continuously measure inbound RMS energy, silent-leg watchdog, and AMD cadence."""
    audio_stream = rtc.AudioStream(track)
    last_emit = 0.0
    voicemail_handled = False

    async for event in audio_stream:
        frame = event.frame
        snap = monitor.process_pcm16(frame.data)

        if amd.enabled and amd.classification == "pending":
            amd_result = amd.observe_audio_cadence(snap.rms)
            if amd_result.classification != "pending":
                await telemetry.publish(amd_result.to_event())
                if amd_result.classification == "voicemail" and not voicemail_handled:
                    voicemail_handled = True
                    await on_voicemail_detected()

        now = time.monotonic()
        if now - last_emit >= 0.5 or snap.silent_leg_alert:
            last_emit = now
            await telemetry.publish(snap.to_event())


def _parse_json_metadata(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _agent_id_from_room_name(room_name: str) -> str | None:
    """Extract agent_id from VoiceRoute room naming pattern `vr[-out]-<agent_id>-<hex6>`."""
    name = (room_name or "").strip()
    if name.startswith("vr-out-"):
        body = name[len("vr-out-") :]
    elif name.startswith("vr-"):
        body = name[len("vr-") :]
    else:
        return None
    parts = body.rsplit("-", 1)
    if len(parts) == 2 and len(parts[1]) >= 4 and parts[0]:
        return parts[0]
    return None


async def entrypoint(ctx: JobContext) -> None:
    """LiveKit worker entrypoint for both WebRTC browser sessions and SIP PSTN calls."""
    tracer = init_otel_tracer()
    await ctx.connect()

    # Collect metadata from room, job dispatch, and caller participant (signed in JWT)
    room_meta: dict[str, Any] = _parse_json_metadata(getattr(ctx.room, "metadata", None))
    if not room_meta:
        job = getattr(ctx, "job", None)
        room_meta = _parse_json_metadata(getattr(job, "metadata", None) if job else None)
    if not room_meta:
        # Wait briefly for the caller participant whose JWT carries full agent_id + overrides
        try:
            participant = await asyncio.wait_for(ctx.wait_for_participant(), timeout=5.0)
            room_meta = _parse_json_metadata(getattr(participant, "metadata", None))
        except Exception:
            logger.debug("Participant metadata unavailable within 5s; falling back to room name")

    resolved_agent_id = room_meta.get("agent_id") or _agent_id_from_room_name(ctx.room.name)
    call_id = room_meta.get("call_id") or f"call-{uuid.uuid4().hex[:10]}"
    base_config = resolve_agent_config(
        agent_id=resolved_agent_id,
        inbound_did=room_meta.get("inbound_did"),
    )
    config = base_config.with_overrides(room_meta.get("overrides"))
    logger.info(
        "Resolved agent=%s (%s) mode=%s room=%s call_id=%s",
        config.agent_id,
        config.display_name,
        config.mode,
        ctx.room.name,
        call_id,
    )

    redis_client = await _create_redis_client()
    api_base_url = os.environ.get("API_BASE_URL", "http://localhost:8000")

    telemetry = CallTelemetryPublisher(
        call_id=call_id,
        room_name=ctx.room.name,
        room=ctx.room,
        redis_client=redis_client,
        tracer=tracer,
    )

    telephony_channel = room_meta.get("telephony_channel", "webrtc")
    cost_meter = CostMeter(
        mode=config.mode,
        telephony_channel=telephony_channel,
        transport=room_meta.get("transport", "livekit_cloud"),
        stt_key=f"{config.pipeline.stt.provider}/{config.pipeline.stt.model}",
        llm_key=f"{config.pipeline.llm.provider}/{config.pipeline.llm.model}",
        tts_provider=config.pipeline.tts.provider,
        baseline_wrapper=config.pricing_comparison.baseline_wrapper,
        baseline_per_min_usd=config.pricing_comparison.baseline_per_min_usd,
    )

    audio_monitor = AudioHealthMonitor()
    dtmf_router = DTMFRouter(config.dtmf_routes)
    amd_detector = AMDDetector(enabled=config.telephony.amd_enabled)

    async def _audit_to_telemetry(record: dict[str, Any]) -> None:
        await telemetry.publish({"type": "tool_audit", **record})

    async def _dlq_to_telemetry(record: dict[str, Any]) -> None:
        await telemetry.publish({"type": "webhook_dlq", **record})

    dispatcher = ToolDispatcher(
        redis_client=redis_client,
        confirmation_guard=ConfirmationGuard(require_prior_readback=False),
        audit_logger=_audit_to_telemetry,
        dlq_logger=_dlq_to_telemetry,
    )

    transfer_controller = CallTransferController(
        room_name=ctx.room.name,
        default_target=config.telephony.warm_transfer_target,
        timeout_sec=config.telephony.transfer_timeout_sec,
        emit_event=telemetry.publish,
    )

    bundle = build_pipeline(config, prewarmed_vad=ctx.proc.userdata.get("vad"))

    current_turn: dict[str, TurnTimingState | None] = {"active": None}
    turn_counter = {"n": 0}
    agent_speaking_flag = {"speaking": False}
    disposition = {"value": "completed"}

    def _ensure_turn() -> TurnTimingState:
        if current_turn["active"] is None:
            turn_counter["n"] += 1
            current_turn["active"] = TurnTimingState(turn_index=turn_counter["n"])
        return current_turn["active"]

    hangup_scheduled = {"active": False}
    disconnected = asyncio.Event()

    @ctx.room.on("disconnected")
    def _on_disconnect(*_args: Any) -> None:
        disconnected.set()

    async def _graceful_hangup(reason: str) -> None:
        if hangup_scheduled["active"]:
            return
        hangup_scheduled["active"] = True
        disposition["value"] = reason or "caller_completed"
        logger.info(
            "Scheduling graceful call hangup call_id=%s room=%s reason=%s",
            call_id,
            ctx.room.name,
            disposition["value"],
        )
        await telemetry.publish(
            {
                "type": "call_ending",
                "reason": disposition["value"],
            }
        )

        async def _disconnect_after_goodbye() -> None:
            # Wait briefly for the model to begin speaking its goodbye,
            # then wait until it finishes speaking (capped at 4.5s) plus playout buffer.
            start_wait = time.monotonic()
            while not agent_speaking_flag["speaking"] and (time.monotonic() - start_wait) < 2.0:
                await asyncio.sleep(0.1)

            speak_wait = time.monotonic()
            while agent_speaking_flag["speaking"] and (time.monotonic() - speak_wait) < 4.5:
                await asyncio.sleep(0.15)

            # Allow WebRTC jitter/playout buffer to finish playing the last syllable
            await asyncio.sleep(0.55)
            await telemetry.publish(
                {
                    "type": "call_hangup",
                    "reason": disposition["value"],
                }
            )
            await asyncio.sleep(0.35)
            with contextlib.suppress(Exception):
                await session.aclose()
            with contextlib.suppress(Exception):
                await ctx.room.disconnect()
            # Also delete the room via LiveKit Server API so browser & SIP legs terminate immediately
            with contextlib.suppress(Exception):
                lk_url = os.environ.get("LIVEKIT_URL", "").strip()
                lk_key = os.environ.get("LIVEKIT_API_KEY", "").strip()
                lk_secret = os.environ.get("LIVEKIT_API_SECRET", "").strip()
                if lk_url and lk_key and lk_secret:
                    async with lk_api.LiveKitAPI(
                        url=lk_url, api_key=lk_key, api_secret=lk_secret
                    ) as api_client:
                        await api_client.room.delete_room(
                            lk_api.DeleteRoomRequest(room=ctx.room.name)
                        )
            disconnected.set()

        asyncio.create_task(_disconnect_after_goodbye())

    agent = VoiceRouteAgent(
        config=config,
        call_id=call_id,
        dispatcher=dispatcher,
        transfer_controller=transfer_controller,
        telemetry=telemetry,
        get_current_turn=lambda: current_turn["active"],
        on_end_call=_graceful_hangup,
    )

    session = AgentSession(**bundle.to_session_kwargs())

    async def _publish_cost_snapshot() -> None:
        await telemetry.publish({"type": "cost_update", **cost_meter.breakdown()})

    async def _handle_voicemail_drop() -> None:
        disposition["value"] = "voicemail_left"
        await telemetry.publish(
            {
                "type": "disposition",
                "disposition": "voicemail_left",
                "message": "Voicemail detected; playing concise drop message and disconnecting.",
            }
        )
        await session.say(config.telephony.voicemail_message, allow_interruptions=False)
        await _persist_call_record(
            api_base_url,
            {
                "call_id": call_id,
                "room_name": ctx.room.name,
                "agent_id": config.agent_id,
                "mode": config.mode,
                "disposition": "voicemail_left",
                "cost": cost_meter.breakdown(),
                "turns": telemetry.turns,
            },
        )

    # Wire LiveKit AgentSession lifecycle events into monotonic turn timestamps
    @session.on("user_state_changed")
    def _on_user_state(ev: Any) -> None:
        new_state = getattr(ev, "new_state", "")
        old_state = getattr(ev, "old_state", "")
        now_ns = time.monotonic_ns()
        if new_state == "speaking":
            last_activity["ts"] = time.monotonic()

        if new_state == "speaking" and agent_speaking_flag["speaking"]:
            turn = _ensure_turn()
            turn.interrupted = True
            turn.barge_in_vad_ns = now_ns
        elif old_state == "speaking" and new_state == "listening":
            turn = _ensure_turn()
            turn.vad_speech_end_ns = now_ns
            turn.audio_end_ns = now_ns

    @session.on("user_input_transcribed")
    def _on_user_transcript(ev: Any) -> None:
        if dtmf_router.is_stt_suppressed():
            return
        transcript = str(getattr(ev, "transcript", "") or "")
        if getattr(ev, "is_final", False):
            turn = _ensure_turn()
            turn.stt_final_ns = time.monotonic_ns()
            turn.turn_commit_ns = turn.stt_final_ns
            turn.user_transcript = transcript
            turn.llm_start_ns = turn.stt_final_ns
            if detect_user_hangup_intent(transcript):
                logger.info("Hangup intent detected (STT): %r", transcript)
                asyncio.create_task(_graceful_hangup("caller_completed"))

    @session.on("conversation_item_added")
    def _on_conversation_item(ev: Any) -> None:
        item = getattr(ev, "item", None)
        if item is None:
            return
        role = getattr(item, "role", "")
        text = getattr(item, "text_content", None)
        if callable(text):
            text = text()
        if not text:
            content = getattr(item, "content", None)
            if isinstance(content, list):
                text = " ".join(str(c) for c in content if isinstance(c, str))
            elif isinstance(content, str):
                text = content
        text_str = str(text or "")
        if role == "user" and text_str:
            if current_turn["active"] is not None and not current_turn["active"].user_transcript:
                current_turn["active"].user_transcript = text_str
            if detect_user_hangup_intent(text_str):
                logger.info("Hangup intent detected (user item): %r", text_str)
                asyncio.create_task(_graceful_hangup("caller_completed"))
        elif role == "assistant" and text_str:
            if current_turn["active"] is not None:
                current_turn["active"].agent_transcript = text_str
            elif telemetry.turns:
                telemetry.turns[-1]["agent_transcript"] = text_str
            if turn_counter["n"] >= 2 and detect_assistant_farewell(text_str):
                logger.info("Assistant farewell detected; ending call: %r", text_str)
                asyncio.create_task(_graceful_hangup("caller_completed"))

    @session.on("agent_state_changed")
    def _on_agent_state(ev: Any) -> None:
        new_state = getattr(ev, "new_state", "")
        old_state = getattr(ev, "old_state", "")
        now_ns = time.monotonic_ns()

        if old_state == "speaking" and new_state != "speaking":
            agent_speaking_flag["speaking"] = False
            turn = current_turn["active"]
            if turn and turn.barge_in_vad_ns and turn.barge_in_flush_ns is None:
                turn.barge_in_flush_ns = now_ns
        elif new_state == "speaking":
            agent_speaking_flag["speaking"] = True
            turn = current_turn["active"]
            if turn is not None:
                if turn.tts_first_byte_ns is None:
                    turn.tts_first_byte_ns = now_ns
                telemetry.record_turn_span(turn)
                asyncio.create_task(telemetry.publish(turn.to_payload(call_id)))
                asyncio.create_task(_publish_cost_snapshot())
                current_turn["active"] = None

    @session.on("metrics_collected")
    def _on_metrics(ev: Any) -> None:
        metrics = getattr(ev, "metrics", None)
        if metrics is None:
            return
        turn = _ensure_turn()
        mtype = type(metrics).__name__.lower()

        if "eou" in mtype or "endpoint" in mtype:
            delay = getattr(metrics, "end_of_utterance_delay", None)
            if delay is not None:
                turn.endpointing_ms_override = float(delay) * 1000.0
        elif "stt" in mtype:
            dur = getattr(metrics, "duration", None)
            audio_dur = getattr(metrics, "audio_duration", None)
            if dur is not None:
                turn.stt_ms_override = float(dur) * 1000.0
            if audio_dur is not None:
                cost_meter.record_stt_audio(float(audio_dur))
        elif "llm" in mtype:
            ttft = getattr(metrics, "ttft", None)
            if ttft is not None:
                turn.llm_ttft_ms_override = float(ttft) * 1000.0
            cost_meter.record_llm_usage(
                prompt_tokens=int(getattr(metrics, "prompt_tokens", 0) or 0),
                completion_tokens=int(getattr(metrics, "completion_tokens", 0) or 0),
                cached_tokens=int(getattr(metrics, "prompt_cached_tokens", 0) or 0),
            )
        elif "tts" in mtype:
            ttfb = getattr(metrics, "ttfb", None)
            if ttfb is not None:
                turn.tts_ttfb_ms_override = float(ttfb) * 1000.0
            chars = int(getattr(metrics, "characters_count", 0) or 0)
            if chars > 0:
                cost_meter.record_tts_characters(chars)

    # Wire SIP DTMF keypad events & studio control messages
    async def _process_dtmf(digit: str) -> None:
        if transfer_controller.state == "awaiting_accept_dtmf":
            transfer_controller.submit_target_dtmf(digit)
            return
        dtmf_res = dtmf_router.handle_digit(digit)
        await telemetry.publish(dtmf_res.to_event())
        if dtmf_res.action == "warm_transfer":
            await transfer_controller.execute_warm_transfer(
                whisper_summary="Caller pressed 0 on keypad requesting live agent."
            )
        elif dtmf_res.action:
            await session.generate_reply(
                instructions=f"Caller pressed keypad digit {digit} ({dtmf_res.action}). Acknowledge briefly and proceed."
            )

    @ctx.room.on("sip_dtmf_received")
    def _on_sip_dtmf(dtmf: Any) -> None:
        digit = str(getattr(dtmf, "digit", "") or "")
        if digit:
            asyncio.create_task(_process_dtmf(digit))

    @ctx.room.on("data_received")
    def _on_data_packet(packet: rtc.DataPacket) -> None:
        if packet.topic != "voiceroute.control":
            return
        try:
            msg = json.loads(packet.data.decode("utf-8"))
        except Exception:
            return
        cmd = msg.get("command")
        if cmd == "dtmf" and msg.get("digit"):
            asyncio.create_task(_process_dtmf(str(msg["digit"])))
        elif cmd == "warm_transfer":
            asyncio.create_task(
                transfer_controller.execute_warm_transfer(
                    whisper_summary=msg.get(
                        "whisper_summary",
                        "Manual studio warm transfer test with caller context.",
                    ),
                    simulated_decision=msg.get("simulated_decision"),
                )
            )
        elif cmd == "amd_signal" and msg.get("signal"):
            res = amd_detector.ingest_carrier_signal(str(msg["signal"]))
            asyncio.create_task(telemetry.publish(res.to_event()))
            if res.classification == "voicemail":
                asyncio.create_task(_handle_voicemail_drop())

    # Monitor inbound audio tracks for RMS health & silent-leg watchdog
    audio_tasks: list[asyncio.Task[Any]] = []

    @ctx.room.on("track_subscribed")
    def _on_track_subscribed(
        track: rtc.Track,
        publication: rtc.RemoteTrackPublication,
        participant: rtc.RemoteParticipant,
    ) -> None:
        if isinstance(track, rtc.RemoteAudioTrack):
            audio_tasks.append(
                asyncio.create_task(
                    _monitor_inbound_audio(
                        track,
                        audio_monitor,
                        amd_detector,
                        telemetry,
                        _handle_voicemail_drop,
                    )
                )
            )

    # Publish initial session metadata so the debugger UI populates immediately
    await telemetry.publish(
        {
            "type": "session_started",
            "agent_id": config.agent_id,
            "display_name": config.display_name,
            "pipeline": bundle.metadata,
            "telephony": config.telephony.model_dump(),
            "dtmf_routes": config.dtmf_routes,
            "pricing_comparison": config.pricing_comparison.model_dump(),
        }
    )

    # Track call activity for hard duration cap & idle/silence timeout
    max_duration_sec = int(
        room_meta.get("max_duration_sec")
        or os.environ.get("MAX_CALL_DURATION_SECONDS", "180")
        or 180
    )
    max_idle_sec = int(
        room_meta.get("max_idle_sec")
        or os.environ.get("MAX_CALL_IDLE_SECONDS", "45")
        or 45
    )
    last_activity = {"ts": time.monotonic()}

    # Periodic 2-second cost ticker + abuse-protection duration/idle watchdog
    stop_ticker = asyncio.Event()
    warned_limit = {"sent": False}
    call_started_mono = time.monotonic()

    async def _cost_ticker_loop() -> None:
        while not stop_ticker.is_set():
            await _publish_cost_snapshot()
            now_mono = time.monotonic()
            elapsed = now_mono - call_started_mono
            remaining = max_duration_sec - elapsed

            # 20-second polite warning before hard call limit
            if not warned_limit["sent"] and 0 < remaining <= 20 and not hangup_scheduled["active"]:
                warned_limit["sent"] = True
                await telemetry.publish(
                    {
                        "type": "call_limit_warning",
                        "remaining_seconds": max(1, int(round(remaining))),
                        "max_duration_sec": max_duration_sec,
                    }
                )
                with contextlib.suppress(Exception):
                    if config.mode in ("gemini_live", "openai_realtime"):
                        await session.generate_reply(
                            instructions=(
                                "Briefly tell the caller in one short sentence: "
                                "'Just a quick heads up, this demo call will wrap up in about 20 seconds.'"
                            )
                        )
                    else:
                        await session.say(
                            "Just a quick heads up, this demo call will wrap up in about 20 seconds.",
                            allow_interruptions=True,
                        )

            # Hard duration cap
            if elapsed >= max_duration_sec and not hangup_scheduled["active"]:
                logger.info(
                    "Max call duration reached (%ss) call_id=%s; ending call",
                    max_duration_sec,
                    call_id,
                )
                await _graceful_hangup("max_duration_reached")
                break

            # Idle/silence watchdog (ignore while agent is speaking)
            idle_for = now_mono - last_activity["ts"]
            if (
                not agent_speaking_flag["speaking"]
                and idle_for >= max_idle_sec
                and not hangup_scheduled["active"]
            ):
                logger.info(
                    "Idle timeout reached (%ss silent) call_id=%s; ending call",
                    max_idle_sec,
                    call_id,
                )
                await _graceful_hangup("idle_timeout")
                break

            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_ticker.wait(), timeout=2.0)

    ticker_task = asyncio.create_task(_cost_ticker_loop())

    await session.start(room=ctx.room, agent=agent)

    # Always greet immediately on browser WebRTC calls; only wait for AMD on real PSTN outbound legs
    if not config.telephony.amd_enabled or telephony_channel == "webrtc":
        if config.mode in ("gemini_live", "openai_realtime"):
            await session.generate_reply(
                instructions=(
                    "Greet the caller warmly right now by saying ONLY this exact greeting "
                    f"(do not mention keypad numbers or press-1/2/0 menus): {config.greeting}"
                )
            )
        else:
            await session.say(config.greeting, allow_interruptions=True)

    # Wait until room disconnects, then persist full call diagnostics
    await disconnected.wait()

    stop_ticker.set()
    ticker_task.cancel()
    for t in audio_tasks:
        t.cancel()

    final_cost = cost_meter.breakdown()
    await telemetry.publish(
        {
            "type": "session_ended",
            "disposition": disposition["value"],
            "cost": final_cost,
            "turn_count": len(telemetry.turns),
        }
    )
    await _persist_call_record(
        api_base_url,
        {
            "call_id": call_id,
            "room_name": ctx.room.name,
            "agent_id": config.agent_id,
            "display_name": config.display_name,
            "mode": config.mode,
            "pipeline": bundle.metadata,
            "disposition": disposition["value"],
            "cost": final_cost,
            "turns": telemetry.turns,
            "silent_leg_alert": audio_monitor.silent_leg_alert_triggered,
        },
    )
    if redis_client is not None:
        await redis_client.aclose()


if __name__ == "__main__":
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=prewarm,
        )
    )
