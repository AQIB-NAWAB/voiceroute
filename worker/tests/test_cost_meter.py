"""Tests for live CostMeter unit accounting and Vapi/Retell savings projections."""

from __future__ import annotations

from worker.telemetry import CostMeter


def test_cascade_cost_meter_beats_retell_baseline_by_over_65_percent() -> None:
    meter = CostMeter(
        mode="cascade",
        telephony_channel="twilio_sip",
        transport="livekit_cloud",
        stt_key="deepgram/nova-3",
        llm_key="openai/gpt-4o-mini",
        tts_provider="cartesia",
        baseline_wrapper="retell",
        baseline_per_min_usd=0.16,
        manual_duration_seconds=120.0,  # 2 minutes
    )
    meter.record_stt_audio(120.0)
    meter.record_llm_usage(
        prompt_tokens=3000,
        cached_tokens=2000,
        completion_tokens=350,
    )
    meter.record_tts_characters(1100)

    snap = meter.breakdown()
    assert snap["elapsed_seconds"] == 120.0
    assert snap["effective_per_min_usd"] < 0.05
    assert snap["baseline_per_min_usd"] == 0.16
    assert snap["savings_pct"] > 65.0
    assert snap["savings_usd"] > 0.20


def test_prompt_caching_reduces_llm_cost() -> None:
    uncached = CostMeter(
        mode="cascade",
        telephony_channel="webrtc",
        llm_key="openai/gpt-4o-mini",
        manual_duration_seconds=60.0,
    )
    uncached.record_llm_usage(prompt_tokens=100_000, cached_tokens=0, completion_tokens=1000)

    cached = CostMeter(
        mode="cascade",
        telephony_channel="webrtc",
        llm_key="openai/gpt-4o-mini",
        manual_duration_seconds=60.0,
    )
    cached.record_llm_usage(prompt_tokens=100_000, cached_tokens=80_000, completion_tokens=1000)

    assert cached.breakdown()["components_usd"]["llm"] < uncached.breakdown()["components_usd"]["llm"]


def test_monthly_migration_projection_and_breakeven() -> None:
    meter = CostMeter(
        mode="cascade",
        telephony_channel="twilio_sip",
        transport="livekit_cloud",
        stt_key="deepgram/nova-3",
        llm_key="openai/gpt-4o-mini",
        tts_provider="cartesia",
        baseline_wrapper="retell",
        baseline_per_min_usd=0.16,
        manual_duration_seconds=60.0,
    )
    meter.record_stt_audio(60.0)
    meter.record_llm_usage(prompt_tokens=1500, cached_tokens=900, completion_tokens=180)
    meter.record_tts_characters(550)

    proj = meter.monthly_projection(25_000, engineering_migration_cost_usd=3500.0)
    assert proj["monthly_savings_usd"] > 2500.0
    assert proj["annual_savings_usd"] > 30000.0
    assert proj["breakeven_months"] is not None
    assert proj["breakeven_months"] < 1.5
