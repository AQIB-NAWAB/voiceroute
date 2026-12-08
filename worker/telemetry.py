"""Monotonic turn-latency telemetry, real-time cost-per-minute metering, and OTEL spans."""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

logger = logging.getLogger("voiceroute.telemetry")

# Transparent unit pricing table (USD) used for live call metering and Vapi/Retell comparisons.
# Kept in one place so unit tests, worker metering, and web calculator stay consistent.
TELEPHONY_RATES_PER_MIN: dict[str, float] = {
    "webrtc": 0.0,
    "twilio_sip": 0.0085,
    "telnyx_sip": 0.0050,
}

TRANSPORT_RATES_PER_MIN: dict[str, float] = {
    "livekit_cloud": 0.0040,
    "self_hosted": 0.0010,
}

STT_RATES_PER_MIN: dict[str, float] = {
    "deepgram/nova-3": 0.0043,
    "deepgram/nova-2": 0.0043,
    "openai/gpt-4o-mini-transcribe": 0.0060,
    "openai_realtime": 0.0,  # bundled into realtime audio tokens
}

# USD per 1,000,000 tokens: (input, cached_input, output)
LLM_RATES_PER_1M_TOKENS: dict[str, tuple[float, float, float]] = {
    "openai/gpt-4o-mini": (0.15, 0.075, 0.60),
    "openai/gpt-4o": (2.50, 1.25, 10.00),
    "groq/qwen/qwen3.8-27b": (0.20, 0.20, 0.40),
    "groq/openai/gpt-oss-20b": (0.10, 0.10, 0.30),
    "groq/llama-3.3-70b-versatile": (0.59, 0.59, 0.79),
    "groq/llama-3.1-8b-instant": (0.05, 0.05, 0.08),
    "openrouter/openai/gpt-4o-mini": (0.15, 0.075, 0.60),
    "openrouter/google/gemini-2.0-flash-001": (0.10, 0.025, 0.40),
    "xai/grok-3-mini": (0.30, 0.075, 0.50),
    "anthropic/claude-3-5-haiku": (0.80, 0.08, 4.00),
    "anthropic/claude-3-5-sonnet": (3.00, 0.30, 15.00),
    "openai_realtime/gpt-4o-realtime-preview": (5.00, 2.50, 20.00),
}

# USD per 1,000 characters synthesized
TTS_RATES_PER_1K_CHARS: dict[str, float] = {
    "deepgram": 0.015,
    "cartesia": 0.038,
    "elevenlabs": 0.095,
    "openai": 0.015,
    "openai_realtime": 0.0,
}

# Native speech-to-speech audio rates (approx per audio minute)
REALTIME_AUDIO_PER_MIN_USD = 0.060
GEMINI_LIVE_AUDIO_PER_MIN_USD = 0.032


def init_otel_tracer() -> trace.Tracer:
    """Initialize OpenTelemetry tracer with optional OTLP export (Langfuse / Arize Phoenix)."""
    service_name = os.environ.get("OTEL_SERVICE_NAME", "voiceroute-worker")
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))

    otlp_endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if otlp_endpoint:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )
            from opentelemetry.sdk.trace.export import BatchSpanProcessor

            exporter = OTLPSpanExporter(endpoint=otlp_endpoint)
            provider.add_span_processor(BatchSpanProcessor(exporter))
            logger.info("OTLP trace export enabled -> %s", otlp_endpoint)
        except Exception:
            logger.exception("Failed to initialize OTLP exporter; continuing with local tracer")

    trace.set_tracer_provider(provider)
    return trace.get_tracer("voiceroute")


@dataclass(slots=True)
class TurnTimingState:
    """Monotonic nanosecond timestamps collected across a single conversation turn."""

    turn_index: int
    vad_speech_end_ns: int | None = None
    turn_commit_ns: int | None = None
    audio_end_ns: int | None = None
    stt_final_ns: int | None = None
    llm_start_ns: int | None = None
    llm_first_token_ns: int | None = None
    tool_start_ns: int | None = None
    tool_end_ns: int | None = None
    tts_start_ns: int | None = None
    tts_first_byte_ns: int | None = None
    barge_in_vad_ns: int | None = None
    barge_in_flush_ns: int | None = None

    # Optional pre-computed durations (from LiveKit MetricsCollectedEvent)
    endpointing_ms_override: float | None = None
    stt_ms_override: float | None = None
    llm_ttft_ms_override: float | None = None
    tool_call_ms_override: float | None = None
    tts_ttfb_ms_override: float | None = None
    barge_in_ms_override: float | None = None

    tool_name: str | None = None
    tool_idempotency_status: str | None = None
    user_transcript: str = ""
    agent_transcript: str = ""
    interrupted: bool = False

    @staticmethod
    def _diff_ms(start_ns: int | None, end_ns: int | None) -> float:
        if start_ns is None or end_ns is None or end_ns < start_ns:
            return 0.0
        return round((end_ns - start_ns) / 1_000_000.0, 2)

    @property
    def endpointing_ms(self) -> float:
        if self.endpointing_ms_override is not None:
            return round(self.endpointing_ms_override, 2)
        return self._diff_ms(self.vad_speech_end_ns, self.turn_commit_ns)

    @property
    def stt_ms(self) -> float:
        if self.stt_ms_override is not None:
            return round(self.stt_ms_override, 2)
        return self._diff_ms(self.audio_end_ns, self.stt_final_ns)

    @property
    def llm_ttft_ms(self) -> float:
        if self.llm_ttft_ms_override is not None:
            return round(self.llm_ttft_ms_override, 2)
        return self._diff_ms(self.llm_start_ns, self.llm_first_token_ns)

    @property
    def tool_call_ms(self) -> float:
        if self.tool_call_ms_override is not None:
            return round(self.tool_call_ms_override, 2)
        return self._diff_ms(self.tool_start_ns, self.tool_end_ns)

    @property
    def tts_ttfb_ms(self) -> float:
        if self.tts_ttfb_ms_override is not None:
            return round(self.tts_ttfb_ms_override, 2)
        return self._diff_ms(self.tts_start_ns, self.tts_first_byte_ns)

    @property
    def barge_in_ms(self) -> float | None:
        if self.barge_in_ms_override is not None:
            return round(self.barge_in_ms_override, 2)
        if self.barge_in_vad_ns is not None and self.barge_in_flush_ns is not None:
            return self._diff_ms(self.barge_in_vad_ns, self.barge_in_flush_ns)
        return None

    @property
    def total_turn_ms(self) -> float:
        """End-of-speech to first audible reply byte (north-star target: <800ms)."""
        if self.vad_speech_end_ns is not None and self.tts_first_byte_ns is not None:
            direct = self._diff_ms(self.vad_speech_end_ns, self.tts_first_byte_ns)
            if direct > 0:
                return direct
        return round(
            self.endpointing_ms
            + self.stt_ms
            + self.llm_ttft_ms
            + self.tool_call_ms
            + self.tts_ttfb_ms,
            2,
        )

    def to_payload(self, call_id: str) -> dict[str, Any]:
        return {
            "type": "turn_metrics",
            "call_id": call_id,
            "turn_index": self.turn_index,
            "timestamp": datetime.now(UTC).isoformat(),
            "endpointing_ms": self.endpointing_ms,
            "stt_ms": self.stt_ms,
            "llm_ttft_ms": self.llm_ttft_ms,
            "tool_call_ms": self.tool_call_ms,
            "tts_ttfb_ms": self.tts_ttfb_ms,
            "barge_in_ms": self.barge_in_ms,
            "total_turn_ms": self.total_turn_ms,
            "target_met": self.total_turn_ms < 800.0,
            "tool_name": self.tool_name,
            "tool_idempotency_status": self.tool_idempotency_status,
            "user_transcript": self.user_transcript,
            "agent_transcript": self.agent_transcript,
            "interrupted": self.interrupted,
        }


@dataclass
class CostMeter:
    """Real-time per-unit call cost meter comparing custom LiveKit stack vs Vapi/Retell."""

    mode: str = "cascade"
    telephony_channel: str = "webrtc"  # "webrtc" | "twilio_sip" | "telnyx_sip"
    transport: str = "livekit_cloud"  # "livekit_cloud" | "self_hosted"
    stt_key: str = "deepgram/nova-3"
    llm_key: str = "openai/gpt-4o-mini"
    tts_provider: str = "cartesia"
    baseline_wrapper: str = "retell"
    baseline_per_min_usd: float = 0.16

    started_monotonic: float = field(default_factory=time.monotonic)
    stt_audio_seconds: float = 0.0
    llm_prompt_tokens: int = 0
    llm_cached_tokens: int = 0
    llm_completion_tokens: int = 0
    tts_characters: int = 0
    manual_duration_seconds: float | None = None

    @property
    def elapsed_seconds(self) -> float:
        if self.manual_duration_seconds is not None:
            return max(0.0, self.manual_duration_seconds)
        return max(0.0, time.monotonic() - self.started_monotonic)

    @property
    def elapsed_minutes(self) -> float:
        return self.elapsed_seconds / 60.0

    def record_stt_audio(self, seconds: float) -> None:
        self.stt_audio_seconds += max(0.0, seconds)

    def record_llm_usage(
        self,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        cached_tokens: int = 0,
    ) -> None:
        self.llm_prompt_tokens += max(0, prompt_tokens)
        self.llm_cached_tokens += max(0, min(cached_tokens, prompt_tokens))
        self.llm_completion_tokens += max(0, completion_tokens)

    def record_tts_characters(self, text_or_count: str | int) -> None:
        if isinstance(text_or_count, str):
            self.tts_characters += len(text_or_count)
        else:
            self.tts_characters += max(0, text_or_count)

    def breakdown(self) -> dict[str, Any]:
        minutes = self.elapsed_minutes
        telephony_usd = minutes * TELEPHONY_RATES_PER_MIN.get(self.telephony_channel, 0.0)
        transport_usd = minutes * TRANSPORT_RATES_PER_MIN.get(self.transport, 0.004)

        if self.mode in ("openai_realtime", "gemini_live"):
            stt_usd = 0.0
            tts_usd = 0.0
            per_min_audio = (
                GEMINI_LIVE_AUDIO_PER_MIN_USD
                if self.mode == "gemini_live"
                else REALTIME_AUDIO_PER_MIN_USD
            )
            llm_usd = minutes * per_min_audio
            # Add explicit text token costs if tracked
            in_rate, cache_rate, out_rate = LLM_RATES_PER_1M_TOKENS.get(
                "openai_realtime/gpt-4o-realtime-preview", (5.0, 2.5, 20.0)
            )
            uncached = max(0, self.llm_prompt_tokens - self.llm_cached_tokens)
            llm_usd += (
                (uncached * in_rate)
                + (self.llm_cached_tokens * cache_rate)
                + (self.llm_completion_tokens * out_rate)
            ) / 1_000_000.0
        else:
            stt_minutes = (
                self.stt_audio_seconds / 60.0 if self.stt_audio_seconds > 0 else minutes
            )
            stt_usd = stt_minutes * STT_RATES_PER_MIN.get(self.stt_key, 0.0043)

            in_rate, cache_rate, out_rate = LLM_RATES_PER_1M_TOKENS.get(
                self.llm_key, (0.15, 0.075, 0.60)
            )
            uncached_prompt = max(0, self.llm_prompt_tokens - self.llm_cached_tokens)
            llm_usd = (
                (uncached_prompt * in_rate)
                + (self.llm_cached_tokens * cache_rate)
                + (self.llm_completion_tokens * out_rate)
            ) / 1_000_000.0

            tts_rate = TTS_RATES_PER_1K_CHARS.get(self.tts_provider, 0.038)
            tts_usd = (self.tts_characters / 1000.0) * tts_rate

        total_usd = telephony_usd + transport_usd + stt_usd + llm_usd + tts_usd
        # Compute effective $/min (guard against near-zero duration at call start)
        denom_min = max(minutes, 1.0 / 60.0)
        effective_per_min = total_usd / denom_min

        baseline_call_usd = minutes * self.baseline_per_min_usd
        savings_usd = max(0.0, baseline_call_usd - total_usd)
        savings_pct = (
            ((self.baseline_per_min_usd - effective_per_min) / self.baseline_per_min_usd) * 100.0
            if self.baseline_per_min_usd > 0
            else 0.0
        )

        return {
            "elapsed_seconds": round(self.elapsed_seconds, 2),
            "components_usd": {
                "telephony": round(telephony_usd, 6),
                "transport": round(transport_usd, 6),
                "stt": round(stt_usd, 6),
                "llm": round(llm_usd, 6),
                "tts": round(tts_usd, 6),
            },
            "units": {
                "stt_audio_seconds": round(self.stt_audio_seconds, 2),
                "llm_prompt_tokens": self.llm_prompt_tokens,
                "llm_cached_tokens": self.llm_cached_tokens,
                "llm_completion_tokens": self.llm_completion_tokens,
                "tts_characters": self.tts_characters,
            },
            "total_cost_usd": round(total_usd, 6),
            "effective_per_min_usd": round(effective_per_min, 4),
            "baseline_wrapper": self.baseline_wrapper,
            "baseline_per_min_usd": round(self.baseline_per_min_usd, 4),
            "baseline_call_cost_usd": round(baseline_call_usd, 6),
            "savings_usd": round(savings_usd, 6),
            "savings_pct": round(savings_pct, 1),
        }

    def monthly_projection(
        self,
        minutes_per_month: int,
        *,
        engineering_migration_cost_usd: float = 3500.0,
    ) -> dict[str, Any]:
        """Project monthly savings and break-even timeline vs Vapi/Retell."""
        snap = self.breakdown()
        custom_rate = snap["effective_per_min_usd"]
        wrapper_rate = self.baseline_per_min_usd
        custom_monthly = minutes_per_month * custom_rate
        wrapper_monthly = minutes_per_month * wrapper_rate
        monthly_savings = max(0.0, wrapper_monthly - custom_monthly)
        breakeven_months = (
            round(engineering_migration_cost_usd / monthly_savings, 2)
            if monthly_savings > 0
            else None
        )
        return {
            "minutes_per_month": minutes_per_month,
            "custom_per_min_usd": custom_rate,
            "wrapper_per_min_usd": wrapper_rate,
            "custom_monthly_usd": round(custom_monthly, 2),
            "wrapper_monthly_usd": round(wrapper_monthly, 2),
            "monthly_savings_usd": round(monthly_savings, 2),
            "annual_savings_usd": round(monthly_savings * 12.0, 2),
            "breakeven_months": breakeven_months,
        }


class CallTelemetryPublisher:
    """Streams live telemetry events via LiveKit DataChannel, Redis Pub/Sub, and OTEL."""

    DATA_TOPIC = "voiceroute.telemetry"

    def __init__(
        self,
        *,
        call_id: str,
        room_name: str,
        room: Any | None = None,
        redis_client: Any | None = None,
        tracer: trace.Tracer | None = None,
    ) -> None:
        self.call_id = call_id
        self.room_name = room_name
        self.room = room
        self.redis = redis_client
        self.tracer = tracer or trace.get_tracer("voiceroute")
        self.turns: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []

    async def publish(self, event: dict[str, Any]) -> None:
        """Broadcast an event to LiveKit DataChannel and Redis Pub/Sub."""
        enriched = {
            "call_id": self.call_id,
            "room_name": self.room_name,
            "timestamp": datetime.now(UTC).isoformat(),
            **event,
        }
        self.events.append(enriched)
        if enriched.get("type") == "turn_metrics":
            self.turns.append(enriched)

        encoded = json.dumps(enriched).encode("utf-8")

        # 1. LiveKit DataChannel (sub-50ms direct to browser studio)
        if self.room is not None and getattr(self.room, "local_participant", None) is not None:
            try:
                await self.room.local_participant.publish_data(
                    encoded,
                    reliable=True,
                    topic=self.DATA_TOPIC,
                )
            except Exception:
                logger.debug("DataChannel publish skipped/failed", exc_info=True)

        # 2. Redis Pub/Sub (for FastAPI SSE relay)
        if self.redis is not None:
            try:
                payload_str = encoded.decode("utf-8")
                await self.redis.publish(f"voiceroute:telemetry:{self.room_name}", payload_str)
                await self.redis.publish("voiceroute:telemetry:all", payload_str)
            except Exception:
                logger.debug("Redis pub/sub publish skipped/failed", exc_info=True)

    def record_turn_span(self, turn: TurnTimingState) -> None:
        """Emit an OpenTelemetry span summarizing every turn stage."""
        with self.tracer.start_as_current_span("voiceroute.turn") as span:
            span.set_attribute("call.id", self.call_id)
            span.set_attribute("turn.index", turn.turn_index)
            span.set_attribute("latency.endpointing_ms", turn.endpointing_ms)
            span.set_attribute("latency.stt_ms", turn.stt_ms)
            span.set_attribute("latency.llm_ttft_ms", turn.llm_ttft_ms)
            span.set_attribute("latency.tool_call_ms", turn.tool_call_ms)
            span.set_attribute("latency.tts_ttfb_ms", turn.tts_ttfb_ms)
            span.set_attribute("latency.total_turn_ms", turn.total_turn_ms)
            if turn.barge_in_ms is not None:
                span.set_attribute("latency.barge_in_ms", turn.barge_in_ms)
            if turn.tool_name:
                span.set_attribute("tool.name", turn.tool_name)
                span.set_attribute(
                    "tool.idempotency_status", turn.tool_idempotency_status or ""
                )
            span.set_attribute("turn.interrupted", turn.interrupted)
