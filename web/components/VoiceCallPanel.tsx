"use client";

import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Room, RoomEvent } from "livekit-client";
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Grid3X3,
  Mic,
  PhoneForwarded,
  PhoneOff,
  Play,
  SlidersHorizontal,
} from "lucide-react";
import { AudioScope } from "@/components/AudioScope";
import { API_BASE_URL, mintCallToken, startSimulatedCall } from "@/lib/api";
import type {
  AgentConfigSummary,
  AudioHealthEvent,
  CostBreakdown,
  TransferStateEvent,
  TurnMetric,
} from "@/lib/types";

export interface VoiceCallPanelHandle {
  startCall: () => void;
  startSimulation: () => void;
}

interface VoiceCallPanelProps {
  agents: AgentConfigSummary[];
  selectedAgentId: string;
  turns: TurnMetric[];
  onTurnMetric: (turn: TurnMetric) => void;
  onCostUpdate: (cost: CostBreakdown) => void;
  onResetSession: () => void;
}

const DTMF_KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "0", "#"];

const SHORT_DTMF_LABELS: Record<string, string> = {
  schedule_appointment: "Book",
  billing_faq: "Billing",
  warm_transfer: "Human",
  emergency_dispatch: "Urgent",
  do_not_call_opt_out: "Opt out",
};

const TRANSFER_STEPS = [
  { key: "holding_caller", label: "Caller on hold" },
  { key: "dialing_target", label: "Calling human" },
  { key: "whispering_context", label: "Briefing human" },
  { key: "bridged", label: "Connected" },
];

function formatTimer(seconds: number): string {
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

export const VoiceCallPanel = forwardRef<VoiceCallPanelHandle, VoiceCallPanelProps>(
  function VoiceCallPanel(
    { agents, selectedAgentId, turns, onTurnMetric, onCostUpdate, onResetSession },
    ref
  ) {
    const activeAgent = agents.find((a) => a.agent_id === selectedAgentId) || agents[0];

    const [showKeypad, setShowKeypad] = useState(false);
    const [showModels, setShowModels] = useState(false);

    const [mode, setMode] = useState<"cascade" | "openai_realtime">("cascade");
    const [ttsProvider, setTtsProvider] = useState<"deepgram" | "cartesia" | "elevenlabs" | "openai">(
      "deepgram"
    );
    const [llmChoice, setLlmChoice] = useState<string>("groq:llama-3.3-70b-versatile");
    const [status, setStatus] = useState<"idle" | "connecting" | "connected" | "simulating">("idle");
    const [statusMessage, setStatusMessage] = useState<string>("");
    const [elapsedSec, setElapsedSec] = useState<number>(0);
    const [audioHealth, setAudioHealth] = useState<AudioHealthEvent | null>(null);
    const [transferEvents, setTransferEvents] = useState<TransferStateEvent[]>([]);
    const [lastDtmf, setLastDtmf] = useState<string>("");

    const roomRef = useRef<Room | null>(null);
    const sseRef = useRef<EventSource | null>(null);
    const remoteAudioRef = useRef<HTMLAudioElement | null>(null);

    useEffect(() => {
      if (status !== "connected" && status !== "simulating") {
        setElapsedSec(0);
        return;
      }
      const id = setInterval(() => setElapsedSec((s) => s + 1), 1000);
      return () => clearInterval(id);
    }, [status]);

    const handleTelemetryPayload = useCallback(
      (payload: Record<string, unknown>) => {
        const type = payload.type;
        if (type === "turn_metrics") {
          onTurnMetric(payload as unknown as TurnMetric);
        } else if (type === "cost_update") {
          onCostUpdate(payload as unknown as CostBreakdown);
        } else if (type === "audio_health") {
          setAudioHealth(payload as unknown as AudioHealthEvent);
        } else if (type === "transfer_state") {
          setTransferEvents((prev) => [...prev.slice(-4), payload as unknown as TransferStateEvent]);
        } else if (type === "dtmf_received") {
          setLastDtmf(`Pressed ${payload.digit}`);
        } else if (type === "session_ended") {
          setStatus("idle");
          setStatusMessage("Call finished cleanly.");
        }
      },
      [onCostUpdate, onTurnMetric]
    );

    const cleanupConnections = useCallback(() => {
      if (sseRef.current) {
        sseRef.current.close();
        sseRef.current = null;
      }
      if (roomRef.current) {
        roomRef.current.disconnect();
        roomRef.current = null;
      }
    }, []);

    useEffect(() => cleanupConnections, [cleanupConnections]);

    const subscribeSse = useCallback(
      (targetRoom: string) => {
        if (sseRef.current) sseRef.current.close();
        const es = new EventSource(
          `${API_BASE_URL}/api/telemetry/stream/${encodeURIComponent(targetRoom)}`
        );
        es.onmessage = (ev) => {
          try {
            handleTelemetryPayload(JSON.parse(ev.data));
          } catch {
            // ignore keepalive comments
          }
        };
        sseRef.current = es;
      },
      [handleTelemetryPayload]
    );

    const handleStartWebRtcCall = useCallback(async () => {
      cleanupConnections();
      onResetSession();
      setTransferEvents([]);
      setLastDtmf("");
      setStatus("connecting");
      setStatusMessage("Connecting your microphone...");

      try {
        const [llmProvider, ...modelParts] = llmChoice.split(":");
        const tokenRes = await mintCallToken({
          agent_id: selectedAgentId,
          overrides: {
            mode,
            tts_provider: ttsProvider,
            llm_provider: llmProvider,
            llm_model: modelParts.join(":"),
          },
        });

        if (!tokenRes.livekit_configured || !tokenRes.token) {
          setStatus("idle");
          setStatusMessage("Add LiveKit keys in .env, or click Play Sample Call below.");
          return;
        }

        subscribeSse(tokenRes.room_name);

        const room = new Room({ adaptiveStream: true, dynacast: true });
        roomRef.current = room;

        room.on(RoomEvent.TrackSubscribed, (track) => {
          if (track.kind === "audio" && remoteAudioRef.current) {
            track.attach(remoteAudioRef.current);
          }
        });

        room.on(RoomEvent.DataReceived, (data, _participant, _kind, topic) => {
          if (topic === "voiceroute.telemetry") {
            try {
              handleTelemetryPayload(JSON.parse(new TextDecoder().decode(data)));
            } catch {
              // ignore malformed packet
            }
          }
        });

        room.on(RoomEvent.Disconnected, () => {
          setStatus("idle");
          setStatusMessage("Call ended.");
        });

        await room.connect(tokenRes.livekit_url, tokenRes.token);
        await room.localParticipant.setMicrophoneEnabled(true);
        setStatus("connected");
        setStatusMessage("Connected — speak naturally or interrupt mid-sentence.");
      } catch (err) {
        setStatus("idle");
        setStatusMessage(err instanceof Error ? err.message : "Could not connect call.");
      }
    }, [
      cleanupConnections,
      handleTelemetryPayload,
      llmChoice,
      mode,
      onResetSession,
      selectedAgentId,
      subscribeSse,
      ttsProvider,
    ]);

    const handleRunSimulation = useCallback(async () => {
      cleanupConnections();
      onResetSession();
      setTransferEvents([]);
      setLastDtmf("");
      setStatus("simulating");
      setStatusMessage("Running live 3-turn sample call with booking & warm transfer...");
      const targetRoom = `sim-${selectedAgentId}-${Math.random().toString(16).slice(2, 7)}`;
      subscribeSse(targetRoom);

      try {
        const [, ...modelParts] = llmChoice.split(":");
        await startSimulatedCall({
          agent_id: selectedAgentId,
          room_name: targetRoom,
          mode,
          tts_provider: ttsProvider,
          llm_model: modelParts.join(":"),
          include_barge_in: true,
          include_booking: true,
          include_warm_transfer: true,
        });
      } catch (err) {
        setStatus("idle");
        setStatusMessage(err instanceof Error ? err.message : "API is offline.");
      }
    }, [
      cleanupConnections,
      llmChoice,
      mode,
      onResetSession,
      selectedAgentId,
      subscribeSse,
      ttsProvider,
    ]);

    useImperativeHandle(
      ref,
      () => ({
        startCall: handleStartWebRtcCall,
        startSimulation: handleRunSimulation,
      }),
      [handleRunSimulation, handleStartWebRtcCall]
    );

    const sendControlCommand = async (payload: Record<string, unknown>) => {
      if (roomRef.current && status === "connected") {
        const bytes = new TextEncoder().encode(JSON.stringify(payload));
        await roomRef.current.localParticipant.publishData(bytes, {
          reliable: true,
          topic: "voiceroute.control",
        });
      }
    };

    const handleDtmfPress = async (digit: string) => {
      const mapped = activeAgent?.dtmf_routes?.[digit];
      setLastDtmf(mapped ? `Pressed ${digit} (${SHORT_DTMF_LABELS[mapped] || mapped})` : `Pressed ${digit}`);
      await sendControlCommand({ command: "dtmf", digit });
    };

    const handleHangup = () => {
      cleanupConnections();
      setStatus("idle");
      setStatusMessage("Call ended.");
    };

    const isLive = status === "connected" || status === "simulating";
    const completedTransferStates = new Set(transferEvents.map((e) => e.state));

    return (
      <div className="space-y-4">
        <audio ref={remoteAudioRef} autoPlay playsInline className="hidden" />

        {/* Clean Phone Call Card */}
        <section className="card rounded-2xl p-5">
          <div className="flex items-start justify-between gap-3">
            <div>
              <span className="inline-flex items-center gap-1.5 rounded-full bg-emerald-50 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-700 ring-1 ring-emerald-200">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                {isLive ? `On Call · ${formatTimer(elapsedSec)}` : "Ready to answer"}
              </span>
              <h2 className="mt-2.5 text-lg font-bold tracking-tight text-zinc-900">
                {activeAgent?.display_name || "AI Receptionist"}
              </h2>
              <p className="mt-0.5 text-xs text-zinc-500">
                Phone line {activeAgent?.telephony.inbound_did} · Speaks with{" "}
                <span className="font-medium text-zinc-700">
                  {mode === "openai_realtime" ? "OpenAI Realtime" : "Groq + Deepgram"}
                </span>
              </p>
            </div>
          </div>

          {/* Primary Call Actions */}
          <div className="mt-5 space-y-2.5">
            {status === "idle" ? (
              <>
                <button
                  onClick={handleStartWebRtcCall}
                  className="flex w-full items-center justify-center gap-2 rounded-xl bg-zinc-900 px-4 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-zinc-800 active:scale-[0.99]"
                >
                  <Mic className="h-4 w-4" />
                  Call {activeAgent?.display_name.split(" ")[0] || "Agent"} in Browser
                </button>
                <button
                  onClick={handleRunSimulation}
                  className="flex w-full items-center justify-center gap-2 rounded-xl border border-zinc-200 bg-white px-4 py-2.5 text-sm font-medium text-zinc-700 transition hover:bg-zinc-50"
                >
                  <Play className="h-3.5 w-3.5 text-emerald-600" />
                  Watch 5-Second Sample Call
                </button>
              </>
            ) : (
              <button
                onClick={handleHangup}
                className="flex w-full items-center justify-center gap-2 rounded-xl bg-red-600 px-4 py-3 text-sm font-semibold text-white transition hover:bg-red-700"
              >
                <PhoneOff className="h-4 w-4" />
                Hang Up ({formatTimer(elapsedSec)})
              </button>
            )}
          </div>

          {statusMessage && (
            <p className="mt-3 text-center text-xs text-zinc-500">{statusMessage}</p>
          )}

          {/* Live Audio Wave */}
          <div className="mt-4">
            <AudioScope
              rms={audioHealth?.rms ?? 0}
              dbfs={audioHealth?.dbfs ?? -96}
              active={isLive}
              silentLegAlert={Boolean(audioHealth?.silent_leg_alert)}
            />
          </div>

          {/* Live Conversation Transcript Bubbles */}
          {turns.length > 0 && (
            <div className="mt-4 space-y-2.5 border-t border-zinc-100 pt-4">
              <div className="text-xs font-semibold text-zinc-500">Live Conversation</div>
              <div className="max-h-56 space-y-2.5 overflow-y-auto pr-1">
                {turns.map((turn) => (
                  <div key={turn.turn_index} className="space-y-1.5">
                    {turn.user_transcript && (
                      <div className="ml-6 rounded-2xl rounded-tr-sm bg-zinc-900 px-3.5 py-2 text-xs leading-relaxed text-white">
                        {turn.user_transcript}
                      </div>
                    )}
                    {turn.agent_transcript && (
                      <div className="mr-6 rounded-2xl rounded-tl-sm bg-zinc-100 px-3.5 py-2 text-xs leading-relaxed text-zinc-800">
                        {turn.agent_transcript}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Warm Transfer Live Progress (auto-shows when transfer runs) */}
          {transferEvents.length > 0 && (
            <div className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50/70 p-3.5">
              <div className="text-xs font-semibold text-emerald-900">
                Warm Transfer to Human Receptionist
              </div>
              <div className="mt-2.5 grid grid-cols-2 gap-2">
                {TRANSFER_STEPS.map((step) => {
                  const done = completedTransferStates.has(step.key);
                  return (
                    <div
                      key={step.key}
                      className={`flex items-center gap-1.5 text-xs ${
                        done ? "font-medium text-emerald-800" : "text-zinc-400"
                      }`}
                    >
                      <CheckCircle2
                        className={`h-3.5 w-3.5 ${done ? "text-emerald-600" : "text-zinc-300"}`}
                      />
                      {step.label}
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </section>

        {/* Progressive Disclosure Drawers (Keeps main view ultra-clean!) */}
        <div className="space-y-2">
          {/* Drawer 1: Phone Keypad & Human Transfer */}
          <div className="card overflow-hidden rounded-xl">
            <button
              type="button"
              onClick={() => setShowKeypad((v) => !v)}
              className="flex w-full items-center justify-between px-4 py-3 text-left text-xs font-semibold text-zinc-700 hover:bg-zinc-50"
            >
              <span className="flex items-center gap-2">
                <Grid3X3 className="h-3.5 w-3.5 text-zinc-500" />
                Phone Keypad &amp; Transfer to Human
              </span>
              {showKeypad ? (
                <ChevronUp className="h-4 w-4 text-zinc-400" />
              ) : (
                <ChevronDown className="h-4 w-4 text-zinc-400" />
              )}
            </button>

            {showKeypad && (
              <div className="border-t border-zinc-100 p-4">
                {lastDtmf && (
                  <div className="mb-2 text-center text-xs font-medium text-emerald-700">
                    {lastDtmf}
                  </div>
                )}
                <div className="grid grid-cols-3 gap-2">
                  {DTMF_KEYS.map((digit) => {
                    const route = activeAgent?.dtmf_routes?.[digit];
                    return (
                      <button
                        key={digit}
                        onClick={() => handleDtmfPress(digit)}
                        className="flex flex-col items-center justify-center rounded-lg border border-zinc-200 bg-zinc-50 py-2 text-sm font-semibold text-zinc-800 transition hover:bg-zinc-100"
                      >
                        <span>{digit}</span>
                        {route && (
                          <span className="text-[10px] font-normal text-zinc-500">
                            {SHORT_DTMF_LABELS[route] || route}
                          </span>
                        )}
                      </button>
                    );
                  })}
                </div>

                <button
                  onClick={() =>
                    sendControlCommand({
                      command: "warm_transfer",
                      whisper_summary: "Caller requested a live receptionist from the web demo.",
                      simulated_decision: "1",
                    })
                  }
                  className="mt-3 flex w-full items-center justify-center gap-1.5 rounded-lg border border-zinc-300 bg-white px-3 py-2 text-xs font-semibold text-zinc-800 hover:bg-zinc-50"
                >
                  <PhoneForwarded className="h-3.5 w-3.5 text-emerald-600" />
                  Transfer Caller with Context Brief
                </button>
              </div>
            )}
          </div>

          {/* Drawer 2: Swap Voice AI Models */}
          <div className="card overflow-hidden rounded-xl">
            <button
              type="button"
              onClick={() => setShowModels((v) => !v)}
              className="flex w-full items-center justify-between px-4 py-3 text-left text-xs font-semibold text-zinc-700 hover:bg-zinc-50"
            >
              <span className="flex items-center gap-2">
                <SlidersHorizontal className="h-3.5 w-3.5 text-zinc-500" />
                Swap AI Models (STT / LLM / Voice)
              </span>
              {showModels ? (
                <ChevronUp className="h-4 w-4 text-zinc-400" />
              ) : (
                <ChevronDown className="h-4 w-4 text-zinc-400" />
              )}
            </button>

            {showModels && (
              <div className="space-y-3 border-t border-zinc-100 p-4 text-xs">
                <div>
                  <label className="block font-medium text-zinc-600">Pipeline Mode</label>
                  <div className="mt-1.5 grid grid-cols-2 gap-1.5 rounded-lg bg-zinc-100 p-1">
                    <button
                      type="button"
                      onClick={() => setMode("cascade")}
                      className={`rounded-md py-1.5 font-medium transition ${
                        mode === "cascade"
                          ? "bg-white text-zinc-900 shadow-sm"
                          : "text-zinc-500 hover:text-zinc-800"
                      }`}
                    >
                      Cascade (Fastest)
                    </button>
                    <button
                      type="button"
                      onClick={() => setMode("openai_realtime")}
                      className={`rounded-md py-1.5 font-medium transition ${
                        mode === "openai_realtime"
                          ? "bg-white text-zinc-900 shadow-sm"
                          : "text-zinc-500 hover:text-zinc-800"
                      }`}
                    >
                      OpenAI Realtime
                    </button>
                  </div>
                </div>

                <div>
                  <label className="block font-medium text-zinc-600">AI Brain (LLM)</label>
                  <select
                    value={llmChoice}
                    onChange={(e) => setLlmChoice(e.target.value)}
                    disabled={mode === "openai_realtime"}
                    className="mt-1 w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 text-xs text-zinc-900 disabled:opacity-50"
                  >
                    <option value="groq:llama-3.3-70b-versatile">Groq · Llama 3.3 70B (~110ms)</option>
                    <option value="groq:llama-3.1-8b-instant">Groq · Llama 3.1 8B Instant</option>
                    <option value="openrouter:openai/gpt-4o-mini">OpenRouter · GPT-4o-mini</option>
                    <option value="openai:gpt-4o-mini">OpenAI · gpt-4o-mini</option>
                    <option value="anthropic:claude-3-5-haiku">Anthropic · Claude 3.5 Haiku</option>
                  </select>
                </div>

                <div>
                  <label className="block font-medium text-zinc-600">Voice Engine (TTS)</label>
                  <select
                    value={ttsProvider}
                    onChange={(e) =>
                      setTtsProvider(
                        e.target.value as "deepgram" | "cartesia" | "elevenlabs" | "openai"
                      )
                    }
                    disabled={mode === "openai_realtime"}
                    className="mt-1 w-full rounded-lg border border-zinc-200 bg-white px-3 py-2 text-xs text-zinc-900 disabled:opacity-50"
                  >
                    <option value="deepgram">Deepgram Aura-2 (Ready)</option>
                    <option value="cartesia">Cartesia Sonic-2</option>
                    <option value="elevenlabs">ElevenLabs Flash v2.5</option>
                    <option value="openai">OpenAI Voice</option>
                  </select>
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    );
  }
);
