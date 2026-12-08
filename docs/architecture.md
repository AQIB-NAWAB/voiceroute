# VoiceRoute Architecture

## 1. End-to-End Topology

VoiceRoute separates real-time media execution from control-plane orchestration so each layer can scale independently while streaming sub-second observability back to engineers.

```mermaid
flowchart TD
    subgraph Telephony["Telephony & Browser Ingress"]
        TW["Twilio SIP Trunk (Primary)"]
        TX["Telnyx SIP Trunk (Failover)"]
        WEB["Next.js WebRTC Debugger UI"]
    end

    subgraph Media["LiveKit Media Plane"]
        LK["LiveKit Server / Cloud"]
    end

    subgraph Worker["Python Voice Worker (livekit-agents v1.x)"]
        CFG["YAML Config Loader (agents/*.yaml)"]
        PF["Pipeline Factory (Cascade vs OpenAI Realtime)"]
        AH["AudioHealthMonitor (PCM16 RMS + >5s Silent-Leg Watchdog)"]
        CC["CallControl (Warm Transfer Whisper, Cold REFER, DTMF, AMD)"]
        TD["ToolDispatcher (Confirmation Guard + Redis NX Lock + 3x Retry DLQ)"]
        TM["Telemetry & CostMeter (Monotonic Timestamps + OTEL)"]
    end

    subgraph Control["FastAPI Control & Persistence"]
        API["FastAPI (Tokens, SIP Admin, Outbound Dial, SSE Relay)"]
        RED["Redis (Idempotency Locks + Telemetry Pub/Sub)"]
        PG["PostgreSQL (calls, turns, tool_audit_log, webhook_dlq)"]
    end

    TW --> LK
    TX --> LK
    WEB <-->|WebRTC + DataChannel| LK
    LK <--> Worker
    CFG --> PF
    TD --> RED
    TM -->|DataChannel| LK
    TM -->|Pub/Sub| RED
    RED --> API
    API -->|SSE| WEB
    API --> PG
```

## 2. Monotonic Turn Latency Accounting

Every turn records `time.monotonic_ns()` checkpoints inside `worker/telemetry.py`:

| Stage | Definition | North-Star Target |
|---|---|---|
| **Audio Health** | Inbound PCM16 RMS energy + `>5s` silent-leg watchdog | `0` one-way silent legs |
| **Endpointing** | `vad_speech_end` -> `turn_commit` | `150–450 ms` |
| **STT** | `audio_end` -> `stt_final_transcript` | `<150 ms` (Deepgram Nova-3 streaming) |
| **LLM TTFT** | `llm_request_start` -> `llm_first_token` | `<220 ms` (GPT-4o-mini / prompt caching) |
| **Tool Call** | `tool_start` -> `tool_response` + idempotency badge | `<150 ms` |
| **TTS TTFB** | `tts_request_start` -> `tts_first_audio_byte` | `<120 ms` (Cartesia Sonic-2) |
| **Barge-In** | `caller_interrupt_vad` -> `agent_audio_flush` | `<250 ms` |
| **Total Turn** | End-of-speech -> first audible reply byte | **`<800 ms`** |

## 3. Warm (Attended) Transfer Sequence

```mermaid
sequenceDiagram
    participant Caller
    participant Worker as VoiceRoute Worker
    participant SIP as LiveKit SIP
    participant Human as Human Specialist

    Caller->>Worker: "Transfer me to the front desk" (or DTMF 0)
    Worker->>Caller: Hold audio ("Hold one moment while I brief our receptionist...")
    Worker->>SIP: Dial warm_transfer_target (consult leg)
    SIP->>Human: Ring & Answer
    Worker->>Human: Context Whisper ("Sarah Chen, 2:30 PM booking, press 1 to accept")
    alt Human presses DTMF 1 within 20s
        Human->>Worker: DTMF 1
        Worker->>SIP: Bridge Caller <-> Human
    else Human presses DTMF 2 or 20s timeout
        Worker->>Caller: Unhold & capture priority callback
    end
```

## 4. Deterministic Tool Execution & Idempotency

1. **Confirmation Guard (`worker/tools/dispatcher.py`)**: Tools marked `require_explicit_confirmation: true` cannot execute unless required fields (`date`, `time`, `caller_name`, `caller_phone`) are present and `confirmed_by_caller === true`.
2. **Idempotency Key**: `sha256(f"{call_id}:{tool_name}:{canonical_json(args)}")` (stripping transient confirmation flags and sorting JSON keys).
3. **Redis Lock**: `SET voiceroute:idem:lock:<hash> ... NX EX 3600`. Duplicate LLM retries return `idempotency_status: "deduplicated_hit"` with the cached booking confirmation.
4. **Retries + DLQ**: Failed webhooks retry 3 times with exponential backoff (`0.25s`, `0.5s`, `1.0s`), then log full payloads to PostgreSQL `webhook_dlq` so no caller commitment is ever silently dropped.
