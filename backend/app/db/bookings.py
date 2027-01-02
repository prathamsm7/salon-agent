"""Create, list, cancel, and move appointments. Each confirmed booking holds one calendar event."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from app.db.errors import VoiceDenied
from app.db.models import (
    Booking,
    BookingService,
    CancellationRequest,
    Conversation,
    FinancialOperation,
    Slot,
    WalletTransaction,
)
from app.db.session import SessionLocal
from app.db.slots import lock_slot
from app.db.wallet import (
    booking_payment_totals,
    lock_wallet,
    refund_booking,
    reserve_wallet_funds,
)
from app.salon_time import change_locked, salon_now, slot_is_past, slot_start
from app.services.policy.financial_policy import FinancialPolicy, PolicyConfigurationError

_LOCKED = (
    "This appointment is within 12 hours, so it cannot be rescheduled or updated. "
    "Tell the customer the change has to be made more than 12 hours before the start."
)

AUTO_REFUND_LIMIT_PAISE = 50_000
REFUND_APPROVAL_REASON = "Refund approval required because the amount exceeds 500 rupees."

ALLOW_EXISTING_BOOKING_SERVICE_ADDITIONS = False


def booking_query():
    """Load an appointment with its services, slot, and stylist in one query."""
    return select(Booking).options(
        joinedload(Booking.services),
        joinedload(Booking.slot).joinedload(Slot.staff),
    )


def booking_payload(booking: Booking) -> dict:
    """Turn a booking row into the dict the voice tools and HTTP API share."""
    slot = booking.slot
    staff_name = slot.staff.name if slot and slot.staff else ""
    services = [
        {
            "service_id": item.service_id,
            "name": item.name,
            "price_inr": item.price_inr,
            "duration_min": item.duration_min,
        }
        for item in booking.services
    ]
    start = slot_start(slot.date, slot.time) if slot else None
    active = booking.status == "confirmed" and start is not None and start > salon_now()
    return {
        "booking_id": booking.code,
        "conversation_id": booking.conversation_id,
        "status": (
            booking.status
            if booking.status in {"cancelled", "pending", "failed"}
            else ("confirmed" if active else "past")
        ),
        "stored_status": booking.status,
        "active": active,
        "date": slot.date if slot else None,
        "time": slot.time if slot else None,
        "slot_id": slot.slot_id if slot else None,
        "staff_id": slot.staff_id if slot else None,
        "staff_name": staff_name,
        "services": services,
        "total_paise": booking.total_paise,
        "policy_version": booking.policy_version,
        "booking_payment_percent": booking.booking_payment_percent,
        "late_refund_percent": booking.late_refund_percent,
        "hold_ttl_minutes": booking.hold_ttl_minutes,
        "calendar_revision": booking.calendar_revision,
    }


def is_active(payload: dict) -> bool:
    """True when the appointment is confirmed and its start time is still ahead."""
    return bool(payload.get("active"))


def _visit_title(services: list[dict]) -> str:
    names = [
        str(item.get("name") or "").strip()
        for item in services
        if str(item.get("name") or "").strip()
    ]
    return ", ".join(names)[:180] or "Salon appointment"


def _visit_minutes(services: list[dict]) -> int:
    total = sum(int(item.get("duration_min") or 0) for item in services)
    return total if total > 0 else 60


def _ensure_opening(db, slot_id: str) -> Slot | None:
    """Find or create the slot row for a shown calendar time. Does not lock it."""
    from app.calendar.schedule import parse_opening

    parsed = parse_opening(slot_id)
    if parsed is None:
        return db.get(Slot, slot_id)
    staff_id, date_value, spoken = parsed
    existing = db.scalar(
        select(Slot).where(
            Slot.staff_id == staff_id,
            Slot.date == date_value,
            Slot.time == spoken,
        )
    )
    if existing is not None:
        return existing
    existing = Slot(
        slot_id=slot_id,
        date=date_value,
        time=spoken,
        staff_id=staff_id,
        status="available",
    )
    try:
        with db.begin_nested():
            db.add(existing)
            db.flush()
    except IntegrityError:
        existing = db.scalar(
            select(Slot).where(
                Slot.staff_id == staff_id,
                Slot.date == date_value,
                Slot.time == spoken,
            )
        )
    return existing


def _slot_for_opening(db, slot_id: str) -> Slot | None:
    """Lock the slot row for a shown calendar time, creating it when this is the first booking."""
    existing = _ensure_opening(db, slot_id)
    if existing is None:
        return None
    return lock_slot(db, existing.slot_id)


def confirm_booking(
    user_id: int,
    conversation_id: int,
    slot_id: str,
    services: list[dict],
    policy: FinancialPolicy,
    operation_key: str,
) -> dict | None:
    """Reserve funds and queue an idempotent calendar booking."""
    from app.voice.catalog import SERVICES_BY_ID

    try:
        effective = FinancialPolicy.configured()
    except PolicyConfigurationError as exc:
        raise VoiceDenied("Booking policy is not configured. Please try again later.") from exc
    if effective != policy:
        raise VoiceDenied("The booking terms changed. Please review a new quote.")
    canonical = []
    seen = set()
    for service in services:
        service_id = str(service.get("service_id") or "")
        stored = SERVICES_BY_ID.get(service_id)
        if not stored or service_id in seen:
            raise VoiceDenied("A selected service is invalid. Please select it again.")
        seen.add(service_id)
        item = {
            "service_id": service_id,
            "name": stored["name"],
            "price_inr": int(stored.get("price_inr") or 0),
            "duration_min": int(stored.get("duration_min") or 0),
        }
        if item["price_inr"] <= 0 or item["duration_min"] <= 0:
            raise VoiceDenied("A selected service has an invalid price or duration.")
        if item != service:
            raise VoiceDenied("The selected service changed. Please review a new quote.")
        canonical.append(item)
    total_paise = sum(item["price_inr"] for item in canonical) * 100
    try:
        payment_paise = policy.booking_payment(total_paise)
    except ValueError as exc:
        raise VoiceDenied("The booking amount is invalid.") from exc

    with SessionLocal() as db:
        conversation = db.get(Conversation, conversation_id)
        if conversation is None or conversation.user_id != user_id:
            raise VoiceDenied("This chat is not on the signed-in account.")
        lock_wallet(db, user_id)
        prior = db.scalar(
            select(FinancialOperation).where(FinancialOperation.operation_key == operation_key)
        )
        if prior is not None:
            if prior.user_id != user_id or prior.kind != "BOOKING_CREATE":
                raise VoiceDenied("The booking request conflicts with another operation.")
            previous_booking = db.scalar(booking_query().where(Booking.id == prior.booking_id))
            if (
                previous_booking is None
                or previous_booking.conversation_id != conversation_id
                or previous_booking.slot_id != slot_id
                or prior.amount_paise != payment_paise
                or booking_payload(previous_booking)["services"] != canonical
            ):
                raise VoiceDenied("The booking request conflicts with the earlier quote.")
            booking_id = prior.booking_id
        else:
            booking_id = None
        existing = db.scalar(
            select(Booking).where(
                Booking.conversation_id == conversation_id,
                Booking.status.in_(["confirmed", "pending"]),
            )
        )
        if existing is not None and (booking_id is None or existing.id != booking_id):
            raise VoiceDenied(
                "This chat already has an appointment. Reschedule or cancel that one."
            )
        if booking_id is None:
            slot = _slot_for_opening(db, slot_id)
            if slot is None or slot.status != "available" or slot_is_past(slot.date, slot.time):
                db.rollback()
                return None
            code = f"BOOK-{slot.date.replace('-', '')}-{secrets.token_hex(6).upper()}"
            booking = Booking(
                code=code,
                user_id=user_id,
                slot_id=slot.slot_id,
                conversation_id=conversation_id,
                status="pending",
                policy_version=policy.version,
                booking_payment_percent=policy.booking_payment_percent,
                late_refund_percent=policy.late_refund_percent,
                hold_ttl_minutes=policy.hold_ttl_minutes,
                total_paise=total_paise,
            )
            slot.status = "booked"
            db.add(booking)
            db.flush()
            reserve_wallet_funds(
                db, user_id, code, operation_key, payment_paise,
                datetime.now(timezone.utc) + timedelta(minutes=policy.hold_ttl_minutes),
            )
            for service in canonical:
                db.add(BookingService(booking_id=booking.id, **service))
            db.add(
                FinancialOperation(
                    operation_key=operation_key,
                    booking_id=booking.id,
                    user_id=user_id,
                    kind="BOOKING_CREATE",
                    status="PENDING",
                    amount_paise=payment_paise,
                    payload={"event_id": secrets.token_hex(16)},
                )
            )
            conversation.updated_at = datetime.now(timezone.utc)
            booking_id = booking.id
            db.commit()

    from app.services.financial_operations import process_operation

    process_operation(operation_key)
    with SessionLocal() as db:
        booking = db.scalar(booking_query().where(Booking.id == booking_id))
        operation = db.scalar(
            select(FinancialOperation).where(FinancialOperation.operation_key == operation_key)
        )
        if not booking:
            raise VoiceDenied("The booking request could not be loaded.")
        payload = booking_payload(booking)
        payload["operation_status"] = operation.status if operation else "FAILED"
        payload["paid_paise"] = payment_paise if booking.status == "confirmed" else 0
        return payload


def add_services_to_booking(
    user_id: int,
    code: str,
    services: list[dict],
    operation_key: str,
    expected_revision: int,
    expected_payment_paise: int,
    expected_total_paise: int,
) -> dict:
    """Reserve the confirmed incremental payment and queue the calendar extension."""
    if not ALLOW_EXISTING_BOOKING_SERVICE_ADDITIONS:
        raise VoiceDenied(
            "New services cannot be added to an existing appointment right now."
        )
    from app.voice.catalog import SERVICES_BY_ID

    canonical = []
    seen = set()
    for service in services:
        service_id = str(service.get("service_id") or "")
        stored = SERVICES_BY_ID.get(service_id)
        if not stored or service_id in seen:
            raise VoiceDenied("A selected service is invalid. Please select it again.")
        seen.add(service_id)
        item = {
            "service_id": service_id,
            "name": stored["name"],
            "price_inr": int(stored.get("price_inr") or 0),
            "duration_min": int(stored.get("duration_min") or 0),
        }
        if item["price_inr"] <= 0 or item["duration_min"] <= 0:
            raise VoiceDenied("A selected service has an invalid price or duration.")
        if item != service:
            raise VoiceDenied("A service changed. Please review a new quote.")
        canonical.append(item)
    if not canonical:
        raise VoiceDenied("Select a service before updating the appointment.")
    with SessionLocal() as db:
        lock_wallet(db, user_id)
        booking = db.scalar(
            select(Booking)
            .where(Booking.user_id == user_id, Booking.code == code)
            .with_for_update()
        )
        if booking is None:
            raise VoiceDenied("That appointment was not found on this account.")
        prior = db.scalar(
            select(FinancialOperation).where(FinancialOperation.operation_key == operation_key)
        )
        if prior:
            if (
                prior.user_id != user_id
                or prior.booking_id != booking.id
                or prior.kind != "SERVICE_ADD"
                or prior.amount_paise != expected_payment_paise
                or prior.payload.get("services") != canonical
            ):
                raise VoiceDenied("The service request conflicts with another operation.")
        else:
            current = db.scalar(booking_query().where(Booking.id == booking.id))
            if current is None or not booking_payload(current)["active"]:
                raise VoiceDenied("Only an upcoming appointment can take another service.")
            if current.slot is None or change_locked(current.slot.date, current.slot.time):
                raise VoiceDenied(_LOCKED)
            if not booking.google_calendar_id or not booking.google_event_id:
                raise VoiceDenied("The appointment calendar record needs review.")
            if db.scalar(
                select(FinancialOperation.id).where(
                    FinancialOperation.booking_id == booking.id,
                    FinancialOperation.kind.in_(["SERVICE_ADD", "RESCHEDULE"]),
                    FinancialOperation.status.in_(["PENDING", "PROCESSING", "UNDER_REVIEW"]),
                )
            ):
                raise VoiceDenied("Another service update is still being processed.")
            if db.scalar(
                select(CancellationRequest.id).where(
                    CancellationRequest.booking_id == booking.id,
                    CancellationRequest.status == "REQUESTED",
                )
            ):
                raise VoiceDenied(
                    "The appointment changed while this update was being prepared. "
                    "Please review it and try again."
                )
            saved = booking_payload(current)
            existing_ids = {item["service_id"] for item in saved["services"]}
            if any(item["service_id"] in existing_ids for item in canonical):
                raise VoiceDenied("A selected service is already on this appointment.")
            try:
                policy = _booking_policy(booking)
                added_paise = sum(item["price_inr"] for item in canonical) * 100
                payment_paise = policy.booking_payment(added_paise)
            except (PolicyConfigurationError, ValueError) as exc:
                raise VoiceDenied("The accepted booking policy needs review.") from exc
            saved_total = sum(item["price_inr"] for item in saved["services"]) * 100
            if (
                booking.total_paise != saved_total
                or expected_total_paise != saved_total + added_paise
                or expected_payment_paise != payment_paise
                or expected_revision != booking.calendar_revision
            ):
                raise VoiceDenied("The appointment changed. Please review a new quote.")
            reserve_wallet_funds(
                db, user_id, code, operation_key, payment_paise,
                datetime.now(timezone.utc) + timedelta(minutes=policy.hold_ttl_minutes),
            )
            db.add(
                FinancialOperation(
                    operation_key=operation_key,
                    booking_id=booking.id,
                    user_id=user_id,
                    kind="SERVICE_ADD",
                    status="PENDING",
                    amount_paise=payment_paise,
                    payload={
                        "services": canonical,
                        "added_paise": added_paise,
                        "expected_revision": expected_revision,
                    },
                )
            )
            db.commit()
        booking_id = booking.id

    from app.services.financial_operations import process_operation

    process_operation(operation_key)
    with SessionLocal() as db:
        saved = db.scalar(booking_query().where(Booking.id == booking_id))
        operation = db.scalar(
            select(FinancialOperation).where(FinancialOperation.operation_key == operation_key)
        )
        if saved is None or operation is None:
            raise VoiceDenied("The service update could not be loaded.")
        result = booking_payload(saved)
        result["operation_status"] = operation.status
        result["paid_paise"] = operation.amount_paise if operation.status == "COMPLETED" else 0
        return result


def user_bookings(user_id: int) -> dict:
    """Split this customer's appointments into upcoming and past lists."""
    with SessionLocal() as db:
        rows = db.scalars(
            booking_query()
            .where(Booking.user_id == user_id)
            .order_by(Booking.created_at.desc())
        ).unique().all()
    active = []
    past = []
    for booking in rows:
        payload = booking_payload(booking)
        captured, refunded = booking_payment_totals(db, user_id, booking.code)
        payload["paid_paise"] = captured - refunded
        if payload["active"] or payload["stored_status"] == "pending":
            active.append(payload)
        else:
            past.append(payload)
    active.sort(key=lambda item: (item["date"] or "", item["time"] or ""))
    past.sort(key=lambda item: (item["date"] or "", item["time"] or ""), reverse=True)
    return {"active": active, "past": past}


def booking_for_user(user_id: int, code: str) -> dict | None:
    """Load one appointment when it belongs to this customer."""
    with SessionLocal() as db:
        booking = db.scalar(
            booking_query().where(Booking.user_id == user_id, Booking.code == code)
        )
        if booking is None:
            return None
        payload = booking_payload(booking)
        captured, refunded = booking_payment_totals(db, user_id, code)
        payload["paid_paise"] = captured - refunded
        return payload


def booking_operation_status(
    user_id: int, operation_key: str, kind: str = "BOOKING_CREATE"
) -> dict | None:
    with SessionLocal() as db:
        operation = db.scalar(
            select(FinancialOperation).where(
                FinancialOperation.operation_key == operation_key,
                FinancialOperation.user_id == user_id,
                FinancialOperation.kind == kind,
            )
        )
        if operation is None:
            return None
        booking = db.scalar(booking_query().where(Booking.id == operation.booking_id))
        if booking is None:
            return None
        result = booking_payload(booking)
        result["operation_status"] = operation.status
        result["paid_paise"] = operation.amount_paise if operation.status == "COMPLETED" else 0
        return result


def _booking_policy(booking: Booking) -> FinancialPolicy:
    if (
        booking.policy_version is None
        or booking.booking_payment_percent is None
        or booking.late_refund_percent is None
        or booking.hold_ttl_minutes is None
    ):
        raise PolicyConfigurationError("The accepted booking policy is missing.")
    return FinancialPolicy(
        booking.policy_version,
        booking.booking_payment_percent,
        booking.late_refund_percent,
        booking.hold_ttl_minutes,
    )


def refund_requires_approval(amount_paise: int) -> bool:
    return amount_paise > AUTO_REFUND_LIMIT_PAISE


def _request_review(db, request: CancellationRequest, reason: str) -> None:
    request.status = "UNDER_REVIEW"
    request.reason = reason
    key = f"review:{request.id}"
    existing = db.scalar(
        select(FinancialOperation).where(FinancialOperation.operation_key == key)
    )
    if existing is None:
        booking = db.get(Booking, request.booking_id)
        transaction_ids = list(
            db.scalars(
                select(WalletTransaction.id).where(
                    WalletTransaction.user_id == request.user_id,
                    WalletTransaction.booking_code == (booking.code if booking else None),
                )
            ).all()
        )
        db.add(
            FinancialOperation(
                operation_key=key,
                booking_id=request.booking_id,
                user_id=request.user_id,
                kind="REFUND_REVIEW",
                status="UNDER_REVIEW",
                amount_paise=request.eligible_paise or 0,
                payload={
                    "reason": reason,
                    "cancellation_id": request.id,
                    "policy_version": request.policy_version,
                    "requested_at": request.requested_at.isoformat(),
                    "appointment_start": (
                        request.appointment_start.isoformat() if request.appointment_start else None
                    ),
                    "captured_paise": request.captured_paise,
                    "previous_refunds_paise": request.refunded_paise,
                    "transaction_ids": transaction_ids,
                },
            )
        )
    else:
        existing.status = "UNDER_REVIEW"
        existing.amount_paise = request.eligible_paise or 0
        existing.payload = {
            **(existing.payload or {}),
            "reason": reason,
            "cancellation_id": request.id,
            "refund_paise": request.eligible_paise,
        }


def preview_refund(user_id: int, code: str) -> dict:
    """Calculate an estimate without creating a cancellation request."""
    with SessionLocal() as db:
        lock_wallet(db, user_id)
        booking = db.scalar(
            select(Booking)
            .where(Booking.user_id == user_id, Booking.code == code)
            .with_for_update()
        )
        if booking is None:
            raise VoiceDenied("That appointment was not found on this account.")
        if booking.status != "confirmed":
            raise VoiceDenied("This appointment is not eligible for an automatic refund estimate.")
        if db.scalar(
            select(FinancialOperation.id).where(
                FinancialOperation.booking_id == booking.id,
                FinancialOperation.kind.in_(["SERVICE_ADD", "RESCHEDULE"]),
                FinancialOperation.status.in_(["PENDING", "PROCESSING", "UNDER_REVIEW"]),
            )
        ):
            raise VoiceDenied("An appointment change must finish before the refund can be estimated.")
        slot = db.get(Slot, booking.slot_id)
        start = slot_start(slot.date, slot.time) if slot else None
        captured, refunded = booking_payment_totals(db, user_id, code)
        try:
            policy = _booking_policy(booking)
            if start is None or captured <= 0 or refunded != 0:
                raise ValueError("The booking or payment history needs review.")
            amount = policy.cancellation_refund(
                captured, refunded, start, datetime.now(timezone.utc)
            )
            if amount is None:
                raise ValueError("The appointment has already started.")
        except (PolicyConfigurationError, ValueError) as exc:
            raise VoiceDenied("This refund requires human review.") from exc
        return {
            "refund_paise": amount,
            "policy_version": policy.version,
            "requires_approval": refund_requires_approval(amount),
        }


def refund_status_for_user(user_id: int, code: str) -> dict | None:
    with SessionLocal() as db:
        booking = db.scalar(
            select(Booking).where(Booking.user_id == user_id, Booking.code == code)
        )
        if booking is None:
            return None
        request = db.scalar(
            select(CancellationRequest).where(
                CancellationRequest.booking_id == booking.id,
                CancellationRequest.user_id == user_id,
            )
        )
        review = db.scalar(
            select(FinancialOperation).where(
                FinancialOperation.booking_id == booking.id,
                FinancialOperation.user_id == user_id,
                FinancialOperation.kind == "REFUND_REVIEW",
                FinancialOperation.status == "UNDER_REVIEW",
            )
        )
        if review:
            return {
                "status": "UNDER_REVIEW",
                "refund_paise": request.eligible_paise if request else review.amount_paise,
                "reason": (request.reason if request else None) or review.payload.get("reason"),
            }
        if request is None:
            return {"status": "NOT_REQUESTED", "refund_paise": None}
        if request.status == "COMPLETED":
            reference = f"refund:{booking.id}:{request.id}"
            operation = db.scalar(
                select(FinancialOperation).where(
                    FinancialOperation.operation_key == reference,
                    FinancialOperation.status == "COMPLETED",
                )
            )
            _, refunded = booking_payment_totals(db, user_id, code)
            if (
                operation is None
                or request.eligible_paise is None
                or operation.amount_paise != request.eligible_paise
                or refunded < request.eligible_paise
            ):
                return {"status": "UNDER_REVIEW", "refund_paise": None}
        return {"status": request.status, "refund_paise": request.eligible_paise}


def prepare_cancellation(user_id: int, code: str) -> dict:
    """Persist the original request time and calculate its policy result."""
    with SessionLocal() as db:
        lock_wallet(db, user_id)
        booking = db.scalar(
            select(Booking)
            .where(Booking.user_id == user_id, Booking.code == code)
            .with_for_update()
        )
        if booking is None:
            raise VoiceDenied("That appointment was not found on this account.")
        request = db.scalar(
            select(CancellationRequest)
            .where(CancellationRequest.booking_id == booking.id)
            .with_for_update()
        )
        if request and request.status == "COMPLETED":
            return {
                "status": request.status,
                "refund_paise": request.eligible_paise,
                "reason": request.reason,
            }
        if request and request.status == "UNDER_REVIEW":
            if request.reason != "An appointment update needs human review.":
                return {
                    "status": request.status,
                    "refund_paise": request.eligible_paise,
                    "reason": request.reason,
                }
            review = db.scalar(
                select(FinancialOperation).where(
                    FinancialOperation.booking_id == request.booking_id,
                    FinancialOperation.kind == "REFUND_REVIEW",
                    FinancialOperation.operation_key == f"review:{request.id}",
                )
            )
            if review:
                db.delete(review)
            request.status = "REQUESTED"
            request.reason = None
            request.eligible_paise = None
        if booking.status != "confirmed":
            raise VoiceDenied("This appointment cannot be cancelled automatically.")
        slot = db.get(Slot, booking.slot_id)
        start = slot_start(slot.date, slot.time) if slot else None
        if request is None:
            request = CancellationRequest(
                booking_id=booking.id,
                user_id=user_id,
                requested_at=datetime.now(timezone.utc),
                appointment_start=start,
                status="REQUESTED",
                policy_version=booking.policy_version,
            )
            db.add(request)
            db.flush()
        elif request.status == "WITHDRAWN":
            request.requested_at = datetime.now(timezone.utc)
            request.appointment_start = start
            request.status = "REQUESTED"
            request.eligible_paise = None
            request.reason = None
        elif request.eligible_paise is not None:
            if refund_requires_approval(request.eligible_paise):
                _request_review(db, request, REFUND_APPROVAL_REASON)
                db.commit()
            return {
                "status": request.status,
                "refund_paise": request.eligible_paise,
                "reason": request.reason,
            }
        booking.cancellation_requested_at = request.requested_at
        pending_change = db.scalar(
            select(FinancialOperation).where(
                FinancialOperation.booking_id == booking.id,
                FinancialOperation.kind.in_(["SERVICE_ADD", "RESCHEDULE"]),
                FinancialOperation.status.in_(["PENDING", "PROCESSING", "UNDER_REVIEW"]),
            )
        )
        if pending_change:
            if pending_change.status == "UNDER_REVIEW":
                _request_review(db, request, "An appointment update needs human review.")
                db.commit()
                return {"status": request.status, "refund_paise": None, "reason": request.reason}
            db.commit()
            return {"status": "WAITING", "refund_paise": None, "reason": None}
        captured, refunded = booking_payment_totals(db, user_id, code)
        request.captured_paise = captured
        request.refunded_paise = refunded
        try:
            policy = _booking_policy(booking)
            if start is None:
                raise ValueError("The appointment start time is missing.")
            if start != request.appointment_start:
                raise ValueError("The appointment changed after the cancellation request.")
            if captured <= 0 or refunded != 0:
                raise ValueError("The payment history requires review.")
            if not booking.google_event_id or not booking.google_calendar_id:
                raise ValueError("The appointment calendar record is incomplete.")
            amount = policy.cancellation_refund(captured, refunded, start, request.requested_at)
            if amount is None:
                raise ValueError("The appointment has already started.")
            request.eligible_paise = amount
            if refund_requires_approval(amount):
                _request_review(db, request, REFUND_APPROVAL_REASON)
        except (PolicyConfigurationError, ValueError) as exc:
            _request_review(db, request, str(exc))
        db.commit()
        return {
            "status": request.status,
            "refund_paise": request.eligible_paise,
            "reason": request.reason,
        }


def withdraw_cancellation(user_id: int, code: str) -> bool:
    with SessionLocal() as db:
        lock_wallet(db, user_id)
        booking = db.scalar(
            select(Booking)
            .where(Booking.user_id == user_id, Booking.code == code)
            .with_for_update()
        )
        if booking is None:
            raise VoiceDenied("That appointment was not found on this account.")
        request = db.scalar(
            select(CancellationRequest)
            .where(CancellationRequest.booking_id == booking.id)
            .with_for_update()
        )
        if request is None or request.status != "REQUESTED":
            return False
        request.status = "WITHDRAWN"
        booking.cancellation_requested_at = None
        db.commit()
        return True


def cancel_booking(
    user_id: int,
    code: str,
    *,
    approved_by_admin: bool = False,
) -> dict | None:
    """Apply the saved cancellation result and queue calendar deletion."""
    with SessionLocal() as db:
        lock_wallet(db, user_id)
        booking = db.scalar(
            select(Booking)
            .where(Booking.user_id == user_id, Booking.code == code)
            .with_for_update()
        )
        if booking is None:
            return None
        request = db.scalar(
            select(CancellationRequest)
            .where(CancellationRequest.booking_id == booking.id, CancellationRequest.user_id == user_id)
            .with_for_update()
        )
        if request is None:
            raise VoiceDenied("Review the cancellation summary before confirming.")
        review = None
        if request.status == "UNDER_REVIEW":
            if not approved_by_admin:
                raise VoiceDenied("This cancellation needs human review. No refund was issued.")
            review = db.scalar(
                select(FinancialOperation).where(
                    FinancialOperation.booking_id == booking.id,
                    FinancialOperation.user_id == user_id,
                    FinancialOperation.kind == "REFUND_REVIEW",
                    FinancialOperation.status == "UNDER_REVIEW",
                    FinancialOperation.operation_key == f"review:{request.id}",
                )
            )
            if (
                review is None
                or request.reason != REFUND_APPROVAL_REASON
                or review.amount_paise != request.eligible_paise
            ):
                raise VoiceDenied(
                    "This review is not eligible for manual approval."
                )
            request.status = "REQUESTED"
        if request.status == "COMPLETED":
            loaded = db.scalar(booking_query().where(Booking.id == booking.id))
            if loaded is None:
                return None
            payload = booking_payload(loaded)
            payload["wallet_refund_paise"] = request.eligible_paise
            return payload
        if request.status != "REQUESTED" or request.eligible_paise is None:
            raise VoiceDenied("Review a current cancellation quote before confirming.")
        if booking.status != "confirmed":
            raise VoiceDenied("This appointment cannot be cancelled automatically.")
        slot = db.get(Slot, booking.slot_id)
        start = slot_start(slot.date, slot.time) if slot else None
        captured, refunded = booking_payment_totals(db, user_id, code)
        try:
            policy = _booking_policy(booking)
            if start is None or start != request.appointment_start:
                raise ValueError("The appointment time changed after the cancellation request.")
            if captured != request.captured_paise or refunded != request.refunded_paise:
                raise ValueError("The payment history changed after the cancellation request.")
            amount = policy.cancellation_refund(captured, refunded, start, request.requested_at)
            if amount is None or amount != request.eligible_paise:
                raise ValueError("The cancellation result could not be confirmed.")
            if refund_requires_approval(amount) and not approved_by_admin:
                _request_review(db, request, REFUND_APPROVAL_REASON)
                db.commit()
                raise VoiceDenied(
                    "This refund requires salon approval. The appointment has not been cancelled."
                )
        except (PolicyConfigurationError, ValueError) as exc:
            _request_review(db, request, str(exc))
            db.commit()
            raise VoiceDenied("This cancellation needs human review. No refund was issued.") from exc
        reference = f"refund:{booking.id}:{request.id}"
        refund_booking(db, user_id, code, amount, reference)
        if review is not None:
            review.status = "COMPLETED"
            review.payload = {
                **(review.payload or {}),
                "approved": True,
                "approved_by_admin": True,
                "approved_at": datetime.now(timezone.utc).isoformat(),
            }
        db.add(
            FinancialOperation(
                operation_key=reference,
                booking_id=booking.id,
                user_id=user_id,
                kind="CANCELLATION_REFUND",
                status="COMPLETED",
                amount_paise=amount,
                payload={
                    "cancellation_id": request.id,
                    "policy_version": policy.version,
                    "captured_paise": captured,
                    "previous_refunds_paise": refunded,
                },
            )
        )
        delete_key = f"calendar-delete:{booking.id}:{request.id}"
        db.add(
            FinancialOperation(
                operation_key=delete_key,
                booking_id=booking.id,
                user_id=user_id,
                kind="CALENDAR_DELETE",
                status="PENDING",
                amount_paise=0,
                payload={"cancellation_id": request.id},
            )
        )
        booking.status = "cancelled"
        request.status = "COMPLETED"
        db.commit()
        loaded = db.scalar(booking_query().where(Booking.id == booking.id))
        if loaded is None:
            raise VoiceDenied("The cancellation was saved but could not be loaded.")
        payload = booking_payload(loaded)
        payload["wallet_refund_paise"] = amount
    from app.services.financial_operations import process_operation

    process_operation(delete_key)
    return payload


def approve_cancellation_review(code: str) -> dict:
    """Approve one threshold-based refund review without weakening other checks."""
    with SessionLocal() as db:
        booking = db.scalar(select(Booking).where(Booking.code == code))
        if booking is None:
            raise VoiceDenied("That appointment was not found.")
        user_id = booking.user_id
    if user_id is None:
        raise VoiceDenied("That appointment has no customer account.")
    result = cancel_booking(user_id, code, approved_by_admin=True)
    if result is None:
        raise VoiceDenied("That appointment could not be cancelled.")
    return result


def reschedule_booking(
    user_id: int,
    code: str,
    new_slot_id: str,
    operation_key: str,
    expected_slot_id: str,
    expected_revision: int,
) -> dict | None:
    """Reserve a destination and queue an idempotent calendar move."""
    with SessionLocal() as db:
        booking = db.scalar(
            select(Booking)
            .where(Booking.user_id == user_id, Booking.code == code)
            .with_for_update()
        )
        if booking is None:
            raise VoiceDenied("That appointment was not found on this account.")
        prior = db.scalar(
            select(FinancialOperation).where(FinancialOperation.operation_key == operation_key)
        )
        if prior is not None:
            if (
                prior.user_id != user_id
                or prior.booking_id != booking.id
                or prior.kind != "RESCHEDULE"
                or prior.payload.get("new_slot_id") != new_slot_id
                or prior.payload.get("old_slot_id") != expected_slot_id
                or prior.payload.get("expected_revision") != expected_revision
            ):
                raise VoiceDenied("The reschedule request conflicts with another operation.")
        else:
            if booking.slot_id != expected_slot_id or booking.calendar_revision != expected_revision:
                raise VoiceDenied("The appointment changed. Please review a new reschedule quote.")
            if not booking.google_event_id or not booking.google_calendar_id:
                raise VoiceDenied("The appointment calendar record needs review.")
            if db.scalar(
                select(CancellationRequest.id).where(
                    CancellationRequest.booking_id == booking.id,
                    CancellationRequest.status == "REQUESTED",
                )
            ):
                raise VoiceDenied("Withdraw the pending cancellation request before rescheduling.")
            if db.scalar(
                select(FinancialOperation.id).where(
                    FinancialOperation.booking_id == booking.id,
                    FinancialOperation.kind.in_(["SERVICE_ADD", "RESCHEDULE"]),
                    FinancialOperation.status.in_(["PENDING", "PROCESSING", "UNDER_REVIEW"]),
                )
            ):
                raise VoiceDenied("Another appointment update must finish before this can be moved.")
            current = db.scalar(booking_query().where(Booking.id == booking.id))
            if current is None or not booking_payload(current)["active"]:
                raise VoiceDenied("Only an upcoming appointment can be moved.")
            ensured = _ensure_opening(db, new_slot_id)
            if ensured is None:
                db.rollback()
                return None
            locked = {
                slot_id: lock_slot(db, slot_id)
                for slot_id in sorted({booking.slot_id, ensured.slot_id})
            }
            old_slot = locked.get(booking.slot_id)
            new_slot = locked.get(ensured.slot_id)
            if old_slot is None or new_slot is None:
                db.rollback()
                return None
            if new_slot.slot_id == old_slot.slot_id:
                raise VoiceDenied("That is already the time on this appointment.")
            if change_locked(old_slot.date, old_slot.time):
                raise VoiceDenied(_LOCKED)
            if new_slot.status != "available" or slot_is_past(new_slot.date, new_slot.time):
                db.rollback()
                return None
            new_slot.status = "booked"
            db.add(
                FinancialOperation(
                    operation_key=operation_key,
                    booking_id=booking.id,
                    user_id=user_id,
                    kind="RESCHEDULE",
                    status="PENDING",
                    amount_paise=0,
                    payload={
                        "old_slot_id": old_slot.slot_id,
                        "new_slot_id": new_slot.slot_id,
                        "expected_revision": expected_revision,
                        "event_id": secrets.token_hex(16),
                    },
                )
            )
            db.commit()
        booking_id = booking.id

    from app.services.financial_operations import process_operation

    process_operation(operation_key)
    with SessionLocal() as db:
        moved = db.scalar(booking_query().where(Booking.id == booking_id))
        operation = db.scalar(
            select(FinancialOperation).where(FinancialOperation.operation_key == operation_key)
        )
        if moved is None or operation is None:
            raise VoiceDenied("The reschedule request could not be loaded.")
        result = booking_payload(moved)
        result["operation_status"] = operation.status
        return result
