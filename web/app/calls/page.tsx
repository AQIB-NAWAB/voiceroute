"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import {
  Activity,
  AlertTriangle,
  AudioWaveform,
  Calendar,
  CalendarCheck2,
  Check,
  CheckCircle2,
  ChevronRight,
  Clock,
  Copy,
  DollarSign,
  ExternalLink,
  History,
  MessageSquare,
  Network,
  Phone,
  PhoneCall,
  PhoneForwarded,
  PhoneOff,
  RefreshCw,
  Search,
  TrendingDown,
  Voicemail,
  X,
  Zap,
} from "lucide-react";
import { LatencyWaterfall } from "@/components/LatencyWaterfall";
import {
  fetchCalendarStatus,
  fetchCalls,
  provisionSipBlueprint,
  type CalendarStatusResponse,
} from "@/lib/api";
import type { CallRecord } from "@/lib/types";

const AGENT_AVATAR_STYLES: Record<string, string> = {
  "acme-dental-receptionist": "bg-gradient-to-br from-sky-500 to-blue-600 text-white",
  "apex-solar-outbound": "bg-gradient-to-br from-violet-500 to-indigo-600 text-white",
  "pulsecare-medical-intake": "bg-gradient-to-br from-rose-500 to-pink-600 text-white",
  "skyline-real-estate": "bg-gradient-to-br from-amber-500 to-orange-600 text-white",
  "summit-hvac-dispatch": "bg-gradient-to-br from-emerald-500 to-teal-600 text-white",
};

const FALLBACK_AVATARS = [
  "bg-gradient-to-br from-sky-500 to-blue-600 text-white",
  "bg-gradient-to-br from-emerald-500 to-teal-600 text-white",
  "bg-gradient-to-br from-rose-500 to-pink-600 text-white",
  "bg-gradient-to-br from-violet-500 to-indigo-600 text-white",
  "bg-gradient-to-br from-amber-500 to-orange-600 text-white",
];

function getInitials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "VR";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[1][0]}`.toUpperCase();
}

function getAvatarClass(agentId: string): string {
  if (AGENT_AVATAR_STYLES[agentId]) return AGENT_AVATAR_STYLES[agentId];
  let hash = 0;
  for (let i = 0; i < agentId.length; i++) {
    hash = (hash * 31 + agentId.charCodeAt(i)) % FALLBACK_AVATARS.length;
  }
  return FALLBACK_AVATARS[Math.abs(hash) % FALLBACK_AVATARS.length];
}

function formatDuration(seconds: number): string {
  const total = Math.max(0, Math.round(seconds || 0));
  if (total < 60) return `${total}s`;
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}m ${String(secs).padStart(2, "0")}s`;
}

function formatRelativeTime(iso?: string): string {
  if (!iso) return "Recent";
  const ts = new Date(iso).getTime();
  if (Number.isNaN(ts)) return "Recent";
  const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (diffSec < 60) return "Just now";
  if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
  if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
  return new Date(ts).toLocaleDateString([], { month: "short", day: "numeric" });
}

function formatFullTimestamp(iso?: string): string {
  if (!iso) return "Recorded session";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "Recorded session";
  return dt.toLocaleString([], {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
}

function formatEngineMode(mode?: string): string {
  switch (mode) {
    case "gemini_live":
      return "Gemini 4 Live";
    case "openai_realtime":
      return "OpenAI Realtime";
    case "cascade":
      return "Voice Cascade";
    default:
      return "LiveKit Voice";
  }
}

type DispositionMeta = {
  label: string;
  category: "completed" | "transferred" | "voicemail" | "alert";
  icon: typeof CheckCircle2;
  textClass: string;
  bgClass: string;
};

function getDispositionMeta(disposition: string, silentLegAlert?: boolean): DispositionMeta {
  const normalized = (disposition || "completed").toLowerCase();
  if (silentLegAlert) {
    return {
      label: "Silent Audio",
      category: "alert",
      icon: AlertTriangle,
      textClass: "text-rose-700",
      bgClass: "bg-rose-50 ring-rose-200/80",
    };
  }
  if (normalized.includes("transfer")) {
    return {
      label: "Transferred",
      category: "transferred",
      icon: PhoneForwarded,
      textClass: "text-sky-700",
      bgClass: "bg-sky-50 ring-sky-200/80",
    };
  }
  if (normalized.includes("voicemail")) {
    return {
      label: "Voicemail",
      category: "voicemail",
      icon: Voicemail,
      textClass: "text-amber-700",
      bgClass: "bg-amber-50 ring-amber-200/80",
    };
  }
  if (normalized.includes("caller_completed")) {
    return {
      label: "Ended Cleanly",
      category: "completed",
      icon: CheckCircle2,
      textClass: "text-emerald-700",
      bgClass: "bg-emerald-50 ring-emerald-200/80",
    };
  }
  return {
    label: "Completed",
    category: "completed",
    icon: CheckCircle2,
    textClass: "text-emerald-700",
    bgClass: "bg-emerald-50 ring-emerald-200/80",
  };
}

function getAverageTurnMs(call: CallRecord): number | null {
  if (!call.turns || call.turns.length === 0) return null;
  const total = call.turns.reduce((sum, t) => sum + (t.total_turn_ms || 0), 0);
  return Math.round(total / call.turns.length);
}

type FilterKey = "all" | "completed" | "transferred" | "voicemail";

export default function CallDiagnosticsPage() {
  const [calls, setCalls] = useState<CallRecord[]>([]);
  const [summary, setSummary] = useState({
    total_calls: 0,
    p50_turn_ms: 0,
    p95_turn_ms: 0,
    avg_savings_pct: 0,
  });
  const [selectedCallId, setSelectedCallId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [searchQuery, setSearchQuery] = useState("");
  const [filter, setFilter] = useState<FilterKey>("all");
  const [sipBlueprint, setSipBlueprint] = useState<string>("");
  const [sipLoading, setSipLoading] = useState(false);
  const [copiedId, setCopiedId] = useState(false);
  const [copiedSip, setCopiedSip] = useState(false);
  const [calendarStatus, setCalendarStatus] = useState<CalendarStatusResponse | null>(null);
  const [showBookings, setShowBookings] = useState(false);

  const loadCalls = async () => {
    setLoading(true);
    try {
      const [data, cal] = await Promise.all([
        fetchCalls(),
        fetchCalendarStatus().catch(() => null),
      ]);
      setCalls(data.calls);
      setSummary(data.summary);
      if (cal) setCalendarStatus(cal);
      if (data.calls.length > 0 && !selectedCallId) {
        setSelectedCallId(data.calls[0].call_id);
      }
    } catch {
      // ignore if API offline
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadCalls();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const filteredCalls = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return calls.filter((call) => {
      const meta = getDispositionMeta(call.disposition, call.silent_leg_alert);
      if (filter !== "all" && meta.category !== filter) return false;
      if (!q) return true;
      return (
        (call.display_name || "").toLowerCase().includes(q) ||
        (call.agent_id || "").toLowerCase().includes(q) ||
        (call.call_id || "").toLowerCase().includes(q) ||
        meta.label.toLowerCase().includes(q)
      );
    });
  }, [calls, filter, searchQuery]);

  const selectedCall =
    filteredCalls.find((c) => c.call_id === selectedCallId) ||
    calls.find((c) => c.call_id === selectedCallId) ||
    filteredCalls[0] ||
    null;

  const handleToggleSipPlan = async (agentId: string) => {
    if (sipBlueprint) {
      setSipBlueprint("");
      return;
    }
    setSipLoading(true);
    try {
      const plan = await provisionSipBlueprint(agentId);
      setSipBlueprint(JSON.stringify(plan, null, 2));
    } catch (err) {
      setSipBlueprint(err instanceof Error ? err.message : "Failed to load SIP setup");
    } finally {
      setSipLoading(false);
    }
  };

  const handleCopyCallId = (callId: string) => {
    navigator.clipboard?.writeText(callId).catch(() => {});
    setCopiedId(true);
    setTimeout(() => setCopiedId(false), 1600);
  };

  const handleCopySip = () => {
    if (!sipBlueprint) return;
    navigator.clipboard?.writeText(sipBlueprint).catch(() => {});
    setCopiedSip(true);
    setTimeout(() => setCopiedSip(false), 1600);
  };

  const selectedMeta = selectedCall
    ? getDispositionMeta(selectedCall.disposition, selectedCall.silent_leg_alert)
    : null;

  return (
    <div className="space-y-6 pb-12">
      {/* Page Header + Compact Inline Metrics */}
      <div className="space-y-4 border-b border-zinc-200 pb-5">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-zinc-200 bg-white text-zinc-900">
              <History className="h-4 w-4" />
            </div>
            <div>
              <h1 className="text-xl font-bold tracking-tight text-zinc-900">Past Calls</h1>
              <p className="text-xs text-zinc-500">
                Recorded sessions, turn speeds, and SIP routing.
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {calendarStatus && (
              <button
                type="button"
                onClick={() => setShowBookings((prev) => !prev)}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
                  showBookings
                    ? "border-zinc-900 bg-zinc-900 text-white"
                    : "border-zinc-200 bg-white text-zinc-700 hover:bg-zinc-50"
                }`}
              >
                <span
                  className={`h-1.5 w-1.5 rounded-full ${
                    calendarStatus.connected ? "bg-emerald-500" : "bg-zinc-300"
                  }`}
                />
                <CalendarCheck2 className="h-3.5 w-3.5" />
                <span>
                  {calendarStatus.provider === "calcom"
                    ? "Cal.com"
                    : calendarStatus.provider === "google"
                      ? "Google Calendar"
                      : "Calendar"}
                </span>
                {calendarStatus.bookings.length > 0 && (
                  <span
                    className={`rounded px-1 font-mono text-[10px] ${
                      showBookings ? "bg-white/15 text-white" : "bg-zinc-100 text-zinc-600"
                    }`}
                  >
                    {calendarStatus.bookings.length}
                  </span>
                )}
              </button>
            )}
            <button
              onClick={loadCalls}
              className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-xs font-semibold text-zinc-700 transition hover:bg-zinc-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
              Refresh
            </button>
            <Link
              href="/"
              className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-900 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-zinc-800"
            >
              <Phone className="h-3.5 w-3.5" />
              New Call
            </Link>
          </div>
        </div>

        {/* Clean Single-Line Summary (No Bloated KPI Boxes) */}
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-xs text-zinc-500">
          <span className="inline-flex items-center gap-1.5">
            <PhoneCall className="h-3.5 w-3.5 text-zinc-400" />
            <strong className="font-mono font-semibold tabular-nums text-zinc-900">
              {summary.total_calls}
            </strong>
            <span>{summary.total_calls === 1 ? "call" : "calls"}</span>
          </span>

          <span className="hidden h-3 w-px bg-zinc-200 sm:inline-block" />

          <span className="inline-flex items-center gap-1.5">
            <Zap className="h-3.5 w-3.5 text-zinc-400" />
            <strong className="font-mono font-semibold tabular-nums text-zinc-900">
              {summary.p50_turn_ms ? `${Math.round(summary.p50_turn_ms)} ms` : "—"}
            </strong>
            <span>median reply</span>
          </span>

          <span className="hidden h-3 w-px bg-zinc-200 sm:inline-block" />

          <span className="inline-flex items-center gap-1.5">
            <Activity className="h-3.5 w-3.5 text-zinc-400" />
            <strong className="font-mono font-semibold tabular-nums text-zinc-900">
              {summary.p95_turn_ms ? `${Math.round(summary.p95_turn_ms)} ms` : "—"}
            </strong>
            <span>p95</span>
          </span>

          <span className="hidden h-3 w-px bg-zinc-200 sm:inline-block" />

          <span className="inline-flex items-center gap-1.5">
            <TrendingDown className="h-3.5 w-3.5 text-emerald-600" />
            <strong className="font-mono font-semibold tabular-nums text-emerald-700">
              {summary.avg_savings_pct ? `${Math.round(summary.avg_savings_pct)}%` : "—"}
            </strong>
            <span>avg savings</span>
          </span>
        </div>
      </div>

      {/* Collapsible Live Calendar Bookings Drawer */}
      {showBookings && calendarStatus && (
        <div className="card overflow-hidden rounded-2xl">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-100 bg-zinc-50/70 px-5 py-3">
            <div className="flex items-center gap-2 text-xs">
              <CalendarCheck2 className="h-3.5 w-3.5 text-emerald-600" />
              <span className="font-semibold text-zinc-900">
                {calendarStatus.provider === "calcom"
                  ? "Connected to Cal.com (Google Calendar Sync)"
                  : calendarStatus.provider === "google"
                    ? "Connected to Google Calendar"
                    : "Calendar Sandbox"}
              </span>
              <span className="text-zinc-400">·</span>
              <span className="font-mono text-[11px] text-zinc-500">
                {calendarStatus.timezone}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setShowBookings(false)}
              className="rounded-md p-1 text-zinc-400 hover:bg-zinc-200/60 hover:text-zinc-700"
              aria-label="Close bookings"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>

          {calendarStatus.bookings.length === 0 ? (
            <div className="px-5 py-6 text-xs text-zinc-500">
              No appointments booked in this session yet. Call the AI and ask to book a slot — it
              will check live availability and schedule directly onto your calendar.
            </div>
          ) : (
            <div className="divide-y divide-zinc-100">
              {calendarStatus.bookings.map((bk) => (
                <div
                  key={bk.booking_id}
                  className="flex flex-wrap items-center justify-between gap-3 px-5 py-3 text-xs"
                >
                  <div className="flex items-center gap-3">
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
                    <div>
                      <div className="font-semibold text-zinc-900">
                        {bk.service} — {bk.caller_name}
                      </div>
                      <div className="mt-0.5 font-mono text-[11px] text-zinc-500">
                        {bk.date} at {bk.time} · {bk.caller_phone}
                        {bk.caller_email ? ` · ${bk.caller_email}` : ""} · {bk.booking_id}
                      </div>
                    </div>
                  </div>
                  {bk.calendar_url && (
                    <a
                      href={bk.calendar_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 bg-white px-2.5 py-1 text-[11px] font-semibold text-zinc-700 transition hover:bg-zinc-50"
                    >
                      Open in Calendar
                      <ExternalLink className="h-3 w-3" />
                    </a>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Left: Call History List */}
        <div className="card flex flex-col overflow-hidden rounded-2xl lg:col-span-4">
          <div className="space-y-3 border-b border-zinc-100 bg-zinc-50/70 p-3.5">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-xs font-semibold text-zinc-700">
                <PhoneCall className="h-3.5 w-3.5 text-zinc-500" />
                <span>Recent Calls</span>
              </div>
              <span className="rounded-md bg-zinc-200/70 px-1.5 py-0.5 font-mono text-[11px] font-medium tabular-nums text-zinc-700">
                {filteredCalls.length}
              </span>
            </div>

            {/* Search Input */}
            <div className="relative">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-400" />
              <input
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search business or call ID..."
                className="w-full rounded-lg border border-zinc-200 bg-white py-1.5 pl-8 pr-7 text-xs text-zinc-800 placeholder:text-zinc-400 focus:border-zinc-400 focus:outline-none"
              />
              {searchQuery && (
                <button
                  onClick={() => setSearchQuery("")}
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-zinc-400 hover:text-zinc-600"
                  aria-label="Clear search"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
            </div>

            {/* Subtle Filter Tabs */}
            <div className="flex items-center gap-1">
              {(
                [
                  { id: "all", label: "All" },
                  { id: "completed", label: "Completed" },
                  { id: "transferred", label: "Transferred" },
                  { id: "voicemail", label: "Voicemail" },
                ] as { id: FilterKey; label: string }[]
              ).map((tab) => (
                <button
                  key={tab.id}
                  onClick={() => setFilter(tab.id)}
                  className={`rounded-md px-2 py-1 text-[11px] font-medium transition ${
                    filter === tab.id
                      ? "bg-zinc-900 text-white"
                      : "text-zinc-500 hover:bg-zinc-200/60 hover:text-zinc-800"
                  }`}
                >
                  {tab.label}
                </button>
              ))}
            </div>
          </div>

          {filteredCalls.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center px-6 py-12 text-center">
              <span className="flex h-11 w-11 items-center justify-center rounded-full bg-zinc-100 text-zinc-400">
                <PhoneOff className="h-5 w-5" />
              </span>
              <p className="mt-3 text-sm font-semibold text-zinc-800">
                {calls.length === 0 ? "No calls recorded yet" : "No matching calls"}
              </p>
              <p className="mt-1 text-xs text-zinc-500">
                {calls.length === 0
                  ? "Start a live or sample call to inspect latency and cost here."
                  : "Try clearing your search or switching filters."}
              </p>
              {calls.length === 0 && (
                <Link
                  href="/"
                  className="mt-4 inline-flex items-center gap-1.5 rounded-lg bg-zinc-900 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-zinc-800"
                >
                  <Phone className="h-3.5 w-3.5" />
                  Start a Test Call
                </Link>
              )}
            </div>
          ) : (
            <div className="max-h-[680px] divide-y divide-zinc-100 overflow-y-auto">
              {filteredCalls.map((call) => {
                const active = selectedCall?.call_id === call.call_id;
                const meta = getDispositionMeta(call.disposition, call.silent_leg_alert);
                const StatusIcon = meta.icon;
                const displayName = call.display_name || call.agent_id;
                const avgMs = getAverageTurnMs(call);

                return (
                  <button
                    key={call.call_id}
                    onClick={() => {
                      setSelectedCallId(call.call_id);
                      setSipBlueprint("");
                    }}
                    className={`group flex w-full items-start gap-3 border-l-2 px-3.5 py-3.5 text-left transition ${
                      active
                        ? "border-l-zinc-900 bg-zinc-50"
                        : "border-l-transparent hover:bg-zinc-50/70"
                    }`}
                  >
                    {/* Business Contact Avatar */}
                    <span
                      className={`mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-xs font-bold tracking-tight shadow-xs ${getAvatarClass(
                        call.agent_id
                      )}`}
                    >
                      {getInitials(displayName)}
                    </span>

                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate text-sm font-semibold text-zinc-900">
                          {displayName}
                        </span>
                        <span className="shrink-0 text-[11px] text-zinc-400">
                          {formatRelativeTime(call.created_at)}
                        </span>
                      </div>

                      {/* Outcome & Speed Line */}
                      <div className="mt-1 flex items-center gap-2 text-[11px]">
                        <span
                          className={`inline-flex items-center gap-1 font-medium ${meta.textClass}`}
                        >
                          <StatusIcon className="h-3 w-3" />
                          {meta.label}
                        </span>
                        <span className="text-zinc-300">·</span>
                        <span className="truncate text-zinc-500">
                          {formatEngineMode(call.mode)}
                        </span>
                      </div>

                      {/* Bottom Metadata Strip */}
                      <div className="mt-2 flex items-center justify-between gap-2 text-[11px] text-zinc-500">
                        <div className="flex items-center gap-2.5 font-mono tabular-nums">
                          <span className="inline-flex items-center gap-1">
                            <Clock className="h-3 w-3 text-zinc-400" />
                            {formatDuration(call.cost?.elapsed_seconds || 0)}
                          </span>
                          <span className="inline-flex items-center gap-1">
                            <MessageSquare className="h-3 w-3 text-zinc-400" />
                            {call.turns?.length || 0}
                          </span>
                          {avgMs !== null && (
                            <span className="inline-flex items-center gap-0.5">
                              <Zap className="h-3 w-3 text-zinc-400" />
                              {avgMs}ms
                            </span>
                          )}
                        </div>

                        <div className="flex items-center gap-1">
                          <span className="font-mono font-semibold tabular-nums text-emerald-700">
                            ${(call.cost?.effective_per_min_usd || 0).toFixed(3)}/m
                          </span>
                          <ChevronRight
                            className={`h-3.5 w-3.5 transition ${
                              active
                                ? "text-zinc-700"
                                : "text-zinc-300 group-hover:translate-x-0.5 group-hover:text-zinc-500"
                            }`}
                          />
                        </div>
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>

        {/* Right: Selected Call Inspector */}
        <div className="space-y-4 lg:col-span-8">
          {selectedCall && selectedMeta ? (
            <>
              <div className="card overflow-hidden rounded-2xl">
                {/* Inspector Header */}
                <div className="flex flex-wrap items-start justify-between gap-4 p-5">
                  <div className="flex items-start gap-3.5">
                    <span
                      className={`flex h-11 w-11 shrink-0 items-center justify-center rounded-full text-sm font-bold tracking-tight shadow-xs ${getAvatarClass(
                        selectedCall.agent_id
                      )}`}
                    >
                      {getInitials(selectedCall.display_name || selectedCall.agent_id)}
                    </span>

                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 className="text-base font-bold text-zinc-900">
                          {selectedCall.display_name || selectedCall.agent_id}
                        </h2>
                        <span
                          className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[11px] font-semibold ring-1 ring-inset ${selectedMeta.bgClass} ${selectedMeta.textClass}`}
                        >
                          <selectedMeta.icon className="h-3 w-3" />
                          {selectedMeta.label}
                        </span>
                      </div>

                      <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-zinc-500">
                        <span className="inline-flex items-center gap-1">
                          <Calendar className="h-3.5 w-3.5 text-zinc-400" />
                          {formatFullTimestamp(selectedCall.created_at)}
                        </span>
                        <span className="inline-flex items-center gap-1">
                          <AudioWaveform className="h-3.5 w-3.5 text-zinc-400" />
                          {formatEngineMode(selectedCall.mode)}
                        </span>
                        <button
                          onClick={() => handleCopyCallId(selectedCall.call_id)}
                          className="inline-flex items-center gap-1 rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-[11px] text-zinc-600 transition hover:bg-zinc-200/80 hover:text-zinc-900"
                          title="Copy Call ID"
                        >
                          <span>{selectedCall.call_id}</span>
                          {copiedId ? (
                            <Check className="h-3 w-3 text-emerald-600" />
                          ) : (
                            <Copy className="h-3 w-3 text-zinc-400" />
                          )}
                        </button>
                      </div>
                    </div>
                  </div>

                  <button
                    onClick={() => handleToggleSipPlan(selectedCall.agent_id)}
                    className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
                      sipBlueprint
                        ? "border-zinc-900 bg-zinc-900 text-white"
                        : "border-zinc-200 bg-white text-zinc-700 hover:bg-zinc-50"
                    }`}
                  >
                    <Network className="h-3.5 w-3.5" />
                    {sipLoading ? "Loading..." : sipBlueprint ? "Hide SIP Config" : "SIP Routing"}
                  </button>
                </div>

                {/* Compact Call Economics Row (Speed is shown once in LatencyWaterfall below) */}
                <div className="grid grid-cols-3 divide-x divide-zinc-100 border-t border-zinc-100 bg-zinc-50/50">
                  <div className="flex items-center gap-2 px-4 py-3">
                    <Clock className="h-3.5 w-3.5 shrink-0 text-zinc-400" />
                    <div className="min-w-0">
                      <div className="text-[11px] text-zinc-500">Duration</div>
                      <div className="font-mono text-xs font-semibold tabular-nums text-zinc-900">
                        {formatDuration(selectedCall.cost?.elapsed_seconds || 0)}
                      </div>
                    </div>
                  </div>

                  <div className="flex items-center gap-2 px-4 py-3">
                    <DollarSign className="h-3.5 w-3.5 shrink-0 text-zinc-400" />
                    <div className="min-w-0">
                      <div className="text-[11px] text-zinc-500">Rate</div>
                      <div className="font-mono text-xs font-semibold tabular-nums text-zinc-900">
                        ${(selectedCall.cost?.effective_per_min_usd || 0).toFixed(3)}/min
                      </div>
                    </div>
                  </div>

                  <div className="flex items-center gap-2 px-4 py-3">
                    <TrendingDown className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                    <div className="min-w-0">
                      <div className="text-[11px] text-zinc-500">
                        vs {(selectedCall.cost?.baseline_wrapper || "Retell").toUpperCase()}
                      </div>
                      <div className="font-mono text-xs font-semibold tabular-nums text-emerald-700">
                        {Math.round(selectedCall.cost?.savings_pct || 0)}% cheaper
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              {/* Collapsible SIP Trunk Blueprint */}
              {sipBlueprint && (
                <div className="card overflow-hidden rounded-2xl">
                  <div className="flex items-center justify-between border-b border-zinc-100 bg-zinc-50 px-4 py-2.5">
                    <div className="flex items-center gap-2 text-xs font-semibold text-zinc-700">
                      <Network className="h-3.5 w-3.5 text-zinc-500" />
                      <span>Twilio Primary / Telnyx Failover SIP Trunk Plan</span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <button
                        onClick={handleCopySip}
                        className="inline-flex items-center gap-1 rounded-md border border-zinc-200 bg-white px-2 py-1 text-[11px] font-medium text-zinc-600 hover:bg-zinc-50"
                      >
                        {copiedSip ? (
                          <>
                            <Check className="h-3 w-3 text-emerald-600" />
                            Copied
                          </>
                        ) : (
                          <>
                            <Copy className="h-3 w-3" />
                            Copy JSON
                          </>
                        )}
                      </button>
                      <button
                        onClick={() => setSipBlueprint("")}
                        className="rounded-md p-1 text-zinc-400 hover:bg-zinc-200/70 hover:text-zinc-700"
                        aria-label="Close SIP config"
                      >
                        <X className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                  <pre className="max-h-72 overflow-auto bg-zinc-950 p-4 font-mono text-[11px] leading-relaxed text-zinc-200">
                    {sipBlueprint}
                  </pre>
                </div>
              )}

              {/* Turn-by-Turn Latency Waterfall & Transcript */}
              <LatencyWaterfall
                turns={selectedCall.turns || []}
                cost={selectedCall.cost || null}
                baselineWrapper={selectedCall.cost?.baseline_wrapper}
                baselinePerMinUsd={selectedCall.cost?.baseline_per_min_usd}
                targetMs={800}
              />
            </>
          ) : (
            <div className="card flex flex-col items-center justify-center rounded-2xl px-6 py-16 text-center">
              <span className="flex h-12 w-12 items-center justify-center rounded-full bg-zinc-100 text-zinc-400">
                <PhoneCall className="h-5 w-5" />
              </span>
              <h2 className="mt-4 text-sm font-semibold text-zinc-900">Select a call to inspect</h2>
              <p className="mt-1 max-w-sm text-xs text-zinc-500">
                Choose any call from the history list on the left to review its turn-by-turn
                latency breakdown, transcript, and cost comparison.
              </p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
