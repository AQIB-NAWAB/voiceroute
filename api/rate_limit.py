"""Production rate limiting, concurrency caps, and daily spend circuit breakers for VoiceRoute.

Protects public deployments against abuse and runaway API bills across:
- Live WebRTC/SIP call minting (`POST /api/token`, `POST /api/outbound/dial`)
- Real calendar bookings (`POST /api/mock-crm/book`)
- Demo call simulations (`POST /api/demo/simulate`)

Uses Redis when connected and falls back cleanly to in-memory sliding windows locally.
"""

from __future__ import annotations

import os
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


@dataclass(slots=True)
class RateLimitSettings:
    enabled: bool
    calls_per_hour: int
    calls_per_day: int
    global_daily_calls: int
    max_concurrent_calls: int
    bookings_per_day: int
    simulations_per_hour: int
    max_call_duration_sec: int
    max_call_idle_sec: int
    bypass_token: str

    @classmethod
    def from_env(cls) -> RateLimitSettings:
        return cls(
            enabled=_env_bool("RATE_LIMIT_ENABLED", True),
            calls_per_hour=_env_int("RATE_LIMIT_CALLS_PER_HOUR", 3),
            calls_per_day=_env_int("RATE_LIMIT_CALLS_PER_DAY", 5),
            global_daily_calls=_env_int("RATE_LIMIT_GLOBAL_DAILY_CALLS", 100),
            max_concurrent_calls=_env_int("RATE_LIMIT_MAX_CONCURRENT_CALLS", 3),
            bookings_per_day=_env_int("RATE_LIMIT_BOOKINGS_PER_DAY", 10),
            simulations_per_hour=_env_int("RATE_LIMIT_SIMULATIONS_PER_HOUR", 15),
            max_call_duration_sec=_env_int("MAX_CALL_DURATION_SECONDS", 180, minimum=30),
            max_call_idle_sec=_env_int("MAX_CALL_IDLE_SECONDS", 45, minimum=15),
            bypass_token=os.environ.get("RATE_LIMIT_BYPASS_TOKEN", "").strip(),
        )


def extract_client_ip(request: Request) -> str:
    """Resolve real caller IP behind proxies (Vercel, Cloudflare, Fly.io, Railway, Nginx)."""
    cf_ip = request.headers.get("cf-connecting-ip", "").strip()
    if cf_ip:
        return cf_ip
    xff = request.headers.get("x-forwarded-for", "").strip()
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    real_ip = request.headers.get("x-real-ip", "").strip()
    if real_ip:
        return real_ip
    return request.client.host if request.client else "unknown"


class UsageLimiter:
    """Sliding-window rate limiter + concurrent call slot guard (Redis or in-memory)."""

    def __init__(self) -> None:
        self._windows: dict[str, deque[float]] = {}
        self._active_calls: dict[str, float] = {}  # call_id -> expires_at monotonic
        self._redis: Any | None = None

    def attach_redis(self, redis_client: Any | None) -> None:
        self._redis = redis_client

    def reset(self) -> None:
        self._windows.clear()
        self._active_calls.clear()

    @property
    def settings(self) -> RateLimitSettings:
        return RateLimitSettings.from_env()

    def is_bypassed(self, request: Request | None) -> bool:
        cfg = self.settings
        if not cfg.enabled:
            return True
        if request is None or not cfg.bypass_token:
            return False
        provided = request.headers.get("x-voiceroute-bypass", "").strip()
        return bool(provided and provided == cfg.bypass_token)

    def _prune_active_calls(self, now: float) -> None:
        expired = [cid for cid, exp in self._active_calls.items() if exp <= now]
        for cid in expired:
            self._active_calls.pop(cid, None)

    def _window_count(self, key: str, window_sec: int, now: float) -> tuple[int, int]:
        bucket = self._windows.get(key)
        if not bucket:
            return 0, 0
        cutoff = now - window_sec
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if not bucket:
            self._windows.pop(key, None)
            return 0, 0
        retry_after = max(1, int(bucket[0] + window_sec - now))
        return len(bucket), retry_after

    async def _redis_incr_window(self, key: str, window_sec: int) -> tuple[int, int]:
        assert self._redis is not None
        rkey = f"voiceroute:rl:{key}"
        count = int(await self._redis.incr(rkey))
        if count == 1:
            await self._redis.expire(rkey, window_sec)
        ttl = int(await self._redis.ttl(rkey))
        return count, max(1, ttl if ttl > 0 else window_sec)

    async def _redis_get_window(self, key: str, window_sec: int) -> tuple[int, int]:
        assert self._redis is not None
        rkey = f"voiceroute:rl:{key}"
        raw = await self._redis.get(rkey)
        if raw is None:
            return 0, 0
        ttl = int(await self._redis.ttl(rkey))
        return int(raw), max(1, ttl if ttl > 0 else window_sec)

    async def _check_and_record(
        self,
        checks: list[tuple[str, int, int, str]],
    ) -> None:
        """Atomically verify all (key, limit, window_sec, message) rules before recording."""
        now = time.monotonic()

        if self._redis is not None:
            try:
                for key, limit, window_sec, message in checks:
                    current, retry_after = await self._redis_get_window(key, window_sec)
                    if current >= limit:
                        raise HTTPException(
                            status_code=429,
                            detail=message,
                            headers={"Retry-After": str(retry_after)},
                        )
                for key, _limit, window_sec, _message in checks:
                    await self._redis_incr_window(key, window_sec)
                return
            except HTTPException:
                raise
            except Exception:
                # Fall through cleanly to in-memory limiter if Redis hiccups
                pass

        for key, limit, window_sec, message in checks:
            current, retry_after = self._window_count(key, window_sec, now)
            if current >= limit:
                raise HTTPException(
                    status_code=429,
                    detail=message,
                    headers={"Retry-After": str(retry_after)},
                )

        for key, _limit, _window_sec, _message in checks:
            bucket = self._windows.setdefault(key, deque())
            bucket.append(now)

    async def enforce_live_call(self, request: Request, call_id: str) -> dict[str, Any]:
        """Enforce concurrency, per-IP hourly/daily caps, and global daily circuit breaker."""
        cfg = self.settings
        if self.is_bypassed(request):
            return {
                "max_call_duration_sec": cfg.max_call_duration_sec,
                "max_call_idle_sec": cfg.max_call_idle_sec,
                "calls_remaining_today": cfg.calls_per_day,
            }

        now = time.monotonic()
        self._prune_active_calls(now)

        if len(self._active_calls) >= cfg.max_concurrent_calls:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"All {cfg.max_concurrent_calls} live demo lines are busy right now. "
                    "Please try again in a minute or run Sample Call."
                ),
                headers={"Retry-After": "30"},
            )

        ip = extract_client_ip(request)
        await self._check_and_record(
            [
                (
                    f"call:ip:{ip}:1h",
                    cfg.calls_per_hour,
                    3600,
                    (
                        f"Demo limit reached ({cfg.calls_per_hour} live calls/hour). "
                        "Try Sample Call or check back shortly."
                    ),
                ),
                (
                    f"call:ip:{ip}:24h",
                    cfg.calls_per_day,
                    86400,
                    (
                        f"Daily demo limit reached ({cfg.calls_per_day} live calls/day). "
                        "Try Sample Call or come back tomorrow."
                    ),
                ),
                (
                    "call:global:24h",
                    cfg.global_daily_calls,
                    86400,
                    (
                        "Daily live demo capacity reached for today. "
                        "You can still explore Sample Call and the Cost Calculator."
                    ),
                ),
            ]
        )

        # Reserve concurrent slot with auto-expiry fallback in case a call drops abruptly
        self._active_calls[call_id] = now + cfg.max_call_duration_sec + 30
        used_today, _ = self._window_count(f"call:ip:{ip}:24h", 86400, now)
        return {
            "max_call_duration_sec": cfg.max_call_duration_sec,
            "max_call_idle_sec": cfg.max_call_idle_sec,
            "calls_remaining_today": max(0, cfg.calls_per_day - used_today),
        }

    def release_call(self, call_id: str) -> None:
        self._active_calls.pop(call_id, None)

    async def enforce_booking(self, request: Request, call_id: str = "") -> None:
        cfg = self.settings
        if self.is_bypassed(request):
            return
        checks: list[tuple[str, int, int, str]] = [
            (
                "book:global:24h",
                cfg.bookings_per_day,
                86400,
                f"Daily calendar booking limit reached ({cfg.bookings_per_day} bookings/day).",
            )
        ]
        if call_id:
            checks.insert(
                0,
                (
                    f"book:call:{call_id}:1h",
                    2,
                    3600,
                    "Booking limit reached for this call (max 2 bookings per call).",
                ),
            )
        await self._check_and_record(checks)

    async def enforce_simulation(self, request: Request) -> None:
        cfg = self.settings
        if self.is_bypassed(request):
            return
        ip = extract_client_ip(request)
        await self._check_and_record(
            [
                (
                    f"sim:ip:{ip}:1h",
                    cfg.simulations_per_hour,
                    3600,
                    f"Sample call limit reached ({cfg.simulations_per_hour} per hour).",
                )
            ]
        )

    async def inspect_status(self, request: Request) -> dict[str, Any]:
        cfg = self.settings
        now = time.monotonic()
        self._prune_active_calls(now)
        ip = extract_client_ip(request)

        if self._redis is not None:
            try:
                used_hour, _ = await self._redis_get_window(f"call:ip:{ip}:1h", 3600)
                used_day, _ = await self._redis_get_window(f"call:ip:{ip}:24h", 86400)
                used_global, _ = await self._redis_get_window("call:global:24h", 86400)
            except Exception:
                used_hour, _ = self._window_count(f"call:ip:{ip}:1h", 3600, now)
                used_day, _ = self._window_count(f"call:ip:{ip}:24h", 86400, now)
                used_global, _ = self._window_count("call:global:24h", 86400, now)
        else:
            used_hour, _ = self._window_count(f"call:ip:{ip}:1h", 3600, now)
            used_day, _ = self._window_count(f"call:ip:{ip}:24h", 86400, now)
            used_global, _ = self._window_count("call:global:24h", 86400, now)

        return {
            "enabled": cfg.enabled,
            "max_call_duration_sec": cfg.max_call_duration_sec,
            "max_call_idle_sec": cfg.max_call_idle_sec,
            "calls_per_hour": cfg.calls_per_hour,
            "calls_per_day": cfg.calls_per_day,
            "calls_remaining_hour": max(0, cfg.calls_per_hour - used_hour),
            "calls_remaining_day": max(0, cfg.calls_per_day - used_day),
            "active_concurrent_calls": len(self._active_calls),
            "max_concurrent_calls": cfg.max_concurrent_calls,
            "global_calls_remaining_today": max(0, cfg.global_daily_calls - used_global),
        }
