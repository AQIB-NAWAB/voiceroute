# SIP Trunk Setup Guide (Twilio Primary + Telnyx Failover)

This guide walks through connecting live PSTN phone numbers into LiveKit SIP with carrier failover, DTMF routing, warm transfers, and outbound Answering Machine Detection (AMD).

## 1. Prerequisites

- A LiveKit Cloud project (or self-hosted LiveKit + `livekit/sip` bridge)
- A Twilio Elastic SIP Trunk (primary) and/or a Telnyx SIP Connection (fallback)
- One or more E.164 DIDs (e.g., `+15551234567`)

## 2. Configure Carrier Credentials in `.env`

```env
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=...
LIVEKIT_API_SECRET=...

TWILIO_SIP_ADDRESS=your-trunk.pstn.twilio.com
TWILIO_SIP_USERNAME=voiceroute_twilio
TWILIO_SIP_PASSWORD=...

TELNYX_SIP_ADDRESS=sip.telnyx.com
TELNYX_SIP_USERNAME=voiceroute_telnyx
TELNYX_SIP_PASSWORD=...
```

## 3. Preview & Provision LiveKit Trunks from YAML

Inspect the exact trunk and dispatch plan without mutating LiveKit:

```bash
uv run python -m api.sip_admin --agent agents/demo-receptionist.yaml --dry-run
```

Apply the inbound trunk, primary/fallback outbound trunks, and individual room dispatch rule:

```bash
uv run python -m api.sip_admin --agent agents/demo-receptionist.yaml
```

Record the returned outbound trunk IDs in `.env`:

```env
SIP_OUTBOUND_TRUNK_ID=ST_primary_twilio_id
SIP_FALLBACK_OUTBOUND_TRUNK_ID=ST_fallback_telnyx_id
```

## 4. Point Twilio / Telnyx Origination URI to LiveKit

In your Twilio Elastic SIP Trunk -> **Origination**:
- Add your LiveKit Cloud SIP endpoint URI (e.g., `sip:<project-id>.sip.livekit.cloud`).
- Enable **RFC 2833 / telephone-event** for DTMF so LiveKit emits clean `sip_dtmf_received` events without leaking keypad tones into STT audio.

## 5. Triggering Outbound Calls with AMD & Carrier Failover

```bash
curl -X POST http://localhost:8000/api/outbound/dial \
  -H "Content-Type: application/json" \
  -d '{
    "agent_id": "apex-outbound-qualifier",
    "to_number": "+15559876543"
  }'
```

If the primary carrier trunk returns a SIP 5xx / timeout error, `api/sip_admin.py` automatically fails over to the secondary trunk configured in `telephony.carriers.fallback`.
