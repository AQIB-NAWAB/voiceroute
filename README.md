<p align="center">
  <img src="docs/assets/cover.jpg" alt="VoiceRoute — Self-Hosted LiveKit + SIP Voice AI Call Router" width="100%" />
</p>

<h1 align="center">VoiceRoute</h1>

<p align="center">
  <strong>Self-hosted SIP + LiveKit Voice AI call router, real calendar scheduler, and live millisecond latency &amp; cost debugger vs Vapi/Retell.</strong>
</p>

<p align="center">
  <a href="https://voiceroute-psi.vercel.app"><strong>Live Demo ↗</strong></a> ·
  <a href="docs/architecture.md">Architecture</a> ·
  <a href="docs/sip-setup-twilio-telnyx.md">Twilio/Telnyx SIP Guide</a> ·
  <a href="docs/vapi-retell-migration-guide.md">Vapi/Retell Cost Math</a>
</p>

---

## Try It Live

**Live Production App:** [https://voiceroute-psi.vercel.app](https://voiceroute-psi.vercel.app)

Pick any contact on the interactive iPhone (e.g., **Acme Dental**), tap the call button, interrupt mid-sentence, book a real calendar appointment, trigger a warm human transfer with hold music, or say *"I'm done, stop the call"* for automatic hangup.

> *Tip for showcasing: drag and drop a 30-second screen recording (MP4/MOV) right here in GitHub's README editor so visitors can hear the live voice latency and interruption cutoff immediately.*

---

## Why VoiceRoute Exists

Production Voice AI deployments rarely fail on prompts — they fail on telephony, turn latency, broken barge-in, duplicate calendar bookings, and `$0.16–$0.22/min` wrapper bills.

| Capability | What VoiceRoute Solves |
|---|---|
| **Swappable Voice Engines** | Switch live between **Gemini 4 Live** (native speech-to-speech, ~439 ms replies), **Voice Cascade** (Silero VAD + Deepgram Nova-3 + Groq `qwen/qwen3.8-27b` + Deepgram Aura-2 / Cartesia), and **OpenAI Realtime** from the phone UI. |
| **Real Calendar Scheduling** | Native **Cal.com API v2** (Google Calendar sync) + direct **Google Calendar OAuth 2.0** adapter with FreeBusy conflict checking, E.164 phone normalization, and zero-config sandbox fallback. |
| **Millisecond Turn Waterfall** | Captures exact monotonic timestamps per turn (Listening, STT, LLM TTFT, Tool Call, Voice TTFB, Barge-In cutoff) over LiveKit DataChannel + SSE. |
| **Live Cost-Per-Minute Engine** | Meters exact SIP, LiveKit, STT, LLM, and TTS costs (`~$0.036/min` vs `$0.16+/min` on Retell/Vapi — ~78% savings) plus an interactive Savings Calculator. |
| **Warm Transfer & Hold Music** | Places the caller on hold with synthesized lounge jazz, dials a human specialist via SIP, speaks a context whisper, waits for DTMF `1` accept, or falls back cleanly after 20s. |
| **Deterministic Confirmations & Hangup** | Code-enforced `confirmed_by_caller: true` guard + SHA-256 Redis `SET NX EX 3600` idempotency locks + 3x backoff retry DLQ + automatic end-of-call hangup detection. |
| **Abuse & Spend Protection** | Built-in per-IP hourly/daily call quotas, global daily circuit breaker, concurrency cap, per-call booking cap, 3-minute max call timer (with 20s spoken warning), and 45s idle auto-hangup. |
| **Single-File Multi-Client Cloning** | Ship a new vertical in minutes by dropping an `agents/<client>.yaml` file — zero code changes. |

---

## Architecture Overview

```mermaid
flowchart LR
    PSTN["PSTN Caller / Twilio or Telnyx SIP"] -->|SIP Trunk + Failover| LK["LiveKit Media Server (WebRTC + SIP)"]
    Browser["Next.js 15 Studio (iPhone UI)"] -->|WebRTC Audio + DataChannel| LK
    LK --> Worker["Python Voice Worker Daemon (livekit-agents v1.x)"]
    Worker --> Pipe["Gemini 4 Live | Cascade (Silero + Deepgram + Groq/OpenAI) | OpenAI Realtime"]
    Worker --> Tools["Tool Dispatcher (Confirmation Guard + Redis NX Lock + 3x Retry DLQ)"]
    Tools --> Cal["Cal.com v2 / Google Calendar API / Sandbox"]
    Worker -->|DataChannel + Redis Pub/Sub| API["FastAPI Control Plane (Tokens, Rate Limits, SIP Admin, SSE)"]
    Worker -->|OTLP Spans| OTEL["OpenTelemetry / Langfuse"]
    API --> PG["PostgreSQL + Redis (graceful in-memory fallback)"]
    API -->|SSE Stream| Browser
```

See [docs/architecture.md](docs/architecture.md) for full component and sequence diagrams.

---

## Quick Start (Local Dev)

### 1. Configure environment

```bash
cp .env.example .env
# Add LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET,
# GOOGLE_API_KEY (for Gemini 4 Live), DEEPGRAM_API_KEY, GROQ_API_KEY,
# and optionally CALCOM_API_KEY for live Google Calendar booking
```

### 2. Install dependencies

```bash
uv sync --extra dev
cd web && npm install
```

### 3. Run services

```bash
# Option A: Local hot-reload dev terminals
make dev-api       # FastAPI control plane -> http://localhost:8000
make dev-worker    # LiveKit Agents worker -> connects to LIVEKIT_URL
make dev-web       # Next.js Studio UI     -> http://localhost:3000

# Option B: Full stack with PostgreSQL + Redis in Docker
docker compose up --build
```

### 4. Run tests & checks

```bash
uv run pytest -q
uv run ruff check worker api
npm --prefix web run typecheck
```

---

## Deploy Everything on Vercel

VoiceRoute ships with a ready-to-deploy [vercel.json](vercel.json) using **Vercel Services** (`frontend` Next.js + `backend` FastAPI container via `Dockerfile.api`) and **Vercel Daemons** (`worker` long-running LiveKit worker via `Dockerfile.worker`):

```bash
vercel link
# Add your LIVEKIT_*, GOOGLE_API_KEY, DEEPGRAM_API_KEY, GROQ_API_KEY,
# CALCOM_API_KEY, and RATE_LIMIT_* variables in Vercel Project Settings
vercel deploy --prod
```

---

## Single-File Client Verticals (`agents/*.yaml`)

Included agents:
- `agents/demo-receptionist.yaml` — **Acme Dental** (receptionist, scheduling, warm transfer)
- `agents/hvac-dispatch.yaml` — **Summit HVAC** (24/7 emergency dispatch + technician scheduling)
- `agents/outbound-qualifier.yaml` — **Apex Solar** (outbound qualification + AMD voicemail drop)
- `agents/medical-intake.yaml` — **PulseCare Clinic** (patient intake + nurse warm transfer)
- `agents/real-estate-concierge.yaml` — **Skyline Realty** (property inquiry + private showings)

---

## Documentation

- [Architecture & Telemetry Design](docs/architecture.md)
- [Twilio & Telnyx SIP Trunk Setup + Warm Transfer + AMD](docs/sip-setup-twilio-telnyx.md)
- [Migrating Off Vapi / Retell to LiveKit + Cost Math](docs/vapi-retell-migration-guide.md)

## License

MIT — see [LICENSE](LICENSE).
