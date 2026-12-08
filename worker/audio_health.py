"""Real-time inbound audio health monitor and silent-leg (one-way audio) watchdog.

Computes inbound PCM16 RMS energy on every frame and flags >5s of near-zero RMS
after call answer so one-way RTP/carrier ringback defects are surfaced immediately.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np


@dataclass(slots=True)
class AudioHealthSnapshot:
    rms: float
    dbfs: float
    silent_duration_sec: float
    silent_leg_alert: bool
    one_way_audio_suspected: bool
    frames_processed: int
    total_speech_frames: int

    def to_event(self) -> dict[str, Any]:
        return {
            "type": "audio_health",
            "rms": round(self.rms, 5),
            "dbfs": round(self.dbfs, 1),
            "silent_duration_sec": round(self.silent_duration_sec, 2),
            "silent_leg_alert": self.silent_leg_alert,
            "one_way_audio_suspected": self.one_way_audio_suspected,
            "frames_processed": self.frames_processed,
            "total_speech_frames": self.total_speech_frames,
        }


@dataclass
class AudioHealthMonitor:
    """Monitors inbound caller audio RMS energy and raises a silent-leg alert after >5s."""

    silent_rms_threshold: float = 0.003
    silent_alert_sec: float = 5.0
    answered_monotonic: float = field(default_factory=time.monotonic)

    last_rms: float = 0.0
    last_dbfs: float = -96.0
    frames_processed: int = 0
    total_speech_frames: int = 0
    _silence_started_at: float | None = None
    _last_voice_at: float | None = None
    silent_leg_alert_triggered: bool = False

    @staticmethod
    def compute_pcm16_rms(pcm_bytes: bytes | bytearray | memoryview) -> float:
        """Return normalized RMS energy in [0.0, 1.0] for 16-bit signed PCM audio."""
        if not pcm_bytes:
            return 0.0
        samples = np.frombuffer(pcm_bytes, dtype=np.int16)
        if samples.size == 0:
            return 0.0
        normalized = samples.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(normalized * normalized)))
        return min(1.0, max(0.0, rms))

    @staticmethod
    def rms_to_dbfs(rms: float) -> float:
        if rms <= 1e-5:
            return -96.0
        return max(-96.0, 20.0 * math.log10(rms))

    def process_pcm16(
        self,
        pcm_bytes: bytes | bytearray | memoryview,
        *,
        now_monotonic: float | None = None,
    ) -> AudioHealthSnapshot:
        """Ingest an inbound PCM16 audio frame and return updated health metrics."""
        rms = self.compute_pcm16_rms(pcm_bytes)
        return self.process_rms(rms, now_monotonic=now_monotonic)

    def process_rms(
        self,
        rms: float,
        *,
        now_monotonic: float | None = None,
    ) -> AudioHealthSnapshot:
        """Update watchdog state directly from a pre-computed RMS value."""
        now = time.monotonic() if now_monotonic is None else now_monotonic
        self.frames_processed += 1
        self.last_rms = rms
        self.last_dbfs = self.rms_to_dbfs(rms)

        if rms >= self.silent_rms_threshold:
            self.total_speech_frames += 1
            self._last_voice_at = now
            self._silence_started_at = None
            silent_duration = 0.0
        else:
            if self._silence_started_at is None:
                self._silence_started_at = (
                    self.answered_monotonic if self._last_voice_at is None else now
                )
            silent_duration = max(0.0, now - self._silence_started_at)

        alert = silent_duration >= self.silent_alert_sec
        if alert:
            self.silent_leg_alert_triggered = True

        # One-way audio is strongly suspected if we have received zero voice frames
        # for >= silent_alert_sec right after call answer.
        one_way_suspected = alert and self.total_speech_frames == 0

        return AudioHealthSnapshot(
            rms=self.last_rms,
            dbfs=self.last_dbfs,
            silent_duration_sec=silent_duration,
            silent_leg_alert=alert,
            one_way_audio_suspected=one_way_suspected,
            frames_processed=self.frames_processed,
            total_speech_frames=self.total_speech_frames,
        )
