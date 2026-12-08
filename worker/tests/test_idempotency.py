"""Tests for SHA-256 canonical idempotency locks, deduplication, retries, and DLQ logging."""

from __future__ import annotations

from typing import Any

import pytest

from worker.tools.dispatcher import (
    InMemoryIdempotencyStore,
    ToolDispatcher,
    ToolSpec,
    compute_idempotency_key,
)


def test_idempotency_key_is_canonical_and_ignores_confirmation_flag() -> None:
    key_a = compute_idempotency_key(
        "call-123",
        "book_appointment",
        {
            "date": "2026-12-08",
            "time": "02:30 PM",
            "caller_name": "Sarah Chen",
            "caller_phone": "+15550192",
            "confirmed_by_caller": False,
        },
    )
    key_b = compute_idempotency_key(
        "call-123",
        "book_appointment",
        {
            "caller_phone": "+15550192",
            "caller_name": "Sarah Chen",
            "time": "02:30 PM",
            "date": "2026-12-08",
            "confirmed_by_caller": True,
        },
    )
    key_different_call = compute_idempotency_key(
        "call-999",
        "book_appointment",
        {
            "date": "2026-12-08",
            "time": "02:30 PM",
            "caller_name": "Sarah Chen",
            "caller_phone": "+15550192",
        },
    )
    assert key_a == key_b
    assert len(key_a) == 64
    assert key_a != key_different_call


@pytest.mark.asyncio
async def test_idempotent_tool_never_double_books_on_llm_retry() -> None:
    webhook_calls = 0

    async def fake_webhook(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        nonlocal webhook_calls
        webhook_calls += 1
        return {"booking_id": "BK-1001", "status": "confirmed"}

    dispatcher = ToolDispatcher(
        redis_client=InMemoryIdempotencyStore(),
        webhook_caller=fake_webhook,
        backoff_base_sec=0.001,
    )
    spec = ToolSpec(
        name="book_appointment",
        webhook_url="http://mock/book",
        require_explicit_confirmation=True,
        idempotent=True,
    )
    args = {
        "date": "2026-12-08",
        "time": "02:30 PM",
        "caller_name": "Sarah Chen",
        "caller_phone": "555-0192",
        "confirmed_by_caller": True,
    }

    first = await dispatcher.execute(call_id="call-42", spec=spec, args=args)
    second = await dispatcher.execute(call_id="call-42", spec=spec, args=args)

    assert first.ok is True
    assert first.idempotency_status == "executed"
    assert first.attempts == 1

    assert second.ok is True
    assert second.idempotency_status == "deduplicated_hit"
    assert second.attempts == 0
    assert second.data["booking_id"] == "BK-1001"
    assert webhook_calls == 1


@pytest.mark.asyncio
async def test_webhook_retries_three_times_and_writes_to_dlq() -> None:
    attempts_seen = 0
    dlq_records: list[dict[str, Any]] = []

    async def failing_webhook(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        nonlocal attempts_seen
        attempts_seen += 1
        raise TimeoutError("CRM webhook timed out")

    async def capture_dlq(record: dict[str, Any]) -> None:
        dlq_records.append(record)

    dispatcher = ToolDispatcher(
        redis_client=InMemoryIdempotencyStore(),
        webhook_caller=failing_webhook,
        dlq_logger=capture_dlq,
        max_retries=3,
        backoff_base_sec=0.001,
    )
    spec = ToolSpec(
        name="book_appointment",
        webhook_url="http://mock/book",
        require_explicit_confirmation=True,
        idempotent=True,
    )
    res = await dispatcher.execute(
        call_id="call-dlq",
        spec=spec,
        args={
            "date": "2026-12-09",
            "time": "10:30 AM",
            "caller_name": "Alex Rivera",
            "caller_phone": "555-0188",
            "confirmed_by_caller": True,
        },
    )

    assert res.ok is False
    assert res.idempotency_status == "failed_dlq"
    assert res.attempts == 3
    assert attempts_seen == 3
    assert len(dlq_records) == 1
    assert dlq_records[0]["call_id"] == "call-dlq"
    assert "TimeoutError" in dlq_records[0]["last_error"]


@pytest.mark.asyncio
async def test_webhook_succeeds_after_transient_failure() -> None:
    calls = 0

    async def flaky_webhook(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls < 2:
            raise ConnectionError("503 upstream busy")
        return {"booking_id": "BK-RECOVERED"}

    dispatcher = ToolDispatcher(
        redis_client=InMemoryIdempotencyStore(),
        webhook_caller=flaky_webhook,
        max_retries=3,
        backoff_base_sec=0.001,
    )
    spec = ToolSpec(name="check_availability", webhook_url="http://mock/slots")
    res = await dispatcher.execute(
        call_id="call-flaky",
        spec=spec,
        args={"date": "2026-12-10"},
    )
    assert res.ok is True
    assert res.attempts == 2
    assert res.data["booking_id"] == "BK-RECOVERED"
