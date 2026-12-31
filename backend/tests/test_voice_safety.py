import os
import unittest
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.services.policy.financial_policy import FinancialPolicy
from app.voice.appointments import extend_booked_services
from app.voice.dispatch import HANDLERS, dispatch
from app.voice.refunds import get_cancellation_policy


class PolicyResponseSafetyTests(unittest.TestCase):
    def test_policy_answer_is_plain_text_without_internal_details(self):
        generated = (
            "**Policy version:** 1.0\n"
            "- Cancel at least **12 hours** before for a full refund.\n"
            "Backend terms: use the configured percentage."
        )
        with patch(
            "app.voice.refunds.PolicyService.answer_policy",
            return_value=(FinancialPolicy("1.0", 50, 25, 10), generated),
        ):
            result = get_cancellation_policy(
                {"user_id": 4},
                question="When can I cancel for a full refund?",
            )

        self.assertEqual(
            result,
            "Cancel at least 12 hours before for a full refund.",
        )

    def test_tool_exceptions_do_not_reach_the_customer(self):
        def fail(_session: dict, **_params: object) -> str:
            raise RuntimeError("database password and internal query details")

        with (
            patch.dict(HANDLERS, {"failure_test": fail}),
            patch(
                "app.voice.dispatch.trace_tool_call",
                side_effect=lambda **kwargs: kwargs["execute"](),
            ),
        ):
            result = dispatch({"user_id": 4}, "failure_test")

        self.assertNotIn("password", result)
        self.assertNotIn("query", result)
        self.assertIn("technical details", result)


class ExistingBookingServiceUpdateTests(unittest.TestCase):
    def test_adding_a_service_withdraws_an_unconfirmed_cancellation(self):
        current = {
            "active": True,
            "booking_id": "BOOK-TEST",
            "date": "2099-01-03",
            "time": "6:00 PM",
            "staff_name": "Neha",
            "services": [],
            "total_paise": 100_000,
            "paid_paise": 50_000,
            "policy_version": "1.0",
            "booking_payment_percent": 50,
            "late_refund_percent": 25,
            "hold_ttl_minutes": 10,
            "calendar_revision": 2,
        }
        service = {
            "service_id": "S-TEST",
            "name": "Basic Pedicure",
            "price_inr": 850,
            "duration_min": 60,
        }
        session = {
            "user_id": 4,
            "booking_id": "BOOK-TEST",
            "pending_cancel_id": "BOOK-TEST",
        }

        with (
            patch(
                "app.voice.appointments.booking_for_user",
                return_value=current,
            ),
            patch(
                "app.voice.appointments._catalog",
                return_value={"S-TEST": service},
            ),
            patch.dict(
                "app.voice.appointments.SERVICES_BY_ID",
                {"S-TEST": service},
                clear=False,
            ),
            patch(
                "app.voice.appointments.withdraw_cancellation",
                return_value=True,
            ) as withdraw,
        ):
            result = extend_booked_services(
                session,
                service_ids=["S-TEST"],
                confirmed=False,
            )

        withdraw.assert_called_once_with(4, "BOOK-TEST")
        self.assertIsNone(session["pending_cancel_id"])
        self.assertIn("Ask whether to confirm this exact change.", result)
        self.assertIn("S-TEST", str(session["pending_service_add"]))


if __name__ == "__main__":
    unittest.main()
