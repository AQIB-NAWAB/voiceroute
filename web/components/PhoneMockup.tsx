"use client";

import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState } from "react";
import { Room, RoomEvent } from "livekit-client";
import {
  BatteryFull,
  ChevronLeft,
  ChevronRight,
  Clock,
  Delete,
  Grid3X3,
  Mic,
  MicOff,
  Phone,
  PhoneForwarded,
  PhoneOff,
  Play,
  Search,
  Signal,
  SlidersHorizontal,
  UserCircle2,
  Volume2,
  Wifi,
  X,
} from "lucide-react";
import { API_BASE_URL, mintCallToken, startSimulatedCall } from "@/lib/api";
import {
  playDtmfTone,
  playHangupTone,
  playRingbackChime,
  startHoldJazz,
  stopHoldJazz,
} from "@/lib/tones";
import type {
  AgentConfigSummary,
  AudioHealthEvent,
  CostBreakdown,
  TransferStateEvent,
  TurnMetric,
} from "@/lib/types";

export interface PhoneMockupHandle {
  startCall: () => void;
  startSimulation: () => void;
}

interface PhoneMockupProps {
  agents: AgentConfigSummary[];
  selectedAgentId: string;
  onSelectAgent: (agentId: string) => void;
  turns: TurnMetric[];
  onTurnMetric: (turn: TurnMetric) => void;
  onCostUpdate: (cost: CostBreakdown) => void;
  onResetSession: () => void;
}

interface RecentCallItem {
  agentId: string;
  name: string;
  did: string;
  timeLabel: string;
  durationSec: number;
  kind: "Live" | "Sample";
}

const KEYPAD = [
  { d: "1", sub: "" },
  { d: "2", sub: "ABC" },
  { d: "3", sub: "DEF" },
  { d: "4", sub: "GHI" },
  { d: "5", sub: "JKL" },
  { d: "6", sub: "MNO" },
  { d: "7", sub: "PQRS" },
  { d: "8", sub: "TUV" },
  { d: "9", sub: "WXYZ" },
  { d: "*", sub: "" },
  { d: "0", sub: "+" },
  { d: "#", sub: "" },
];

const SHORT_ROUTE: Record<string, string> = {
  schedule_appointment: "Schedule",
  billing_faq: "Billing",
  warm_transfer: "Human",
  emergency_dispatch: "Urgent",
  do_not_call_opt_out: "Opt Out",
};

const AVATAR_GRADIENTS = [
  "from-sky-500 to-blue-600",
  "from-emerald-500 to-teal-600",
  "from-rose-500 to-pink-600",
  "from-violet-500 to-indigo-600",
  "from-amber-500 to-orange-600",
];

function formatDuration(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function getInitials(name: string): string {
  return name
    .split(" ")
    .slice(0, 2)
    .map((p) => p[0] || "")
    .join("")
    .toUpperCase();
}

export const PhoneMockup = forwardRef<PhoneMockupHandle, PhoneMockupProps>(function PhoneMockup(
  {
    agents,
    selectedAgentId,
    onSelectAgent,
    turns,
    onTurnMetric,
    onCostUpdate,
    onResetSession,
  },
  ref
) {
  const activeAgent = agents.find((a) => a.agent_id === selectedAgentId) || agents[0];

  // iOS Phone App navigation state
  const [phoneTab, setPhoneTab] = useState<"recents" | "contacts" | "keypad">("contacts");
  const [viewingContactId, setViewingContactId] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [keypadBuffer, setKeypadBuffer] = useState("");
  const [recents, setRecents] = useState<RecentCallItem[]>([]);

  // Active call state
  const [status, setStatus] = useState<"idle" | "connecting" | "connected" | "simulating">("idle");
  const [muted, setMuted] = useState(false);
  const [speakerOn, setSpeakerOn] = useState(true);
  const [activeSheet, setActiveSheet] = useState<"none" | "keypad" | "models">("none");
  const [dialedDigits, setDialedDigits] = useState("");
  const [elapsedSec, setElapsedSec] = useState(0);
  const [statusBanner, setStatusBanner] = useState("");
  const [audioHealth, setAudioHealth] = useState<AudioHealthEvent | null>(null);
  const [transferEvents, setTransferEvents] = useState<TransferStateEvent[]>([]);
  const [isHoldJazzPlaying, setIsHoldJazzPlaying] = useState(false);

  // Swappable stack settings
  const [mode, setMode] = useState<"cascade" | "gemini_live" | "openai_realtime">("gemini_live");
  const [ttsProvider, setTtsProvider] = useState<"deepgram" | "cartesia" | "elevenlabs" | "openai">(
    "deepgram"
  );
  const [llmChoice, setLlmChoice] = useState("groq:qwen/qwen3.8-27b");

  const roomRef = useRef<Room | null>(null);
  const sseRef = useRef<EventSource | null>(null);
  const remoteAudioRef = useRef<HTMLAudioElement | null>(null);
  const hangupHandledRef = useRef(false);

  const isOnCall = status === "connecting" || status === "connected" || status === "simulating";

  useEffect(() => {
    if (status !== "connected" && status !== "simulating") {
      setElapsedSec(0);
      return;
    }
    const id = setInterval(() => setElapsedSec((s) => s + 1), 1000);
    return () => clearInterval(id);
  }, [status]);

  const recordRecent = useCallback(
    (agent: AgentConfigSummary, kind: "Live" | "Sample") => {
      const now = new Date();
      const timeLabel = now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
      setRecents((prev) => [
        {
          agentId: agent.agent_id,
          name: agent.display_name,
          did: agent.telephony.inbound_did,
          timeLabel,
          durationSec: 0,
          kind,
        },
        ...prev.slice(0, 7),
      ]);
    },
    []
  );

  const handleTelemetry = useCallback(
    (payload: Record<string, unknown>) => {
      const type = payload.type;
      if (type === "turn_metrics") {
        onTurnMetric(payload as unknown as TurnMetric);
      } else if (type === "cost_update") {
        onCostUpdate(payload as unknown as CostBreakdown);
      } else if (type === "audio_health") {
        setAudioHealth(payload as unknown as AudioHealthEvent);
      } else if (type === "transfer_state") {
        const tEv = payload as unknown as TransferStateEvent;
        setTransferEvents((prev) => [...prev.slice(-4), tEv]);
        if (
          tEv.state === "holding_caller" ||
          tEv.state === "dialing_target" ||
          tEv.state === "whispering_context" ||
          tEv.state === "awaiting_accept_dtmf"
        ) {
          startHoldJazz();
          setIsHoldJazzPlaying(true);
        } else {
          stopHoldJazz();
          setIsHoldJazzPlaying(false);
        }
      } else if (type === "call_limit_warning") {
        const secs = Number(payload.remaining_seconds || 20);
        setStatusBanner(`${secs}s left in demo`);
      } else if (type === "call_ending") {
        setStatusBanner("Ending call...");
      } else if (type === "call_hangup") {
        if (hangupHandledRef.current) return;
        hangupHandledRef.current = true;
        stopHoldJazz();
        setIsHoldJazzPlaying(false);
        playHangupTone();
        if (roomRef.current) {
          roomRef.current.disconnect();
          roomRef.current = null;
        }
        if (sseRef.current) {
          sseRef.current.close();
          sseRef.current = null;
        }
        setStatus("idle");
        setActiveSheet("none");
        setStatusBanner("");
      } else if (type === "session_ended") {
        stopHoldJazz();
        setIsHoldJazzPlaying(false);
        setStatus("idle");
        setActiveSheet("none");
        setStatusBanner("Call ended");
      }
    },
    [onCostUpdate, onTurnMetric]
  );

  const cleanup = useCallback(() => {
    stopHoldJazz();
    setIsHoldJazzPlaying(false);
    if (sseRef.current) {
      sseRef.current.close();
      sseRef.current = null;
    }
    if (roomRef.current) {
      roomRef.current.disconnect();
      roomRef.current = null;
    }
  }, []);

  useEffect(() => cleanup, [cleanup]);

  const subscribeSse = useCallback(
    (roomName: string) => {
      if (sseRef.current) sseRef.current.close();
      const es = new EventSource(
        `${API_BASE_URL}/api/telemetry/stream/${encodeURIComponent(roomName)}`
      );
      es.onmessage = (ev) => {
        try {
          handleTelemetry(JSON.parse(ev.data));
        } catch {
          // ignore keepalive
        }
      };
      sseRef.current = es;
    },
    [handleTelemetry]
  );

  const startLiveCall = useCallback(
    async (targetAgentId?: string) => {
      const agentId = targetAgentId || selectedAgentId;
      const targetAgent = agents.find((a) => a.agent_id === agentId) || activeAgent;
      if (targetAgentId && targetAgentId !== selectedAgentId) {
        onSelectAgent(targetAgentId);
      }
      if (targetAgent) recordRecent(targetAgent, "Live");

      cleanup();
      hangupHandledRef.current = false;
      onResetSession();
      setTransferEvents([]);
      setDialedDigits("");
      setActiveSheet("none");
      setMuted(false);
      setStatus("connecting");
      setStatusBanner("Calling mobile...");
      playRingbackChime();

      try {
        const [llmProvider, ...modelParts] = llmChoice.split(":");
        const tokenRes = await mintCallToken({
          agent_id: agentId,
          overrides: {
            mode,
            tts_provider: ttsProvider,
            llm_provider: llmProvider,
            llm_model: modelParts.join(":"),
          },
        });

        if (!tokenRes.livekit_configured || !tokenRes.token) {
          setStatus("idle");
          setStatusBanner("Add LiveKit keys or try Sample Call");
          return;
        }

        subscribeSse(tokenRes.room_name);

        const room = new Room({
          adaptiveStream: true,
          dynacast: true,
          audioCaptureDefaults: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        });
        roomRef.current = room;

        room.on(RoomEvent.TrackSubscribed, (track) => {
          if (track.kind === "audio" && remoteAudioRef.current) {
            track.attach(remoteAudioRef.current);
          }
        });

        room.on(RoomEvent.TrackUnsubscribed, (track) => {
          if (track.kind === "audio") {
            track.detach();
          }
        });

        room.on(RoomEvent.DataReceived, (data, _p, _k, topic) => {
          if (topic === "voiceroute.telemetry") {
            try {
              handleTelemetry(JSON.parse(new TextDecoder().decode(data)));
            } catch {
              // ignore
            }
          }
        });

        room.on(RoomEvent.ParticipantDisconnected, (participant) => {
          // If the AI agent leaves the room (after hangup), end the browser call cleanly too
          if (
            participant.identity.startsWith("agent-") ||
            room.remoteParticipants.size === 0
          ) {
            if (!hangupHandledRef.current) {
              hangupHandledRef.current = true;
              stopHoldJazz();
              setIsHoldJazzPlaying(false);
              playHangupTone();
            }
            if (sseRef.current) {
              sseRef.current.close();
              sseRef.current = null;
            }
            room.disconnect();
            roomRef.current = null;
            setStatus("idle");
            setActiveSheet("none");
            setStatusBanner("");
          }
        });

        room.on(RoomEvent.Disconnected, () => {
          if (!hangupHandledRef.current) {
            hangupHandledRef.current = true;
            playHangupTone();
          }
          stopHoldJazz();
          setIsHoldJazzPlaying(false);
          if (sseRef.current) {
            sseRef.current.close();
            sseRef.current = null;
          }
          roomRef.current = null;
          setStatus("idle");
          setActiveSheet("none");
          setStatusBanner("");
        });

        await room.connect(tokenRes.livekit_url, tokenRes.token);
        await room.localParticipant.setMicrophoneEnabled(true, {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        });
        setStatus("connected");
        setStatusBanner("mobile");
      } catch (err) {
        setStatus("idle");
        setStatusBanner(err instanceof Error ? err.message : "Call failed");
      }
    },
    [
      activeAgent,
      agents,
      cleanup,
      handleTelemetry,
      llmChoice,
      mode,
      onResetSession,
      onSelectAgent,
      recordRecent,
      selectedAgentId,
      subscribeSse,
      ttsProvider,
    ]
  );

  const startSampleCall = useCallback(
    async (targetAgentId?: string) => {
      const agentId = targetAgentId || selectedAgentId;
      const targetAgent = agents.find((a) => a.agent_id === agentId) || activeAgent;
      if (targetAgentId && targetAgentId !== selectedAgentId) {
        onSelectAgent(targetAgentId);
      }
      if (targetAgent) recordRecent(targetAgent, "Sample");

      cleanup();
      hangupHandledRef.current = false;
      onResetSession();
      setTransferEvents([]);
      setDialedDigits("");
      setActiveSheet("none");
      setStatus("simulating");
      setStatusBanner("Sample Call · Live Stream");
      playRingbackChime();

      const roomName = `sim-${agentId}-${Math.random().toString(16).slice(2, 7)}`;
      subscribeSse(roomName);

      try {
        const [, ...modelParts] = llmChoice.split(":");
        await startSimulatedCall({
          agent_id: agentId,
          room_name: roomName,
          mode,
          tts_provider: ttsProvider,
          llm_model: modelParts.join(":"),
          include_barge_in: true,
          include_booking: true,
          include_warm_transfer: true,
        });
      } catch (err) {
        setStatus("idle");
        setStatusBanner(err instanceof Error ? err.message : "API offline");
      }
    },
    [
      activeAgent,
      agents,
      cleanup,
      llmChoice,
      mode,
      onResetSession,
      onSelectAgent,
      recordRecent,
      selectedAgentId,
      subscribeSse,
      ttsProvider,
    ]
  );

  useImperativeHandle(
    ref,
    () => ({
      startCall: () => startLiveCall(),
      startSimulation: () => startSampleCall(),
    }),
    [startLiveCall, startSampleCall]
  );

  const sendControl = async (payload: Record<string, unknown>) => {
    if (roomRef.current && status === "connected") {
      const bytes = new TextEncoder().encode(JSON.stringify(payload));
      await roomRef.current.localParticipant.publishData(bytes, {
        reliable: true,
        topic: "voiceroute.control",
      });
    }
  };

  const toggleMute = async () => {
    const next = !muted;
    setMuted(next);
    if (roomRef.current && status === "connected") {
      await roomRef.current.localParticipant.setMicrophoneEnabled(!next);
    }
  };

  const pressInCallKey = async (digit: string) => {
    playDtmfTone(digit);
    setDialedDigits((prev) => (prev + digit).slice(-14));
    await sendControl({ command: "dtmf", digit });
  };

  const pressDialerKey = (digit: string) => {
    playDtmfTone(digit);
    setKeypadBuffer((prev) => (prev + digit).slice(0, 15));
  };

  const dialFromKeypad = () => {
    const digitsOnly = keypadBuffer.replace(/\D/g, "");
    const matched = agents.find((a) =>
      a.telephony.inbound_did.replace(/\D/g, "").endsWith(digitsOnly)
    );
    startLiveCall(matched?.agent_id || selectedAgentId);
  };

  const triggerWarmTransfer = async () => {
    setActiveSheet("none");
    startHoldJazz();
    setIsHoldJazzPlaying(true);
    setStatusBanner("Connecting to receptionist...");
    setTransferEvents((prev) => [
      ...prev.slice(-3),
      {
        state: "holding_caller",
        detail: "Connecting to receptionist...",
      },
    ]);
    await sendControl({
      command: "warm_transfer",
      whisper_summary: "Caller tapped Transfer on the phone screen requesting a live specialist.",
      simulated_decision: "1",
    });
  };

  const hangup = () => {
    playHangupTone();
    cleanup();
    setStatus("idle");
    setActiveSheet("none");
    setStatusBanner("");
  };

  const filteredAgents = agents.filter(
    (a) =>
      a.display_name.toLowerCase().includes(searchQuery.toLowerCase()) ||
      a.telephony.inbound_did.includes(searchQuery) ||
      a.description.toLowerCase().includes(searchQuery.toLowerCase())
  );

  const viewingContact = viewingContactId
    ? agents.find((a) => a.agent_id === viewingContactId) || null
    : null;
  const latestTransfer = transferEvents.length > 0 ? transferEvents[transferEvents.length - 1] : null;
  const voiceLevel = isOnCall ? Math.min(1, Math.max(0.18, (audioHealth?.rms ?? 0.08) * 5)) : 0;

  return (
    <div className="flex flex-col items-center">
      <audio ref={remoteAudioRef} autoPlay playsInline className="hidden" />

      {/* Realistic iPhone 16 Pro Titanium Bezel Frame */}
      <div className="relative w-full max-w-[322px] rounded-[44px] bg-gradient-to-b from-zinc-700 via-zinc-800 to-zinc-900 p-[5px] shadow-[0_24px_60px_-18px_rgba(0,0,0,0.42),0_6px_16px_-6px_rgba(0,0,0,0.22)]">
        {/* Hardware Side Buttons */}
        <div className="absolute -left-[3px] top-24 h-7 w-[3px] rounded-l bg-zinc-700" />
        <div className="absolute -left-[3px] top-36 h-10 w-[3px] rounded-l bg-zinc-700" />
        <div className="absolute -right-[3px] top-32 h-14 w-[3px] rounded-r bg-zinc-700" />

        {/* Inner iPhone Screen */}
        <div
          className={`relative flex h-[568px] flex-col overflow-hidden rounded-[39px] transition-colors duration-300 ${
            isOnCall ? "bg-[#0c0c0f] text-white" : "bg-[#f2f2f7] text-zinc-900"
          }`}
        >
          {/* Authentic iOS 18 Frosted Graphite-Charcoal Call Wallpaper (Zero Neon Glow) */}
          {isOnCall && (
            <div
              className="pointer-events-none absolute inset-0"
              style={{
                background:
                  "linear-gradient(180deg, #3c3f45 0%, #26282d 42%, #18191d 100%)",
              }}
            />
          )}

          {/* iOS Status Bar + Dynamic Island */}
          <div className="relative z-20 flex items-center justify-between px-7 pt-3.5 pb-2">
            <span
              className={`font-sans text-xs font-semibold tracking-tight ${
                isOnCall ? "text-white" : "text-zinc-900"
              }`}
            >
              9:41
            </span>

            {/* Dynamic Island */}
            <div
              className={`flex items-center justify-between rounded-full bg-black px-3 transition-all duration-300 ${
                isOnCall ? "h-7 w-36 ring-1 ring-white/10" : "h-6 w-24"
              }`}
            >
              {isOnCall ? (
                <>
                  <span className="flex items-center gap-1 font-mono text-[10px] font-semibold text-emerald-400">
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 animate-pulse" />
                    {formatDuration(elapsedSec)}
                  </span>
                  <div className="flex items-center gap-[2px]">
                    {[0.6, 1, 0.75, 0.9, 0.5].map((m, i) => (
                      <span
                        key={i}
                        style={{ height: `${Math.max(4, Math.round(voiceLevel * m * 14))}px` }}
                        className="w-[2px] rounded-full bg-emerald-400 transition-all duration-150"
                      />
                    ))}
                  </div>
                </>
              ) : (
                <span className="mx-auto h-2 w-2 rounded-full bg-zinc-900 ring-1 ring-zinc-800" />
              )}
            </div>

            <div
              className={`flex items-center gap-1.5 ${
                isOnCall ? "text-white/90" : "text-zinc-900"
              }`}
            >
              <Signal className="h-3.5 w-3.5" />
              <Wifi className="h-3.5 w-3.5" />
              <BatteryFull className="h-4 w-4" />
            </div>
          </div>

          {/* ===================================================================== */}
          {/* STATE A: ACTIVE FULL-SCREEN iOS CALL                                  */}
          {/* ===================================================================== */}
          {isOnCall ? (
            <div className="relative z-10 flex flex-1 flex-col justify-between px-6 pt-4 pb-6">
              <div className="text-center">
                <div className="font-sans text-sm font-medium tabular-nums text-white/70">
                  {status === "connecting"
                    ? "calling mobile..."
                    : isHoldJazzPlaying
                      ? "HOLD"
                      : formatDuration(elapsedSec)}
                </div>
                <h2 className="mt-1 text-2xl font-semibold tracking-tight text-white">
                  {activeAgent?.display_name || "Acme Dental"}
                </h2>
                <p className="mt-0.5 text-xs text-white/50">
                  {isHoldJazzPlaying
                    ? "Transferring..."
                    : latestTransfer?.state === "bridged"
                      ? "Connected"
                      : statusBanner}
                </p>
              </div>

              {activeSheet === "keypad" ? (
                <div className="my-auto space-y-3">
                  <div className="min-h-[28px] text-center font-mono text-2xl tracking-widest text-white">
                    {dialedDigits || (
                      <span className="text-xs font-normal tracking-normal text-zinc-400">
                        Press 1 Schedule · 2 Billing · 0 Human
                      </span>
                    )}
                  </div>
                  <div className="mx-auto grid max-w-[244px] grid-cols-3 gap-3">
                    {KEYPAD.map((k) => {
                      const route = activeAgent?.dtmf_routes?.[k.d];
                      return (
                        <button
                          key={k.d}
                          type="button"
                          onClick={() => pressInCallKey(k.d)}
                          className="flex h-[62px] w-[62px] flex-col items-center justify-center rounded-full bg-white/[0.15] text-white backdrop-blur transition hover:bg-white/[0.25] active:scale-95"
                        >
                          <span className="text-xl font-medium leading-none">{k.d}</span>
                          <span className="mt-0.5 text-[8px] font-semibold tracking-wider text-zinc-300">
                            {route ? SHORT_ROUTE[route] || k.sub : k.sub}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                  <button
                    type="button"
                    onClick={() => setActiveSheet("none")}
                    className="mx-auto block text-xs font-medium text-zinc-300 hover:text-white"
                  >
                    Hide Keypad
                  </button>
                </div>
              ) : (
                <div className="my-auto flex flex-col items-center justify-center space-y-4">
                  {/* Authentic Matte Apple iOS Contact Monogram (No Neon Halo) */}
                  <div className="flex h-20 w-20 items-center justify-center rounded-full bg-white/[0.14] text-2xl font-semibold tracking-tight text-white/95 ring-1 ring-white/10">
                    {getInitials(activeAgent?.display_name || "VR")}
                  </div>

                  {/* Subtle Neutral White iOS Audio Bars */}
                  <div className="flex h-7 items-center justify-center gap-1">
                    {[0.35, 0.7, 1, 0.8, 0.55, 0.9, 0.65, 0.4].map((w, i) => (
                      <span
                        key={i}
                        style={{
                          height: `${Math.max(4, Math.round((isHoldJazzPlaying ? 0.6 : voiceLevel) * w * 22))}px`,
                        }}
                        className={`w-1 rounded-full transition-all duration-150 ${
                          isHoldJazzPlaying ? "bg-white/45" : "bg-white/75"
                        }`}
                      />
                    ))}
                  </div>
                </div>
              )}

              {/* iOS 6-Button Action Grid + Red Hangup */}
              <div className="space-y-5">
                {activeSheet !== "keypad" && (
                  <div className="mx-auto grid max-w-[252px] grid-cols-3 gap-4">
                    <button
                      type="button"
                      onClick={toggleMute}
                      className="flex flex-col items-center gap-1.5"
                    >
                      <span
                        className={`flex h-14 w-14 items-center justify-center rounded-full transition ${
                          muted
                            ? "bg-white text-zinc-950"
                            : "bg-white/[0.14] text-white hover:bg-white/[0.22]"
                        }`}
                      >
                        {muted ? <MicOff className="h-5 w-5" /> : <Mic className="h-5 w-5" />}
                      </span>
                      <span className="text-[10px] text-zinc-300">mute</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => setActiveSheet("keypad")}
                      className="flex flex-col items-center gap-1.5"
                    >
                      <span className="flex h-14 w-14 items-center justify-center rounded-full bg-white/[0.14] text-white transition hover:bg-white/[0.22]">
                        <Grid3X3 className="h-5 w-5" />
                      </span>
                      <span className="text-[10px] text-zinc-300">keypad</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => setSpeakerOn((s) => !s)}
                      className="flex flex-col items-center gap-1.5"
                    >
                      <span
                        className={`flex h-14 w-14 items-center justify-center rounded-full transition ${
                          speakerOn
                            ? "bg-white text-zinc-950"
                            : "bg-white/[0.14] text-white hover:bg-white/[0.22]"
                        }`}
                      >
                        <Volume2 className="h-5 w-5" />
                      </span>
                      <span className="text-[10px] text-zinc-300">speaker</span>
                    </button>

                    <button
                      type="button"
                      onClick={triggerWarmTransfer}
                      className="flex flex-col items-center gap-1.5"
                    >
                      <span
                        className={`flex h-14 w-14 items-center justify-center rounded-full transition ${
                          isHoldJazzPlaying
                            ? "bg-white text-zinc-950"
                            : "bg-white/[0.15] text-white hover:bg-white/[0.24]"
                        }`}
                      >
                        <PhoneForwarded className="h-5 w-5" />
                      </span>
                      <span className="text-[10px] text-white/75">transfer</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => setActiveSheet("models")}
                      className="flex flex-col items-center gap-1.5"
                    >
                      <span className="flex h-14 w-14 items-center justify-center rounded-full bg-white/[0.14] text-white transition hover:bg-white/[0.22]">
                        <SlidersHorizontal className="h-5 w-5" />
                      </span>
                      <span className="text-[10px] text-zinc-300">models</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => startSampleCall()}
                      className="flex flex-col items-center gap-1.5"
                    >
                      <span className="flex h-14 w-14 items-center justify-center rounded-full bg-white/[0.14] text-white transition hover:bg-white/[0.22]">
                        <Play className="h-5 w-5" />
                      </span>
                      <span className="text-[10px] text-zinc-300">sample</span>
                    </button>
                  </div>
                )}

                <div className="flex justify-center">
                  <button
                    type="button"
                    onClick={hangup}
                    aria-label="End Call"
                    className="flex h-[62px] w-[62px] items-center justify-center rounded-full bg-[#FF3B30] text-white transition hover:bg-[#ff4f45] active:scale-95"
                  >
                    <PhoneOff className="h-6 w-6" />
                  </button>
                </div>
              </div>
            </div>
          ) : (
            /* ===================================================================== */
            /* STATE B: REAL iOS PHONE APP (CONTACTS / DETAIL / RECENTS / KEYPAD)    */
            /* ===================================================================== */
            <div className="relative z-10 flex flex-1 flex-col overflow-hidden">
              {/* ---------- TAB 1: CONTACTS LIST OR CONTACT DETAIL ---------- */}
              {phoneTab === "contacts" && !viewingContact && (
                <div className="flex flex-1 flex-col overflow-hidden px-4 pt-2">
                  <div className="flex items-center justify-between px-1">
                    <h2 className="text-2xl font-bold tracking-tight text-zinc-900">Contacts</h2>
                    <button
                      type="button"
                      onClick={() => setActiveSheet("models")}
                      title="Voice AI Settings"
                      className="rounded-full bg-zinc-200/80 p-1.5 text-zinc-700 hover:bg-zinc-300/70"
                    >
                      <SlidersHorizontal className="h-4 w-4" />
                    </button>
                  </div>

                  {/* iOS Search Field */}
                  <div className="relative mt-2.5">
                    <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-400" />
                    <input
                      type="text"
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="Search AI lines..."
                      className="w-full rounded-xl bg-zinc-200/75 py-1.5 pl-8 pr-3 text-xs text-zinc-900 placeholder:text-zinc-500 focus:outline-none"
                    />
                  </div>

                  {/* iOS My Card Header */}
                  <div className="mt-2 flex items-center gap-2.5 rounded-2xl bg-white px-3 py-2 shadow-sm ring-1 ring-black/[0.04]">
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-zinc-900 text-[11px] font-bold text-white">
                      VR
                    </div>
                    <div className="min-w-0 flex-1 text-left">
                      <div className="text-xs font-bold text-zinc-900">VoiceRoute Line</div>
                      <div className="text-[10px] text-zinc-500">My Card · WebRTC + SIP</div>
                    </div>
                  </div>

                  {/* Alphabetically Grouped iOS Contacts */}
                  <div className="mt-2 flex-1 space-y-2 overflow-y-auto pb-2 text-left">
                    {Object.entries(
                      [...filteredAgents]
                        .sort((a, b) => a.display_name.localeCompare(b.display_name))
                        .reduce<Record<string, AgentConfigSummary[]>>((acc, agent) => {
                          const letter = (agent.display_name[0] || "#").toUpperCase();
                          (acc[letter] ||= []).push(agent);
                          return acc;
                        }, {})
                    ).map(([letter, group]) => (
                      <div key={letter}>
                        <div className="mb-0.5 px-2 text-[9px] font-bold uppercase tracking-wider text-zinc-500">
                          {letter}
                        </div>
                        <div className="divide-y divide-zinc-200/80 overflow-hidden rounded-2xl bg-white shadow-sm ring-1 ring-black/[0.04]">
                          {group.map((agent) => {
                            const idx = agents.findIndex((x) => x.agent_id === agent.agent_id);
                            const grad = AVATAR_GRADIENTS[(idx >= 0 ? idx : 0) % AVATAR_GRADIENTS.length];
                            return (
                              <div
                                key={agent.agent_id}
                                className="flex items-center justify-between gap-2 px-3 py-2 transition hover:bg-zinc-50"
                              >
                                <button
                                  type="button"
                                  onClick={() => {
                                    onSelectAgent(agent.agent_id);
                                    setViewingContactId(agent.agent_id);
                                  }}
                                  className="flex min-w-0 flex-1 items-center gap-2.5 text-left"
                                >
                                  <div
                                    className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-gradient-to-br ${grad} text-[10px] font-bold text-white shadow-sm`}
                                  >
                                    {getInitials(agent.display_name)}
                                  </div>
                                  <div className="min-w-0 flex-1">
                                    <div className="truncate text-xs font-semibold text-zinc-900">
                                      {agent.display_name}
                                    </div>
                                    <div className="truncate font-mono text-[10px] text-zinc-500">
                                      {agent.telephony.inbound_did}
                                    </div>
                                  </div>
                                </button>

                                <div className="flex items-center gap-1">
                                  <button
                                    type="button"
                                    onClick={() => startLiveCall(agent.agent_id)}
                                    title={`Call ${agent.display_name}`}
                                    className="flex h-7 w-7 items-center justify-center rounded-full bg-emerald-500 text-white shadow-sm transition hover:bg-emerald-600 active:scale-95"
                                  >
                                    <Phone className="h-3 w-3 fill-current" />
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => {
                                      onSelectAgent(agent.agent_id);
                                      setViewingContactId(agent.agent_id);
                                    }}
                                    aria-label="View Contact"
                                    className="p-0.5 text-zinc-400 hover:text-zinc-600"
                                  >
                                    <ChevronRight className="h-3.5 w-3.5" />
                                  </button>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* ---------- CONTACT DETAIL SHEET (iOS STYLE) ---------- */}
              {phoneTab === "contacts" && viewingContact && (
                <div className="flex flex-1 flex-col overflow-y-auto px-4 pt-1 pb-3">
                  <button
                    type="button"
                    onClick={() => setViewingContactId(null)}
                    className="inline-flex items-center gap-0.5 self-start text-xs font-medium text-blue-600 hover:text-blue-700"
                  >
                    <ChevronLeft className="h-4 w-4" />
                    Contacts
                  </button>

                  <div className="mt-3 flex flex-col items-center text-center">
                    <div className="flex h-20 w-20 items-center justify-center rounded-full bg-gradient-to-br from-zinc-700 to-zinc-900 text-2xl font-bold text-white shadow-md">
                      {getInitials(viewingContact.display_name)}
                    </div>
                    <h3 className="mt-3 text-lg font-bold tracking-tight text-zinc-900">
                      {viewingContact.display_name}
                    </h3>
                    <p className="mt-0.5 text-xs text-zinc-500">
                      {viewingContact.description || "VoiceRoute AI Agent"}
                    </p>
                  </div>

                  {/* iOS Quick Action Buttons Row */}
                  <div className="mt-4 grid grid-cols-3 gap-2">
                    <button
                      type="button"
                      onClick={() => startLiveCall(viewingContact.agent_id)}
                      className="flex flex-col items-center gap-1 rounded-2xl bg-emerald-500 py-2.5 text-white shadow-sm transition hover:bg-emerald-600 active:scale-95"
                    >
                      <Phone className="h-4 w-4 fill-current" />
                      <span className="text-[11px] font-semibold">call live</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => startSampleCall(viewingContact.agent_id)}
                      className="flex flex-col items-center gap-1 rounded-2xl bg-white py-2.5 text-blue-600 shadow-sm ring-1 ring-black/[0.05] transition hover:bg-zinc-50"
                    >
                      <Play className="h-4 w-4 fill-current" />
                      <span className="text-[11px] font-semibold">sample</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => setActiveSheet("models")}
                      className="flex flex-col items-center gap-1 rounded-2xl bg-white py-2.5 text-zinc-700 shadow-sm ring-1 ring-black/[0.05] transition hover:bg-zinc-50"
                    >
                      <SlidersHorizontal className="h-4 w-4" />
                      <span className="text-[11px] font-semibold">models</span>
                    </button>
                  </div>

                  {/* iOS Contact Info Cards */}
                  <div className="mt-4 space-y-2.5 text-xs">
                    <div className="rounded-2xl bg-white px-3.5 py-2.5 shadow-sm ring-1 ring-black/[0.04]">
                      <div className="text-[10px] text-zinc-400">mobile / SIP DID</div>
                      <div className="mt-0.5 font-mono font-medium text-blue-600">
                        {viewingContact.telephony.inbound_did}
                      </div>
                    </div>

                    <div className="rounded-2xl bg-white px-3.5 py-2.5 shadow-sm ring-1 ring-black/[0.04]">
                      <div className="text-[10px] text-zinc-400">voice stack</div>
                      <div className="mt-0.5 font-medium text-zinc-800">
                        {mode === "gemini_live"
                          ? "Gemini Live (Native Audio S2S)"
                          : mode === "openai_realtime"
                            ? "OpenAI Realtime S2S"
                            : `Deepgram Nova-3 · ${llmChoice.split(":")[0].toUpperCase()} · ${ttsProvider}`}
                      </div>
                    </div>

                    <div className="rounded-2xl bg-white px-3.5 py-2.5 shadow-sm ring-1 ring-black/[0.04]">
                      <div className="text-[10px] text-zinc-400">keypad shortcuts</div>
                      <div className="mt-1 flex flex-wrap gap-1.5">
                        {Object.entries(viewingContact.dtmf_routes).map(([k, v]) => (
                          <span
                            key={k}
                            className="rounded-md bg-zinc-100 px-2 py-0.5 font-mono text-[10px] text-zinc-700"
                          >
                            {k}: {SHORT_ROUTE[v] || v}
                          </span>
                        ))}
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {/* ---------- TAB 2: RECENTS ---------- */}
              {phoneTab === "recents" && (
                <div className="flex flex-1 flex-col overflow-hidden px-4 pt-2">
                  <h2 className="px-1 text-2xl font-bold tracking-tight text-zinc-900">Recents</h2>
                  {recents.length === 0 ? (
                    <div className="my-auto text-center text-xs text-zinc-500">
                      No calls placed yet.
                      <br />
                      Pick a contact to make your first call.
                    </div>
                  ) : (
                    <div className="mt-3 divide-y divide-zinc-200/80 overflow-hidden rounded-2xl bg-white shadow-sm ring-1 ring-black/[0.04]">
                      {recents.map((item, idx) => (
                        <button
                          key={`${item.agentId}-${idx}`}
                          type="button"
                          onClick={() =>
                            item.kind === "Sample"
                              ? startSampleCall(item.agentId)
                              : startLiveCall(item.agentId)
                          }
                          className="flex w-full items-center justify-between px-3.5 py-3 text-left hover:bg-zinc-50"
                        >
                          <div>
                            <div className="text-[13px] font-semibold text-zinc-900">
                              {item.name}
                            </div>
                            <div className="text-[11px] text-zinc-500">
                              {item.kind} · {item.did}
                            </div>
                          </div>
                          <span className="text-[11px] text-zinc-400">{item.timeLabel}</span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {/* ---------- TAB 3: iOS KEYPAD DIALER ---------- */}
              {phoneTab === "keypad" && (
                <div className="flex flex-1 flex-col justify-between px-5 pt-4 pb-3">
                  <div className="min-h-[44px] text-center">
                    <div className="truncate font-mono text-2xl font-semibold tracking-wider text-zinc-900">
                      {keypadBuffer || (
                        <span className="font-sans text-xs font-normal text-zinc-400">
                          Dial or tap green to call {activeAgent?.display_name.split(" ")[0]}
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="mx-auto grid max-w-[244px] grid-cols-3 gap-3">
                    {KEYPAD.map((k) => (
                      <button
                        key={k.d}
                        type="button"
                        onClick={() => pressDialerKey(k.d)}
                        className="flex h-[62px] w-[62px] flex-col items-center justify-center rounded-full bg-zinc-200/90 text-zinc-900 transition hover:bg-zinc-300 active:scale-95"
                      >
                        <span className="text-xl font-semibold leading-none">{k.d}</span>
                        {k.sub && (
                          <span className="mt-0.5 text-[8px] font-bold tracking-widest text-zinc-500">
                            {k.sub}
                          </span>
                        )}
                      </button>
                    ))}
                  </div>

                  <div className="grid grid-cols-3 items-center">
                    <div />
                    <button
                      type="button"
                      onClick={dialFromKeypad}
                      aria-label="Dial"
                      className="mx-auto flex h-[62px] w-[62px] items-center justify-center rounded-full bg-emerald-500 text-white shadow-md transition hover:bg-emerald-600 active:scale-95"
                    >
                      <Phone className="h-6 w-6 fill-current" />
                    </button>
                    <div className="flex justify-center">
                      {keypadBuffer && (
                        <button
                          type="button"
                          onClick={() => setKeypadBuffer((p) => p.slice(0, -1))}
                          className="p-2 text-zinc-500 hover:text-zinc-800"
                        >
                          <Delete className="h-5 w-5" />
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              )}

              {/* Authentic iOS Bottom Phone Tab Bar */}
              <div className="grid grid-cols-3 border-t border-zinc-200 bg-white/90 px-4 pt-2 pb-1 backdrop-blur">
                <button
                  type="button"
                  onClick={() => {
                    setPhoneTab("recents");
                    setViewingContactId(null);
                  }}
                  className={`flex flex-col items-center gap-0.5 text-[10px] font-medium ${
                    phoneTab === "recents" ? "text-blue-600" : "text-zinc-400"
                  }`}
                >
                  <Clock className="h-5 w-5" />
                  Recents
                </button>

                <button
                  type="button"
                  onClick={() => {
                    setPhoneTab("contacts");
                    setViewingContactId(null);
                  }}
                  className={`flex flex-col items-center gap-0.5 text-[10px] font-medium ${
                    phoneTab === "contacts" ? "text-blue-600" : "text-zinc-400"
                  }`}
                >
                  <UserCircle2 className="h-5 w-5" />
                  Contacts
                </button>

                <button
                  type="button"
                  onClick={() => {
                    setPhoneTab("keypad");
                    setViewingContactId(null);
                  }}
                  className={`flex flex-col items-center gap-0.5 text-[10px] font-medium ${
                    phoneTab === "keypad" ? "text-blue-600" : "text-zinc-400"
                  }`}
                >
                  <Grid3X3 className="h-5 w-5" />
                  Keypad
                </button>
              </div>
            </div>
          )}

          {/* Slide-Up Model Switcher Sheet */}
          {activeSheet === "models" && (
            <div className="absolute inset-x-0 bottom-0 z-30 rounded-t-3xl border-t border-zinc-200 bg-white p-5 text-zinc-900 shadow-2xl">
              <div className="flex items-center justify-between">
                <span className="text-xs font-bold text-zinc-900">Swap Voice AI Stack</span>
                <button
                  type="button"
                  onClick={() => setActiveSheet("none")}
                  className="rounded-full bg-zinc-100 p-1 text-zinc-600 hover:bg-zinc-200"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>

              <div className="mt-3 space-y-3 text-xs">
                <div className="grid grid-cols-3 gap-1 rounded-xl bg-zinc-100 p-1">
                  <button
                    type="button"
                    onClick={() => setMode("gemini_live")}
                    className={`rounded-lg py-1.5 text-[11px] font-semibold ${
                      mode === "gemini_live" ? "bg-white text-zinc-900 shadow-sm" : "text-zinc-500"
                    }`}
                  >
                    Gemini Live
                  </button>
                  <button
                    type="button"
                    onClick={() => setMode("cascade")}
                    className={`rounded-lg py-1.5 text-[11px] font-semibold ${
                      mode === "cascade" ? "bg-white text-zinc-900 shadow-sm" : "text-zinc-500"
                    }`}
                  >
                    Cascade
                  </button>
                  <button
                    type="button"
                    onClick={() => setMode("openai_realtime")}
                    className={`rounded-lg py-1.5 text-[11px] font-semibold ${
                      mode === "openai_realtime"
                        ? "bg-white text-zinc-900 shadow-sm"
                        : "text-zinc-500"
                    }`}
                  >
                    OpenAI RT
                  </button>
                </div>

                <div>
                  <label className="text-[11px] font-medium text-zinc-500">AI Brain (LLM)</label>
                  <select
                    value={llmChoice}
                    onChange={(e) => setLlmChoice(e.target.value)}
                    disabled={mode !== "cascade"}
                    className="mt-1 w-full rounded-xl border border-zinc-200 bg-zinc-50 px-3 py-2 text-xs text-zinc-900 disabled:opacity-40"
                  >
                    <option value="groq:qwen/qwen3.8-27b">Groq · Qwen 3.8 27B (~136ms)</option>
                    <option value="groq:openai/gpt-oss-20b">Groq · GPT-OSS 20B</option>
                    <option value="openrouter:openai/gpt-4o-mini">OpenRouter · GPT-4o-mini</option>
                    <option value="openai:gpt-4o-mini">OpenAI · gpt-4o-mini</option>
                  </select>
                </div>

                <div>
                  <label className="text-[11px] font-medium text-zinc-500">Voice Engine (TTS)</label>
                  <select
                    value={ttsProvider}
                    onChange={(e) =>
                      setTtsProvider(
                        e.target.value as "deepgram" | "cartesia" | "elevenlabs" | "openai"
                      )
                    }
                    disabled={mode !== "cascade"}
                    className="mt-1 w-full rounded-xl border border-zinc-200 bg-zinc-50 px-3 py-2 text-xs text-zinc-900 disabled:opacity-40"
                  >
                    <option value="deepgram">Deepgram Aura-2</option>
                    <option value="cartesia">Cartesia Sonic-2</option>
                    <option value="elevenlabs">ElevenLabs Flash</option>
                    <option value="openai">OpenAI Voice</option>
                  </select>
                </div>
              </div>
            </div>
          )}

          {/* Home Indicator Bar */}
          <div
            className={`relative z-20 flex justify-center pb-2 pt-1 ${
              isOnCall ? "" : "bg-white/90"
            }`}
          >
            <div
              className={`h-1 w-28 rounded-full ${
                isOnCall ? "bg-white/30" : "bg-zinc-900/25"
              }`}
            />
          </div>
        </div>
      </div>
    </div>
  );
});
