from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models_extras import WalletHold
from app.db.session import SessionLocal


def create_wallet_hold(db: Session, user_id: int, booking_code: str, amount_inr: int, hold_seconds: int = 600) -> WalletHold | None:
    now = datetime.utcnow()
    expires = now + timedelta(seconds=hold_seconds)
    existing = db.scalar(
        select(WalletHold).where(WalletHold.booking_code == booking_code)
    )
    if existing:
        return None
    hold = WalletHold(
        user_id=user_id,
        booking_code=booking_code,
        amount_inr=amount_inr,
        expires_at=expires,
    )
    db.add(hold)
    db.flush()
    return hold


def release_wallet_hold(db: Session, booking_code: str) -> int:
    hold = db.scalar(
        select(WalletHold).where(WalletHold.booking_code == booking_code)
    )
    if hold is None:
        return 0
    amount = hold.amount_inr
    db.delete(hold)
    db.flush()
    return amount


def find_wallet_hold(db: Session, booking_code: str) -> WalletHold | None:
    return db.scalar(select(WalletHold).where(WalletHold.booking_code == booking_code))


def clean_expired_holds(db: Session) -> int:
    now = datetime.utcnow()
    expired = db.query(WalletHold).filter(WalletHold.expires_at < now).all()
    count = len(expired)
    for hold in expired:
        db.delete(hold)
    db.flush()
    return count

