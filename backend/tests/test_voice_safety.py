import os
import unittest
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.db.bookings import add_services_to_booking
from app.db.errors import VoiceDenied
from app.services.policy.financial_policy import FinancialPolicy
from app.voice.deepgram_session import tool_activity_message
from app.voice.appointments import (
    _format_saved,
    cancel_appointment,
    extend_booked_services,
    read_booking,
)
from app.voice.dispatch import HANDLERS, _add_services, dispatch
from app.voice.refunds import get_cancellation_policy, get_refund_quote


class PolicyResponseSafetyTests(unittest.TestCase):
    def test_large_refund_quote_mentions_approval_without_cancel_offer(self):
        with patch(
            "app.voice.refunds.preview_refund",
            return_value={
                "refund_paise": 70_000,
                "requires_approval": True,
                "policy_version": "1.0",
            },
        ):
            result = get_refund_quote(
                {"user_id": 4, "booking_id": "BOOK-TEST"},
            )

        self.assertIn("700.00 rupees", result)
        self.assertIn("Refunds above 500 rupees require salon approval", result)
        self.assertIn("Nothing has been cancelled", result)

    def test_large_refund_cancellation_uses_positive_review_message(self):
        current = {
            "booking_id": "BOOK-TEST",
            "stored_status": "confirmed",
            "staff_name": "Neha",
            "time": "6:00 PM",
            "date": "2027-01-03",
            "services": [{"name": "Hair Styling"}],
        }
        with (
            patch("app.voice.appointments.booking_for_user", return_value=current),
            patch(
                "app.voice.appointments.prepare_cancellation",
                return_value={
                    "status": "UNDER_REVIEW",
                    "refund_paise": 70_000,
                    "reason": "Refund approval required because the amount exceeds 500 rupees.",
                },
            ),
        ):
            result = cancel_appointment(
                {"user_id": 4},
                booking_id="BOOK-TEST",
            )

        self.assertIn("qualifies for an estimated refund of 700.00 rupees", result)
        self.assertIn("sent for review", result)
        self.assertIn("appointment remains confirmed for now", result)
        self.assertIn("only after the salon accepts the cancellation", result)
    def test_tool_activity_messages_are_customer_safe(self):
        self.assertEqual(
            tool_activity_message("check_availability"),
            "Checking the salon calendar",
        )
        self.assertEqual(
            tool_activity_message("get_refund_quote"),
            "Checking your refund estimate",
        )
        self.assertIsNone(tool_activity_message("unknown_internal_handler"))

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
    def test_existing_booking_service_addition_is_disabled_by_default(self):
        session = {
            "booking_id": "BOOK-TEST",
            "booking_status": "confirmed",
            "pending_service_add": {"terms": "stale"},
            "service_operation_key": "service:stale",
        }
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "app.voice.dispatch.extend_booked_services"
            ) as extend,
        ):
            result = _add_services(
                session,
                service_ids=["S-TEST"],
                booking_id="BOOK-TEST",
                confirmed=True,
            )

        extend.assert_not_called()
        self.assertIsNone(session["pending_service_add"])
        self.assertIsNone(session["service_operation_key"])
        self.assertIn("cannot be added to an existing appointment", result)
        self.assertIn("remains unchanged", result)

    def test_database_blocks_disabled_service_add_before_opening_a_session(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("app.db.bookings.SessionLocal") as session_factory,
        ):
            with self.assertRaisesRegex(
                VoiceDenied,
                "cannot be added to an existing appointment",
            ):
                add_services_to_booking(
                    4,
                    "BOOK-TEST",
                    [{"service_id": "S-TEST"}],
                    "service:test",
                    1,
                    35_000,
                    210_000,
                )

        session_factory.assert_not_called()

    def test_saved_booking_list_includes_financial_details(self):
        result = _format_saved(
            [
                {
                    "booking_id": "BOOK-TEST",
                    "staff_name": "Neha",
                    "time": "6:00 PM",
                    "date": "2027-01-03",
                    "status": "confirmed",
                    "stored_status": "confirmed",
                    "services": [
                        {"name": "Head Massage"},
                        {"name": "Women's Hair Styling"},
                    ],
                    "total_paise": 140_000,
                    "paid_paise": 70_000,
                }
            ],
            "Upcoming",
        )

        self.assertIn("Total: 1400.00 rupees.", result)
        self.assertIn("Paid: 700.00 rupees.", result)
        self.assertIn("Remaining at the salon: 700.00 rupees.", result)

    def test_read_booking_returns_stored_total_paid_and_remaining(self):
        current = {
            "booking_id": "BOOK-TEST",
            "staff_name": "Neha",
            "time": "6:00 PM",
            "date": "2027-01-03",
            "status": "confirmed",
            "services": [
                {
                    "service_id": "S036",
                    "name": "Head Massage",
                    "price_inr": 500,
                    "duration_min": 30,
                },
                {
                    "service_id": "S011",
                    "name": "Women's Hair Styling",
                    "price_inr": 900,
                    "duration_min": 60,
                },
            ],
            "total_paise": 140_000,
            "paid_paise": 70_000,
        }
        session = {
            "user_id": 4,
            "booking_id": "BOOK-TEST",
        }

        with patch("app.voice.appointments.booking_for_user", return_value=current):
            result = read_booking(session)

        self.assertIn("Total: 1400.00 rupees.", result)
        self.assertIn("Paid: 700.00 rupees.", result)
        self.assertIn("Remaining at the salon: 700.00 rupees.", result)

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
                "app.db.bookings.ALLOW_EXISTING_BOOKING_SERVICE_ADDITIONS",
                True,
            ),
            patch(
                "app.voice.dispatch.ALLOW_EXISTING_BOOKING_SERVICE_ADDITIONS",
                True,
            ),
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
