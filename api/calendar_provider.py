"""Real Calendar Booking Adapter for VoiceRoute (Cal.com API v2 + Google Calendar API v3).

Priority order:
1. Cal.com API v2 (free individual plan — automatically syncs to Google Calendar)
2. Direct Google Calendar API v3 (OAuth 2.0 refresh token)
3. Built-in MockCRMStore sandbox fallback (zero-config offline demos & tests)
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import httpx

from worker.tools.mock_crm import DEFAULT_SLOTS, MockCRMStore

logger = logging.getLogger("voiceroute.calendar")

CALCOM_BASE_URL = "https://api.cal.com/v2"
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_CALENDAR_API = "https://www.googleapis.com/calendar/v3"
GOOGLE_SCOPES = "https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.readonly"

DEFAULT_CONFIG_PATH = Path(".voiceroute_calendar.json")


def parse_local_slot(date_str: str, time_str: str, tz_name: str) -> datetime:
    """Parse flexible date ('2026-12-10') + time ('10:30 AM', '14:30', '2:30pm') into aware datetime."""
    tz = ZoneInfo(tz_name)
    cleaned_date = (date_str or "").strip()
    try:
        parsed_date = date.fromisoformat(cleaned_date[:10])
    except ValueError:
        parsed_date = (datetime.now(tz) + timedelta(days=1)).date()

    cleaned_time = (time_str or "10:00 AM").strip().upper()
    # Try ISO timestamp directly if passed
    if "T" in cleaned_time:
        try:
            iso_dt = datetime.fromisoformat(cleaned_time.replace("Z", "+00:00"))
            return iso_dt.astimezone(tz)
        except ValueError:
            pass

    parsed_time: time | None = None
    for fmt in ("%I:%M %p", "%I:%M%p", "%I %p", "%I%p", "%H:%M:%S", "%H:%M"):
        try:
            parsed_time = datetime.strptime(cleaned_time, fmt).time()
            break
        except ValueError:
            continue

    if parsed_time is None:
        m = re.search(r"(\d{1,2})(?::(\d{2}))?\s*(AM|PM)?", cleaned_time)
        if m:
            hour = int(m.group(1))
            minute = int(m.group(2) or 0)
            meridiem = m.group(3)
            if meridiem == "PM" and hour < 12:
                hour += 12
            elif meridiem == "AM" and hour == 12:
                hour = 0
            hour = max(0, min(23, hour))
            minute = max(0, min(59, minute))
            parsed_time = time(hour, minute)
        else:
            parsed_time = time(10, 0)

    return datetime.combine(parsed_date, parsed_time, tzinfo=tz)


_EMAIL_REGEX = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")


def normalize_spoken_email(raw: str | None) -> str:
    """Normalize spoken or typed email addresses (e.g. 'john at gmail dot com' -> 'john@gmail.com')."""
    text = (raw or "").strip().lower()
    if not text:
        return ""
    text = re.sub(r"\s+at\s+", "@", text)
    text = re.sub(r"\s+dot\s+", ".", text)
    text = re.sub(r"\s+underscore\s+", "_", text)
    text = re.sub(r"\s+(dash|hyphen)\s+", "-", text)
    text = re.sub(r"\s+", "", text)
    text = text.strip(".,;:<>\"'")
    return text if _EMAIL_REGEX.match(text) else ""


def format_slot_label(dt: datetime) -> str:
    """Format an aware datetime into clean 12-hour slot text like '10:30 AM'."""
    return dt.strftime("%I:%M %p")


class CalendarService:
    """Unified availability & booking service supporting Cal.com, Google Calendar, and sandbox."""

    def __init__(
        self,
        *,
        sandbox: MockCRMStore,
        config_path: Path | None = None,
    ) -> None:
        self.sandbox = sandbox
        self.config_path = config_path or Path(
            os.environ.get("VOICEROUTE_CALENDAR_CONFIG", str(DEFAULT_CONFIG_PATH))
        )
        self._state: dict[str, Any] = self._load_state()
        self._idempotency_cache: dict[str, dict[str, Any]] = {}
        self._recent_bookings: list[dict[str, Any]] = []
        # Cache local label -> exact UTC ISO slot from Cal.com availability checks
        self._calcom_slot_map: dict[tuple[str, str], str] = {}

    # ------------------------------------------------------------------
    # State & Configuration
    # ------------------------------------------------------------------

    def _load_state(self) -> dict[str, Any]:
        if self.config_path.exists():
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                logger.warning("Failed to parse %s; ignoring", self.config_path)
        return {}

    def _save_state(self) -> None:
        try:
            self.config_path.write_text(json.dumps(self._state, indent=2), encoding="utf-8")
            os.chmod(self.config_path, 0o600)
        except Exception:
            logger.warning("Could not persist calendar config to %s", self.config_path)

    @property
    def timezone(self) -> str:
        return (
            str(self._state.get("timezone") or "").strip()
            or os.environ.get("CALENDAR_TIMEZONE", "").strip()
            or "Asia/Karachi"
        )

    @property
    def default_email(self) -> str:
        return (
            str(self._state.get("default_email") or "").strip()
            or os.environ.get("CALENDAR_DEFAULT_EMAIL", "").strip()
            or "caller@voiceroute.local"
        )

    @property
    def calcom_api_key(self) -> str:
        return (
            str(self._state.get("calcom_api_key") or "").strip()
            or os.environ.get("CALCOM_API_KEY", "").strip()
        )

    @property
    def calcom_event_type_id(self) -> int | None:
        raw = self._state.get("calcom_event_type_id") or os.environ.get("CALCOM_EVENT_TYPE_ID")
        if raw is None or str(raw).strip() == "":
            return None
        try:
            return int(str(raw).strip())
        except ValueError:
            return None

    @property
    def google_client_id(self) -> str:
        return os.environ.get("GOOGLE_CALENDAR_CLIENT_ID", "").strip()

    @property
    def google_client_secret(self) -> str:
        return os.environ.get("GOOGLE_CALENDAR_CLIENT_SECRET", "").strip()

    @property
    def google_refresh_token(self) -> str:
        return (
            str(self._state.get("google_refresh_token") or "").strip()
            or os.environ.get("GOOGLE_CALENDAR_REFRESH_TOKEN", "").strip()
        )

    @property
    def google_calendar_id(self) -> str:
        return (
            str(self._state.get("google_calendar_id") or "").strip()
            or os.environ.get("GOOGLE_CALENDAR_ID", "").strip()
            or "primary"
        )

    @property
    def active_provider(self) -> str:
        preferred = str(self._state.get("provider") or "").strip()
        if preferred == "calcom" and self.calcom_api_key:
            return "calcom"
        if preferred == "google" and self.google_refresh_token and self.google_client_id:
            return "google"
        if preferred == "sandbox":
            return "sandbox"
        if self.calcom_api_key:
            return "calcom"
        if self.google_refresh_token and self.google_client_id and self.google_client_secret:
            return "google"
        return "sandbox"

    def status(self) -> dict[str, Any]:
        provider = self.active_provider
        return {
            "provider": provider,
            "connected": provider in ("calcom", "google"),
            "timezone": self.timezone,
            "default_email": self.default_email if self.default_email != "caller@voiceroute.local" else "",
            "calcom": {
                "configured": bool(self.calcom_api_key),
                "event_type_id": self.calcom_event_type_id,
                "event_type_title": self._state.get("calcom_event_type_title") or "",
            },
            "google": {
                "oauth_ready": bool(self.google_client_id and self.google_client_secret),
                "connected": bool(
                    self.google_refresh_token and self.google_client_id and self.google_client_secret
                ),
                "calendar_id": self.google_calendar_id,
                "account_email": self._state.get("google_account_email") or "",
            },
            "bookings_count": len(self.list_bookings()),
        }

    def disconnect(self) -> dict[str, Any]:
        self._state = {"provider": "sandbox", "timezone": self.timezone}
        self._calcom_slot_map.clear()
        self._save_state()
        return self.status()

    # ------------------------------------------------------------------
    # Cal.com API v2 Connection & Methods
    # ------------------------------------------------------------------

    async def connect_calcom(
        self,
        *,
        api_key: str,
        event_type_id: int | None = None,
        timezone: str | None = None,
        default_email: str | None = None,
    ) -> dict[str, Any]:
        key = api_key.strip()
        if not key:
            raise ValueError("Cal.com API key is required.")

        resolved_id = event_type_id
        event_title = ""
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(
                f"{CALCOM_BASE_URL}/event-types",
                headers={
                    "Authorization": f"Bearer {key}",
                    "cal-api-version": "2024-06-14",
                },
            )
            if resp.status_code >= 400:
                detail = resp.text[:240]
                raise ValueError(f"Cal.com rejected this API key ({resp.status_code}): {detail}")

            payload = resp.json()
            data = payload.get("data", payload)
            # Cal.com v2 returns either a list or {"eventTypeGroups": [{"eventTypes": [...]}]}
            candidates: list[dict[str, Any]] = []
            if isinstance(data, list):
                candidates = [e for e in data if isinstance(e, dict)]
            elif isinstance(data, dict):
                if isinstance(data.get("eventTypes"), list):
                    candidates = [e for e in data["eventTypes"] if isinstance(e, dict)]
                elif isinstance(data.get("eventTypeGroups"), list):
                    for grp in data["eventTypeGroups"]:
                        if isinstance(grp, dict) and isinstance(grp.get("eventTypes"), list):
                            candidates.extend(
                                e for e in grp["eventTypes"] if isinstance(e, dict)
                            )

            if resolved_id is not None:
                matched = next((e for e in candidates if int(e.get("id", -1)) == resolved_id), None)
                if matched:
                    event_title = str(matched.get("title") or matched.get("slug") or "")
            elif candidates:
                preferred = (
                    next(
                        (
                            e
                            for e in candidates
                            if not e.get("hidden") and e.get("lengthInMinutes") == 30
                        ),
                        None,
                    )
                    or next((e for e in candidates if not e.get("hidden")), candidates[0])
                )
                resolved_id = int(preferred["id"])
                event_title = str(preferred.get("title") or preferred.get("slug") or "")

        if resolved_id is None:
            raise ValueError(
                "Connected to Cal.com, but no Event Type was found. Create one (e.g. 30 Min Meeting) in Cal.com first."
            )

        self._state.update(
            {
                "provider": "calcom",
                "calcom_api_key": key,
                "calcom_event_type_id": resolved_id,
                "calcom_event_type_title": event_title,
                "timezone": (timezone or self.timezone).strip(),
            }
        )
        if default_email and default_email.strip():
            self._state["default_email"] = default_email.strip()
        self._save_state()
        return self.status()

    async def _calcom_check_availability(
        self, requested_date: str | None, service: str
    ) -> dict[str, Any]:
        tz = ZoneInfo(self.timezone)
        try:
            target_date = (
                date.fromisoformat(requested_date[:10])
                if requested_date
                else (datetime.now(tz) + timedelta(days=1)).date()
            )
        except ValueError:
            target_date = (datetime.now(tz) + timedelta(days=1)).date()

        start_local = datetime.combine(target_date, time(0, 0), tzinfo=tz)
        end_local = datetime.combine(target_date, time(23, 59, 59), tzinfo=tz)
        event_type_id = self.calcom_event_type_id
        if event_type_id is None:
            raise RuntimeError("CALCOM_EVENT_TYPE_ID is not configured")

        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(
                f"{CALCOM_BASE_URL}/slots",
                params={
                    "start": start_local.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                    "end": end_local.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                    "eventTypeId": str(event_type_id),
                    "timeZone": self.timezone,
                },
                headers={
                    "Authorization": f"Bearer {self.calcom_api_key}",
                    "cal-api-version": "2024-09-04",
                },
            )
            resp.raise_for_status()
            payload = resp.json()

        raw_slots_by_day = payload.get("data", {})
        slot_labels: list[str] = []
        iso_date = target_date.isoformat()

        if isinstance(raw_slots_by_day, dict):
            # Support both {"2026-12-10": [{"start": "..."}]} and {"slots": {"2026-12-10": [...]}}
            day_map = raw_slots_by_day.get("slots", raw_slots_by_day)
            if isinstance(day_map, dict):
                for items in day_map.values():
                    if not isinstance(items, list):
                        continue
                    for entry in items:
                        start_iso = (
                            entry.get("start") or entry.get("time")
                            if isinstance(entry, dict)
                            else str(entry)
                        )
                        if not start_iso:
                            continue
                        try:
                            dt = datetime.fromisoformat(start_iso.replace("Z", "+00:00")).astimezone(
                                tz
                            )
                        except ValueError:
                            continue
                        if dt.date() != target_date:
                            continue
                        label = format_slot_label(dt)
                        if label not in slot_labels:
                            slot_labels.append(label)
                            self._calcom_slot_map[(iso_date, label)] = (
                                dt.astimezone(UTC).isoformat().replace("+00:00", "Z")
                            )

        return {
            "date": iso_date,
            "service": service,
            "available_slots": slot_labels[:8],
            "total_available": len(slot_labels),
            "timezone": self.timezone,
            "calendar_provider": "calcom",
        }

    async def _calcom_book_appointment(
        self,
        *,
        call_id: str,
        idempotency_key: str,
        date_str: str,
        time_str: str,
        caller_name: str,
        caller_phone: str,
        caller_email: str = "",
        service: str,
    ) -> dict[str, Any]:
        event_type_id = self.calcom_event_type_id
        if event_type_id is None:
            raise RuntimeError("CALCOM_EVENT_TYPE_ID is not configured")

        local_dt = parse_local_slot(date_str, time_str, self.timezone)
        iso_date = local_dt.date().isoformat()
        label = format_slot_label(local_dt)
        start_utc = self._calcom_slot_map.get(
            (iso_date, label),
            local_dt.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        )

        resolved_email = normalize_spoken_email(caller_email) or self.default_email
        attendee: dict[str, Any] = {
            "name": caller_name or "VoiceRoute Caller",
            "email": resolved_email,
            "timeZone": self.timezone,
        }
        digits = re.sub(r"[^\d+]", "", caller_phone or "")
        e164_phone: str | None = None
        if digits.startswith("+") and 10 <= len(digits[1:]) <= 15:
            e164_phone = digits
        elif digits.startswith("0") and len(digits) == 11 and self.timezone == "Asia/Karachi":
            e164_phone = f"+92{digits[1:]}"
        elif 10 <= len(digits) <= 15 and not digits.startswith("0"):
            e164_phone = f"+{digits}"
        if e164_phone:
            attendee["phoneNumber"] = e164_phone

        body: dict[str, Any] = {
            "start": start_utc,
            "eventTypeId": event_type_id,
            "attendee": attendee,
            "bookingFieldsResponses": {
                "notes": (
                    f"Service: {service} | Phone: {caller_phone} | "
                    f"Booked live via VoiceRoute AI (Call {call_id})"
                )
            },
            "metadata": {
                "source": "voiceroute",
                "call_id": call_id,
                "service": service,
                "caller_phone": caller_phone,
                "idempotency_key": idempotency_key,
            },
        }

        async with httpx.AsyncClient(timeout=10.0) as client:
            headers = {
                "Authorization": f"Bearer {self.calcom_api_key}",
                "Content-Type": "application/json",
                "cal-api-version": "2024-08-13",
            }
            resp = await client.post(f"{CALCOM_BASE_URL}/bookings", headers=headers, json=body)
            # If Cal.com rejects an unparseable phoneNumber, retry once with phone preserved in notes/metadata
            if resp.status_code == 400 and "phoneNumber" in attendee:
                attendee.pop("phoneNumber", None)
                resp = await client.post(f"{CALCOM_BASE_URL}/bookings", headers=headers, json=body)
            if resp.status_code in (400, 409):
                err_text = resp.text[:300]
                logger.warning("Cal.com booking rejected (%s): %s", resp.status_code, err_text)
                return {
                    "status": "slot_unavailable",
                    "calendar_provider": "calcom",
                    "message": f"That slot ({label} on {iso_date}) is no longer available on the calendar. Please pick another time.",
                    "detail": err_text,
                }
            resp.raise_for_status()
            payload = resp.json()

        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        uid = str(data.get("uid") or data.get("id") or f"CAL-{uuid.uuid4().hex[:8].upper()}")
        cal_url = f"https://app.cal.com/booking/{uid}" if data.get("uid") else "https://app.cal.com/bookings/upcoming"

        record = {
            "booking_id": uid,
            "call_id": call_id,
            "idempotency_key": idempotency_key,
            "date": iso_date,
            "time": label,
            "service": service,
            "caller_name": caller_name,
            "caller_phone": caller_phone,
            "caller_email": resolved_email,
            "status": "confirmed",
            "deduplicated": False,
            "calendar_provider": "calcom",
            "calendar_url": cal_url,
            "message": (
                f"Confirmed {service} for {caller_name} on {iso_date} at {label}. "
                f"Calendar invite sent to {resolved_email}. Confirmation code {uid}."
            ),
        }
        return record

    # ------------------------------------------------------------------
    # Direct Google Calendar API v3 (OAuth 2.0)
    # ------------------------------------------------------------------

    def build_google_auth_url(self, redirect_uri: str) -> str:
        if not self.google_client_id or not self.google_client_secret:
            raise ValueError(
                "Set GOOGLE_CALENDAR_CLIENT_ID and GOOGLE_CALENDAR_CLIENT_SECRET in .env first."
            )
        params = urlencode(
            {
                "client_id": self.google_client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": GOOGLE_SCOPES,
                "access_type": "offline",
                "prompt": "consent",
            }
        )
        return f"{GOOGLE_AUTH_URL}?{params}"

    async def exchange_google_code(self, code: str, redirect_uri: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": self.google_client_id,
                    "client_secret": self.google_client_secret,
                    "redirect_uri": redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            resp.raise_for_status()
            token_data = resp.json()

            refresh_token = token_data.get("refresh_token") or self.google_refresh_token
            access_token = token_data.get("access_token", "")
            account_email = ""
            if access_token:
                cal_resp = await client.get(
                    f"{GOOGLE_CALENDAR_API}/calendars/primary",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                if cal_resp.status_code == 200:
                    account_email = str(cal_resp.json().get("id") or "")

        if not refresh_token:
            raise ValueError("Google OAuth did not return a refresh_token. Please try connecting again.")

        self._state.update(
            {
                "provider": "google",
                "google_refresh_token": refresh_token,
                "google_calendar_id": "primary",
                "google_account_email": account_email,
                "timezone": self.timezone,
            }
        )
        self._save_state()
        return self.status()

    async def _get_google_access_token(self) -> str:
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": self.google_client_id,
                    "client_secret": self.google_client_secret,
                    "refresh_token": self.google_refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            resp.raise_for_status()
            return str(resp.json()["access_token"])

    async def _google_busy_intervals(
        self, access_token: str, target_date: date
    ) -> list[tuple[datetime, datetime]]:
        tz = ZoneInfo(self.timezone)
        start_local = datetime.combine(target_date, time(0, 0), tzinfo=tz)
        end_local = datetime.combine(target_date, time(23, 59, 59), tzinfo=tz)
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.post(
                f"{GOOGLE_CALENDAR_API}/freeBusy",
                headers={"Authorization": f"Bearer {access_token}"},
                json={
                    "timeMin": start_local.isoformat(),
                    "timeMax": end_local.isoformat(),
                    "timeZone": self.timezone,
                    "items": [{"id": self.google_calendar_id}],
                },
            )
            resp.raise_for_status()
            data = resp.json()

        busy_raw = (
            data.get("calendars", {})
            .get(self.google_calendar_id, {})
            .get("busy", [])
        )
        intervals: list[tuple[datetime, datetime]] = []
        for item in busy_raw:
            try:
                b_start = datetime.fromisoformat(item["start"].replace("Z", "+00:00")).astimezone(tz)
                b_end = datetime.fromisoformat(item["end"].replace("Z", "+00:00")).astimezone(tz)
                intervals.append((b_start, b_end))
            except Exception:
                continue
        return intervals

    async def _google_check_availability(
        self, requested_date: str | None, service: str
    ) -> dict[str, Any]:
        tz = ZoneInfo(self.timezone)
        try:
            target_date = (
                date.fromisoformat(requested_date[:10])
                if requested_date
                else (datetime.now(tz) + timedelta(days=1)).date()
            )
        except ValueError:
            target_date = (datetime.now(tz) + timedelta(days=1)).date()

        access_token = await self._get_google_access_token()
        busy = await self._google_busy_intervals(access_token, target_date)

        available: list[str] = []
        for slot_label in DEFAULT_SLOTS:
            slot_start = parse_local_slot(target_date.isoformat(), slot_label, self.timezone)
            slot_end = slot_start + timedelta(minutes=30)
            overlaps = any(slot_start < b_end and slot_end > b_start for b_start, b_end in busy)
            if not overlaps:
                available.append(slot_label)

        return {
            "date": target_date.isoformat(),
            "service": service,
            "available_slots": available,
            "timezone": self.timezone,
            "calendar_provider": "google",
        }

    async def _google_book_appointment(
        self,
        *,
        call_id: str,
        idempotency_key: str,
        date_str: str,
        time_str: str,
        caller_name: str,
        caller_phone: str,
        caller_email: str = "",
        service: str,
    ) -> dict[str, Any]:
        slot_start = parse_local_slot(date_str, time_str, self.timezone)
        slot_end = slot_start + timedelta(minutes=30)
        iso_date = slot_start.date().isoformat()
        label = format_slot_label(slot_start)

        access_token = await self._get_google_access_token()
        busy = await self._google_busy_intervals(access_token, slot_start.date())
        if any(slot_start < b_end and slot_end > b_start for b_start, b_end in busy):
            return {
                "status": "slot_unavailable",
                "calendar_provider": "google",
                "message": f"The {label} slot on {iso_date} conflicts with an existing calendar event. Please pick another time.",
            }

        booking_id = f"GC-{uuid.uuid4().hex[:8].upper()}"
        clean_email = normalize_spoken_email(caller_email)
        event_body: dict[str, Any] = {
            "summary": f"{service} — {caller_name}",
            "description": (
                f"Scheduled automatically via VoiceRoute AI\n"
                f"Caller: {caller_name}\n"
                f"Phone: {caller_phone}\n"
                f"Email: {clean_email or 'N/A'}\n"
                f"Call ID: {call_id}\n"
                f"Confirmation: {booking_id}"
            ),
            "start": {"dateTime": slot_start.isoformat(), "timeZone": self.timezone},
            "end": {"dateTime": slot_end.isoformat(), "timeZone": self.timezone},
            "extendedProperties": {
                "private": {
                    "source": "voiceroute",
                    "call_id": call_id,
                    "idempotency_key": idempotency_key,
                    "booking_id": booking_id,
                }
            },
        }
        if clean_email:
            event_body["attendees"] = [{"email": clean_email, "displayName": caller_name}]

        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{GOOGLE_CALENDAR_API}/calendars/{self.google_calendar_id}/events",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
                json=event_body,
            )
            resp.raise_for_status()
            created = resp.json()

        return {
            "booking_id": booking_id,
            "google_event_id": created.get("id", ""),
            "call_id": call_id,
            "idempotency_key": idempotency_key,
            "date": iso_date,
            "time": label,
            "service": service,
            "caller_name": caller_name,
            "caller_phone": caller_phone,
            "status": "confirmed",
            "deduplicated": False,
            "calendar_provider": "google",
            "calendar_url": created.get("htmlLink", "https://calendar.google.com"),
            "message": (
                f"Confirmed {service} for {caller_name} on {iso_date} at {label} "
                f"on your Google Calendar. Confirmation code {booking_id}."
            ),
        }

    # ------------------------------------------------------------------
    # Public Unified Interface
    # ------------------------------------------------------------------

    async def check_availability(
        self, requested_date: str | None = None, service: str = "General Consultation"
    ) -> dict[str, Any]:
        provider = self.active_provider
        if provider == "calcom":
            try:
                return await self._calcom_check_availability(requested_date, service)
            except Exception:
                logger.exception("Cal.com availability check failed; falling back to sandbox")
        elif provider == "google":
            try:
                return await self._google_check_availability(requested_date, service)
            except Exception:
                logger.exception("Google Calendar availability check failed; falling back to sandbox")

        res = self.sandbox.check_availability(requested_date=requested_date, service=service)
        res["calendar_provider"] = "sandbox"
        return res

    async def book_appointment(
        self,
        *,
        call_id: str,
        idempotency_key: str,
        date_str: str,
        time_str: str,
        caller_name: str,
        caller_phone: str,
        caller_email: str = "",
        service: str = "General Appointment",
    ) -> dict[str, Any]:
        if idempotency_key in self._idempotency_cache:
            existing = self._idempotency_cache[idempotency_key]
            return {
                **existing,
                "deduplicated": True,
                "message": f"Booking {existing['booking_id']} already confirmed.",
            }

        provider = self.active_provider
        result: dict[str, Any]
        if provider == "calcom":
            result = await self._calcom_book_appointment(
                call_id=call_id,
                idempotency_key=idempotency_key,
                date_str=date_str,
                time_str=time_str,
                caller_name=caller_name,
                caller_phone=caller_phone,
                caller_email=caller_email,
                service=service,
            )
        elif provider == "google":
            result = await self._google_book_appointment(
                call_id=call_id,
                idempotency_key=idempotency_key,
                date_str=date_str,
                time_str=time_str,
                caller_name=caller_name,
                caller_phone=caller_phone,
                caller_email=caller_email,
                service=service,
            )
        else:
            result = self.sandbox.book_appointment(
                call_id=call_id,
                idempotency_key=idempotency_key,
                date_str=date_str,
                time_str=time_str,
                caller_name=caller_name,
                caller_phone=caller_phone,
                caller_email=normalize_spoken_email(caller_email),
                service=service,
            )
            result["calendar_provider"] = "sandbox"

        if result.get("status") == "confirmed":
            self._idempotency_cache[idempotency_key] = result
            self._recent_bookings.insert(0, result)
        return result

    def list_bookings(self) -> list[dict[str, Any]]:
        seen: set[str] = set()
        merged: list[dict[str, Any]] = []
        for item in [*self._recent_bookings, *self.sandbox.list_bookings()]:
            bid = str(item.get("booking_id") or "")
            if bid and bid in seen:
                continue
            if bid:
                seen.add(bid)
            merged.append(item)
        return merged
