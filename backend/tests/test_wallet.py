import os
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from fastapi import HTTPException

from app.api.wallet import WalletCreditRequest, wallet_credit
from app.db.errors import VoiceDenied, WalletCreditConflict
from app.db.models import User, WalletTransaction
from app.db.wallet import charge_booking, credit_wallet, refund_booking, wallet_balance
from app.voice.appointments import book_appointment


class WalletTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        User.__table__.create(self.engine)
        WalletTransaction.__table__.create(self.engine)
        with Session(self.engine) as db:
            db.add(User(name="Tara", email="tara@example.com", phone=None))
            db.commit()
        self.db = Session(self.engine)
        self.user_id = 1

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_booking_charge_and_refund_update_wallet_once(self):
        self.db.add(
            WalletTransaction(
                user_id=self.user_id,
                kind="wallet_credit",
                amount_inr=2000,
            )
        )
        self.db.commit()

        charge_booking(self.db, self.user_id, "BOOK-1", 1200)
        self.assertEqual(wallet_balance(self.db, self.user_id), 800)

        self.assertEqual(refund_booking(self.db, self.user_id, "BOOK-1"), 1200)
        self.assertEqual(refund_booking(self.db, self.user_id, "BOOK-1"), 1200)
        self.assertEqual(wallet_balance(self.db, self.user_id), 2000)

    def test_booking_charge_rejects_insufficient_balance(self):
        with self.assertRaisesRegex(VoiceDenied, "Add funds before confirming"):
            charge_booking(self.db, self.user_id, "BOOK-2", 1000)
        self.assertEqual(wallet_balance(self.db, self.user_id), 0)

    def test_manual_wallet_credit_is_idempotent_by_reference(self):
        with patch(
            "app.db.wallet.SessionLocal",
            side_effect=lambda: Session(self.engine),
        ):
            first = credit_wallet(self.user_id, 500, "manual-credit-1")
            retry = credit_wallet(self.user_id, 500, "manual-credit-1")

            self.assertFalse(first["duplicate"])
            self.assertTrue(retry["duplicate"])
            self.assertEqual(first["transaction_id"], retry["transaction_id"])
            self.assertEqual(retry["balance_inr"], 500)
            with self.assertRaises(WalletCreditConflict):
                credit_wallet(self.user_id, 700, "manual-credit-1")

        self.assertEqual(wallet_balance(self.db, self.user_id), 500)

    def test_manual_credit_endpoint_requires_admin_token(self):
        request = WalletCreditRequest(
            user_id=self.user_id,
            amount_inr=500,
            reference="manual-credit-2",
        )
        with patch.dict(os.environ, {"WALLET_ADMIN_TOKEN": "secret"}):
            with self.assertRaises(HTTPException) as raised:
                wallet_credit(request, admin_token="wrong")
        self.assertEqual(raised.exception.status_code, 401)

        with (
            patch.dict(os.environ, {"WALLET_ADMIN_TOKEN": "secret"}),
            patch(
                "app.api.wallet.credit_wallet",
                return_value={"balance_inr": 500, "duplicate": False},
            ) as credit,
        ):
            result = wallet_credit(request, admin_token="secret")
        credit.assert_called_once_with(self.user_id, 500, "manual-credit-2")
        self.assertEqual(result["balance_inr"], 500)

    def test_booking_requires_wallet_balance_and_quotes_payment(self):
        session = {
            "user_id": self.user_id,
            "selected_services": [{"service_id": "service-1"}],
            "available_slots": [
                {
                    "slot_id": "slot-1",
                    "staff_name": "Asha",
                    "time": "10:00 AM",
                    "date": "2026-12-29",
                }
            ],
        }
        catalog = {
            "service-1": {
                "service_id": "service-1",
                "name": "Haircut",
                "price_inr": 500,
                "duration_min": 30,
            }
        }
        with (
            patch("app.voice.appointments.SERVICES_BY_ID", catalog),
            patch("app.voice.appointments.get_wallet_balance", return_value=700),
        ):
            result = book_appointment(session, slot_id="slot-1")

        self.assertIn("Total: 500 rupees", result)
        self.assertIn("paid from the salon wallet after confirmation", result)

        with (
            patch("app.voice.appointments.SERVICES_BY_ID", catalog),
            patch("app.voice.appointments.get_wallet_balance", return_value=100),
        ):
            result = book_appointment(session, slot_id="slot-1")

        self.assertIn("Add funds before confirming", result)
        self.assertIsNone(session.get("pending_slot_id"))


if __name__ == "__main__":
    unittest.main()
