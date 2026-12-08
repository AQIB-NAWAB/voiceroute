"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowDown, DollarSign, Gauge } from "lucide-react";
import { CostComparisonCard } from "@/components/CostComparisonCard";
import { LatencyWaterfall } from "@/components/LatencyWaterfall";
import { PhoneMockup, type PhoneMockupHandle } from "@/components/PhoneMockup";
import { fetchAgents } from "@/lib/api";
import type { AgentConfigSummary, CostBreakdown, TurnMetric } from "@/lib/types";

const FALLBACK_AGENTS: AgentConfigSummary[] = [
  {
    agent_id: "acme-dental-receptionist",
    display_name: "Acme Dental",
    description: "Dental receptionist with appointment booking and warm transfer",
    mode: "cascade",
    greeting: "Hi, thanks for calling Acme Dental!",
    telephony: {
      inbound_did: "+15551234567",
      carriers: { primary: "twilio", fallback: "telnyx" },
      warm_transfer_target: "+15559876543",
      transfer_timeout_sec: 20,
      amd_enabled: false,
      voicemail_message: "",
    },
    pipeline: {
      vad: "silero",
      min_endpointing_delay_ms: 450,
      stt: { provider: "deepgram", model: "nova-3", language: "en-US" },
      llm: { provider: "groq", model: "qwen/qwen3.8-27b", temperature: 0.2 },
      tts: { provider: "deepgram", model: "aura-2-thalia-en", voice_id: "aura-2-thalia-en" },
    },
    dtmf_routes: { "1": "schedule_appointment", "2": "billing_faq", "0": "warm_transfer" },
    pricing_comparison: { baseline_wrapper: "retell", baseline_per_min_usd: 0.16 },
  },
];

type DetailTab = "speed" | "cost";

export default function LiveStudioPage() {
  const [agents, setAgents] = useState<AgentConfigSummary[]>(FALLBACK_AGENTS);
  const [selectedAgentId, setSelectedAgentId] = useState<string>("acme-dental-receptionist");
  const [turns, setTurns] = useState<TurnMetric[]>([]);
  const [cost, setCost] = useState<CostBreakdown | null>(null);
  const [activeTab, setActiveTab] = useState<DetailTab>("speed");

  const phoneRef = useRef<PhoneMockupHandle | null>(null);
  const detailsRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    fetchAgents()
      .then((list) => {
        if (list.length > 0) {
          setAgents(list);
          setSelectedAgentId(list[0].agent_id);
        }
      })
      .catch(() => {});
  }, []);

  const handleTurnMetric = useCallback((turn: TurnMetric) => {
    setTurns((prev) => [...prev, turn]);
  }, []);

  const handleCostUpdate = useCallback((nextCost: CostBreakdown) => {
    setCost(nextCost);
  }, []);

  const handleResetSession = useCallback(() => {
    setTurns([]);
    setCost(null);
  }, []);

  const activeAgent = agents.find((a) => a.agent_id === selectedAgentId) || agents[0];
  const avgMs =
    turns.length > 0
      ? Math.round(turns.reduce((sum, t) => sum + t.total_turn_ms, 0) / turns.length)
      : null;
  const effectivePerMin = cost?.effective_per_min_usd ?? 0.036;

  const openSection = (tab: DetailTab) => {
    setActiveTab(tab);
    detailsRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  return (
    <div className="space-y-12 pb-16">
      {/* Centered Hero + iPhone (Fits cleanly above the fold) */}
      <section className="flex flex-col items-center text-center">
        <h1 className="text-2xl font-bold tracking-tight text-zinc-900 sm:text-3xl">
          Call the AI right from this phone.
        </h1>
        <p className="mt-1 max-w-md text-xs text-zinc-500 sm:text-sm">
          Pick a contact to call live, interrupt mid-sentence, or transfer to a human.
        </p>

        <div className="mt-4 w-full max-w-[322px]">
          <PhoneMockup
            ref={phoneRef}
            agents={agents}
            selectedAgentId={selectedAgentId}
            onSelectAgent={setSelectedAgentId}
            turns={turns}
            onTurnMetric={handleTurnMetric}
            onCostUpdate={handleCostUpdate}
            onResetSession={handleResetSession}
          />
        </div>

        {/* Quiet 1-line summary — jumps straight to the matching tab below */}
        <div className="mt-5 flex items-center justify-center gap-4 text-xs text-zinc-500">
          <button
            type="button"
            onClick={() => openSection("speed")}
            className="inline-flex items-center gap-1.5 transition hover:text-zinc-900"
          >
            <span className="font-mono font-semibold tabular-nums text-zinc-900">
              {avgMs !== null ? `${avgMs} ms` : "<800 ms"}
            </span>
            <span>reply</span>
          </button>

          <span className="h-3 w-px bg-zinc-200" />

          <button
            type="button"
            onClick={() => openSection("cost")}
            className="inline-flex items-center gap-1.5 transition hover:text-zinc-900"
          >
            <span className="font-mono font-semibold tabular-nums text-zinc-900">
              ${effectivePerMin.toFixed(3)}/min
            </span>
            <span>cost</span>
          </button>

          <span className="h-3 w-px bg-zinc-200" />

          <button
            type="button"
            onClick={() => openSection(activeTab)}
            className="inline-flex items-center gap-1 font-medium text-zinc-700 transition hover:text-zinc-950"
          >
            Details
            <ArrowDown className="h-3 w-3" />
          </button>
        </div>
      </section>

      {/* Focused Single-View Inspector (One Panel At A Time) */}
      <section
        ref={detailsRef}
        className="mx-auto max-w-3xl scroll-mt-20 space-y-5 border-t border-zinc-200/80 pt-10"
      >
        <div className="flex flex-wrap items-center justify-between gap-3">
          {/* Clean Segmented Control */}
          <div
            role="tablist"
            aria-label="Call details view"
            className="inline-flex items-center rounded-xl border border-zinc-200/90 bg-zinc-100/80 p-1"
          >
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "speed"}
              onClick={() => setActiveTab("speed")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition ${
                activeTab === "speed"
                  ? "bg-white text-zinc-900 shadow-sm"
                  : "text-zinc-500 hover:text-zinc-800"
              }`}
            >
              <Gauge className="h-3.5 w-3.5" />
              Response Speed
              {turns.length > 0 && (
                <span className="ml-0.5 rounded bg-zinc-100 px-1.5 py-0.5 font-mono text-[10px] tabular-nums text-zinc-600">
                  {turns.length}
                </span>
              )}
            </button>

            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "cost"}
              onClick={() => setActiveTab("cost")}
              className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition ${
                activeTab === "cost"
                  ? "bg-white text-zinc-900 shadow-sm"
                  : "text-zinc-500 hover:text-zinc-800"
              }`}
            >
              <DollarSign className="h-3.5 w-3.5" />
              Call Cost
            </button>
          </div>

          <span className="text-xs text-zinc-400">
            {activeTab === "speed"
              ? "Live turn timings from the phone above"
              : "Self-hosted LiveKit vs managed voice platforms"}
          </span>
        </div>

        {activeTab === "speed" ? (
          <LatencyWaterfall
            turns={turns}
            cost={cost}
            baselineWrapper={activeAgent?.pricing_comparison.baseline_wrapper}
            baselinePerMinUsd={activeAgent?.pricing_comparison.baseline_per_min_usd}
            targetMs={800}
            onQuickSimulate={() => phoneRef.current?.startSimulation()}
          />
        ) : (
          <CostComparisonCard
            cost={cost}
            baselineWrapper={activeAgent?.pricing_comparison.baseline_wrapper}
            baselinePerMinUsd={activeAgent?.pricing_comparison.baseline_per_min_usd}
          />
        )}
      </section>
    </div>
  );
}
