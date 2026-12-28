from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.errors import VoiceDenied
from app.db.models_extras import WalletHold
from app.db.session import SessionLocal
from app.db.wallet import wallet_balance, lock_wallet
from app.db.wallet_hold import create_wallet_hold, find_wallet_hold, release_wallet_hold, clean_expired_holds


class WalletService:
    def __init__(self) -> None:
        pass

    def reserve_funds(self, user_id: int, booking_code: str, amount_inr: int, hold_seconds: int = 600) -> None:
        with SessionLocal() as db:
            lock_wallet(db, user_id)
            if find_wallet_hold(db, booking_code):
                raise VoiceDenied("A hold already exists for this booking.")
            hold = create_wallet_hold(db, user_id, booking_code, amount_inr, hold_seconds)
            if not hold:
                raise VoiceDenied("Failed to create wallet hold.")
            current_balance = wallet_balance(db, user_id)
            if current_balance < amount_inr:
                release_wallet_hold(db, booking_code)
                raise VoiceDenied("Insufficient wallet funds.")

    def release_funds(self, booking_code: str) -> int:
        with SessionLocal() as db:
            return release_wallet_hold(db, booking_code)

    def get_hold(self, booking_code: str) -> WalletHold | None:
        with SessionLocal() as db:
            return find_wallet_hold(db, booking_code)

    def clean_expired_holds(self) -> int:
        with SessionLocal() as db:
            return clean_expired_holds(db)
