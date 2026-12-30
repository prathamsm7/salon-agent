"""Transactional wallet-hold operations for backend workflows."""

from app.db.models_extras import WalletHold
from app.db.session import SessionLocal
from app.db.wallet_hold import (
    clean_expired_holds,
    create_wallet_hold,
    find_wallet_hold,
    release_wallet_hold,
)


class WalletService:
    def reserve_funds(
        self,
        user_id: int,
        booking_code: str,
        operation_key: str,
        amount_paise: int,
        hold_seconds: int,
    ) -> None:
        with SessionLocal() as db:
            create_wallet_hold(db, user_id, booking_code, operation_key, amount_paise, hold_seconds)
            db.commit()

    def release_funds(self, user_id: int, operation_key: str) -> None:
        with SessionLocal() as db:
            release_wallet_hold(db, user_id, operation_key)
            db.commit()

    def get_hold(self, user_id: int, operation_key: str) -> WalletHold | None:
        with SessionLocal() as db:
            return find_wallet_hold(db, user_id, operation_key)

    def clean_expired_holds(self, user_id: int) -> int:
        with SessionLocal() as db:
            count = clean_expired_holds(db, user_id)
            db.commit()
            return count
