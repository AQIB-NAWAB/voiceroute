"""Tests for deterministic code-level explicit confirmation guards on mutating tools."""

from __future__ import annotations

from typing import Any

import pytest

from worker.tools.dispatcher import (
    ConfirmationGuard,
    InMemoryIdempotencyStore,
    ToolDispatcher,
    ToolSpec,
)


@pytest.mark.asyncio
async def test_booking_blocked_when_confirmed_by_caller_is_false() -> None:
    called = False

    async def fake_webhook(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        nonlocal called
        called = True
        return {"booking_id": "SHOULD-NOT-RUN"}

    dispatcher = ToolDispatcher(
        redis_client=InMemoryIdempotencyStore(),
        webhook_caller=fake_webhook,
    )
    spec = ToolSpec(
        name="book_appointment",
        webhook_url="http://mock/book",
        require_explicit_confirmation=True,
        idempotent=True,
    )

    res = await dispatcher.execute(
        call_id="call-confirm-1",
        spec=spec,
        args={
            "date": "2026-12-08",
            "time": "01:00 PM",
            "caller_name": "Jordan Lee",
            "caller_phone": "555-0111",
            "confirmed_by_caller": False,
        },
    )

    assert res.ok is False
    assert res.idempotency_status == "blocked_unconfirmed"
    assert "CONFIRMATION_REQUIRED" in (res.error or "")
    assert called is False


@pytest.mark.asyncio
async def test_booking_blocked_when_required_fields_missing() -> None:
    dispatcher = ToolDispatcher(redis_client=InMemoryIdempotencyStore())
    spec = ToolSpec(
        name="book_appointment",
        webhook_url="http://mock/book",
        require_explicit_confirmation=True,
        idempotent=True,
    )

    res = await dispatcher.execute(
        call_id="call-confirm-2",
        spec=spec,
        args={
            "date": "2026-12-08",
            "time": "01:00 PM",
            "caller_name": "Jordan Lee",
            "caller_phone": "",
            "confirmed_by_caller": True,
        },
    )

    assert res.ok is False
    assert res.idempotency_status == "blocked_unconfirmed"
    assert "caller_phone" in (res.error or "")


@pytest.mark.asyncio
async def test_strict_prior_readback_guard_requires_two_step_confirmation() -> None:
    guard = ConfirmationGuard(require_prior_readback=True)

    async def fake_webhook(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        return {"booking_id": "BK-STRICT-1"}

    dispatcher = ToolDispatcher(
        redis_client=InMemoryIdempotencyStore(),
        confirmation_guard=guard,
        webhook_caller=fake_webhook,
    )
    spec = ToolSpec(
        name="book_appointment",
        webhook_url="http://mock/book",
        require_explicit_confirmation=True,
        idempotent=True,
    )
    args = {
        "date": "2026-12-08",
        "time": "04:00 PM",
        "caller_name": "Maya Patel",
        "caller_phone": "555-0199",
        "confirmed_by_caller": True,
    }

    # First attempt without prior readback is blocked and registers the readback digest
    first = await dispatcher.execute(call_id="call-strict", spec=spec, args=args)
    assert first.ok is False
    assert first.idempotency_status == "blocked_unconfirmed"

    # Second attempt after readback succeeds
    second = await dispatcher.execute(call_id="call-strict", spec=spec, args=args)
    assert second.ok is True
    assert second.idempotency_status == "executed"
    assert second.data["booking_id"] == "BK-STRICT-1"
