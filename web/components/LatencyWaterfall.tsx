"use client";

import { Activity, CheckCircle2, Clock, Play, ShieldCheck, Zap } from "lucide-react";
import type { CostBreakdown, TurnMetric } from "@/lib/types";

interface LatencyWaterfallProps {
  turns: TurnMetric[];
  cost?: CostBreakdown | null;
  baselineWrapper?: string;
  baselinePerMinUsd?: number;
  targetMs?: number;
  onQuickSimulate?: () => void;
  onQuickCall?: () => void;
}

const STAGES = [
  { key: "endpointing_ms", label: "Listen", color: "#94a3b8" },
  { key: "stt_ms", label: "STT", color: "#0284c7" },
  { key: "llm_ttft_ms", label: "LLM", color: "#6366f1" },
  { key: "tool_call_ms", label: "Tool", color: "#d97706" },
  { key: "tts_ttfb_ms", label: "Voice", color: "#059669" },
] as const;

function plainToolLabel(toolName: string, status: string | null): string {
  if (status === "blocked_unconfirmed") return "Confirmed with caller first";
  if (status === "deduplicated_hit") return "Duplicate prevented";
  if (toolName === "check_availability") return "Checked calendar";
  if (toolName === "book_appointment") return "Appointment booked";
  return toolName.replaceAll("_", " ");
}

export function LatencyWaterfall({
  turns,
  targetMs = 800,
  onQuickSimulate,
}: LatencyWaterfallProps) {
  const maxMs = Math.max(
    1000,
    ...turns.map((t) => Math.ceil((t.total_turn_ms + 100) / 200) * 200)
  );
  const targetLinePct = Math.min(96, (targetMs / maxMs) * 100);

  const avgMs =
    turns.length > 0
      ? Math.round(turns.reduce((sum, t) => sum + t.total_turn_ms, 0) / turns.length)
      : null;
  const passCount = turns.filter((t) => t.total_turn_ms < targetMs).length;
  const latestBarge = [...turns].reverse().find((t) => t.barge_in_ms !== null)?.barge_in_ms ?? null;

  return (
    <section className="card overflow-hidden rounded-2xl">
      {/* Concise Speed-Only Summary Row */}
      <div className="grid grid-cols-1 divide-y divide-zinc-100 border-b border-zinc-100 sm:grid-cols-2 sm:divide-x sm:divide-y-0">
        <div className="flex items-center justify-between gap-4 px-6 py-4">
          <div>
            <div className="text-xs font-medium text-zinc-500">Average Reply</div>
            <div className="mt-1 flex items-baseline gap-2.5">
              <span className="font-mono text-xl font-bold tabular-nums text-zinc-900">
                {avgMs !== null ? `${avgMs} ms` : "—"}
              </span>
              {avgMs !== null && (
                <span className="text-xs font-medium text-emerald-700">
                  {passCount}/{turns.length} under {targetMs}ms
                </span>
              )}
            </div>
          </div>
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-zinc-100 text-zinc-600">
            <Clock className="h-4 w-4" />
          </span>
        </div>

        <div className="flex items-center justify-between gap-4 px-6 py-4">
          <div>
            <div className="text-xs font-medium text-zinc-500">Interruption Stop</div>
            <div className="mt-1 flex items-baseline gap-2.5">
              <span className="font-mono text-xl font-bold tabular-nums text-zinc-900">
                {latestBarge !== null ? `${Math.round(latestBarge)} ms` : "—"}
              </span>
              {latestBarge !== null && (
                <span className="text-xs font-medium text-zinc-500">barge-in cutoff</span>
              )}
            </div>
          </div>
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-zinc-100 text-zinc-600">
            <Zap className="h-4 w-4" />
          </span>
        </div>
      </div>

      {/* Turn Breakdown Body */}
      <div className="p-6">
        {turns.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-8 text-center">
            <span className="flex h-10 w-10 items-center justify-center rounded-full bg-zinc-100 text-zinc-500">
              <Activity className="h-4 w-4" />
            </span>
            <p className="mt-3 text-sm font-semibold text-zinc-900">No turns measured yet</p>
            <p className="mt-1 max-w-sm text-xs leading-relaxed text-zinc-500">
              Start a call on the phone to see per-turn latency across listening, transcription,
              model thinking, tools, and voice output.
            </p>
            {onQuickSimulate && (
              <button
                type="button"
                onClick={onQuickSimulate}
                className="mt-4 inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 bg-white px-3.5 py-2 text-xs font-semibold text-zinc-800 transition hover:bg-zinc-50"
              >
                <Play className="h-3.5 w-3.5 text-zinc-600" />
                Run Sample Trace
              </button>
            )}
          </div>
        ) : (
          <div className="space-y-5">
            {/* Compact Legend */}
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-500">
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
                {STAGES.map((stage) => (
                  <span key={stage.key} className="inline-flex items-center gap-1.5">
                    <span
                      style={{ backgroundColor: stage.color }}
                      className="h-2 w-2 rounded-full"
                    />
                    {stage.label}
                  </span>
                ))}
              </div>
              <span className="font-mono text-[11px] text-zinc-400">
                Target &lt;{targetMs}ms
              </span>
            </div>

            {/* Clean Turn List */}
            <div className="divide-y divide-zinc-100 border-t border-zinc-100">
              {turns.map((turn) => {
                const met = turn.total_turn_ms < targetMs;
                const stageValues = STAGES.map((stage) => ({
                  ...stage,
                  val: Number(turn[stage.key] || 0),
                })).filter((s) => s.val > 0);

                return (
                  <div
                    key={`${turn.turn_index}-${turn.timestamp || ""}`}
                    className="space-y-2.5 py-4 first:pt-4 last:pb-0"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        <span className="font-mono font-semibold text-zinc-900">
                          Turn {turn.turn_index}
                        </span>

                        {turn.interrupted && (
                          <span className="inline-flex items-center gap-1 text-[11px] text-zinc-500">
                            <Zap className="h-3 w-3 text-zinc-400" />
                            Interrupted
                            {turn.barge_in_ms ? ` (${Math.round(turn.barge_in_ms)}ms)` : ""}
                          </span>
                        )}

                        {turn.tool_name && (
                          <span className="inline-flex items-center gap-1 rounded-md bg-zinc-100 px-2 py-0.5 text-[11px] font-medium text-zinc-700">
                            <ShieldCheck className="h-3 w-3 text-emerald-600" />
                            {plainToolLabel(turn.tool_name, turn.tool_idempotency_status)}
                          </span>
                        )}
                      </div>

                      <div className="inline-flex items-center gap-1.5 font-mono text-xs font-semibold tabular-nums">
                        <CheckCircle2
                          className={`h-3.5 w-3.5 ${met ? "text-emerald-600" : "text-amber-500"}`}
                        />
                        <span className={met ? "text-zinc-900" : "text-amber-700"}>
                          {Math.round(turn.total_turn_ms)} ms
                        </span>
                      </div>
                    </div>

                    {/* Slim, Clean Proportional Bar */}
                    <div className="relative h-2.5 w-full overflow-hidden rounded-full bg-zinc-100">
                      <div className="flex h-full items-stretch">
                        {stageValues.length > 0 ? (
                          stageValues.map((stage) => {
                            const widthPct = Math.max(1.5, (stage.val / maxMs) * 100);
                            return (
                              <div
                                key={stage.key}
                                style={{ width: `${widthPct}%`, backgroundColor: stage.color }}
                                title={`${stage.label}: ${Math.round(stage.val)} ms`}
                                className="h-full first:rounded-l-full last:rounded-r-full"
                              />
                            );
                          })
                        ) : (
                          <div
                            style={{
                              width: `${Math.min(100, Math.max(4, (turn.total_turn_ms / maxMs) * 100))}%`,
                            }}
                            className="h-full rounded-full bg-zinc-900"
                          />
                        )}
                      </div>
                      <div
                        style={{ left: `${targetLinePct}%` }}
                        title={`${targetMs}ms target`}
                        className="pointer-events-none absolute inset-y-0 border-l border-dashed border-zinc-900/40"
                      />
                    </div>

                    {/* Stage Timings + Optional Transcript Preview */}
                    {stageValues.length > 0 && (
                      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-zinc-500">
                        {stageValues.map((stage) => (
                          <span key={stage.key}>
                            {stage.label}{" "}
                            <span className="font-mono font-medium tabular-nums text-zinc-800">
                              {Math.round(stage.val)}ms
                            </span>
                          </span>
                        ))}
                      </div>
                    )}

                    {(turn.user_transcript || turn.agent_transcript) && (
                      <div className="space-y-1 pt-0.5 text-xs leading-relaxed text-zinc-600">
                        {turn.user_transcript && (
                          <p className="truncate">
                            <span className="font-medium text-zinc-400">Caller: </span>
                            {turn.user_transcript}
                          </p>
                        )}
                        {turn.agent_transcript && (
                          <p className="truncate">
                            <span className="font-medium text-zinc-400">Agent: </span>
                            {turn.agent_transcript}
                          </p>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
