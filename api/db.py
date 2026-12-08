"""Async PostgreSQL persistence for calls, turn waterfall metrics, tool audit logs, and DLQ.

Automatically falls back to an in-memory store pre-seeded with realistic demo diagnostics
when PostgreSQL is not reachable so local UI inspection works with zero friction.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger("voiceroute.api.db")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS calls (
    call_id TEXT PRIMARY KEY,
    room_name TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'cascade',
    disposition TEXT NOT NULL DEFAULT 'completed',
    silent_leg_alert BOOLEAN NOT NULL DEFAULT FALSE,
    elapsed_seconds DOUBLE PRECISION NOT NULL DEFAULT 0,
    total_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    effective_per_min_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
    baseline_wrapper TEXT NOT NULL DEFAULT 'retell',
    baseline_per_min_usd DOUBLE PRECISION NOT NULL DEFAULT 0.16,
    savings_pct DOUBLE PRECISION NOT NULL DEFAULT 0,
    pipeline_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    cost_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS turns (
    id BIGSERIAL PRIMARY KEY,
    call_id TEXT NOT NULL REFERENCES calls(call_id) ON DELETE CASCADE,
    turn_index INT NOT NULL,
    endpointing_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
    stt_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
    llm_ttft_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
    tool_call_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
    tts_ttfb_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
    barge_in_ms DOUBLE PRECISION,
    total_turn_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
    tool_name TEXT,
    tool_idempotency_status TEXT,
    user_transcript TEXT NOT NULL DEFAULT '',
    agent_transcript TEXT NOT NULL DEFAULT '',
    interrupted BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS tool_audit_log (
    id BIGSERIAL PRIMARY KEY,
    call_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL,
    latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS webhook_dlq (
    id BIGSERIAL PRIMARY KEY,
    call_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    webhook_url TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    attempts INT NOT NULL DEFAULT 3,
    last_error TEXT NOT NULL DEFAULT '',
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""


def _seed_sample_calls() -> dict[str, dict[str, Any]]:
    now = datetime.now(UTC)
    sample_1_time = (now - timedelta(minutes=18)).isoformat()
    sample_2_time = (now - timedelta(hours=1, minutes=12)).isoformat()

    call_1 = {
        "call_id": "call-demo-84a2f1",
        "room_name": "vr-acme-dental-84a2f1",
        "agent_id": "acme-dental-receptionist",
        "display_name": "Acme Dental Front Desk",
        "mode": "cascade",
        "disposition": "appointment_booked",
        "silent_leg_alert": False,
        "created_at": sample_1_time,
        "pipeline": {
            "mode": "cascade",
            "stt_provider": "deepgram",
            "stt_model": "nova-3",
            "llm_provider": "openai",
            "llm_model": "gpt-4o-mini",
            "tts_provider": "cartesia",
            "tts_model": "sonic-2",
        },
        "cost": {
            "elapsed_seconds": 142.0,
            "total_cost_usd": 0.0972,
            "effective_per_min_usd": 0.0411,
            "baseline_wrapper": "retell",
            "baseline_per_min_usd": 0.16,
            "baseline_call_cost_usd": 0.3787,
            "savings_usd": 0.2815,
            "savings_pct": 74.3,
            "components_usd": {
                "telephony": 0.0201,
                "transport": 0.0095,
                "stt": 0.0102,
                "llm": 0.0068,
                "tts": 0.0506,
            },
            "units": {
                "stt_audio_seconds": 142.0,
                "llm_prompt_tokens": 3420,
                "llm_cached_tokens": 2180,
                "llm_completion_tokens": 410,
                "tts_characters": 1330,
            },
        },
        "turns": [
            {
                "turn_index": 1,
                "endpointing_ms": 182.0,
                "stt_ms": 118.0,
                "llm_ttft_ms": 196.0,
                "tool_call_ms": 0.0,
                "tts_ttfb_ms": 114.0,
                "barge_in_ms": None,
                "total_turn_ms": 610.0,
                "target_met": True,
                "tool_name": None,
                "tool_idempotency_status": None,
                "user_transcript": "Hi, do you have any teeth cleaning slots open tomorrow afternoon?",
                "agent_transcript": "Let me check tomorrow's afternoon availability for a cleaning right now.",
                "interrupted": False,
            },
            {
                "turn_index": 2,
                "endpointing_ms": 164.0,
                "stt_ms": 112.0,
                "llm_ttft_ms": 184.0,
                "tool_call_ms": 92.0,
                "tts_ttfb_ms": 108.0,
                "barge_in_ms": 148.0,
                "total_turn_ms": 660.0,
                "target_met": True,
                "tool_name": "check_availability",
                "tool_idempotency_status": "executed",
                "user_transcript": "Wait — actually 2:30 PM works great. Book it for Sarah Chen, 555-0192.",
                "agent_transcript": "Just to confirm: teeth cleaning tomorrow at 2:30 PM for Sarah Chen at 555-0192. Should I lock that in?",
                "interrupted": True,
            },
            {
                "turn_index": 3,
                "endpointing_ms": 158.0,
                "stt_ms": 104.0,
                "llm_ttft_ms": 179.0,
                "tool_call_ms": 118.0,
                "tts_ttfb_ms": 105.0,
                "barge_in_ms": None,
                "total_turn_ms": 664.0,
                "target_met": True,
                "tool_name": "book_appointment",
                "tool_idempotency_status": "executed",
                "user_transcript": "Yes, please go ahead and confirm it.",
                "agent_transcript": "You're all set, Sarah! Your confirmation code is BK-4F92A1C0.",
                "interrupted": False,
            },
        ],
    }

    call_2 = {
        "call_id": "call-demo-31c9b0",
        "room_name": "vr-hvac-dispatch-31c9b0",
        "agent_id": "summit-hvac-dispatch",
        "display_name": "Summit HVAC 24/7 Dispatch",
        "mode": "cascade",
        "disposition": "warm_transfer_bridged",
        "silent_leg_alert": False,
        "created_at": sample_2_time,
        "pipeline": {
            "mode": "cascade",
            "stt_provider": "deepgram",
            "stt_model": "nova-3",
            "llm_provider": "openai",
            "llm_model": "gpt-4o-mini",
            "tts_provider": "cartesia",
            "tts_model": "sonic-2",
        },
        "cost": {
            "elapsed_seconds": 96.0,
            "total_cost_usd": 0.0684,
            "effective_per_min_usd": 0.0428,
            "baseline_wrapper": "vapi",
            "baseline_per_min_usd": 0.19,
            "baseline_call_cost_usd": 0.3040,
            "savings_usd": 0.2356,
            "savings_pct": 77.5,
            "components_usd": {
                "telephony": 0.0136,
                "transport": 0.0064,
                "stt": 0.0069,
                "llm": 0.0049,
                "tts": 0.0366,
            },
            "units": {
                "stt_audio_seconds": 96.0,
                "llm_prompt_tokens": 2180,
                "llm_cached_tokens": 1350,
                "llm_completion_tokens": 295,
                "tts_characters": 963,
            },
        },
        "turns": [
            {
                "turn_index": 1,
                "endpointing_ms": 170.0,
                "stt_ms": 124.0,
                "llm_ttft_ms": 188.0,
                "tool_call_ms": 0.0,
                "tts_ttfb_ms": 112.0,
                "barge_in_ms": None,
                "total_turn_ms": 594.0,
                "target_met": True,
                "tool_name": None,
                "tool_idempotency_status": None,
                "user_transcript": "Our furnace just died and it's 38 degrees inside. Can a tech come tonight?",
                "agent_transcript": "I'm connecting you to our on-call technician now. Hold one moment while I brief them with your details.",
                "interrupted": False,
            }
        ],
    }

    return {call_1["call_id"]: call_1, call_2["call_id"]: call_2}


class DatabaseStore:
    """Async PostgreSQL repository with transparent in-memory fallback."""

    def __init__(self, database_url: str | None = None) -> None:
        self.database_url = database_url or os.environ.get("DATABASE_URL", "").strip()
        self.pool: Any | None = None
        self.backend: str = "memory"
        self._memory_calls: dict[str, dict[str, Any]] = _seed_sample_calls()
        self._memory_audit: list[dict[str, Any]] = []
        self._memory_dlq: list[dict[str, Any]] = []

    async def init(self) -> None:
        if not self.database_url:
            logger.info("DATABASE_URL not set; using in-memory diagnostics store")
            return
        try:
            import asyncpg

            self.pool = await asyncpg.create_pool(
                self.database_url, min_size=1, max_size=5, timeout=3.0
            )
            async with self.pool.acquire() as conn:
                await conn.execute(SCHEMA_SQL)
            self.backend = "postgres"
            logger.info("Connected to PostgreSQL and ensured VoiceRoute schema")
        except Exception as exc:
            logger.warning(
                "PostgreSQL unavailable (%s); falling back to in-memory diagnostics store",
                exc,
            )
            self.pool = None
            self.backend = "memory"

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    async def save_call(self, payload: dict[str, Any]) -> dict[str, Any]:
        call_id = payload["call_id"]
        created_at = payload.get("created_at") or datetime.now(UTC).isoformat()
        cost = payload.get("cost") or {}
        turns = payload.get("turns") or []
        record = {
            "call_id": call_id,
            "room_name": payload.get("room_name", ""),
            "agent_id": payload.get("agent_id", "unknown"),
            "display_name": payload.get("display_name", payload.get("agent_id", "")),
            "mode": payload.get("mode", "cascade"),
            "disposition": payload.get("disposition", "completed"),
            "silent_leg_alert": bool(payload.get("silent_leg_alert", False)),
            "pipeline": payload.get("pipeline") or {},
            "cost": cost,
            "turns": turns,
            "created_at": created_at,
        }

        if self.pool is None:
            self._memory_calls[call_id] = record
            return record

        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute(
                """
                INSERT INTO calls (
                    call_id, room_name, agent_id, display_name, mode, disposition,
                    silent_leg_alert, elapsed_seconds, total_cost_usd,
                    effective_per_min_usd, baseline_wrapper, baseline_per_min_usd,
                    savings_pct, pipeline_json, cost_json
                )
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14::jsonb,$15::jsonb)
                ON CONFLICT (call_id) DO UPDATE SET
                    disposition = EXCLUDED.disposition,
                    silent_leg_alert = EXCLUDED.silent_leg_alert,
                    elapsed_seconds = EXCLUDED.elapsed_seconds,
                    total_cost_usd = EXCLUDED.total_cost_usd,
                    effective_per_min_usd = EXCLUDED.effective_per_min_usd,
                    savings_pct = EXCLUDED.savings_pct,
                    cost_json = EXCLUDED.cost_json
                """,
                call_id,
                record["room_name"],
                record["agent_id"],
                record["display_name"],
                record["mode"],
                record["disposition"],
                record["silent_leg_alert"],
                float(cost.get("elapsed_seconds", 0.0)),
                float(cost.get("total_cost_usd", 0.0)),
                float(cost.get("effective_per_min_usd", 0.0)),
                str(cost.get("baseline_wrapper", "retell")),
                float(cost.get("baseline_per_min_usd", 0.16)),
                float(cost.get("savings_pct", 0.0)),
                json.dumps(record["pipeline"]),
                json.dumps(cost),
            )
            await conn.execute("DELETE FROM turns WHERE call_id = $1", call_id)
            for turn in turns:
                await conn.execute(
                    """
                    INSERT INTO turns (
                        call_id, turn_index, endpointing_ms, stt_ms, llm_ttft_ms,
                        tool_call_ms, tts_ttfb_ms, barge_in_ms, total_turn_ms,
                        tool_name, tool_idempotency_status, user_transcript,
                        agent_transcript, interrupted
                    )
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
                    """,
                    call_id,
                    int(turn.get("turn_index", 0)),
                    float(turn.get("endpointing_ms", 0.0)),
                    float(turn.get("stt_ms", 0.0)),
                    float(turn.get("llm_ttft_ms", 0.0)),
                    float(turn.get("tool_call_ms", 0.0)),
                    float(turn.get("tts_ttfb_ms", 0.0)),
                    turn.get("barge_in_ms"),
                    float(turn.get("total_turn_ms", 0.0)),
                    turn.get("tool_name"),
                    turn.get("tool_idempotency_status"),
                    str(turn.get("user_transcript", "")),
                    str(turn.get("agent_transcript", "")),
                    bool(turn.get("interrupted", False)),
                )
        return record

    async def list_calls(self, limit: int = 50) -> list[dict[str, Any]]:
        if self.pool is None:
            calls = sorted(
                self._memory_calls.values(),
                key=lambda c: c.get("created_at", ""),
                reverse=True,
            )
            return calls[:limit]

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM calls ORDER BY created_at DESC LIMIT $1", limit
            )
            results: list[dict[str, Any]] = []
            for row in rows:
                turns_rows = await conn.fetch(
                    "SELECT * FROM turns WHERE call_id = $1 ORDER BY turn_index ASC",
                    row["call_id"],
                )
                results.append(
                    {
                        "call_id": row["call_id"],
                        "room_name": row["room_name"],
                        "agent_id": row["agent_id"],
                        "display_name": row["display_name"],
                        "mode": row["mode"],
                        "disposition": row["disposition"],
                        "silent_leg_alert": row["silent_leg_alert"],
                        "pipeline": json.loads(row["pipeline_json"])
                        if isinstance(row["pipeline_json"], str)
                        else dict(row["pipeline_json"]),
                        "cost": json.loads(row["cost_json"])
                        if isinstance(row["cost_json"], str)
                        else dict(row["cost_json"]),
                        "turns": [dict(t) for t in turns_rows],
                        "created_at": row["created_at"].isoformat(),
                    }
                )
            return results

    async def get_call(self, call_id: str) -> dict[str, Any] | None:
        if self.pool is None:
            return self._memory_calls.get(call_id)

        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM calls WHERE call_id = $1", call_id)
            if row is None:
                return None
            turns_rows = await conn.fetch(
                "SELECT * FROM turns WHERE call_id = $1 ORDER BY turn_index ASC", call_id
            )
            return {
                "call_id": row["call_id"],
                "room_name": row["room_name"],
                "agent_id": row["agent_id"],
                "display_name": row["display_name"],
                "mode": row["mode"],
                "disposition": row["disposition"],
                "silent_leg_alert": row["silent_leg_alert"],
                "pipeline": json.loads(row["pipeline_json"])
                if isinstance(row["pipeline_json"], str)
                else dict(row["pipeline_json"]),
                "cost": json.loads(row["cost_json"])
                if isinstance(row["cost_json"], str)
                else dict(row["cost_json"]),
                "turns": [dict(t) for t in turns_rows],
                "created_at": row["created_at"].isoformat(),
            }

    async def save_dlq(self, record: dict[str, Any]) -> None:
        if self.pool is None:
            self._memory_dlq.append(record)
            return
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO webhook_dlq (
                    call_id, tool_name, webhook_url, idempotency_key,
                    attempts, last_error, payload_json
                ) VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb)
                """,
                record.get("call_id", ""),
                record.get("tool_name", ""),
                record.get("webhook_url", ""),
                record.get("idempotency_key", ""),
                int(record.get("attempts", 3)),
                str(record.get("last_error", "")),
                json.dumps(record.get("payload", {})),
            )
