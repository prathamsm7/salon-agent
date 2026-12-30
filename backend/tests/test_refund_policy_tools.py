import os
import unittest
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.voice.refunds import get_cancellation_policy


class RefundPolicyToolTests(unittest.TestCase):
    def test_policy_answer_uses_configured_percentage_without_promising_refund(self):
        settings = {
            "POLICY_VERSION": "1.0",
            "BOOKING_PAYMENT_PERCENT": "50",
            "LATE_CANCELLATION_REFUND_PERCENT": "30",
            "CANCELLATION_CUTOFF_HOURS": "12",
            "RESCHEDULE_CUTOFF_HOURS": "12",
            "WALLET_HOLD_TTL_MINUTES": "10",
        }
        with patch.dict(os.environ, settings, clear=True):
            result = get_cancellation_policy({"user_id": 1})
        self.assertIn("30 percent", result)
        self.assertIn("at least 12 hours", result)
        self.assertIn("does not yet enforce", result)
        self.assertIn("do not promise a refund amount", result)

    def test_missing_configuration_does_not_invent_policy(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                get_cancellation_policy({"user_id": 1}),
                "The cancellation policy is not available right now.",
            )

    def test_policy_requires_signed_in_customer(self):
        self.assertIn("Sign in", get_cancellation_policy({}))


if __name__ == "__main__":
    unittest.main()
