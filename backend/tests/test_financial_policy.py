import os
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch

from app.services.policy.financial_policy import FinancialPolicy, PolicyConfigurationError
from app.db.bookings import refund_requires_approval


class FinancialPolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = FinancialPolicy("1.0", 50, 25, 10)
        self.start = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)

    def test_booking_payment_and_remaining_for_configured_percentages(self):
        for percent, payment in ((1, 101), (50, 5050), (100, 10100)):
            with self.subTest(percent=percent):
                policy = FinancialPolicy("1.0", percent, 25, 10)
                self.assertEqual(policy.booking_payment(10100), payment)
        self.assertEqual(self.policy.booking_payment(101), 51)

    def test_exact_cutoff_is_full_refund_of_net_paid(self):
        for delta in (timedelta(hours=13), timedelta(hours=12)):
            with self.subTest(delta=delta):
                self.assertEqual(
                    self.policy.cancellation_refund(10001, 1000, self.start, self.start - delta),
                    9001,
                )

    def test_late_refund_floors_fractional_paise(self):
        self.assertEqual(
            self.policy.cancellation_refund(10001, 1000, self.start, self.start - timedelta(hours=1)),
            2250,
        )

    def test_refund_approval_limit_includes_exactly_500_rupees(self):
        self.assertFalse(refund_requires_approval(50_000))
        self.assertTrue(refund_requires_approval(50_001))

    def test_started_appointment_requires_review_but_salon_cancellation_refunds(self):
        self.assertIsNone(self.policy.cancellation_refund(10000, 0, self.start, self.start))
        self.assertEqual(
            self.policy.cancellation_refund(
                10000, 2000, self.start, self.start, salon_cancelled=True
            ),
            8000,
        )

    def test_inconsistent_payments_and_naive_datetimes_are_rejected(self):
        with self.assertRaises(ValueError):
            self.policy.cancellation_refund(100, 101, self.start, self.start)
        fractional_paise: Any = 100.5
        with self.assertRaises(ValueError):
            self.policy.cancellation_refund(fractional_paise, 0, self.start, self.start)
        with self.assertRaises(ValueError):
            self.policy.cancellation_refund(100, 0, self.start.replace(tzinfo=None), self.start)

    def test_required_configuration_is_validated(self):
        values = {
            "POLICY_VERSION": "1.0",
            "BOOKING_PAYMENT_PERCENT": "50",
            "LATE_CANCELLATION_REFUND_PERCENT": "25",
            "CANCELLATION_CUTOFF_HOURS": "12",
            "RESCHEDULE_CUTOFF_HOURS": "12",
            "WALLET_HOLD_TTL_MINUTES": "10",
        }
        with patch.dict(os.environ, values, clear=True):
            self.assertEqual(FinancialPolicy.configured(), self.policy)
            for name, value in (
                ("POLICY_VERSION", ""),
                ("BOOKING_PAYMENT_PERCENT", "0"),
                ("LATE_CANCELLATION_REFUND_PERCENT", "100"),
                ("CANCELLATION_CUTOFF_HOURS", "11"),
                ("WALLET_HOLD_TTL_MINUTES", "0"),
            ):
                with self.subTest(name=name), patch.dict(os.environ, {name: value}):
                    with self.assertRaises(PolicyConfigurationError):
                        FinancialPolicy.configured()


if __name__ == "__main__":
    unittest.main()
