"use client";

import { useState } from "react";
import Link from "next/link";
import { ArrowRight } from "lucide-react";
import type { CostBreakdown } from "@/lib/types";

interface CostComparisonCardProps {
  cost: CostBreakdown | null;
  baselineWrapper?: string;
  baselinePerMinUsd?: number;
}

const VOLUME_PRESETS = [
  { label: "10k", minutes: 10000 },
  { label: "25k", minutes: 25000 },
  { label: "50k", minutes: 50000 },
  { label: "100k", minutes: 100000 },
];

export function CostComparisonCard({
  cost,
  baselineWrapper = "retell",
  baselinePerMinUsd = 0.16,
}: CostComparisonCardProps) {
  const [selectedVolume, setSelectedVolume] = useState<number>(25000);

  const effectivePerMin = cost?.effective_per_min_usd ?? 0.036;
  const wrapperRate = cost?.baseline_per_min_usd ?? baselinePerMinUsd;
  const wrapperLabel = (cost?.baseline_wrapper || baselineWrapper).toUpperCase();
  const savingsPct =
    cost?.savings_pct ??
    Math.round(((wrapperRate - effectivePerMin) / wrapperRate) * 1000) / 10;

  const customWidthPct = Math.min(100, Math.max(8, (effectivePerMin / wrapperRate) * 100));
  const customMonthly = Math.round(effectivePerMin * selectedVolume);
  const wrapperMonthly = Math.round(wrapperRate * selectedVolume);
  const monthlySavings = Math.max(0, wrapperMonthly - customMonthly);
  const annualSavings = monthlySavings * 12;

  const components = cost?.components_usd || {
    telephony: 0.0085,
    transport: 0.004,
    stt: 0.0043,
    llm: 0.0032,
    tts: 0.016,
  };

  return (
    <section className="card overflow-hidden rounded-2xl">
      {/* Header + Monthly Volume Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-100 px-6 py-4">
        <div>
          <div className="flex items-baseline gap-2">
            <span className="font-mono text-xl font-bold tabular-nums text-zinc-900">
              ${effectivePerMin.toFixed(3)}/min
            </span>
            <span className="font-mono text-xs tabular-nums text-zinc-400 line-through">
              ${wrapperRate.toFixed(2)}/min
            </span>
            <span className="text-xs font-semibold text-emerald-700">
              {savingsPct.toFixed(0)}% less than {wrapperLabel}
            </span>
          </div>
          {cost && (
            <p className="mt-0.5 text-xs text-zinc-500">
              This call: <span className="font-mono">${cost.total_cost_usd.toFixed(4)}</span> (
              {Math.round(cost.elapsed_seconds)}s)
            </p>
          )}
        </div>

        <div className="flex items-center gap-1 rounded-lg bg-zinc-100 p-1">
          {VOLUME_PRESETS.map((preset) => {
            const active = selectedVolume === preset.minutes;
            return (
              <button
                key={preset.minutes}
                type="button"
                onClick={() => setSelectedVolume(preset.minutes)}
                className={`rounded-md px-2.5 py-1 text-[11px] font-semibold transition ${
                  active
                    ? "bg-white text-zinc-900 shadow-sm"
                    : "text-zinc-500 hover:text-zinc-800"
                }`}
              >
                {preset.label} min
              </button>
            );
          })}
        </div>
      </div>

      {/* Main Comparison Bars + Savings Takeaway */}
      <div className="space-y-6 p-6">
        <div className="space-y-4">
          <div>
            <div className="flex items-center justify-between text-xs">
              <span className="font-medium text-zinc-900">VoiceRoute (Self-Hosted)</span>
              <span className="font-mono font-semibold tabular-nums text-zinc-900">
                ${customMonthly.toLocaleString()}/mo
              </span>
            </div>
            <div className="mt-2 h-2.5 w-full overflow-hidden rounded-full bg-zinc-100">
              <div
                style={{ width: `${customWidthPct}%` }}
                className="h-full rounded-full bg-zinc-900 transition-all duration-300"
              />
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between text-xs">
              <span className="text-zinc-500">{wrapperLabel} / Vapi</span>
              <span className="font-mono tabular-nums text-zinc-500">
                ${wrapperMonthly.toLocaleString()}/mo
              </span>
            </div>
            <div className="mt-2 h-2.5 w-full overflow-hidden rounded-full bg-zinc-100">
              <div className="h-full w-full rounded-full bg-zinc-300" />
            </div>
          </div>
        </div>

        {/* Single Clean Savings Row */}
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl bg-zinc-50 px-4 py-3 text-xs">
          <div className="text-zinc-600">
            Estimated savings at{" "}
            <span className="font-mono font-medium text-zinc-900">
              {(selectedVolume / 1000).toFixed(0)}k min/mo
            </span>
          </div>
          <div className="font-mono font-semibold tabular-nums text-emerald-700">
            ${monthlySavings.toLocaleString()}/mo · ${annualSavings.toLocaleString()}/yr
          </div>
        </div>

        {/* Minimal Footer Breakdown + Calculator Link */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-zinc-100 pt-4 text-[11px] text-zinc-500">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 font-mono tabular-nums">
            <span>SIP ${components.telephony.toFixed(4)}</span>
            <span>RTC ${components.transport.toFixed(4)}</span>
            <span>STT ${components.stt.toFixed(4)}</span>
            <span>LLM ${components.llm.toFixed(4)}</span>
            <span>TTS ${components.tts.toFixed(4)}</span>
          </div>

          <Link
            href="/calculator"
            className="inline-flex items-center gap-1 font-sans text-xs font-semibold text-zinc-900 transition hover:text-zinc-600"
          >
            Custom calculator
            <ArrowRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </div>
    </section>
  );
}
