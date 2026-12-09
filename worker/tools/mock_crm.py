"""Built-in Calendar & CRM sandbox for live WebRTC/SIP demos without external SaaS accounts."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any


@dataclass(slots=True)
class BookingRecord:
    booking_id: str
    call_id: str
    idempotency_key: str
    date: str
    time: str
    service: str
    caller_name: str
    caller_phone: str
    caller_email: str = ""
    status: str = "confirmed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "booking_id": self.booking_id,
            "call_id": self.call_id,
            "idempotency_key": self.idempotency_key,
            "date": self.date,
            "time": self.time,
            "service": self.service,
            "caller_name": self.caller_name,
            "caller_phone": self.caller_phone,
            "caller_email": self.caller_email,
            "status": self.status,
        }


DEFAULT_SLOTS = ["09:00 AM", "10:30 AM", "01:00 PM", "02:30 PM", "04:00 PM"]


@dataclass
class MockCRMStore:
    """In-memory deterministic calendar & disposition sandbox used by the live demo."""

    bookings_by_idempotency: dict[str, BookingRecord] = field(default_factory=dict)
    booked_slots: set[tuple[str, str]] = field(default_factory=set)
    dispositions: list[dict[str, Any]] = field(default_factory=list)

    def check_availability(
        self, requested_date: str | None = None, service: str = "General Consultation"
    ) -> dict[str, Any]:
        target_date = requested_date or (date.today() + timedelta(days=1)).isoformat()
        available = [
            slot
            for slot in DEFAULT_SLOTS
            if (target_date, slot) not in self.booked_slots
        ]
        return {
            "date": target_date,
            "service": service,
            "available_slots": available,
            "timezone": "America/New_York",
        }

    def book_appointment(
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
        # Secondary server-side idempotency guarantee in addition to Redis lock
        if idempotency_key in self.bookings_by_idempotency:
            existing = self.bookings_by_idempotency[idempotency_key]
            return {
                **existing.to_dict(),
                "deduplicated": True,
                "message": f"Booking {existing.booking_id} already confirmed.",
            }

        slot_key = (date_str, time_str)
        if slot_key in self.booked_slots:
            return {
                "status": "slot_unavailable",
                "message": f"The {time_str} slot on {date_str} was just taken. Please pick another slot.",
                "available_slots": self.check_availability(date_str, service)["available_slots"],
            }

        booking = BookingRecord(
            booking_id=f"BK-{uuid.uuid4().hex[:8].upper()}",
            call_id=call_id,
            idempotency_key=idempotency_key,
            date=date_str,
            time=time_str,
            service=service,
            caller_name=caller_name,
            caller_phone=caller_phone,
            caller_email=caller_email,
        )
        self.bookings_by_idempotency[idempotency_key] = booking
        self.booked_slots.add(slot_key)
        return {
            **booking.to_dict(),
            "deduplicated": False,
            "message": (
                f"Confirmed {service} for {caller_name} on {date_str} at {time_str}. "
                f"Confirmation code {booking.booking_id}."
            ),
        }

    def log_disposition(self, payload: dict[str, Any]) -> dict[str, Any]:
        entry = {
            "disposition_id": f"DSP-{uuid.uuid4().hex[:8].upper()}",
            **payload,
        }
        self.dispositions.append(entry)
        return entry

    def list_bookings(self) -> list[dict[str, Any]]:
        return [b.to_dict() for b in self.bookings_by_idempotency.values()]
