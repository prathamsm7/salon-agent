"""Wallet holds use the same locked ledger operations as bookings."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models_extras import WalletHold
from app.db.wallet import lock_wallet, release_wallet_hold as _release, reserve_wallet_funds


def create_wallet_hold(
    db: Session,
    user_id: int,
    booking_code: str,
    operation_key: str,
    amount_paise: int,
    hold_seconds: int,
) -> WalletHold:
    if hold_seconds <= 0:
        raise ValueError("The hold duration must be positive.")
    return reserve_wallet_funds(
        db, user_id, booking_code, operation_key, amount_paise,
        datetime.now(timezone.utc) + timedelta(seconds=hold_seconds),
    )


def find_wallet_hold(db: Session, user_id: int, operation_key: str) -> WalletHold | None:
    return db.scalar(
        select(WalletHold).where(
            WalletHold.operation_key == operation_key,
            WalletHold.user_id == user_id,
        )
    )


def release_wallet_hold(db: Session, user_id: int, operation_key: str) -> None:
    _release(db, user_id, operation_key)


def clean_expired_holds(db: Session, user_id: int) -> int:
    lock_wallet(db, user_id)
    holds = db.scalars(
        select(WalletHold).where(
            WalletHold.user_id == user_id,
            WalletHold.status == "ACTIVE",
            WalletHold.expires_at <= datetime.now(timezone.utc),
        ).with_for_update()
    ).all()
    for hold in holds:
        hold.status = "EXPIRED"
    return len(holds)
