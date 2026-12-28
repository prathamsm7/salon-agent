"""Stored salon-wallet balance and booking transactions."""

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.errors import VoiceDenied, WalletCreditConflict
from app.db.models import User, WalletTransaction
from app.db.session import SessionLocal


def wallet_balance(db: Session, user_id: int) -> int:
    """Return a customer's current balance in rupees."""
    amount = db.scalar(
        select(func.coalesce(func.sum(WalletTransaction.amount_inr), 0)).where(
            WalletTransaction.user_id == user_id
        )
    )
    return int(amount or 0)


def get_wallet_balance(user_id: int) -> int:
    with SessionLocal() as db:
        return wallet_balance(db, user_id)


def lock_wallet(db: Session, user_id: int) -> int:
    """Serialize wallet changes by locking the owning customer row."""
    user = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise VoiceDenied("This wallet was not found on the signed-in account.")
    return wallet_balance(db, user_id)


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


def charge_booking(
    db: Session,
    user_id: int,
    booking_code: str,
    amount_inr: int,
) -> None:
    if amount_inr <= 0:
        raise VoiceDenied("The booking total must be greater than zero.")
    existing = db.scalar(
        select(WalletTransaction).where(
            WalletTransaction.booking_code == booking_code,
            WalletTransaction.kind == "booking_charge",
        )
    )
    if existing:
        return
    available = wallet_balance(db, user_id)
    if available < amount_inr:
        raise VoiceDenied(
            f"The salon wallet has {available} rupees, but this booking costs "
            f"{amount_inr} rupees. Add funds before confirming."
        )
    db.add(
        WalletTransaction(
            user_id=user_id,
            booking_code=booking_code,
            kind="booking_charge",
            amount_inr=-amount_inr,
        )
    )


def refund_booking(db: Session, user_id: int, booking_code: str) -> int:
    """Return the charged amount to the wallet once; unpaid bookings return zero."""
    charge = db.scalar(
        select(WalletTransaction).where(
            WalletTransaction.user_id == user_id,
            WalletTransaction.booking_code == booking_code,
            WalletTransaction.kind == "booking_charge",
        )
    )
    if charge is None:
        return 0
    existing = db.scalar(
        select(WalletTransaction).where(
            WalletTransaction.user_id == user_id,
            WalletTransaction.booking_code == booking_code,
            WalletTransaction.kind == "booking_refund",
        )
    )
    if existing:
        return existing.amount_inr
    amount = -charge.amount_inr
    db.add(
        WalletTransaction(
            user_id=user_id,
            booking_code=booking_code,
            kind="booking_refund",
            amount_inr=amount,
        )
    )
    return amount


def booking_refund(user_id: int, booking_code: str) -> int | None:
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
            select(WalletTransaction.amount_inr).where(
                WalletTransaction.user_id == user_id,
                WalletTransaction.booking_code == booking_code,
                WalletTransaction.kind == "booking_refund",
            )
        )
        return int(refund) if refund is not None else 0
