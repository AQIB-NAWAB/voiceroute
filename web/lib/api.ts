import type { AgentConfigSummary, CallRecord, TokenResponse } from "./types";

const RAW_API_URL = process.env.NEXT_PUBLIC_API_URL;
export const API_BASE_URL =
  RAW_API_URL === "same-origin" || RAW_API_URL === ""
    ? ""
    : RAW_API_URL?.replace(/\/$/, "") ||
      (typeof window !== "undefined" &&
      window.location.hostname !== "localhost" &&
      window.location.hostname !== "127.0.0.1"
        ? ""
        : "http://localhost:8000");

export async function fetchHealth(): Promise<{
  status: string;
  db_backend: string;
  redis_connected: boolean;
  livekit_configured: boolean;
  agents_loaded: number;
}> {
  const res = await fetch(`${API_BASE_URL}/health`, { cache: "no-store" });
  if (!res.ok) throw new Error("API health check failed");
  return res.json();
}

export async function fetchAgents(): Promise<AgentConfigSummary[]> {
  const res = await fetch(`${API_BASE_URL}/api/agents`, { cache: "no-store" });
  if (!res.ok) throw new Error("Failed to load agents");
  const data = await res.json();
  return data.agents || [];
}

export async function mintCallToken(payload: {
  agent_id: string;
  participant_name?: string;
  overrides?: Record<string, unknown>;
}): Promise<TokenResponse> {
  const res = await fetch(`${API_BASE_URL}/api/token`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to mint LiveKit call token");
  }
  return res.json();
}

export async function startSimulatedCall(payload: {
  agent_id: string;
  room_name?: string;
  mode: string;
  tts_provider: string;
  llm_model: string;
  include_barge_in: boolean;
  include_booking: boolean;
  include_warm_transfer: boolean;
}): Promise<{ call_id: string; room_name: string; sse_url: string }> {
  const res = await fetch(`${API_BASE_URL}/api/demo/simulate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to start simulated call");
  }
  return res.json();
}

export async function fetchCalls(): Promise<{
  calls: CallRecord[];
  summary: {
    total_calls: number;
    p50_turn_ms: number;
    p95_turn_ms: number;
    avg_savings_pct: number;
  };
}> {
  const res = await fetch(`${API_BASE_URL}/api/calls`, { cache: "no-store" });
  if (!res.ok) throw new Error("Failed to fetch call history");
  return res.json();
}

export async function triggerOutboundDial(payload: {
  agent_id: string;
  to_number: string;
}): Promise<Record<string, unknown>> {
  const res = await fetch(`${API_BASE_URL}/api/outbound/dial`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error("Failed to trigger outbound dial");
  return res.json();
}

export async function provisionSipBlueprint(agentId: string): Promise<Record<string, unknown>> {
  const res = await fetch(`${API_BASE_URL}/api/sip/provision`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ agent_id: agentId, dry_run: true }),
  });
  if (!res.ok) throw new Error("Failed to generate SIP blueprint");
  return res.json();
}

export interface CalendarBooking {
  booking_id: string;
  call_id: string;
  date: string;
  time: string;
  service: string;
  caller_name: string;
  caller_phone: string;
  caller_email?: string;
  status: string;
  calendar_provider?: string;
  calendar_url?: string;
}

export interface CalendarStatusResponse {
  provider: "calcom" | "google" | "sandbox";
  connected: boolean;
  timezone: string;
  default_email: string;
  calcom: {
    configured: boolean;
    event_type_id: number | null;
    event_type_title: string;
  };
  google: {
    oauth_ready: boolean;
    connected: boolean;
    calendar_id: string;
    account_email: string;
  };
  bookings_count: number;
  bookings: CalendarBooking[];
}

export async function fetchCalendarStatus(): Promise<CalendarStatusResponse> {
  const res = await fetch(`${API_BASE_URL}/api/calendar/status`, { cache: "no-store" });
  if (!res.ok) throw new Error("Failed to load calendar status");
  return res.json();
}

export async function connectCalcom(payload: {
  api_key: string;
  timezone?: string;
  default_email?: string;
}): Promise<CalendarStatusResponse> {
  const res = await fetch(`${API_BASE_URL}/api/calendar/connect/calcom`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || "Failed to connect Cal.com");
  }
  return res.json();
}
