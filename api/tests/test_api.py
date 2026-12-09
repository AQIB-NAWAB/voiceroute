"""Integration tests for FastAPI control plane, mock CRM sandbox, and SIP dry-run blueprint."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api.calendar_provider import normalize_spoken_email
from api.main import app, calendar_service


def test_health_and_agents_discovery() -> None:
    with TestClient(app) as client:
        health = client.get("/health")
        assert health.status_code == 200
        hdata = health.json()
        assert hdata["status"] == "ok"
        assert hdata["agents_loaded"] >= 3

        agents = client.get("/api/agents")
        assert agents.status_code == 200
        ids = {a["agent_id"] for a in agents.json()["agents"]}
        assert "acme-dental-receptionist" in ids
        assert "summit-hvac-dispatch" in ids
        assert "apex-outbound-qualifier" in ids


def test_token_endpoint_and_sip_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    with TestClient(app) as client:
        tok = client.post(
            "/api/token",
            json={
                "agent_id": "acme-dental-receptionist",
                "overrides": {"tts_provider": "cartesia", "mode": "cascade"},
            },
        )
        assert tok.status_code == 200
        body = tok.json()
        assert body["call_id"].startswith("call-")
        assert body["agent"]["agent_id"] == "acme-dental-receptionist"

        sip = client.post(
            "/api/sip/provision",
            json={"agent_id": "acme-dental-receptionist", "dry_run": True},
        )
        assert sip.status_code == 200
        plan = sip.json()["plan"]
        assert plan["primary_carrier"] == "twilio"
        assert plan["fallback_carrier"] == "telnyx"


def test_mock_crm_slots_and_idempotent_booking(monkeypatch: pytest.MonkeyPatch) -> None:
    # Keep unit tests isolated in sandbox mode so live Cal.com/Google calendars are never polluted
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    monkeypatch.delenv("CALCOM_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_CALENDAR_REFRESH_TOKEN", raising=False)
    monkeypatch.setattr(calendar_service, "_state", {"provider": "sandbox"})
    monkeypatch.setattr(calendar_service, "_idempotency_cache", {})

    with TestClient(app) as client:
        slots = client.post(
            "/api/mock-crm/slots",
            json={"args": {"date": "2026-12-15", "service": "Dental Cleaning"}},
        )
        assert slots.status_code == 200
        assert len(slots.json()["available_slots"]) > 0

        payload = {
            "call_id": "call-test-crm",
            "idempotency_key": "idem-fixed-key-123",
            "args": {
                "date": "2026-12-15",
                "time": "02:30 PM",
                "caller_name": "Sarah Chen",
                "caller_phone": "555-0192",
                "service": "Dental Cleaning",
            },
        }
        first = client.post("/api/mock-crm/book", json=payload)
        second = client.post("/api/mock-crm/book", json=payload)

        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["booking_id"] == second.json()["booking_id"]
        assert second.json()["deduplicated"] is True


def test_calls_history_and_internal_persistence() -> None:
    with TestClient(app) as client:
        ingest = client.post(
            "/api/internal/calls",
            json={
                "call_id": "call-pytest-001",
                "room_name": "vr-pytest-001",
                "agent_id": "acme-dental-receptionist",
                "display_name": "Acme Dental Front Desk",
                "mode": "cascade",
                "disposition": "appointment_booked",
                "cost": {
                    "elapsed_seconds": 90.0,
                    "effective_per_min_usd": 0.041,
                    "baseline_per_min_usd": 0.16,
                    "savings_pct": 74.4,
                },
                "turns": [
                    {
                        "turn_index": 1,
                        "endpointing_ms": 170.0,
                        "stt_ms": 110.0,
                        "llm_ttft_ms": 180.0,
                        "tool_call_ms": 95.0,
                        "tts_ttfb_ms": 105.0,
                        "total_turn_ms": 660.0,
                    }
                ],
            },
        )
        assert ingest.status_code == 200

        detail = client.get("/api/calls/call-pytest-001")
        assert detail.status_code == 200
        assert detail.json()["turns"][0]["total_turn_ms"] == 660.0


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("sarah at acme dot io", "sarah@acme.io"),
        ("Aqib.Nawab@gmail.com", "aqib.nawab@gmail.com"),
        ("john underscore doe at outlook dot com.", "john_doe@outlook.com"),
        ("not an email", ""),
        ("", ""),
    ],
)
def test_normalize_spoken_email(raw: str, expected: str) -> None:
    assert normalize_spoken_email(raw) == expected
