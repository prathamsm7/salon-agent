"""Stored salon-wallet balance and booking transactions."""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.errors import VoiceDenied, WalletCreditConflict
from app.db.models import User, WalletTransaction
from app.db.models_extras import WalletHold
from app.db.session import SessionLocal

WELCOME_CREDIT_INR = 1000


def wallet_balance(db: Session, user_id: int) -> Decimal:
    """Return a customer's current balance in rupees."""
    amount = db.scalar(
        select(func.coalesce(func.sum(WalletTransaction.amount_inr), 0)).where(
            WalletTransaction.user_id == user_id
        )
    )
    return Decimal(amount or 0)


def get_wallet_balance(user_id: int) -> Decimal:
    with SessionLocal() as db:
        return wallet_balance(db, user_id)


def has_available_wallet_funds(user_id: int, amount_paise: int) -> bool:
    """Check a wallet-backed payment without exposing the stored balance."""
    if type(amount_paise) is not int or amount_paise <= 0:
        raise ValueError("The required payment must be a positive number of paise.")
    with SessionLocal() as db:
        available = lock_wallet(db, user_id)
        return available >= Decimal(amount_paise) / 100


def lock_wallet(db: Session, user_id: int) -> Decimal:
    """Serialize wallet changes by locking the owning customer row."""
    user = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise VoiceDenied("This wallet was not found on the signed-in account.")
    holds = db.scalar(
        select(func.coalesce(func.sum(WalletHold.amount_inr), 0)).where(
            WalletHold.user_id == user_id,
            WalletHold.status == "ACTIVE",
            WalletHold.expires_at > datetime.now(timezone.utc),
        )
    )
    return wallet_balance(db, user_id) - Decimal(holds or 0)


def _credit_result(
    db: Session,
    transaction: WalletTransaction,
    duplicate: bool,
) -> dict:
    return {
        "transaction_id": transaction.id,
        "credited_inr": transaction.amount_inr,
        "balance_inr": wallet_balance(db, transaction.user_id),
        "duplicate": duplicate,
    }


def credit_wallet(user_id: int, amount_inr: int, reference: str) -> dict:
    """Credit a wallet once for a manually supplied transaction reference."""
    reference = reference.strip()
    if amount_inr <= 0 or not reference:
        raise ValueError("A positive amount and transaction reference are required.")

    with SessionLocal() as db:
        lock_wallet(db, user_id)
        transaction = db.scalar(
            select(WalletTransaction).where(WalletTransaction.reference == reference)
        )
        if transaction:
            if (
                transaction.user_id != user_id
                or transaction.kind != "admin_credit"
                or transaction.amount_inr != amount_inr
            ):
                raise WalletCreditConflict(
                    "This reference was already used for a different wallet credit."
                )
            return _credit_result(db, transaction, duplicate=True)

        transaction = WalletTransaction(
            user_id=user_id,
            reference=reference,
            kind="admin_credit",
            amount_inr=amount_inr,
        )
        db.add(transaction)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            transaction = db.scalar(
                select(WalletTransaction).where(
                    WalletTransaction.reference == reference
                )
            )
            if (
                transaction is None
                or transaction.user_id != user_id
                or transaction.kind != "admin_credit"
                or transaction.amount_inr != amount_inr
            ):
                raise WalletCreditConflict(
                    "This reference was already used for a different wallet credit."
                )
            return _credit_result(db, transaction, duplicate=True)
        return _credit_result(db, transaction, duplicate=False)


def ensure_welcome_credit(db: Session, user_id: int) -> bool:
    """Credit a new account once without committing the caller's login transaction."""
    user = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise VoiceDenied("The user could not be loaded for the welcome credit.")
    reference = f"welcome-credit:v1:{user_id}"
    transaction = db.scalar(
        select(WalletTransaction).where(WalletTransaction.reference == reference)
    )
    if transaction is not None:
        if (
            transaction.user_id != user_id
            or transaction.kind != "welcome_credit"
            or transaction.amount_inr != WELCOME_CREDIT_INR
        ):
            raise WalletCreditConflict(
                "The welcome credit reference conflicts with another transaction."
            )
        return False
    db.add(
        WalletTransaction(
            user_id=user_id,
            reference=reference,
            kind="welcome_credit",
            amount_inr=WELCOME_CREDIT_INR,
        )
    )
    db.flush()
    return True


def charge_booking(
    db: Session,
    user_id: int,
    booking_code: str,
    amount_inr: Decimal,
    reference: str | None = None,
) -> None:
    if amount_inr <= 0:
        raise VoiceDenied("The booking total must be greater than zero.")
    reference = reference or f"booking:{booking_code}"
    existing = db.scalar(
        select(WalletTransaction).where(
            WalletTransaction.reference == reference,
        )
    )
    if existing:
        if (
            existing.user_id != user_id
            or existing.booking_code != booking_code
            or existing.kind != "booking_charge"
            or existing.amount_inr != -amount_inr
        ):
            raise VoiceDenied("The payment reference conflicts with another transaction.")
        return
    available = lock_wallet(db, user_id)
    if available < amount_inr:
        raise VoiceDenied("INSUFFICIENT_FUNDS: Add funds before confirming.")
    db.add(
        WalletTransaction(
            user_id=user_id,
            booking_code=booking_code,
            reference=reference,
            kind="booking_charge",
            amount_inr=-amount_inr,
        )
    )


def booking_payment_totals(db: Session, user_id: int, booking_code: str) -> tuple[int, int]:
    """Return captured charges and completed refunds in paise."""
    rows = db.execute(
        select(WalletTransaction.kind, func.sum(WalletTransaction.amount_inr))
        .where(
            WalletTransaction.user_id == user_id,
            WalletTransaction.booking_code == booking_code,
            WalletTransaction.kind.in_(["booking_charge", "booking_refund"]),
        )
        .group_by(WalletTransaction.kind)
    ).all()
    totals = {kind: Decimal(amount or 0) for kind, amount in rows}
    captured = -totals.get("booking_charge", Decimal(0))
    refunded = totals.get("booking_refund", Decimal(0))
    return int(captured * 100), int(refunded * 100)


def reserve_wallet_funds(
    db: Session,
    user_id: int,
    booking_code: str,
    operation_key: str,
    amount_paise: int,
    expires_at: datetime,
) -> WalletHold:
    if amount_paise <= 0:
        raise VoiceDenied("The booking payment must be positive.")
    available = lock_wallet(db, user_id)
    existing = db.scalar(select(WalletHold).where(WalletHold.operation_key == operation_key))
    amount = Decimal(amount_paise) / 100
    if existing is not None:
        if (
            existing.user_id != user_id
            or existing.booking_code != booking_code
            or existing.amount_inr != amount
            or existing.status != "ACTIVE"
            or existing.expires_at is None
            or existing.expires_at <= datetime.now(timezone.utc)
        ):
            raise VoiceDenied("The payment hold conflicts with an existing operation.")
        return existing
    if available < amount:
        raise VoiceDenied("INSUFFICIENT_FUNDS: Add funds before confirming.")
    hold = WalletHold(
        user_id=user_id,
        booking_code=booking_code,
        operation_key=operation_key,
        amount_inr=amount,
        status="ACTIVE",
        expires_at=expires_at,
    )
    db.add(hold)
    db.flush()
    return hold


def capture_wallet_hold(db: Session, user_id: int, operation_key: str) -> None:
    lock_wallet(db, user_id)
    hold = db.scalar(
        select(WalletHold).where(WalletHold.operation_key == operation_key).with_for_update()
    )
    if hold is None or hold.user_id != user_id:
        raise VoiceDenied("The booking payment hold was not found.")
    if hold.status == "CAPTURED":
        entry = db.scalar(
            select(WalletTransaction).where(WalletTransaction.reference == operation_key)
        )
        if (
            entry is None
            or entry.user_id != user_id
            or entry.booking_code != hold.booking_code
            or entry.kind != "booking_charge"
            or entry.amount_inr != -hold.amount_inr
        ):
            raise VoiceDenied("The captured payment needs human review.")
        return
    if (
        hold.status != "ACTIVE"
        or hold.expires_at is None
        or hold.expires_at <= datetime.now(timezone.utc)
    ):
        raise VoiceDenied("The booking payment hold has expired.")
    db.add(
        WalletTransaction(
            user_id=user_id,
            booking_code=hold.booking_code,
            reference=operation_key,
            kind="booking_charge",
            amount_inr=-hold.amount_inr,
        )
    )
    db.flush()
    hold.status = "CAPTURED"
    db.flush()


def release_wallet_hold(db: Session, user_id: int, operation_key: str, *, expired: bool = False) -> None:
    lock_wallet(db, user_id)
    hold = db.scalar(
        select(WalletHold).where(WalletHold.operation_key == operation_key).with_for_update()
    )
    if hold is None or hold.user_id != user_id:
        raise VoiceDenied("The booking payment hold was not found.")
    if hold.status == "ACTIVE":
        hold.status = "EXPIRED" if expired else "RELEASED"
    elif hold.status not in {"RELEASED", "EXPIRED"}:
        raise VoiceDenied("A captured payment cannot be released as a hold.")


def refund_booking(
    db: Session,
    user_id: int,
    booking_code: str,
    amount_paise: int,
    reference: str,
) -> Decimal:
    """Credit a policy-approved amount once, without exceeding captured funds."""
    lock_wallet(db, user_id)
    existing = db.scalar(
        select(WalletTransaction).where(
            WalletTransaction.reference == reference,
        )
    )
    if existing:
        if (
            existing.user_id != user_id
            or existing.booking_code != booking_code
            or existing.kind != "booking_refund"
            or existing.amount_inr != Decimal(amount_paise) / 100
        ):
            raise VoiceDenied("The refund reference conflicts with another transaction.")
        return existing.amount_inr
    from app.db.bookings import _booking_policy
    from app.db.models import Booking, CancellationRequest
    from app.salon_time import slot_start

    booking = db.scalar(
        select(Booking)
        .where(Booking.user_id == user_id, Booking.code == booking_code)
        .with_for_update()
    )
    if booking is None:
        raise VoiceDenied("The appointment was not found on this account.")
    request = db.scalar(
        select(CancellationRequest)
        .where(
            CancellationRequest.booking_id == booking.id,
            CancellationRequest.user_id == user_id,
        )
        .with_for_update()
    )
    if (
        request is None
        or request.status != "REQUESTED"
        or request.eligible_paise != amount_paise
        or reference != f"refund:{booking.id}:{request.id}"
        or request.appointment_start is None
        or booking.status != "confirmed"
        or booking.slot is None
        or slot_start(booking.slot.date, booking.slot.time) != request.appointment_start
    ):
        raise VoiceDenied("The refund has not been authorized by a cancellation request.")
    captured, refunded = booking_payment_totals(db, user_id, booking_code)
    if (
        captured != request.captured_paise
        or refunded != request.refunded_paise
        or amount_paise < 0
        or amount_paise > captured - refunded
    ):
        raise VoiceDenied("The requested refund exceeds the captured amount.")
    try:
        eligible = _booking_policy(booking).cancellation_refund(
            captured, refunded, request.appointment_start, request.requested_at
        )
    except ValueError as exc:
        raise VoiceDenied("The refund policy needs human review.") from exc
    if eligible != amount_paise:
        raise VoiceDenied("The refund does not match the accepted policy.")
    if amount_paise == 0:
        return Decimal(0)
    amount = Decimal(amount_paise) / 100
    db.add(
        WalletTransaction(
            user_id=user_id,
            booking_code=booking_code,
            reference=reference,
            kind="booking_refund",
            amount_inr=amount,
        )
    )
    db.flush()
    return amount


def booking_refund(user_id: int, booking_code: str) -> Decimal | None:
    """Return the saved refund amount, or None when this account has no such booking."""
    from app.db.models import Booking

    with SessionLocal() as db:
        booking = db.scalar(
            select(Booking.id).where(
                Booking.user_id == user_id,
                Booking.code == booking_code,
            )
        )
        if booking is None:
            return None
        refund = db.scalar(
            select(func.coalesce(func.sum(WalletTransaction.amount_inr), 0)).where(
                WalletTransaction.user_id == user_id,
                WalletTransaction.booking_code == booking_code,
                WalletTransaction.kind == "booking_refund",
            )
        )
        return Decimal(refund or 0)
