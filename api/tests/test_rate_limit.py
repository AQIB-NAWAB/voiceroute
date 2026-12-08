"""Tests for public deployment rate limits, concurrency caps, and booking quotas."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api.main import app, calendar_service, usage_limiter


def test_live_call_rate_limit_and_release(monkeypatch: pytest.MonkeyPatch) -> None:
    usage_limiter.reset()
    usage_limiter.attach_redis(None)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_CALLS_PER_HOUR", "2")
    monkeypatch.setenv("RATE_LIMIT_CALLS_PER_DAY", "5")
    monkeypatch.setenv("RATE_LIMIT_MAX_CONCURRENT_CALLS", "3")
    monkeypatch.delenv("LIVEKIT_URL", raising=False)

    with TestClient(app) as client:
        r1 = client.post("/api/token", json={"agent_id": "acme-dental-receptionist"})
        assert r1.status_code == 200
        assert r1.json()["limits"]["max_call_duration_sec"] == 180

        r2 = client.post("/api/token", json={"agent_id": "acme-dental-receptionist"})
        assert r2.status_code == 200

        # 3rd call in the same hour is blocked with 429
        r3 = client.post("/api/token", json={"agent_id": "acme-dental-receptionist"})
        assert r3.status_code == 429
        assert "Retry-After" in r3.headers

        # Bypass token allows owner testing
        monkeypatch.setenv("RATE_LIMIT_BYPASS_TOKEN", "owner-secret-123")
        r4 = client.post(
            "/api/token",
            json={"agent_id": "acme-dental-receptionist"},
            headers={"X-VoiceRoute-Bypass": "owner-secret-123"},
        )
        assert r4.status_code == 200

    usage_limiter.reset()


def test_booking_quota_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    usage_limiter.reset()
    usage_limiter.attach_redis(None)
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_BOOKINGS_PER_DAY", "10")
    monkeypatch.delenv("CALCOM_API_KEY", raising=False)
    monkeypatch.setattr(calendar_service, "_state", {"provider": "sandbox"})
    monkeypatch.setattr(calendar_service, "_idempotency_cache", {})

    with TestClient(app) as client:
        for i, slot in enumerate(["09:00 AM", "10:30 AM"]):
            res = client.post(
                "/api/mock-crm/book",
                json={
                    "call_id": "call-quota-1",
                    "idempotency_key": f"idem-q-{i}",
                    "args": {
                        "date": "2026-12-20",
                        "time": slot,
                        "caller_name": "Test User",
                        "caller_phone": "+15550001111",
                        "service": "Cleaning",
                    },
                },
            )
            assert res.status_code == 200

        # 3rd distinct booking in the same call is blocked
        third = client.post(
            "/api/mock-crm/book",
            json={
                "call_id": "call-quota-1",
                "idempotency_key": "idem-q-2",
                "args": {
                    "date": "2026-12-20",
                    "time": "01:00 PM",
                    "caller_name": "Test User",
                    "caller_phone": "+15550001111",
                    "service": "Cleaning",
                },
            },
        )
        assert third.status_code == 429

    usage_limiter.reset()
