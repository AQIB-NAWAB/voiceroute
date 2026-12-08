export interface AgentConfigSummary {
  agent_id: string;
  display_name: string;
  description: string;
  mode: "cascade" | "gemini_live" | "openai_realtime";
  greeting: string;
  telephony: {
    inbound_did: string;
    carriers: {
      primary: string;
      fallback: string;
    };
    warm_transfer_target: string;
    transfer_timeout_sec: number;
    amd_enabled: boolean;
    voicemail_message: string;
  };
  pipeline: {
    vad: string;
    min_endpointing_delay_ms: number;
    stt: { provider: string; model: string; language: string };
    llm: { provider: string; model: string; temperature: number };
    tts: { provider: string; model: string; voice_id: string };
  };
  dtmf_routes: Record<string, string>;
  pricing_comparison: {
    baseline_wrapper: "retell" | "vapi";
    baseline_per_min_usd: number;
  };
}

export interface TurnMetric {
  turn_index: number;
  timestamp?: string;
  endpointing_ms: number;
  stt_ms: number;
  llm_ttft_ms: number;
  tool_call_ms: number;
  tts_ttfb_ms: number;
  barge_in_ms: number | null;
  total_turn_ms: number;
  target_met?: boolean;
  tool_name: string | null;
  tool_idempotency_status: string | null;
  user_transcript: string;
  agent_transcript: string;
  interrupted: boolean;
}

export interface CostBreakdown {
  elapsed_seconds: number;
  components_usd: {
    telephony: number;
    transport: number;
    stt: number;
    llm: number;
    tts: number;
  };
  units: {
    stt_audio_seconds: number;
    llm_prompt_tokens: number;
    llm_cached_tokens: number;
    llm_completion_tokens: number;
    tts_characters: number;
  };
  total_cost_usd: number;
  effective_per_min_usd: number;
  baseline_wrapper: string;
  baseline_per_min_usd: number;
  baseline_call_cost_usd: number;
  savings_usd: number;
  savings_pct: number;
}

export interface AudioHealthEvent {
  rms: number;
  dbfs: number;
  silent_duration_sec: number;
  silent_leg_alert: boolean;
  one_way_audio_suspected: boolean;
  frames_processed: number;
  total_speech_frames: number;
}

export interface TransferStateEvent {
  state: string;
  target_number?: string;
  detail?: string;
  whisper_summary?: string;
  timestamp?: string;
}

export interface CallRecord {
  call_id: string;
  room_name: string;
  agent_id: string;
  display_name: string;
  mode: string;
  disposition: string;
  silent_leg_alert: boolean;
  created_at: string;
  pipeline: Record<string, unknown>;
  cost: CostBreakdown;
  turns: TurnMetric[];
}

export interface TokenResponse {
  call_id: string;
  room_name: string;
  livekit_url: string;
  livekit_configured: boolean;
  token: string;
  agent: AgentConfigSummary;
}
