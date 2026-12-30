"""Retryable calendar operations for wallet-backed bookings."""

import logging
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select

from app.db.errors import VoiceDenied
from app.db.models import Booking, BookingService, FinancialOperation, Slot, User
from app.db.models_extras import WalletHold
from app.db.session import SessionLocal
from app.db.wallet import capture_wallet_hold, lock_wallet, release_wallet_hold

logger = logging.getLogger("uvicorn.error")
LEASE_SECONDS = 120


def _claim(operation_key: str) -> tuple[str, dict] | None:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        operation = db.scalar(
            select(FinancialOperation)
            .where(FinancialOperation.operation_key == operation_key)
            .with_for_update()
        )
        if operation is None or operation.status in {"COMPLETED", "FAILED", "UNDER_REVIEW"}:
            return None
        if operation.status == "PROCESSING" and operation.lease_until and operation.lease_until > now:
            return None
        booking = db.get(Booking, operation.booking_id)
        if booking is None:
            operation.status = "UNDER_REVIEW"
            operation.last_error = "Booking record is missing."
            db.commit()
            return None
        slot = db.get(Slot, booking.slot_id)
        if slot is None:
            operation.status = "UNDER_REVIEW"
            operation.last_error = "Booking slot is missing."
            db.commit()
            return None
        user = db.get(User, operation.user_id)
        hold = db.scalar(
            select(WalletHold).where(WalletHold.operation_key == operation.operation_key)
        )
        token = secrets.token_hex(16)
        operation.status = "PROCESSING"
        operation.lease_until = now + timedelta(seconds=LEASE_SECONDS)
        operation.lease_token = token
        operation.attempts += 1
        info = {
            "kind": operation.kind,
            "booking_id": booking.id,
            "booking_code": booking.code,
            "booking_status": booking.status,
            "calendar_revision": booking.calendar_revision,
            "user_id": operation.user_id,
            "staff_id": slot.staff_id,
            "date": slot.date,
            "time": slot.time,
            "services": [
                {
                    "service_id": service.service_id,
                    "name": service.name,
                    "price_inr": service.price_inr,
                    "duration_min": service.duration_min,
                }
                for service in booking.services
            ],
            "guest_email": user.email if user else None,
            "calendar_id": booking.google_calendar_id,
            "event_id": booking.google_event_id,
            "payload": dict(operation.payload),
            "attempts": operation.attempts,
            "hold_missing": hold is None,
            "hold_expired": (
                hold is None
                or hold.status not in {"ACTIVE", "CAPTURED"}
                or (
                    hold.status == "ACTIVE"
                    and (hold.expires_at is None or hold.expires_at <= now)
                )
            ) if operation.kind in {"BOOKING_CREATE", "SERVICE_ADD"} else False,
        }
        db.commit()
        return token, info


def _retry(operation_key: str, token: str, message: str) -> None:
    with SessionLocal() as db:
        operation = db.scalar(
            select(FinancialOperation)
            .where(FinancialOperation.operation_key == operation_key)
            .with_for_update()
        )
        if operation and operation.lease_token == token and operation.status == "PROCESSING":
            hold = db.scalar(
                select(WalletHold).where(WalletHold.operation_key == operation_key)
            )
            needs_review = (
                operation.attempts >= 12
                and (
                    operation.kind in {"RESCHEDULE", "CALENDAR_DELETE", "OLD_CALENDAR_DELETE"}
                    or (
                        operation.kind in {"BOOKING_CREATE", "SERVICE_ADD"}
                        and (hold is None or hold.status in {"EXPIRED", "RELEASED"})
                    )
                )
            )
            operation.status = (
                "UNDER_REVIEW" if needs_review else "PENDING"
            )
            operation.lease_until = None
            operation.lease_token = None
            operation.last_error = message[:500]
            db.commit()


def _fail_booking(
    operation_key: str, token: str, reason: str, *, calendar_uncertain: bool = False
) -> None:
    with SessionLocal() as db:
        operation = db.scalar(
            select(FinancialOperation).where(FinancialOperation.operation_key == operation_key)
        )
        if operation is None:
            return
        lock_wallet(db, operation.user_id)
        operation = db.scalar(
            select(FinancialOperation)
            .where(FinancialOperation.operation_key == operation_key)
            .with_for_update()
        )
        if operation is None or operation.lease_token != token or operation.status != "PROCESSING":
            return
        booking = db.scalar(select(Booking).where(Booking.id == operation.booking_id).with_for_update())
        release_wallet_hold(db, operation.user_id, operation_key, expired=True)
        if booking and booking.status == "pending":
            slot = db.scalar(select(Slot).where(Slot.slot_id == booking.slot_id).with_for_update())
            booking.status = "failed"
            booking.conversation_id = None
            if slot and slot.status == "booked" and not calendar_uncertain:
                slot.status = "available"
        operation.status = "UNDER_REVIEW" if calendar_uncertain else "FAILED"
        operation.last_error = reason[:500]
        operation.lease_until = None
        operation.lease_token = None
        db.commit()


def process_operation(operation_key: str) -> None:
    claimed = _claim(operation_key)
    if claimed is None:
        return
    token, info = claimed
    try:
        if info["kind"] in {"BOOKING_CREATE", "SERVICE_ADD"} and info["hold_missing"]:
            raise VoiceDenied("The payment hold needs human review.")
        if info["kind"] == "BOOKING_CREATE":
            _process_booking(operation_key, token, info)
        elif info["kind"] == "CALENDAR_DELETE":
            _process_deletion(operation_key, token, info)
        elif info["kind"] == "SERVICE_ADD":
            _process_service_addition(operation_key, token, info)
        elif info["kind"] == "RESCHEDULE":
            _process_reschedule(operation_key, token, info)
        elif info["kind"] == "OLD_CALENDAR_DELETE":
            _process_old_deletion(operation_key, token, info)
        else:
            raise RuntimeError("Unknown financial operation type.")
    except Exception as exc:
        logger.error("Financial operation %s failed (%s).", operation_key, type(exc).__name__)
        _retry(operation_key, token, type(exc).__name__)


def _process_booking(operation_key: str, token: str, info: dict) -> None:
    from app.calendar.client import calendar_id
    from app.calendar.events import book_on_calendar
    from app.db.bookings import _visit_minutes, _visit_title

    event_id = info["payload"]["event_id"]
    if info["hold_expired"]:
        deleted = _delete_owned_event(calendar_id(info["staff_id"]), event_id)
        _fail_booking(
            operation_key, token, "The booking payment hold expired.",
            calendar_uncertain=not deleted or info["attempts"] > 1,
        )
        return
    try:
        created = book_on_calendar(
            info["staff_id"], info["date"], info["time"],
            _visit_minutes(info["services"]), _visit_title(info["services"]),
            description=info["booking_code"],
            guest_email=info["guest_email"],
            event_id=event_id,
        )
    except RuntimeError as exc:
        logger.warning("Calendar booking %s was rejected (%s).", operation_key, type(exc).__name__)
        deleted = _delete_owned_event(calendar_id(info["staff_id"]), event_id)
        definite_conflict = str(exc) in {
            "That stylist already has a booking at this time.",
            "Bookings are only available from 10:00 AM to 8:00 PM.",
        }
        _fail_booking(
            operation_key, token, "Calendar booking was rejected.",
            calendar_uncertain=(not deleted and not definite_conflict) or info["attempts"] > 1,
        )
        return
    with SessionLocal() as db:
        lock_wallet(db, info["user_id"])
        operation = db.scalar(
            select(FinancialOperation)
            .where(FinancialOperation.operation_key == operation_key)
            .with_for_update()
        )
        if operation is None or operation.lease_token != token or operation.status != "PROCESSING":
            return
        booking = db.scalar(select(Booking).where(Booking.id == info["booking_id"]).with_for_update())
        if booking is None or booking.status != "pending":
            raise VoiceDenied("The booking is no longer awaiting confirmation.")
        capture_wallet_hold(db, info["user_id"], operation_key)
        booking.google_calendar_id = created["calendar_id"]
        booking.google_event_id = created["event_id"]
        booking.status = "confirmed"
        operation.status = "COMPLETED"
        operation.last_error = None
        operation.lease_token = None
        operation.lease_until = None
        db.commit()


def _delete_owned_event(calendar_id: str, event_id: str) -> bool:
    from googleapiclient.errors import HttpError

    from app.calendar.client import service
    from app.calendar.events import delete_calendar_event

    try:
        event = service().events().get(calendarId=calendar_id, eventId=event_id).execute()
    except HttpError as error:
        if getattr(error, "resp", None) is not None and error.resp.status in {404, 410}:
            return False
        raise
    marker = event.get("extendedProperties", {}).get("private", {}).get("operation")
    if marker != event_id:
        raise VoiceDenied("The calendar event belongs to another operation.")
    delete_calendar_event(calendar_id, event_id)
    return True


def _process_deletion(operation_key: str, token: str, info: dict) -> None:
    from app.calendar.events import delete_calendar_event

    if info["calendar_id"] and info["event_id"]:
        delete_calendar_event(info["calendar_id"], info["event_id"])
    with SessionLocal() as db:
        operation = db.scalar(
            select(FinancialOperation)
            .where(FinancialOperation.operation_key == operation_key)
            .with_for_update()
        )
        if operation is None or operation.lease_token != token or operation.status != "PROCESSING":
            return
        booking = db.scalar(select(Booking).where(Booking.id == info["booking_id"]).with_for_update())
        if booking and booking.status == "cancelled":
            slot = db.scalar(select(Slot).where(Slot.slot_id == booking.slot_id).with_for_update())
            if slot and slot.status == "booked":
                slot.status = "available"
        operation.status = "COMPLETED"
        operation.lease_token = None
        operation.lease_until = None
        operation.last_error = None
        db.commit()


def _process_service_addition(operation_key: str, token: str, info: dict) -> None:
    from app.calendar.client import service
    from app.calendar.events import update_event
    from app.db.bookings import _visit_minutes, _visit_title

    if not info["calendar_id"] or not info["event_id"] or info["booking_status"] != "confirmed":
        raise VoiceDenied("The appointment calendar record needs review.")
    revision = info["payload"]["expected_revision"]
    new_services = info["payload"]["services"]
    if info["hold_expired"]:
        event = service().events().get(
            calendarId=info["calendar_id"], eventId=info["event_id"]
        ).execute()
        private = event.get("extendedProperties", {}).get("private", {})
        current_revision = int(private.get("financial_revision", "0"))
        fence_revision = revision + 2
        fence_key = f"rollback:{operation_key}"
        if not (
            current_revision == fence_revision
            and private.get("financial_operation") == fence_key
        ):
            if current_revision not in {revision, revision + 1}:
                raise VoiceDenied("The calendar revision needs human review.")
            if (
                current_revision == revision + 1
                and private.get("financial_operation") != operation_key
            ):
                raise VoiceDenied("The calendar update belongs to another operation.")
            update_event(
                info["calendar_id"], info["event_id"], info["staff_id"],
                info["date"], info["time"], _visit_minutes(info["services"]),
                _visit_title(info["services"]), guest_email=info["guest_email"],
                expected_revision=current_revision, new_revision=fence_revision,
                operation_key=fence_key,
            )
        with SessionLocal() as db:
            lock_wallet(db, info["user_id"])
            operation = db.scalar(
                select(FinancialOperation)
                .where(FinancialOperation.operation_key == operation_key)
                .with_for_update()
            )
            if operation is None or operation.lease_token != token or operation.status != "PROCESSING":
                return
            booking = db.scalar(
                select(Booking).where(Booking.id == info["booking_id"]).with_for_update()
            )
            if booking is None or booking.calendar_revision != revision:
                operation.status = "UNDER_REVIEW"
                operation.last_error = "The booking changed during calendar recovery."
            else:
                release_wallet_hold(db, info["user_id"], operation_key, expired=True)
                booking.calendar_revision = fence_revision
                operation.status = "FAILED"
                operation.last_error = "The service payment hold expired."
            operation.lease_token = None
            operation.lease_until = None
            db.commit()
        return
    if info["calendar_revision"] != revision:
        raise VoiceDenied("The appointment changed. The service update needs review.")
    merged = [*info["services"], *new_services]
    update_event(
        info["calendar_id"], info["event_id"], info["staff_id"],
        info["date"], info["time"], _visit_minutes(merged), _visit_title(merged),
        guest_email=info["guest_email"], expected_revision=revision,
        new_revision=revision + 1, operation_key=operation_key,
    )
    with SessionLocal() as db:
        lock_wallet(db, info["user_id"])
        operation = db.scalar(
            select(FinancialOperation)
            .where(FinancialOperation.operation_key == operation_key)
            .with_for_update()
        )
        if operation is None or operation.lease_token != token or operation.status != "PROCESSING":
            return
        booking = db.scalar(select(Booking).where(Booking.id == info["booking_id"]).with_for_update())
        if booking is None or booking.status != "confirmed" or booking.calendar_revision != revision:
            raise VoiceDenied("The appointment changed. The service update needs review.")
        if booking.total_paise is None:
            raise VoiceDenied("The booking total needs human review.")
        capture_wallet_hold(db, info["user_id"], operation_key)
        for item in new_services:
            db.add(BookingService(booking_id=booking.id, **item))
        booking.total_paise += info["payload"]["added_paise"]
        booking.calendar_revision = revision + 1
        operation.status = "COMPLETED"
        operation.last_error = None
        operation.lease_token = None
        operation.lease_until = None
        db.commit()


def _process_reschedule(operation_key: str, token: str, info: dict) -> None:
    from app.calendar.events import book_on_calendar
    from app.db.bookings import _visit_minutes, _visit_title

    payload = info["payload"]
    with SessionLocal() as db:
        destination = db.get(Slot, payload["new_slot_id"])
        if destination is None:
            raise VoiceDenied("The destination slot needs human review.")
        staff_id, date_value, time_value = destination.staff_id, destination.date, destination.time
    if (
        info["booking_status"] != "confirmed"
        or info["calendar_revision"] != payload["expected_revision"]
    ):
        raise VoiceDenied("The appointment changed while rescheduling.")
    created = book_on_calendar(
        staff_id, date_value, time_value,
        _visit_minutes(info["services"]), _visit_title(info["services"]),
        description=info["booking_code"], ignore_event_id=info["event_id"],
        guest_email=info["guest_email"], event_id=payload["event_id"],
    )
    with SessionLocal() as db:
        operation = db.scalar(
            select(FinancialOperation)
            .where(FinancialOperation.operation_key == operation_key)
            .with_for_update()
        )
        if operation is None or operation.lease_token != token or operation.status != "PROCESSING":
            return
        booking = db.scalar(select(Booking).where(Booking.id == info["booking_id"]).with_for_update())
        if (
            booking is None
            or booking.status != "confirmed"
            or booking.slot_id != payload["old_slot_id"]
            or booking.calendar_revision != payload["expected_revision"]
        ):
            raise VoiceDenied("The appointment changed while rescheduling.")
        slots = {
            slot_id: db.scalar(select(Slot).where(Slot.slot_id == slot_id).with_for_update())
            for slot_id in sorted({payload["old_slot_id"], payload["new_slot_id"]})
        }
        if slots[payload["new_slot_id"]] is None or slots[payload["new_slot_id"]].status != "booked":
            raise VoiceDenied("The destination slot needs human review.")
        old_calendar_id, old_event_id = booking.google_calendar_id, booking.google_event_id
        booking.slot_id = payload["new_slot_id"]
        booking.google_calendar_id = created["calendar_id"]
        booking.google_event_id = created["event_id"]
        booking.calendar_revision = 0
        db.add(
            FinancialOperation(
                operation_key=f"old-calendar-delete:{operation.id}",
                booking_id=booking.id,
                user_id=operation.user_id,
                kind="OLD_CALENDAR_DELETE",
                status="PENDING",
                amount_paise=0,
                payload={
                    "calendar_id": old_calendar_id,
                    "event_id": old_event_id,
                    "old_slot_id": payload["old_slot_id"],
                },
            )
        )
        operation.status = "COMPLETED"
        operation.last_error = None
        operation.lease_token = None
        operation.lease_until = None
        db.commit()


def _process_old_deletion(operation_key: str, token: str, info: dict) -> None:
    from app.calendar.events import delete_calendar_event

    payload = info["payload"]
    if not payload.get("calendar_id") or not payload.get("event_id"):
        raise VoiceDenied("The previous calendar event needs human review.")
    delete_calendar_event(payload["calendar_id"], payload["event_id"])
    with SessionLocal() as db:
        operation = db.scalar(
            select(FinancialOperation)
            .where(FinancialOperation.operation_key == operation_key)
            .with_for_update()
        )
        if operation is None or operation.lease_token != token or operation.status != "PROCESSING":
            return
        slot = db.scalar(
            select(Slot).where(Slot.slot_id == payload["old_slot_id"]).with_for_update()
        )
        in_use = db.scalar(
            select(Booking.id).where(
                Booking.slot_id == payload["old_slot_id"],
                Booking.status.in_(["confirmed", "pending"]),
            )
        )
        if slot and not in_use and slot.status == "booked":
            slot.status = "available"
        operation.status = "COMPLETED"
        operation.last_error = None
        operation.lease_token = None
        operation.lease_until = None
        db.commit()


def process_pending_operations() -> None:
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        user_ids = db.scalars(
            select(WalletHold.user_id).where(
                WalletHold.status == "ACTIVE",
                WalletHold.expires_at <= now,
            ).distinct()
        ).all()
    for user_id in user_ids:
        with SessionLocal() as db:
            lock_wallet(db, user_id)
            holds = db.scalars(
                select(WalletHold).where(
                    WalletHold.user_id == user_id,
                    WalletHold.status == "ACTIVE",
                    WalletHold.expires_at <= now,
                ).with_for_update()
            ).all()
            for hold in holds:
                hold.status = "EXPIRED"
            db.commit()
    with SessionLocal() as db:
        keys = db.scalars(
            select(FinancialOperation.operation_key)
            .where(
                FinancialOperation.kind.in_([
                    "BOOKING_CREATE", "SERVICE_ADD", "CALENDAR_DELETE",
                    "RESCHEDULE", "OLD_CALENDAR_DELETE",
                ]),
                or_(
                    FinancialOperation.status == "PENDING",
                    (FinancialOperation.status == "PROCESSING")
                    & (FinancialOperation.lease_until < now),
                ),
            )
            .order_by(FinancialOperation.id)
            .limit(20)
        ).all()
    for key in keys:
        process_operation(key)
