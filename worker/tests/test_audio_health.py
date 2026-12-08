"""Tests for inbound PCM16 RMS energy and >5s silent-leg (one-way audio) watchdog."""

from __future__ import annotations

import numpy as np

from worker.audio_health import AudioHealthMonitor


def _make_pcm16_frame(amplitude: int, samples: int = 320) -> bytes:
    arr = np.full(samples, amplitude, dtype=np.int16)
    return arr.tobytes()


def test_silent_leg_alert_triggers_after_five_seconds_zero_rms() -> None:
    monitor = AudioHealthMonitor(
        silent_rms_threshold=0.003,
        silent_alert_sec=5.0,
        answered_monotonic=100.0,
    )
    silence = _make_pcm16_frame(0)

    early = monitor.process_pcm16(silence, now_monotonic=103.0)
    assert early.silent_leg_alert is False
    assert early.one_way_audio_suspected is False

    late = monitor.process_pcm16(silence, now_monotonic=105.5)
    assert late.silent_leg_alert is True
    assert late.one_way_audio_suspected is True
    assert late.silent_duration_sec >= 5.0
    assert monitor.silent_leg_alert_triggered is True


def test_speech_frame_clears_active_silence_and_prevents_one_way_flag() -> None:
    monitor = AudioHealthMonitor(
        silent_rms_threshold=0.003,
        silent_alert_sec=5.0,
        answered_monotonic=200.0,
    )
    speech = _make_pcm16_frame(4000)
    silence = _make_pcm16_frame(0)

    snap_speech = monitor.process_pcm16(speech, now_monotonic=201.0)
    assert snap_speech.rms > 0.1
    assert snap_speech.silent_leg_alert is False
    assert snap_speech.total_speech_frames == 1

    # Silence after real speech is not flagged as zero-speech one-way audio
    snap_pause = monitor.process_pcm16(silence, now_monotonic=207.0)
    assert snap_pause.one_way_audio_suspected is False
