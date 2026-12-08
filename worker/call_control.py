"""Telephony call-control state machines: Warm Transfer with Whisper, Cold REFER, DTMF, and AMD.

Implements Phase 2 telecom capabilities so both LiveKit SIP trunks and the browser
debugger studio can exercise real attended transfers, keypad routing, and voicemail drops.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

logger = logging.getLogger("voiceroute.call_control")

AMDClassification = Literal["pending", "human", "voicemail", "fax"]
TransferState = Literal[
    "idle",
    "holding_caller",
    "dialing_target",
    "whispering_context",
    "awaiting_accept_dtmf",
    "bridged",
    "fallback_callback",
    "cold_transferred",
    "failed",
]


@dataclass(slots=True)
class DTMFEventResult:
    digit: str
    action: str | None
    collected_buffer: str
    buffer_complete: bool
    suppress_stt_until_monotonic: float

    def to_event(self) -> dict[str, Any]:
        return {
            "type": "dtmf_received",
            "digit": self.digit,
            "action": self.action,
            "collected_buffer": self.collected_buffer,
            "buffer_complete": self.buffer_complete,
        }


class DTMFRouter:
    """Routes live `sip_dtmf_received` digits to IVR actions or numeric code capture.

    Also maintains a brief STT-suppression window so keypad tones do not corrupt transcripts.
    """

    def __init__(
        self,
        routes: dict[str, str] | None = None,
        *,
        stt_suppression_ms: int = 350,
    ) -> None:
        self.routes = dict(routes or {})
        self.stt_suppression_sec = stt_suppression_ms / 1000.0
        self._capture_mode = False
        self._capture_max_digits = 6
        self._capture_buffer: list[str] = []
        self._suppress_until: float = 0.0

    def start_code_capture(self, max_digits: int = 6) -> None:
        """Switch temporarily into keypad code capture mode (e.g., booking code + #)."""
        self._capture_mode = True
        self._capture_max_digits = max_digits
        self._capture_buffer.clear()

    def stop_code_capture(self) -> str:
        code = "".join(self._capture_buffer)
        self._capture_mode = False
        self._capture_buffer.clear()
        return code

    def is_stt_suppressed(self, now_monotonic: float | None = None) -> bool:
        now = time.monotonic() if now_monotonic is None else now_monotonic
        return now < self._suppress_until

    def handle_digit(
        self, digit: str, *, now_monotonic: float | None = None
    ) -> DTMFEventResult:
        now = time.monotonic() if now_monotonic is None else now_monotonic
        clean_digit = digit.strip()
        self._suppress_until = now + self.stt_suppression_sec

        if self._capture_mode:
            if clean_digit == "#":
                code = self.stop_code_capture()
                return DTMFEventResult(
                    digit=clean_digit,
                    action="code_captured",
                    collected_buffer=code,
                    buffer_complete=True,
                    suppress_stt_until_monotonic=self._suppress_until,
                )
            if clean_digit == "*":
                self._capture_buffer.clear()
                return DTMFEventResult(
                    digit=clean_digit,
                    action="code_cleared",
                    collected_buffer="",
                    buffer_complete=False,
                    suppress_stt_until_monotonic=self._suppress_until,
                )
            self._capture_buffer.append(clean_digit)
            complete = len(self._capture_buffer) >= self._capture_max_digits
            code = "".join(self._capture_buffer)
            if complete:
                self._capture_mode = False
            return DTMFEventResult(
                digit=clean_digit,
                action="code_captured" if complete else "code_digit",
                collected_buffer=code,
                buffer_complete=complete,
                suppress_stt_until_monotonic=self._suppress_until,
            )

        action = self.routes.get(clean_digit)
        return DTMFEventResult(
            digit=clean_digit,
            action=action,
            collected_buffer="",
            buffer_complete=False,
            suppress_stt_until_monotonic=self._suppress_until,
        )


@dataclass
class AMDResult:
    classification: AMDClassification
    source: Literal["carrier_sip", "audio_cadence", "disabled"]
    initial_speech_sec: float = 0.0
    disposition: str = "in_progress"

    def to_event(self) -> dict[str, Any]:
        return {
            "type": "amd_decision",
            "classification": self.classification,
            "source": self.source,
            "initial_speech_sec": round(self.initial_speech_sec, 2),
            "disposition": self.disposition,
        }


class AMDDetector:
    """Outbound Answering Machine Detection supporting carrier SIP headers + cadence fallback.

    Cadence fallback heuristic:
    - Uninterrupted initial remote speech > 3.5s followed by silence/beep -> `voicemail`
    - Short natural greeting (0.15s .. 2.8s) followed by silence >= 0.45s -> `human`
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        voicemail_speech_threshold_sec: float = 3.5,
        pause_confirm_sec: float = 0.45,
        speech_rms_threshold: float = 0.012,
    ) -> None:
        self.enabled = enabled
        self.voicemail_speech_threshold_sec = voicemail_speech_threshold_sec
        self.pause_confirm_sec = pause_confirm_sec
        self.speech_rms_threshold = speech_rms_threshold

        self.classification: AMDClassification = "pending" if enabled else "human"
        self.source: Literal["carrier_sip", "audio_cadence", "disabled"] = (
            "disabled" if not enabled else "audio_cadence"
        )
        self._speech_start_at: float | None = None
        self._speech_duration_sec: float = 0.0
        self._pause_start_at: float | None = None

    def ingest_carrier_signal(self, raw_signal: str) -> AMDResult:
        """Process Twilio/Telnyx SIP AMD attribute values."""
        normalized = raw_signal.strip().lower()
        self.source = "carrier_sip"
        if normalized in ("human", "person"):
            self.classification = "human"
            return AMDResult("human", "carrier_sip", self._speech_duration_sec, "connected_human")
        if normalized in ("fax",):
            self.classification = "fax"
            return AMDResult("fax", "carrier_sip", self._speech_duration_sec, "fax_detected")
        if any(tok in normalized for tok in ("machine", "voicemail", "beep")):
            self.classification = "voicemail"
            return AMDResult(
                "voicemail", "carrier_sip", self._speech_duration_sec, "voicemail_detected"
            )
        return AMDResult(self.classification, "carrier_sip", self._speech_duration_sec, "pending")

    def observe_audio_cadence(
        self,
        rms: float,
        *,
        now_monotonic: float | None = None,
        beep_detected: bool = False,
    ) -> AMDResult:
        """Fallback cadence classifier when carrier SIP AMD headers are absent."""
        if not self.enabled:
            return AMDResult("human", "disabled", 0.0, "connected_human")
        if self.classification != "pending":
            return AMDResult(
                self.classification,
                self.source,
                self._speech_duration_sec,
                "voicemail_detected" if self.classification == "voicemail" else "connected_human",
            )

        now = time.monotonic() if now_monotonic is None else now_monotonic

        if beep_detected:
            self.classification = "voicemail"
            self.source = "audio_cadence"
            return AMDResult(
                "voicemail", "audio_cadence", self._speech_duration_sec, "voicemail_detected"
            )

        if rms >= self.speech_rms_threshold:
            if self._speech_start_at is None:
                self._speech_start_at = now
            self._pause_start_at = None
            self._speech_duration_sec = now - self._speech_start_at
            # Long uninterrupted greeting (>3.5s) is a strong voicemail prompt signature
            if self._speech_duration_sec >= self.voicemail_speech_threshold_sec:
                self.classification = "voicemail"
                self.source = "audio_cadence"
                return AMDResult(
                    "voicemail",
                    "audio_cadence",
                    self._speech_duration_sec,
                    "voicemail_detected",
                )
        else:
            if self._speech_start_at is not None:
                if self._pause_start_at is None:
                    self._pause_start_at = now
                pause_elapsed = now - self._pause_start_at
                if pause_elapsed >= self.pause_confirm_sec:
                    self.source = "audio_cadence"
                    if self._speech_duration_sec >= self.voicemail_speech_threshold_sec:
                        self.classification = "voicemail"
                        return AMDResult(
                            "voicemail",
                            "audio_cadence",
                            self._speech_duration_sec,
                            "voicemail_detected",
                        )
                    if self._speech_duration_sec >= 0.12:
                        self.classification = "human"
                        return AMDResult(
                            "human",
                            "audio_cadence",
                            self._speech_duration_sec,
                            "connected_human",
                        )

        return AMDResult("pending", "audio_cadence", self._speech_duration_sec, "analyzing")


EventEmitter = Callable[[dict[str, Any]], Awaitable[None]]
SpeakFn = Callable[[str], Awaitable[None]]
ConsultDialFn = Callable[[str, str], Awaitable[bool]]


@dataclass
class WarmTransferOutcome:
    state: TransferState
    target_number: str
    whisper_summary: str
    accepted: bool
    elapsed_sec: float
    disposition: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "target_number": self.target_number,
            "whisper_summary": self.whisper_summary,
            "accepted": self.accepted,
            "elapsed_sec": round(self.elapsed_sec, 2),
            "disposition": self.disposition,
            "message": self.message,
        }


class CallTransferController:
    """Orchestrates Warm (Attended) Transfers with Context Whisper and Cold SIP REFER.

    Warm Transfer Flow:
    1. Place caller on hold with hold message/audio.
    2. Dial human target on consult leg via LiveKit SIP outbound trunk.
    3. Speak concise context whisper to the human target.
    4. Wait up to `timeout_sec` (default 20s) for DTMF `1` (accept & bridge) or `2` (decline).
    5. On accept -> bridge caller & target; on timeout/decline -> return to caller with fallback callback.
    """

    def __init__(
        self,
        *,
        room_name: str,
        default_target: str,
        timeout_sec: int = 20,
        emit_event: EventEmitter | None = None,
        consult_dialer: ConsultDialFn | None = None,
        speak_to_target: SpeakFn | None = None,
    ) -> None:
        self.room_name = room_name
        self.default_target = default_target
        self.timeout_sec = timeout_sec
        self._emit = emit_event
        self._consult_dialer = consult_dialer
        self._speak_to_target = speak_to_target

        self.state: TransferState = "idle"
        self._dtmf_decision_future: asyncio.Future[str] | None = None
        self.history: list[dict[str, Any]] = []

    async def _publish(self, payload: dict[str, Any]) -> None:
        record = {"type": "transfer_state", **payload}
        self.history.append(record)
        if self._emit is not None:
            await self._emit(record)

    def submit_target_dtmf(self, digit: str) -> bool:
        """Deliver DTMF accept (`1`) or decline (`2`) from the consulted human agent."""
        if self._dtmf_decision_future is not None and not self._dtmf_decision_future.done():
            self._dtmf_decision_future.set_result(digit.strip())
            return True
        return False

    async def execute_warm_transfer(
        self,
        *,
        whisper_summary: str,
        target_number: str | None = None,
        timeout_sec: float | None = None,
        simulated_decision: str | None = None,
    ) -> WarmTransferOutcome:
        """Run full attended transfer state machine with whisper & DTMF 1 accept / timeout fallback."""
        start = time.monotonic()
        destination = target_number or self.default_target
        wait_timeout = self.timeout_sec if timeout_sec is None else timeout_sec

        # Stage 1: Put caller on hold
        self.state = "holding_caller"
        await self._publish(
            {
                "state": self.state,
                "target_number": destination,
                "detail": "Caller placed on hold with hold audio while contacting human specialist.",
            }
        )

        # Stage 2: Dial consult leg
        self.state = "dialing_target"
        await self._publish(
            {
                "state": self.state,
                "target_number": destination,
                "detail": f"Dialing consult SIP leg to {destination}...",
            }
        )
        if self._consult_dialer is not None:
            connected = await self._consult_dialer(self.room_name, destination)
            if not connected:
                self.state = "fallback_callback"
                elapsed = time.monotonic() - start
                await self._publish(
                    {
                        "state": self.state,
                        "target_number": destination,
                        "detail": "Consult leg failed to answer; returning caller to AI for callback capture.",
                    }
                )
                return WarmTransferOutcome(
                    state=self.state,
                    target_number=destination,
                    whisper_summary=whisper_summary,
                    accepted=False,
                    elapsed_sec=elapsed,
                    disposition="transfer_target_unavailable",
                    message=(
                        "Our specialist could not answer the consult line. "
                        "Offer to log a priority callback for the caller."
                    ),
                )

        # Stage 3: Speak Context Whisper to human target
        self.state = "whispering_context"
        whisper_prompt = (
            f"Incoming warm transfer from VoiceRoute. Context: {whisper_summary}. "
            "Press 1 to accept and bridge the caller, or press 2 to decline."
        )
        await self._publish(
            {
                "state": self.state,
                "target_number": destination,
                "whisper_summary": whisper_summary,
                "detail": whisper_prompt,
            }
        )
        if self._speak_to_target is not None:
            await self._speak_to_target(whisper_prompt)

        # Stage 4: Wait for DTMF 1 accept or timeout
        self.state = "awaiting_accept_dtmf"
        await self._publish(
            {
                "state": self.state,
                "target_number": destination,
                "timeout_sec": wait_timeout,
                "detail": f"Awaiting DTMF 1 accept from {destination} (timeout {wait_timeout}s)...",
            }
        )

        loop = asyncio.get_running_loop()
        self._dtmf_decision_future = loop.create_future()

        if simulated_decision is not None:
            self._dtmf_decision_future.set_result(simulated_decision)

        decision: str | None = None
        try:
            decision = await asyncio.wait_for(
                self._dtmf_decision_future, timeout=wait_timeout
            )
        except TimeoutError:
            decision = None
        finally:
            self._dtmf_decision_future = None

        elapsed = time.monotonic() - start

        if decision == "1":
            self.state = "bridged"
            await self._publish(
                {
                    "state": self.state,
                    "target_number": destination,
                    "detail": "Target pressed 1 — caller bridged to human agent.",
                }
            )
            return WarmTransferOutcome(
                state=self.state,
                target_number=destination,
                whisper_summary=whisper_summary,
                accepted=True,
                elapsed_sec=elapsed,
                disposition="warm_transfer_bridged",
                message=f"Warm transfer accepted by {destination}. Caller is now bridged.",
            )

        # Fallback: declined (DTMF 2) or 20s timeout
        self.state = "fallback_callback"
        reason = "declined by agent (DTMF 2)" if decision == "2" else f"timed out after {wait_timeout}s"
        await self._publish(
            {
                "state": self.state,
                "target_number": destination,
                "detail": f"Warm transfer {reason}; unholding caller for graceful callback.",
            }
        )
        return WarmTransferOutcome(
            state=self.state,
            target_number=destination,
            whisper_summary=whisper_summary,
            accepted=False,
            elapsed_sec=elapsed,
            disposition="transfer_timeout_fallback" if decision is None else "transfer_declined_fallback",
            message=(
                f"Transfer {reason}. Reassure the caller you are still on the line "
                "and collect their preferred callback time."
            ),
        )

    async def execute_cold_transfer(
        self,
        *,
        participant_identity: str,
        target_number: str | None = None,
        livekit_api: Any | None = None,
    ) -> dict[str, Any]:
        """Issue a blind SIP REFER via LiveKit SIP API."""
        destination = target_number or self.default_target
        transfer_uri = destination if destination.startswith("sip:") else f"tel:{destination}"

        if livekit_api is not None:
            from livekit.protocol.sip import TransferSIPParticipantRequest

            await livekit_api.sip.transfer_sip_participant(
                TransferSIPParticipantRequest(
                    room_name=self.room_name,
                    participant_identity=participant_identity,
                    transfer_to=transfer_uri,
                    play_dialtone=True,
                )
            )

        self.state = "cold_transferred"
        result = {
            "state": self.state,
            "participant_identity": participant_identity,
            "transfer_to": transfer_uri,
            "disposition": "cold_transfer_refer",
        }
        await self._publish(result)
        return result
