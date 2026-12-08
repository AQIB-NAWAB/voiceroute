"""Tests for DTMF routing, Outbound AMD cadence/SIP branching, and Warm Transfer state machine."""

from __future__ import annotations

import asyncio

import pytest

from worker.call_control import AMDDetector, CallTransferController, DTMFRouter


def test_dtmf_menu_routing_and_stt_suppression() -> None:
    router = DTMFRouter(
        {"1": "schedule_appointment", "2": "billing_faq", "0": "warm_transfer"},
        stt_suppression_ms=350,
    )
    res = router.handle_digit("0", now_monotonic=10.0)
    assert res.action == "warm_transfer"
    assert router.is_stt_suppressed(now_monotonic=10.2) is True
    assert router.is_stt_suppressed(now_monotonic=10.5) is False


def test_dtmf_multi_digit_code_capture() -> None:
    router = DTMFRouter({"1": "schedule"})
    router.start_code_capture(max_digits=4)
    assert router.handle_digit("4").buffer_complete is False
    assert router.handle_digit("8").buffer_complete is False
    assert router.handle_digit("2").buffer_complete is False
    done = router.handle_digit("#")
    assert done.buffer_complete is True
    assert done.action == "code_captured"
    assert done.collected_buffer == "482"


def test_amd_carrier_signal_and_cadence_fallback() -> None:
    # Carrier signal path
    amd_sip = AMDDetector(enabled=True)
    res_sip = amd_sip.ingest_carrier_signal("machine_end_beep")
    assert res_sip.classification == "voicemail"
    assert res_sip.source == "carrier_sip"

    # Cadence fallback: >3.5s uninterrupted initial greeting -> voicemail
    amd_vm = AMDDetector(enabled=True, voicemail_speech_threshold_sec=3.5)
    assert amd_vm.observe_audio_cadence(0.08, now_monotonic=0.0).classification == "pending"
    assert amd_vm.observe_audio_cadence(0.09, now_monotonic=2.0).classification == "pending"
    vm_res = amd_vm.observe_audio_cadence(0.08, now_monotonic=3.6)
    assert vm_res.classification == "voicemail"

    # Cadence fallback: short greeting (0.8s) + 0.5s pause -> human
    amd_human = AMDDetector(enabled=True, voicemail_speech_threshold_sec=3.5)
    amd_human.observe_audio_cadence(0.08, now_monotonic=0.0)
    amd_human.observe_audio_cadence(0.08, now_monotonic=0.8)
    amd_human.observe_audio_cadence(0.001, now_monotonic=0.9)
    human_res = amd_human.observe_audio_cadence(0.001, now_monotonic=1.45)
    assert human_res.classification == "human"


@pytest.mark.asyncio
async def test_warm_transfer_accept_via_dtmf_1() -> None:
    events: list[str] = []

    async def record_event(ev: dict) -> None:
        events.append(ev["state"])

    ctrl = CallTransferController(
        room_name="vr-test",
        default_target="+15559876543",
        timeout_sec=2,
        emit_event=record_event,
    )

    async def press_one() -> None:
        await asyncio.sleep(0.02)
        ctrl.submit_target_dtmf("1")

    asyncio.create_task(press_one())
    outcome = await ctrl.execute_warm_transfer(
        whisper_summary="Sarah Chen asking about emergency dental visit."
    )

    assert outcome.accepted is True
    assert outcome.state == "bridged"
    assert outcome.disposition == "warm_transfer_bridged"
    assert events == [
        "holding_caller",
        "dialing_target",
        "whispering_context",
        "awaiting_accept_dtmf",
        "bridged",
    ]


@pytest.mark.asyncio
async def test_warm_transfer_timeout_falls_back_to_callback() -> None:
    ctrl = CallTransferController(
        room_name="vr-test-timeout",
        default_target="+15559876543",
        timeout_sec=1,
    )
    outcome = await ctrl.execute_warm_transfer(
        whisper_summary="Caller needs billing help.",
        timeout_sec=0.05,
    )

    assert outcome.accepted is False
    assert outcome.state == "fallback_callback"
    assert outcome.disposition == "transfer_timeout_fallback"
