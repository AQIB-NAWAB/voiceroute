"""Pydantic YAML loader for single-file multi-client VoiceRoute agent configs."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")


def _expand_env_vars(value: Any) -> Any:
    """Recursively expand ${VAR} and ${VAR:-default} placeholders in loaded YAML."""
    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default_val = match.group(2) if match.group(2) is not None else ""
            resolved = os.environ.get(var_name, "").strip()
            if not resolved and var_name == "CALENDAR_API_URL":
                api_base = os.environ.get("API_BASE_URL", "http://localhost:8000").strip().rstrip("/")
                return f"{api_base}/api/mock-crm"
            return resolved if resolved else default_val

        return _ENV_PATTERN.sub(_replace, value)
    if isinstance(value, dict):
        return {k: _expand_env_vars(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env_vars(item) for item in value]
    return value


class CarriersConfig(BaseModel):
    primary: Literal["twilio", "telnyx"] = "twilio"
    fallback: Literal["twilio", "telnyx"] = "telnyx"


class TelephonyConfig(BaseModel):
    inbound_did: str = "+15551234567"
    carriers: CarriersConfig = Field(default_factory=CarriersConfig)
    warm_transfer_target: str = "+15559876543"
    transfer_timeout_sec: int = 20
    amd_enabled: bool = False
    voicemail_message: str = (
        "Hi, we tried reaching you regarding your request. Please give us a call back."
    )


class STTConfig(BaseModel):
    provider: Literal["deepgram", "openai"] = "deepgram"
    model: str = "nova-3"
    language: str = "en-US"


class LLMConfig(BaseModel):
    provider: Literal["openai", "anthropic", "groq", "openrouter", "xai"] = "openai"
    model: str = "gpt-4o-mini"
    temperature: float = 0.2


class TTSConfig(BaseModel):
    provider: Literal["cartesia", "deepgram", "elevenlabs", "openai"] = "deepgram"
    model: str = "aura-2-thalia-en"
    voice_id: str = "aura-2-thalia-en"


class PipelineConfig(BaseModel):
    vad: Literal["silero"] = "silero"
    min_endpointing_delay_ms: int = 450
    max_endpointing_delay_ms: int = 2200
    allow_interruptions: bool = True
    min_interruption_duration_ms: int = 180
    stt: STTConfig = Field(default_factory=STTConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)


class ToolConfig(BaseModel):
    name: str
    description: str = ""
    webhook_url: str
    timeout_ms: int = 2500
    require_explicit_confirmation: bool = False
    idempotent: bool = False


class PricingComparisonConfig(BaseModel):
    baseline_wrapper: Literal["retell", "vapi"] = "retell"
    baseline_per_min_usd: float = 0.16


class AgentConfig(BaseModel):
    agent_id: str
    display_name: str
    description: str = ""
    mode: Literal["cascade", "gemini_live", "openai_realtime"] = "cascade"
    greeting: str = "Hello! How can I help you today?"
    system_prompt: str = "You are a helpful voice assistant."
    telephony: TelephonyConfig = Field(default_factory=TelephonyConfig)
    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)
    dtmf_routes: dict[str, str] = Field(default_factory=dict)
    tools: list[ToolConfig] = Field(default_factory=list)
    pricing_comparison: PricingComparisonConfig = Field(
        default_factory=PricingComparisonConfig
    )
    source_path: str | None = None

    def get_tool(self, name: str) -> ToolConfig | None:
        for tool in self.tools:
            if tool.name == name:
                return tool
        return None

    def with_overrides(self, overrides: dict[str, Any] | None) -> AgentConfig:
        """Return a copy of the config with runtime studio overrides applied."""
        if not overrides:
            return self
        data = self.model_dump()
        if overrides.get("mode") in ("cascade", "gemini_live", "openai_realtime"):
            data["mode"] = overrides["mode"]
        if overrides.get("stt_provider"):
            data["pipeline"]["stt"]["provider"] = overrides["stt_provider"]
        if overrides.get("stt_model"):
            data["pipeline"]["stt"]["model"] = overrides["stt_model"]
        if overrides.get("llm_provider"):
            data["pipeline"]["llm"]["provider"] = overrides["llm_provider"]
        if overrides.get("llm_model"):
            data["pipeline"]["llm"]["model"] = overrides["llm_model"]
        if overrides.get("tts_provider"):
            data["pipeline"]["tts"]["provider"] = overrides["tts_provider"]
        if overrides.get("tts_voice_id"):
            data["pipeline"]["tts"]["voice_id"] = overrides["tts_voice_id"]
        if overrides.get("min_endpointing_delay_ms") is not None:
            data["pipeline"]["min_endpointing_delay_ms"] = int(
                overrides["min_endpointing_delay_ms"]
            )
        if overrides.get("amd_enabled") is not None:
            data["telephony"]["amd_enabled"] = bool(overrides["amd_enabled"])
        return AgentConfig.model_validate(data)


def load_agent_config(path: str | Path) -> AgentConfig:
    """Load and validate a single YAML agent configuration file."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Agent config not found: {file_path}")
    raw = yaml.safe_load(file_path.read_text(encoding="utf-8")) or {}
    expanded = _expand_env_vars(raw)
    config = AgentConfig.model_validate(expanded)
    config.source_path = str(file_path)
    return config


def discover_agents(agents_dir: str | Path = "agents") -> list[AgentConfig]:
    """Load all *.yaml agent configs in the agents directory."""
    directory = Path(agents_dir)
    if not directory.exists():
        return []
    configs: list[AgentConfig] = []
    for yaml_path in sorted(directory.glob("*.yaml")):
        configs.append(load_agent_config(yaml_path))
    return configs


def resolve_agent_config(
    *,
    agent_id: str | None = None,
    inbound_did: str | None = None,
    agents_dir: str | Path | None = None,
    default_config_path: str | Path | None = None,
) -> AgentConfig:
    """Resolve an agent config by agent_id, inbound SIP DID, or default fallback."""
    resolved_dir = Path(
        agents_dir or os.environ.get("VOICEROUTE_AGENTS_DIR", "agents")
    )
    configs = discover_agents(resolved_dir)

    if agent_id:
        for cfg in configs:
            if cfg.agent_id == agent_id:
                return cfg
    if inbound_did:
        normalized = inbound_did.strip()
        for cfg in configs:
            if cfg.telephony.inbound_did == normalized:
                return cfg

    fallback = Path(
        default_config_path
        or os.environ.get("VOICEROUTE_AGENT_CONFIG", "agents/demo-receptionist.yaml")
    )
    if fallback.exists():
        return load_agent_config(fallback)
    if configs:
        return configs[0]
    raise FileNotFoundError(
        f"No agent YAML configurations found in {resolved_dir} or at {fallback}"
    )
