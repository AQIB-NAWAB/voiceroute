"use client";

import { useMemo, useState } from "react";
import Link from "next/link";
import {
  AudioWaveform,
  Calculator,
  CalendarClock,
  Cpu,
  Phone,
  PhoneCall,
  Radio,
  Server,
  TrendingDown,
  Volume2,
} from "lucide-react";
import { calculateMonthlyComparison, type PricingSelection } from "@/lib/pricing";

const VOLUME_PRESETS = [
  { label: "10k", value: 10000 },
  { label: "25k", value: 25000 },
  { label: "50k", value: 50000 },
  { label: "100k", value: 100000 },
];

const MODEL_OPTIONS: {
  id: PricingSelection["llm"];
  label: string;
  tag: string;
}[] = [
  { id: "gemini_live", label: "Gemini 4 Live", tag: "Speech-to-speech" },
  { id: "gpt_4o_mini", label: "Groq Qwen / 4o-mini", tag: "Fast cascade" },
  { id: "claude_haiku", label: "Claude Haiku", tag: "Cascade" },
  { id: "openai_realtime", label: "OpenAI Realtime", tag: "Speech-to-speech" },
];

const VOICE_OPTIONS: {
  id: PricingSelection["tts"];
  label: string;
  rate: string;
}[] = [
  { id: "deepgram_aura", label: "Deepgram Aura-2", rate: "$0.009" },
  { id: "cartesia", label: "Cartesia Sonic", rate: "$0.021" },
  { id: "elevenlabs", label: "ElevenLabs", rate: "$0.048" },
];

function SegmentedToggle<T extends string>({
  options,
  value,
  onChange,
}: {
  options: { id: T; label: string; hint?: string }[];
  value: T;
  onChange: (next: T) => void;
}) {
  return (
    <div className="grid grid-cols-2 gap-1 rounded-xl bg-zinc-100 p-1">
      {options.map((opt) => {
        const active = value === opt.id;
        return (
          <button
            key={opt.id}
            type="button"
            onClick={() => onChange(opt.id)}
            className={`flex items-center justify-between gap-1.5 rounded-lg px-3 py-2 text-xs font-medium transition ${
              active
                ? "bg-white text-zinc-900 shadow-sm"
                : "text-zinc-500 hover:text-zinc-800"
            }`}
          >
            <span className="truncate">{opt.label}</span>
            {opt.hint && (
              <span
                className={`shrink-0 font-mono text-[10px] tabular-nums ${
                  active ? "text-zinc-500" : "text-zinc-400"
                }`}
              >
                {opt.hint}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

export default function CostCalculatorPage() {
  const [selection, setSelection] = useState<PricingSelection>({
    minutesPerMonth: 25000,
    carrier: "twilio",
    hosting: "livekit_cloud",
    stt: "deepgram_nova3",
    llm: "gemini_live",
    tts: "deepgram_aura",
    wrapper: "retell",
    migrationBuildCostUsd: 3500,
  });

  const result = useMemo(() => calculateMonthlyComparison(selection), [selection]);

  const wrapperName = selection.wrapper === "retell" ? "Retell AI" : "Vapi";
  const customBarPct = Math.min(
    100,
    Math.max(6, (result.customMonthlyUsd / Math.max(1, result.wrapperMonthlyUsd)) * 100)
  );

  const stackRows = [
    {
      label: selection.carrier === "twilio" ? "Twilio SIP" : "Telnyx SIP",
      value: result.breakdownPerMin.telephony,
      icon: PhoneCall,
      color: "bg-zinc-900",
    },
    {
      label: selection.hosting === "livekit_cloud" ? "LiveKit Cloud" : "Self-Hosted LiveKit",
      value: result.breakdownPerMin.transport,
      icon: Radio,
      color: "bg-zinc-600",
    },
    ...(result.isSpeechToSpeech
      ? [
          {
            label: selection.llm === "gemini_live" ? "Gemini 4 Live (S2S)" : "OpenAI Realtime (S2S)",
            value: result.breakdownPerMin.llm,
            icon: AudioWaveform,
            color: "bg-emerald-600",
          },
        ]
      : [
          {
            label: "Deepgram Nova-3 STT",
            value: result.breakdownPerMin.stt,
            icon: Cpu,
            color: "bg-sky-600",
          },
          {
            label:
              selection.llm === "gpt_4o_mini"
                ? "Groq Qwen / GPT-4o-mini"
                : selection.llm === "claude_haiku"
                  ? "Claude Haiku"
                  : "GPT-4o",
            value: result.breakdownPerMin.llm,
            icon: Server,
            color: "bg-indigo-600",
          },
          {
            label:
              selection.tts === "deepgram_aura"
                ? "Deepgram Aura-2 TTS"
                : selection.tts === "cartesia"
                  ? "Cartesia Sonic TTS"
                  : "ElevenLabs Flash TTS",
            value: result.breakdownPerMin.tts,
            icon: Volume2,
            color: "bg-emerald-600",
          },
        ]),
  ];

  return (
    <div className="space-y-6 pb-14">
      {/* Compact Page Header */}
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-zinc-200 pb-5">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-zinc-200 bg-white text-zinc-900">
            <Calculator className="h-4 w-4" />
          </div>
          <div>
            <h1 className="text-xl font-bold tracking-tight text-zinc-900">Savings Calculator</h1>
            <p className="text-xs text-zinc-500">
              Compare self-hosted LiveKit + SIP voice infrastructure against Retell and Vapi.
            </p>
          </div>
        </div>

        <Link
          href="/"
          className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-900 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-zinc-800"
        >
          <Phone className="h-3.5 w-3.5" />
          Test Live Call
        </Link>
      </div>

      {/* Main Split Calculator */}
      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        {/* Left: Clean Tactile Controls */}
        <div className="card space-y-6 rounded-2xl p-6 lg:col-span-5">
          {/* Volume Slider + Quick Presets */}
          <div className="space-y-3">
            <div className="flex items-baseline justify-between">
              <label className="text-xs font-semibold text-zinc-700">Monthly Call Volume</label>
              <span className="font-mono text-lg font-bold tabular-nums text-zinc-900">
                {selection.minutesPerMonth.toLocaleString()}{" "}
                <span className="text-xs font-medium text-zinc-400">min</span>
              </span>
            </div>

            <input
              type="range"
              min={5000}
              max={100000}
              step={2500}
              value={selection.minutesPerMonth}
              onChange={(e) =>
                setSelection((s) => ({ ...s, minutesPerMonth: Number(e.target.value) }))
              }
              className="clean-slider w-full"
            />

            <div className="flex items-center justify-between gap-1.5 pt-0.5">
              {VOLUME_PRESETS.map((preset) => {
                const active = selection.minutesPerMonth === preset.value;
                return (
                  <button
                    key={preset.value}
                    type="button"
                    onClick={() =>
                      setSelection((s) => ({ ...s, minutesPerMonth: preset.value }))
                    }
                    className={`flex-1 rounded-lg border py-1 font-mono text-[11px] font-medium transition ${
                      active
                        ? "border-zinc-900 bg-zinc-900 text-white"
                        : "border-zinc-200 bg-white text-zinc-600 hover:bg-zinc-50"
                    }`}
                  >
                    {preset.label}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="space-y-4 border-t border-zinc-100 pt-5">
            {/* Compare Against */}
            <div className="space-y-1.5">
              <label className="block text-xs font-semibold text-zinc-700">Compare Against</label>
              <SegmentedToggle
                value={selection.wrapper}
                onChange={(wrapper) => setSelection((s) => ({ ...s, wrapper }))}
                options={[
                  { id: "retell", label: "Retell AI" },
                  { id: "vapi", label: "Vapi" },
                ]}
              />
            </div>

            {/* AI Model */}
            <div className="space-y-1.5">
              <label className="block text-xs font-semibold text-zinc-700">Voice AI Engine</label>
              <div className="grid grid-cols-2 gap-1.5">
                {MODEL_OPTIONS.map((opt) => {
                  const active = selection.llm === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => setSelection((s) => ({ ...s, llm: opt.id }))}
                      className={`rounded-xl border px-3 py-2 text-left transition ${
                        active
                          ? "border-zinc-900 bg-zinc-900 text-white"
                          : "border-zinc-200 bg-white text-zinc-800 hover:bg-zinc-50"
                      }`}
                    >
                      <div className="truncate text-xs font-semibold">{opt.label}</div>
                      <div
                        className={`mt-0.5 text-[10px] ${
                          active ? "text-zinc-300" : "text-zinc-400"
                        }`}
                      >
                        {opt.tag}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Voice TTS Engine (Only shown when using Cascade models) */}
            {!result.isSpeechToSpeech && (
              <div className="space-y-1.5">
                <label className="block text-xs font-semibold text-zinc-700">Voice Output</label>
                <div className="grid grid-cols-3 gap-1.5">
                  {VOICE_OPTIONS.map((opt) => {
                    const active = selection.tts === opt.id;
                    return (
                      <button
                        key={opt.id}
                        type="button"
                        onClick={() => setSelection((s) => ({ ...s, tts: opt.id }))}
                        className={`rounded-xl border px-2.5 py-2 text-left transition ${
                          active
                            ? "border-zinc-900 bg-zinc-900 text-white"
                            : "border-zinc-200 bg-white text-zinc-800 hover:bg-zinc-50"
                        }`}
                      >
                        <div className="truncate text-[11px] font-semibold">{opt.label}</div>
                        <div
                          className={`mt-0.5 font-mono text-[10px] ${
                            active ? "text-zinc-300" : "text-zinc-400"
                          }`}
                        >
                          {opt.rate}/m
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Carrier & Hosting Toggles */}
            <div className="space-y-1.5">
              <label className="block text-xs font-semibold text-zinc-700">SIP Carrier</label>
              <SegmentedToggle
                value={selection.carrier}
                onChange={(carrier) => setSelection((s) => ({ ...s, carrier }))}
                options={[
                  { id: "twilio", label: "Twilio", hint: "$0.0085" },
                  { id: "telnyx", label: "Telnyx", hint: "$0.0050" },
                ]}
              />
            </div>

            <div className="space-y-1.5">
              <label className="block text-xs font-semibold text-zinc-700">Media Transport</label>
              <SegmentedToggle
                value={selection.hosting}
                onChange={(hosting) => setSelection((s) => ({ ...s, hosting }))}
                options={[
                  { id: "livekit_cloud", label: "LiveKit Cloud", hint: "$0.004" },
                  { id: "self_hosted", label: "Self-Hosted", hint: "$0.001" },
                ]}
              />
            </div>
          </div>

          {/* One-Time Setup Slider */}
          <div className="space-y-2.5 border-t border-zinc-100 pt-5">
            <div className="flex items-baseline justify-between">
              <label className="text-xs font-semibold text-zinc-700">One-Time Setup Cost</label>
              <span className="font-mono text-sm font-bold tabular-nums text-zinc-900">
                ${selection.migrationBuildCostUsd.toLocaleString()}
              </span>
            </div>
            <input
              type="range"
              min={1500}
              max={10000}
              step={500}
              value={selection.migrationBuildCostUsd}
              onChange={(e) =>
                setSelection((s) => ({ ...s, migrationBuildCostUsd: Number(e.target.value) }))
              }
              className="clean-slider w-full"
            />
          </div>
        </div>

        {/* Right: Single Cohesive Estimate Summary Sheet */}
        <div className="card flex flex-col justify-between overflow-hidden rounded-2xl lg:col-span-7">
          {/* Top Hero Savings Section */}
          <div className="space-y-5 p-6 sm:p-7">
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div>
                <div className="text-xs font-medium text-zinc-500">Estimated Annual Savings</div>
                <div className="mt-1.5 flex items-baseline gap-2.5">
                  <span className="font-mono text-4xl font-bold tracking-tight tabular-nums text-zinc-900 sm:text-5xl">
                    ${Math.round(result.annualSavingsUsd).toLocaleString()}
                  </span>
                  <span className="text-sm font-medium text-zinc-400">/year</span>
                </div>
              </div>

              <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 px-3 py-1 text-xs font-semibold text-emerald-700 ring-1 ring-inset ring-emerald-200/80">
                <TrendingDown className="h-3.5 w-3.5" />
                {Math.round(result.savingsPct)}% lower bill
              </span>
            </div>

            {/* Clean Inline Sub-Metrics */}
            <div className="flex flex-wrap items-center gap-x-6 gap-y-2 border-t border-zinc-100 pt-4 text-xs text-zinc-500">
              <span className="inline-flex items-center gap-1.5">
                <TrendingDown className="h-3.5 w-3.5 text-emerald-600" />
                <strong className="font-mono font-semibold tabular-nums text-emerald-700">
                  ${Math.round(result.monthlySavingsUsd).toLocaleString()}/mo
                </strong>
                <span>saved monthly</span>
              </span>

              <span className="hidden h-3 w-px bg-zinc-200 sm:inline-block" />

              <span className="inline-flex items-center gap-1.5">
                <CalendarClock className="h-3.5 w-3.5 text-zinc-400" />
                <span>Pays for itself in</span>
                <strong className="font-mono font-semibold tabular-nums text-zinc-900">
                  {result.breakevenDays !== null ? `${result.breakevenDays} days` : "—"}
                </strong>
              </span>
            </div>
          </div>

          {/* Middle: Monthly Bill Comparison */}
          <div className="space-y-4 border-t border-zinc-100 px-6 py-6 sm:px-7">
            <div className="flex items-center justify-between">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
                Monthly Bill Comparison
              </h2>
              <span className="font-mono text-xs tabular-nums text-zinc-500">
                {selection.minutesPerMonth.toLocaleString()} min/mo
              </span>
            </div>

            <div className="space-y-4">
              <div>
                <div className="flex items-baseline justify-between gap-2 text-xs">
                  <div className="flex items-baseline gap-2">
                    <span className="font-semibold text-zinc-900">VoiceRoute</span>
                    <span className="font-mono text-[11px] text-zinc-400">
                      ${result.customPerMinUsd.toFixed(3)}/min
                    </span>
                  </div>
                  <span className="font-mono text-sm font-bold tabular-nums text-zinc-900">
                    ${Math.round(result.customMonthlyUsd).toLocaleString()}/mo
                  </span>
                </div>
                <div className="mt-2 h-2.5 w-full overflow-hidden rounded-full bg-zinc-100">
                  <div
                    style={{ width: `${customBarPct}%` }}
                    className="h-full rounded-full bg-zinc-900 transition-all duration-300"
                  />
                </div>
              </div>

              <div>
                <div className="flex items-baseline justify-between gap-2 text-xs">
                  <div className="flex items-baseline gap-2">
                    <span className="font-medium text-zinc-500">{wrapperName}</span>
                    <span className="font-mono text-[11px] text-zinc-400">
                      ${result.wrapperPerMinUsd.toFixed(3)}/min
                    </span>
                  </div>
                  <span className="font-mono text-sm font-medium tabular-nums text-zinc-500">
                    ${Math.round(result.wrapperMonthlyUsd).toLocaleString()}/mo
                  </span>
                </div>
                <div className="mt-2 h-2.5 w-full overflow-hidden rounded-full bg-zinc-100">
                  <div className="h-full w-full rounded-full bg-zinc-300" />
                </div>
              </div>
            </div>
          </div>

          {/* Bottom: Clean Per-Minute Cost Breakdown */}
          <div className="space-y-3 border-t border-zinc-100 bg-zinc-50/60 px-6 py-5 sm:px-7">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-zinc-700">Per-Minute Cost Stack</span>
              <span className="font-mono font-bold tabular-nums text-zinc-900">
                ${result.customPerMinUsd.toFixed(4)}/min total
              </span>
            </div>

            {/* Proportional Stack Bar */}
            <div className="flex h-2 w-full overflow-hidden rounded-full bg-zinc-200/80">
              {stackRows.map((row) => {
                const pct =
                  result.customPerMinUsd > 0 ? (row.value / result.customPerMinUsd) * 100 : 0;
                return (
                  <div
                    key={row.label}
                    style={{ width: `${Math.max(2, pct)}%` }}
                    title={`${row.label}: $${row.value.toFixed(4)}/min`}
                    className={`${row.color} h-full border-r border-white/60 last:border-r-0`}
                  />
                );
              })}
            </div>

            {/* Clean List Rows */}
            <div className="divide-y divide-zinc-200/60 pt-1">
              {stackRows.map((row) => {
                const Icon = row.icon;
                const sharePct =
                  result.customPerMinUsd > 0
                    ? Math.round((row.value / result.customPerMinUsd) * 100)
                    : 0;
                return (
                  <div
                    key={row.label}
                    className="flex items-center justify-between py-2 text-xs first:pt-1 last:pb-0"
                  >
                    <span className="inline-flex items-center gap-2 text-zinc-700">
                      <span className={`h-2 w-2 rounded-full ${row.color}`} />
                      <Icon className="h-3.5 w-3.5 text-zinc-400" />
                      <span>{row.label}</span>
                    </span>
                    <span className="flex items-center gap-3 font-mono tabular-nums">
                      <span className="text-[11px] text-zinc-400">{sharePct}%</span>
                      <span className="w-16 text-right font-semibold text-zinc-900">
                        ${row.value.toFixed(4)}
                      </span>
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
