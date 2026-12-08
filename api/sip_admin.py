"""LiveKit SIP Trunk & Dispatch Rule administrator with Twilio/Telnyx carrier failover.

Can be invoked programmatically from FastAPI (`POST /api/sip/provision`, `POST /api/outbound/dial`)
or directly as a CLI:
    uv run python -m api.sip_admin --agent agents/demo-receptionist.yaml --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from dataclasses import dataclass
from typing import Any

from dotenv import load_dotenv

from worker.config import AgentConfig, load_agent_config

load_dotenv()
logger = logging.getLogger("voiceroute.api.sip_admin")


@dataclass(slots=True)
class CarrierTrunkSpec:
    carrier: str
    address: str
    username: str
    password: str
    numbers: list[str]


def build_carrier_specs(config: AgentConfig) -> list[CarrierTrunkSpec]:
    """Build ordered [primary, fallback] SIP carrier trunk definitions from env + YAML."""
    specs_by_carrier = {
        "twilio": CarrierTrunkSpec(
            carrier="twilio",
            address=os.environ.get("TWILIO_SIP_ADDRESS", "your-trunk.pstn.twilio.com"),
            username=os.environ.get("TWILIO_SIP_USERNAME", ""),
            password=os.environ.get("TWILIO_SIP_PASSWORD", ""),
            numbers=[config.telephony.inbound_did],
        ),
        "telnyx": CarrierTrunkSpec(
            carrier="telnyx",
            address=os.environ.get("TELNYX_SIP_ADDRESS", "sip.telnyx.com"),
            username=os.environ.get("TELNYX_SIP_USERNAME", ""),
            password=os.environ.get("TELNYX_SIP_PASSWORD", ""),
            numbers=[config.telephony.inbound_did],
        ),
    }
    ordered = [
        specs_by_carrier[config.telephony.carriers.primary],
        specs_by_carrier[config.telephony.carriers.fallback],
    ]
    return ordered


class SIPAdminClient:
    """Provisions LiveKit SIP inbound/outbound trunks, dispatch rules, and outbound dials."""

    def __init__(
        self,
        *,
        livekit_url: str | None = None,
        api_key: str | None = None,
        api_secret: str | None = None,
    ) -> None:
        self.livekit_url = livekit_url or os.environ.get("LIVEKIT_URL", "").strip()
        self.api_key = api_key or os.environ.get("LIVEKIT_API_KEY", "").strip()
        self.api_secret = api_secret or os.environ.get("LIVEKIT_API_SECRET", "").strip()

    @property
    def is_configured(self) -> bool:
        return bool(
            self.livekit_url
            and self.api_key
            and self.api_secret
            and "your-project" not in self.livekit_url
        )

    async def provision_agent_sip(
        self, config: AgentConfig, *, dry_run: bool = False
    ) -> dict[str, Any]:
        """Create inbound trunk, outbound primary/fallback trunks, and DID dispatch rule."""
        carriers = build_carrier_specs(config)
        plan = {
            "agent_id": config.agent_id,
            "inbound_did": config.telephony.inbound_did,
            "primary_carrier": carriers[0].carrier,
            "fallback_carrier": carriers[1].carrier,
            "room_prefix": f"sip-{config.agent_id}-",
            "inbound_trunk": {
                "name": f"vr-in-{config.agent_id}",
                "numbers": [config.telephony.inbound_did],
            },
            "outbound_trunks": [
                {
                    "role": "primary" if idx == 0 else "fallback",
                    "carrier": spec.carrier,
                    "name": f"vr-out-{config.agent_id}-{spec.carrier}",
                    "address": spec.address,
                    "numbers": spec.numbers,
                }
                for idx, spec in enumerate(carriers)
            ],
            "dispatch_rule": {
                "name": f"vr-dispatch-{config.agent_id}",
                "room_prefix": f"sip-{config.agent_id}-",
                "metadata": json.dumps(
                    {
                        "agent_id": config.agent_id,
                        "inbound_did": config.telephony.inbound_did,
                        "telephony_channel": f"{carriers[0].carrier}_sip",
                    }
                ),
            },
        }

        if dry_run or not self.is_configured:
            return {
                "status": "dry_run" if dry_run else "unconfigured_preview",
                "message": (
                    "Dry-run SIP provisioning plan generated."
                    if dry_run
                    else "LiveKit credentials not configured; returning provisioning blueprint."
                ),
                "plan": plan,
            }

        from livekit import api as lkapi
        from livekit.protocol.sip import (
            CreateSIPDispatchRuleRequest,
            CreateSIPInboundTrunkRequest,
            CreateSIPOutboundTrunkRequest,
            SIPDispatchRule,
            SIPDispatchRuleIndividual,
            SIPInboundTrunkInfo,
            SIPOutboundTrunkInfo,
        )

        client = lkapi.LiveKitAPI(self.livekit_url, self.api_key, self.api_secret)
        try:
            inbound = await client.sip.create_sip_inbound_trunk(
                CreateSIPInboundTrunkRequest(
                    trunk=SIPInboundTrunkInfo(
                        name=plan["inbound_trunk"]["name"],
                        numbers=plan["inbound_trunk"]["numbers"],
                    )
                )
            )
            outbound_ids: list[dict[str, str]] = []
            for spec in carriers:
                out_trunk = await client.sip.create_sip_outbound_trunk(
                    CreateSIPOutboundTrunkRequest(
                        trunk=SIPOutboundTrunkInfo(
                            name=f"vr-out-{config.agent_id}-{spec.carrier}",
                            address=spec.address,
                            numbers=spec.numbers,
                            auth_username=spec.username,
                            auth_password=spec.password,
                        )
                    )
                )
                outbound_ids.append(
                    {"carrier": spec.carrier, "sip_trunk_id": out_trunk.sip_trunk_id}
                )

            dispatch = await client.sip.create_sip_dispatch_rule(
                CreateSIPDispatchRuleRequest(
                    name=plan["dispatch_rule"]["name"],
                    trunk_ids=[inbound.sip_trunk_id],
                    rule=SIPDispatchRule(
                        dispatch_rule_individual=SIPDispatchRuleIndividual(
                            room_prefix=plan["dispatch_rule"]["room_prefix"]
                        )
                    ),
                    metadata=plan["dispatch_rule"]["metadata"],
                )
            )

            return {
                "status": "provisioned",
                "inbound_trunk_id": inbound.sip_trunk_id,
                "outbound_trunks": outbound_ids,
                "dispatch_rule_id": dispatch.sip_dispatch_rule_id,
                "plan": plan,
            }
        finally:
            await client.aclose()

    async def dial_outbound(
        self,
        *,
        to_number: str,
        room_name: str,
        config: AgentConfig,
        call_id: str,
        trunk_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Dial an outbound PSTN number with automatic primary -> fallback SIP trunk failover."""
        candidate_trunks = trunk_ids or [
            tid
            for tid in [
                os.environ.get("SIP_OUTBOUND_TRUNK_ID", "").strip(),
                os.environ.get("SIP_FALLBACK_OUTBOUND_TRUNK_ID", "").strip(),
            ]
            if tid
        ]

        if not self.is_configured or not candidate_trunks:
            return {
                "status": "simulated_dial",
                "call_id": call_id,
                "room_name": room_name,
                "to_number": to_number,
                "agent_id": config.agent_id,
                "amd_enabled": config.telephony.amd_enabled,
                "carrier_order": [
                    config.telephony.carriers.primary,
                    config.telephony.carriers.fallback,
                ],
                "message": (
                    "LIVEKIT_URL or SIP_OUTBOUND_TRUNK_ID not configured — "
                    "outbound call metadata prepared for WebRTC/simulator testing."
                ),
            }

        from livekit import api as lkapi
        from livekit.protocol.sip import CreateSIPParticipantRequest

        client = lkapi.LiveKitAPI(self.livekit_url, self.api_key, self.api_secret)
        errors: list[dict[str, str]] = []
        try:
            for idx, trunk_id in enumerate(candidate_trunks):
                carrier = (
                    config.telephony.carriers.primary
                    if idx == 0
                    else config.telephony.carriers.fallback
                )
                try:
                    participant = await client.sip.create_sip_participant(
                        CreateSIPParticipantRequest(
                            sip_trunk_id=trunk_id,
                            sip_call_to=to_number,
                            room_name=room_name,
                            participant_identity=f"sip-outbound-{call_id}",
                            participant_name=to_number,
                            play_ringtone=True,
                        )
                    )
                    return {
                        "status": "dialing",
                        "call_id": call_id,
                        "room_name": room_name,
                        "to_number": to_number,
                        "carrier_used": carrier,
                        "failover_triggered": idx > 0,
                        "sip_call_id": participant.sip_call_id,
                        "participant_id": participant.participant_id,
                    }
                except Exception as exc:
                    logger.warning(
                        "Outbound SIP dial failed on carrier=%s trunk=%s: %s",
                        carrier,
                        trunk_id,
                        exc,
                    )
                    errors.append({"carrier": carrier, "trunk_id": trunk_id, "error": str(exc)})

            return {
                "status": "failed",
                "call_id": call_id,
                "room_name": room_name,
                "to_number": to_number,
                "errors": errors,
            }
        finally:
            await client.aclose()


def _main() -> None:
    parser = argparse.ArgumentParser(description="VoiceRoute LiveKit SIP Trunk Provisioner")
    parser.add_argument(
        "--agent",
        default="agents/demo-receptionist.yaml",
        help="Path to YAML agent configuration",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print provisioning plan without mutating LiveKit SIP trunks",
    )
    args = parser.parse_args()
    cfg = load_agent_config(args.agent)
    admin = SIPAdminClient()
    result = asyncio.run(admin.provision_agent_sip(cfg, dry_run=args.dry_run))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    _main()
