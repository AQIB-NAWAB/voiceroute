# Migrating Off Vapi / Retell to Self-Hosted LiveKit (VoiceRoute)

## Why Teams Migrate at 20,000+ Minutes/Month

Managed voice wrappers (Vapi, Retell) are great for early prototypes, but at production scale teams hit four ceilings:

1. **Per-minute margin tax**: All-in wrapper bills typically land at **$0.14–$0.22/min** once platform fees, telephony, and TTS/LLM markups are combined.
2. **Opaque turn latency**: Hard to isolate whether a 1.4s pause came from VAD endpointing, STT lag on 8 kHz PSTN audio, prompt bloat, or slow CRM webhooks.
3. **Telephony edge cases**: One-way/silent caller audio, attended warm transfers with context whisper, carrier failover, and DTMF/AMD branching require direct SIP + RTP control.
4. **Tool-call reliability**: Prompt-only booking instructions still occasionally double-book or skip verbal readbacks unless enforced in code with Redis idempotency locks.

## Unit Economics Comparison (Cascade: Deepgram Nova-3 + GPT-4o-mini + Cartesia Sonic-2)

| Cost Component | Self-Hosted VoiceRoute (`$/min`) | Typical Wrapper (`$/min`) |
|---|---:|---:|
| SIP / PSTN Leg (Twilio / Telnyx) | `$0.0050 – $0.0085` | Bundled / marked up |
| LiveKit Transport (Cloud / Self-Hosted) | `$0.0010 – $0.0040` | Platform fee `$0.07–$0.11` |
| Deepgram Nova-3 Streaming STT | `$0.0043` | Pass-through + markup |
| OpenAI GPT-4o-mini (with Prompt Caching) | `$0.0028` | Pass-through + markup |
| Cartesia Sonic-2 TTS | `$0.0209` | Pass-through + markup |
| **Total All-In Rate** | **`~$0.038 – $0.041/min`** | **`$0.16 – $0.20/min`** |

At **25,000 min/month**, migrating cuts monthly spend from **~$4,000/mo** to **~$1,025/mo** — saving **~$2,975/month ($35,700/year)** and paying back a $3,500 engineering migration in **~36 days**.

## Step-by-Step Migration Checklist

1. **Export existing assistant prompt & tools** into `agents/<client>.yaml`.
2. **Swap providers cleanly** in `pipeline:` (keep the same LLM + TTS voice IDs initially for apples-to-apples A/B testing).
3. **Wire CRM webhooks** into `tools:` with `require_explicit_confirmation: true` and `idempotent: true` so duplicate writes are eliminated.
4. **Verify latency & barge-in** in the VoiceRoute Live Studio (`<800 ms` total turn, `<250 ms` barge-in flush) and export OpenTelemetry traces (`OTEL_EXPORTER_OTLP_ENDPOINT`) to Langfuse or Arize Phoenix.
5. **Run automated evals** (e.g., `qsv` black-box Voice Eval Toolkit + `twb` 8 kHz STT benchmark) against the LiveKit worker before cutting over your Twilio/Telnyx DID.
6. **Gradual traffic cutover**: Route 10% -> 50% -> 100% of inbound DIDs via `api/sip_admin.py` while keeping your legacy wrapper as an emergency fallback route for 48 hours.
