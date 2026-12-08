"""Deterministic mid-call tool dispatcher with confirmation guards, Redis idempotency, and DLQ retries.

Directly solves the two most common production failures in Voice AI deployments:
1. Explicit confirmation state guard enforced in code (not just prompt text).
2. SHA-256 Redis idempotency locks (`SET NX EX 3600`) + cached results so LLM retries
   or webhook timeouts never produce duplicate calendar bookings or CRM writes.
3. Structured exponential-backoff retries (3 attempts) with Dead-Letter Queue logging.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import httpx

logger = logging.getLogger("voiceroute.tools.dispatcher")

IdempotencyStatus = Literal[
    "executed",
    "deduplicated_hit",
    "blocked_unconfirmed",
    "in_flight_conflict",
    "failed_dlq",
]


class AsyncRedisLike(Protocol):
    async def set(
        self,
        name: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
    ) -> Any: ...

    async def get(self, name: str) -> Any: ...

    async def delete(self, *names: str) -> Any: ...


class InMemoryIdempotencyStore:
    """Async Redis-compatible fallback store for local dev & unit tests."""

    def __init__(self) -> None:
        self._data: dict[str, tuple[str, float]] = {}

    def _evict_if_expired(self, key: str) -> None:
        item = self._data.get(key)
        if item is not None and item[1] <= time.monotonic():
            del self._data[key]

    async def set(
        self,
        name: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool:
        self._evict_if_expired(name)
        if nx and name in self._data:
            return False
        expires_at = time.monotonic() + (ex if ex is not None else 3600)
        self._data[name] = (value, expires_at)
        return True

    async def get(self, name: str) -> str | None:
        self._evict_if_expired(name)
        item = self._data.get(name)
        return item[0] if item is not None else None

    async def delete(self, *names: str) -> int:
        deleted = 0
        for key in names:
            if key in self._data:
                del self._data[key]
                deleted += 1
        return deleted


@dataclass(slots=True)
class ToolSpec:
    name: str
    webhook_url: str
    timeout_ms: int = 2500
    require_explicit_confirmation: bool = False
    idempotent: bool = False


@dataclass(slots=True)
class ToolExecutionResult:
    ok: bool
    tool_name: str
    idempotency_key: str
    idempotency_status: IdempotencyStatus
    latency_ms: float
    attempts: int
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "tool_name": self.tool_name,
            "idempotency_key": self.idempotency_key,
            "idempotency_status": self.idempotency_status,
            "latency_ms": round(self.latency_ms, 2),
            "attempts": self.attempts,
            "data": self.data,
            "error": self.error,
        }


def canonical_args_json(args: dict[str, Any]) -> str:
    """Serialize tool arguments deterministically, ignoring transient confirmation metadata."""
    normalized = {
        k: v
        for k, v in args.items()
        if k not in ("confirmed_by_caller", "confirmation_utterance")
    }
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"), default=str)


def compute_idempotency_key(call_id: str, tool_name: str, args: dict[str, Any]) -> str:
    """Compute sha256(call_id + tool_name + canonical_args)."""
    payload = f"{call_id}:{tool_name}:{canonical_args_json(args)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ConfirmationGuard:
    """Enforces explicit verbal confirmation before mutating booking/CRM tools run.

    Tracks pending readbacks per call so the LLM cannot silently pass
    `confirmed_by_caller=True` without required fields or an explicit confirmation step.
    """

    REQUIRED_BOOKING_FIELDS = ("date", "time", "caller_name", "caller_phone")

    def __init__(self, *, require_prior_readback: bool = False) -> None:
        self.require_prior_readback = require_prior_readback
        self._readback_digests: set[str] = set()

    def record_readback(self, call_id: str, tool_name: str, args: dict[str, Any]) -> str:
        """Record that the assistant explicitly read back these parameters to the caller."""
        digest = compute_idempotency_key(call_id, tool_name, args)
        self._readback_digests.add(digest)
        return digest

    def validate(
        self,
        *,
        call_id: str,
        tool_name: str,
        args: dict[str, Any],
        required_fields: tuple[str, ...] | None = None,
    ) -> tuple[bool, str | None]:
        """Return (allowed, rejection_reason)."""
        fields_to_check = (
            required_fields
            if required_fields is not None
            else (self.REQUIRED_BOOKING_FIELDS if tool_name == "book_appointment" else ())
        )
        missing = [
            f for f in fields_to_check if not str(args.get(f, "")).strip()
        ]
        if missing:
            return (
                False,
                f"Cannot execute {tool_name}: missing required fields {missing}. "
                "Collect them from the caller, read them back, and obtain explicit confirmation.",
            )

        confirmed = args.get("confirmed_by_caller")
        if confirmed is not True:
            self.record_readback(call_id, tool_name, args)
            summary = ", ".join(
                f"{k}={args.get(k)}" for k in fields_to_check if args.get(k)
            )
            return (
                False,
                f"CONFIRMATION_REQUIRED: Read back these details to the caller ({summary}) "
                "and ask for explicit 'yes' confirmation before calling again with "
                "confirmed_by_caller=true.",
            )

        if self.require_prior_readback:
            digest = compute_idempotency_key(call_id, tool_name, args)
            if digest not in self._readback_digests:
                self.record_readback(call_id, tool_name, args)
                return (
                    False,
                    "CONFIRMATION_REQUIRED: Details changed or were not yet read back. "
                    "Read back the final date, time, name, and phone and get explicit verbal confirmation.",
                )

        return True, None


WebhookCaller = Callable[[str, dict[str, Any], float], Awaitable[dict[str, Any]]]
AuditLogger = Callable[[dict[str, Any]], Awaitable[None]]
DLQLogger = Callable[[dict[str, Any]], Awaitable[None]]


class ToolDispatcher:
    """Executes CRM/calendar webhooks with confirmation guard, Redis locks, and retries."""

    LOCK_TTL_SECONDS = 3600

    def __init__(
        self,
        *,
        redis_client: AsyncRedisLike | None = None,
        confirmation_guard: ConfirmationGuard | None = None,
        webhook_caller: WebhookCaller | None = None,
        audit_logger: AuditLogger | None = None,
        dlq_logger: DLQLogger | None = None,
        max_retries: int = 3,
        backoff_base_sec: float = 0.25,
    ) -> None:
        self.redis: AsyncRedisLike = redis_client or InMemoryIdempotencyStore()
        self.confirmation_guard = confirmation_guard or ConfirmationGuard()
        self._webhook_caller = webhook_caller or self._default_http_caller
        self._audit_logger = audit_logger
        self._dlq_logger = dlq_logger
        self.max_retries = max(1, max_retries)
        self.backoff_base_sec = backoff_base_sec

    async def _default_http_caller(
        self, url: str, payload: dict[str, Any], timeout_sec: float
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            return resp.json()

    async def _emit_audit(self, record: dict[str, Any]) -> None:
        if self._audit_logger is not None:
            try:
                await self._audit_logger(record)
            except Exception:
                logger.exception("Failed to write tool audit log")

    async def _emit_dlq(self, record: dict[str, Any]) -> None:
        if self._dlq_logger is not None:
            try:
                await self._dlq_logger(record)
            except Exception:
                logger.exception("Failed to write webhook DLQ record")

    async def execute(
        self,
        *,
        call_id: str,
        spec: ToolSpec,
        args: dict[str, Any],
    ) -> ToolExecutionResult:
        """Execute a tool call with deterministic confirmation and idempotency checks."""
        start_ns = time.monotonic_ns()
        idem_key = compute_idempotency_key(call_id, spec.name, args)
        redis_lock_key = f"voiceroute:idem:lock:{idem_key}"
        redis_result_key = f"voiceroute:idem:result:{idem_key}"

        # 1. Explicit confirmation guard (enforced in code, never solely prompt text)
        if spec.require_explicit_confirmation:
            allowed, reason = self.confirmation_guard.validate(
                call_id=call_id,
                tool_name=spec.name,
                args=args,
            )
            if not allowed:
                latency_ms = (time.monotonic_ns() - start_ns) / 1_000_000.0
                result = ToolExecutionResult(
                    ok=False,
                    tool_name=spec.name,
                    idempotency_key=idem_key,
                    idempotency_status="blocked_unconfirmed",
                    latency_ms=latency_ms,
                    attempts=0,
                    error=reason,
                )
                await self._emit_audit(
                    {
                        "call_id": call_id,
                        "tool_name": spec.name,
                        "idempotency_key": idem_key,
                        "status": result.idempotency_status,
                        "args": args,
                        "latency_ms": result.latency_ms,
                        "error": reason,
                    }
                )
                return result

        # 2. Redis idempotency lock (`SET NX EX 3600`)
        acquired_lock = False
        if spec.idempotent:
            cached_raw = await self.redis.get(redis_result_key)
            if cached_raw is not None:
                if isinstance(cached_raw, bytes):
                    cached_raw = cached_raw.decode("utf-8")
                cached_data = json.loads(cached_raw)
                latency_ms = (time.monotonic_ns() - start_ns) / 1_000_000.0
                result = ToolExecutionResult(
                    ok=True,
                    tool_name=spec.name,
                    idempotency_key=idem_key,
                    idempotency_status="deduplicated_hit",
                    latency_ms=latency_ms,
                    attempts=0,
                    data=cached_data,
                )
                await self._emit_audit(
                    {
                        "call_id": call_id,
                        "tool_name": spec.name,
                        "idempotency_key": idem_key,
                        "status": result.idempotency_status,
                        "args": args,
                        "response": cached_data,
                        "latency_ms": result.latency_ms,
                    }
                )
                return result

            acquired_lock = bool(
                await self.redis.set(
                    redis_lock_key,
                    json.dumps({"call_id": call_id, "tool": spec.name, "state": "in_flight"}),
                    ex=self.LOCK_TTL_SECONDS,
                    nx=True,
                )
            )
            if not acquired_lock:
                # Another identical call is currently in-flight or already committed
                cached_raw = await self.redis.get(redis_result_key)
                latency_ms = (time.monotonic_ns() - start_ns) / 1_000_000.0
                if cached_raw is not None:
                    if isinstance(cached_raw, bytes):
                        cached_raw = cached_raw.decode("utf-8")
                    return ToolExecutionResult(
                        ok=True,
                        tool_name=spec.name,
                        idempotency_key=idem_key,
                        idempotency_status="deduplicated_hit",
                        latency_ms=latency_ms,
                        attempts=0,
                        data=json.loads(cached_raw),
                    )
                return ToolExecutionResult(
                    ok=False,
                    tool_name=spec.name,
                    idempotency_key=idem_key,
                    idempotency_status="in_flight_conflict",
                    latency_ms=latency_ms,
                    attempts=0,
                    error="Duplicate tool request is already in flight.",
                )

        # 3. Structured webhook execution with exponential backoff retries (3 attempts)
        payload = {
            "call_id": call_id,
            "tool_name": spec.name,
            "idempotency_key": idem_key,
            "args": args,
        }
        timeout_sec = max(0.1, spec.timeout_ms / 1000.0)
        last_error: str | None = None

        for attempt in range(1, self.max_retries + 1):
            try:
                response_data = await self._webhook_caller(
                    spec.webhook_url, payload, timeout_sec
                )
                if spec.idempotent:
                    await self.redis.set(
                        redis_result_key,
                        json.dumps(response_data),
                        ex=self.LOCK_TTL_SECONDS,
                    )
                latency_ms = (time.monotonic_ns() - start_ns) / 1_000_000.0
                result = ToolExecutionResult(
                    ok=True,
                    tool_name=spec.name,
                    idempotency_key=idem_key,
                    idempotency_status="executed",
                    latency_ms=latency_ms,
                    attempts=attempt,
                    data=response_data,
                )
                await self._emit_audit(
                    {
                        "call_id": call_id,
                        "tool_name": spec.name,
                        "idempotency_key": idem_key,
                        "status": result.idempotency_status,
                        "args": args,
                        "response": response_data,
                        "attempts": attempt,
                        "latency_ms": result.latency_ms,
                    }
                )
                return result
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "Webhook call failed (tool=%s, attempt=%d/%d): %s",
                    spec.name,
                    attempt,
                    self.max_retries,
                    last_error,
                )
                if attempt < self.max_retries:
                    await asyncio.sleep(self.backoff_base_sec * (2 ** (attempt - 1)))

        # All retries exhausted -> release in-flight lock & record to Dead-Letter Queue
        if spec.idempotent and acquired_lock:
            await self.redis.delete(redis_lock_key)

        latency_ms = (time.monotonic_ns() - start_ns) / 1_000_000.0
        dlq_record = {
            "call_id": call_id,
            "tool_name": spec.name,
            "webhook_url": spec.webhook_url,
            "idempotency_key": idem_key,
            "payload": payload,
            "attempts": self.max_retries,
            "last_error": last_error,
            "latency_ms": latency_ms,
        }
        await self._emit_dlq(dlq_record)
        await self._emit_audit(
            {
                "call_id": call_id,
                "tool_name": spec.name,
                "idempotency_key": idem_key,
                "status": "failed_dlq",
                "args": args,
                "attempts": self.max_retries,
                "latency_ms": latency_ms,
                "error": last_error,
            }
        )
        return ToolExecutionResult(
            ok=False,
            tool_name=spec.name,
            idempotency_key=idem_key,
            idempotency_status="failed_dlq",
            latency_ms=latency_ms,
            attempts=self.max_retries,
            error=last_error,
        )
