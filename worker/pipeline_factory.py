"""Swappable Voice AI pipeline factory supporting Cascade and OpenAI Realtime modes.

Cascade mode wires Silero VAD + Deepgram/OpenAI STT + OpenAI/Anthropic LLM +
Cartesia/ElevenLabs/OpenAI TTS for LiveKit Agents v1.x `AgentSession`.
Realtime mode wires OpenAI Realtime speech-to-speech directly.
"""

from __future__ import annotations

import contextlib
import logging
import os
from dataclasses import dataclass, field
from typing import Any

from worker.config import AgentConfig

logger = logging.getLogger("voiceroute.pipeline_factory")


@dataclass(slots=True)
class PipelineBundle:
    """Resolved LiveKit Agents v1.x session components and pricing labels."""

    mode: str
    vad: Any = None
    stt: Any = None
    llm: Any = None
    tts: Any = None
    min_endpointing_delay: float = 0.45
    max_endpointing_delay: float = 2.2
    allow_interruptions: bool = True
    min_interruption_duration: float = 0.18
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_session_kwargs(self) -> dict[str, Any]:
        """Return keyword arguments ready to unpack into `AgentSession(...)`."""
        kwargs: dict[str, Any] = {
            "allow_interruptions": self.allow_interruptions,
            "min_interruption_duration": max(0.4, self.min_interruption_duration),
            "min_interruption_words": 2,
            "resume_false_interruption": True,
            "false_interruption_timeout": 1.2,
            "min_endpointing_delay": self.min_endpointing_delay,
            "max_endpointing_delay": self.max_endpointing_delay,
            "preemptive_generation": True,
        }
        if self.vad is not None:
            kwargs["vad"] = self.vad
        if self.stt is not None:
            kwargs["stt"] = self.stt
        if self.llm is not None:
            kwargs["llm"] = self.llm
        if self.tts is not None:
            kwargs["tts"] = self.tts
        return kwargs


def _build_vad(provider: str) -> Any:
    if provider != "silero":
        raise ValueError(f"Unsupported VAD provider: {provider}")
    from livekit.plugins import silero

    return silero.VAD.load(
        min_speech_duration=0.12,
        min_silence_duration=0.32,
        activation_threshold=0.60,
    )


def _build_stt(config: AgentConfig) -> Any:
    stt_cfg = config.pipeline.stt
    if stt_cfg.provider == "deepgram":
        from livekit.plugins import deepgram

        return deepgram.STT(
            model=stt_cfg.model,
            language=stt_cfg.language,
            interim_results=True,
            punctuate=True,
            smart_format=False,
            no_delay=True,
            endpointing_ms=50,
        )
    if stt_cfg.provider == "openai":
        from livekit.plugins import openai

        return openai.STT(
            model=stt_cfg.model or "gpt-4o-mini-transcribe",
            language=stt_cfg.language.split("-")[0],
        )
    raise ValueError(f"Unsupported STT provider: {stt_cfg.provider}")


def _build_llm(config: AgentConfig) -> Any:
    llm_cfg = config.pipeline.llm
    if llm_cfg.provider == "openai":
        from livekit.plugins import openai

        return openai.LLM(
            model=llm_cfg.model,
            temperature=llm_cfg.temperature,
        )
    if llm_cfg.provider == "groq":
        from livekit.plugins import openai

        api_key = os.environ.get("GROQ_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("Groq provider selected but GROQ_API_KEY is not set.")
        # Map deprecated Groq Llama IDs automatically to active ultra-fast Qwen 3.8 27B
        model = llm_cfg.model or "qwen/qwen3.8-27b"
        if model in ("llama-3.3-70b-versatile", "llama-3.1-8b-instant"):
            model = "qwen/qwen3.8-27b"
        extra_body: dict[str, Any] = {}
        if "qwen" in model:
            extra_body["reasoning_effort"] = "none"
        elif "gpt-oss" in model:
            extra_body["reasoning_effort"] = "low"
        return openai.LLM(
            model=model,
            base_url="https://api.groq.com/openai/v1",
            api_key=api_key,
            temperature=llm_cfg.temperature,
            extra_body=extra_body or None,
            _strict_tool_schema=False,
        )
    if llm_cfg.provider == "openrouter":
        from livekit.plugins import openai

        api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("OpenRouter provider selected but OPENROUTER_API_KEY is not set.")
        return openai.LLM.with_openrouter(
            model=llm_cfg.model or "openai/gpt-4o-mini",
            api_key=api_key,
            temperature=llm_cfg.temperature,
        )
    if llm_cfg.provider == "xai":
        from livekit.plugins import openai

        api_key = os.environ.get("XAI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("xAI Grok provider selected but XAI_API_KEY is not set.")
        return openai.LLM.with_x_ai(
            model=llm_cfg.model or "grok-3-mini",
            api_key=api_key,
            temperature=llm_cfg.temperature,
        )
    if llm_cfg.provider == "anthropic":
        try:
            from livekit.plugins import anthropic
        except ImportError as exc:
            raise RuntimeError(
                "Anthropic provider selected but livekit-plugins-anthropic is not installed. "
                "Install with: uv sync --extra anthropic"
            ) from exc
        return anthropic.LLM(
            model=llm_cfg.model,
            temperature=llm_cfg.temperature,
        )
    raise ValueError(f"Unsupported LLM provider: {llm_cfg.provider}")


def _build_tts(config: AgentConfig) -> Any:
    tts_cfg = config.pipeline.tts
    if tts_cfg.provider == "deepgram":
        from livekit.plugins import deepgram

        model = tts_cfg.model if tts_cfg.model.startswith("aura-") else "aura-2-thalia-en"
        tts_instance = deepgram.TTS(model=model, sample_rate=16000)
        with contextlib.suppress(Exception):
            tts_instance.prewarm()
        return tts_instance
    if tts_cfg.provider == "cartesia":
        from livekit.plugins import cartesia

        model = tts_cfg.model if tts_cfg.model.startswith("sonic") else "sonic-2"
        return cartesia.TTS(
            model=model,
            voice=tts_cfg.voice_id,
        )
    if tts_cfg.provider == "elevenlabs":
        try:
            from livekit.plugins import elevenlabs
        except ImportError as exc:
            raise RuntimeError(
                "ElevenLabs provider selected but livekit-plugins-elevenlabs is not installed. "
                "Install with: uv sync --extra elevenlabs"
            ) from exc
        return elevenlabs.TTS(
            model=tts_cfg.model or "eleven_flash_v2_5",
            voice_id=tts_cfg.voice_id,
        )
    if tts_cfg.provider == "openai":
        from livekit.plugins import openai

        voice = tts_cfg.voice_id if tts_cfg.voice_id in {
            "alloy", "ash", "coral", "echo", "fable", "onyx", "nova", "sage", "shimmer"
        } else "coral"
        return openai.TTS(
            model=tts_cfg.model or "gpt-4o-mini-tts",
            voice=voice,
        )
    raise ValueError(f"Unsupported TTS provider: {tts_cfg.provider}")


def build_pipeline(
    config: AgentConfig,
    *,
    prewarmed_vad: Any | None = None,
) -> PipelineBundle:
    """Build either a Cascade or OpenAI Realtime LiveKit voice pipeline."""
    pipe = config.pipeline
    min_ep = pipe.min_endpointing_delay_ms / 1000.0
    max_ep = pipe.max_endpointing_delay_ms / 1000.0
    min_int = pipe.min_interruption_duration_ms / 1000.0

    if config.mode == "gemini_live":
        google_key = os.environ.get("GOOGLE_API_KEY", "").strip()
        gemini_model = os.environ.get("GEMINI_LIVE_MODEL", "google/gemini-live").strip()
        voice = "Aoede"

        realtime_model: Any = None
        if google_key:
            try:
                from livekit.plugins import google

                direct_model = gemini_model.removeprefix("google/")
                if direct_model == "gemini-live":
                    direct_model = "gemini-4-live"
                realtime_model = google.realtime.RealtimeModel(
                    model=direct_model,
                    api_key=google_key,
                    voice=voice,
                    temperature=pipe.llm.temperature,
                )
                logger.info(
                    "Building Gemini 4 Live (direct Google API) pipeline for agent=%s model=%s",
                    config.agent_id,
                    direct_model,
                )
            except ImportError:
                realtime_model = None

        if realtime_model is None:
            from livekit.agents import inference

            lk_model = gemini_model if "/" in gemini_model else f"google/{gemini_model}"
            if lk_model == "google/gemini-4-live":
                lk_model = "google/gemini-live"
            realtime_model = inference.RealtimeModel(
                model=lk_model,
                voice=voice,
            )
            logger.info(
                "Building Gemini Live (LiveKit Inference) pipeline for agent=%s model=%s",
                config.agent_id,
                lk_model,
            )

        return PipelineBundle(
            mode="gemini_live",
            vad=prewarmed_vad,
            llm=realtime_model,
            min_endpointing_delay=min_ep,
            max_endpointing_delay=max_ep,
            allow_interruptions=pipe.allow_interruptions,
            min_interruption_duration=min_int,
            metadata={
                "mode": "gemini_live",
                "stt_provider": "gemini_live",
                "llm_provider": "google",
                "llm_model": gemini_model,
                "tts_provider": "gemini_live",
                "voice": voice,
            },
        )

    if config.mode == "openai_realtime":
        from livekit.plugins import openai

        logger.info(
            "Building OpenAI Realtime pipeline for agent=%s", config.agent_id
        )
        realtime_model = openai.realtime.RealtimeModel(
            model="gpt-4o-realtime-preview",
            voice="coral",
            temperature=pipe.llm.temperature,
        )
        return PipelineBundle(
            mode="openai_realtime",
            vad=prewarmed_vad,
            llm=realtime_model,
            min_endpointing_delay=min_ep,
            max_endpointing_delay=max_ep,
            allow_interruptions=pipe.allow_interruptions,
            min_interruption_duration=min_int,
            metadata={
                "mode": "openai_realtime",
                "stt_provider": "openai_realtime",
                "llm_provider": "openai_realtime",
                "llm_model": "gpt-4o-realtime-preview",
                "tts_provider": "openai_realtime",
            },
        )

    logger.info(
        "Building Cascade pipeline for agent=%s (stt=%s/%s, llm=%s/%s, tts=%s/%s)",
        config.agent_id,
        pipe.stt.provider,
        pipe.stt.model,
        pipe.llm.provider,
        pipe.llm.model,
        pipe.tts.provider,
        pipe.tts.model,
    )
    vad = prewarmed_vad if prewarmed_vad is not None else _build_vad(pipe.vad)
    stt = _build_stt(config)
    llm = _build_llm(config)
    tts = _build_tts(config)

    return PipelineBundle(
        mode="cascade",
        vad=vad,
        stt=stt,
        llm=llm,
        tts=tts,
        min_endpointing_delay=min_ep,
        max_endpointing_delay=max_ep,
        allow_interruptions=pipe.allow_interruptions,
        min_interruption_duration=min_int,
        metadata={
            "mode": "cascade",
            "vad": pipe.vad,
            "stt_provider": pipe.stt.provider,
            "stt_model": pipe.stt.model,
            "llm_provider": pipe.llm.provider,
            "llm_model": pipe.llm.model,
            "tts_provider": pipe.tts.provider,
            "tts_model": pipe.tts.model,
        },
    )
