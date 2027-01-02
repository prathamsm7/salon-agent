import os
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from fastapi import HTTPException

from app.api.admin import approve_refund
from app.api.wallet import WalletCreditRequest, wallet_credit
from app.db.errors import VoiceDenied, WalletCreditConflict
from app.db.models import User, WalletTransaction
from app.db.models_extras import WalletHold
from app.db.wallet import (
    charge_booking,
    credit_wallet,
    ensure_welcome_credit,
    wallet_balance,
)
from app.voice.appointments import book_appointment


class WalletTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        User.__table__.create(self.engine)
        WalletTransaction.__table__.create(self.engine)
        WalletHold.__table__.create(self.engine)
        with Session(self.engine) as db:
            db.add(User(name="Tara", email="tara@example.com", phone=None))
            db.commit()
        self.db = Session(self.engine)
        self.user_id = 1

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_booking_charge_updates_wallet(self):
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

    def test_booking_charge_rejects_insufficient_balance(self):
        with self.assertRaisesRegex(VoiceDenied, "Add funds before confirming"):
            charge_booking(self.db, self.user_id, "BOOK-2", 1000)
        self.assertEqual(wallet_balance(self.db, self.user_id), 0)

    def test_welcome_credit_is_added_once(self):
        self.assertTrue(ensure_welcome_credit(self.db, self.user_id))
        self.db.commit()
        self.assertFalse(ensure_welcome_credit(self.db, self.user_id))
        self.db.commit()

        self.assertEqual(wallet_balance(self.db, self.user_id), 1000)
        transactions = self.db.query(WalletTransaction).all()
        self.assertEqual(len(transactions), 1)
        self.assertEqual(transactions[0].kind, "welcome_credit")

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

    def test_refund_approval_endpoint_requires_admin_token(self):
        with patch.dict(os.environ, {"WALLET_ADMIN_TOKEN": "secret"}):
            with self.assertRaises(HTTPException) as raised:
                approve_refund("BOOK-TEST", admin_token="wrong")
        self.assertEqual(raised.exception.status_code, 401)

        with (
            patch.dict(os.environ, {"WALLET_ADMIN_TOKEN": "secret"}),
            patch(
                "app.api.admin.approve_cancellation_review",
                return_value={
                    "booking_id": "BOOK-TEST",
                    "status": "cancelled",
                    "wallet_refund_paise": 70_000,
                },
            ) as approve,
        ):
            result = approve_refund("BOOK-TEST", admin_token="secret")

        approve.assert_called_once_with("BOOK-TEST")
        self.assertEqual(result["refund_paise"], 70_000)
        self.assertEqual(result["wallet_refund_inr"], "700.00")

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
        with patch("app.voice.appointments.SERVICES_BY_ID", catalog):
            result = book_appointment(session, slot_id="slot-1")

        self.assertIn("Total: 500 rupees", result)
        self.assertIn("Booking payment:", result)

        with (
            patch("app.voice.appointments.SERVICES_BY_ID", catalog),
            patch(
                "app.voice.appointments.confirm_booking",
                side_effect=VoiceDenied("INSUFFICIENT_FUNDS: Add funds before confirming."),
            ),
        ):
            result = book_appointment(session, slot_id="slot-1", confirmed=True)

        self.assertIn("Add funds before confirming", result)


if __name__ == "__main__":
    unittest.main()
