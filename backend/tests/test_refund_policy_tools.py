import os
import unittest
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.voice.refunds import get_cancellation_policy


class RefundPolicyToolTests(unittest.TestCase):
    def test_policy_answer_uses_configured_percentage_without_promising_refund(self):
        answer = (
            "You receive a full refund when you cancel at least 12 hours before. "
            "Less than 12 hours before, the configured refund is 30 percent."
        )
        with patch(
            "app.voice.refunds.PolicyService.answer_policy",
            return_value=(object(), answer),
        ):
            result = get_cancellation_policy({"user_id": 1})
        self.assertIn("30 percent", result)
        self.assertIn("at least 12 hours", result)
        self.assertNotIn("Policy version", result)

    def test_missing_configuration_does_not_invent_policy(self):
        with patch(
            "app.voice.refunds.PolicyService.answer_policy",
            side_effect=RuntimeError("missing configuration"),
        ):
            self.assertEqual(
                get_cancellation_policy({"user_id": 1}),
                "The policy is not available right now. Please try again later.",
            )

    def test_policy_requires_signed_in_customer(self):
        self.assertIn("Sign in", get_cancellation_policy({}))


if __name__ == "__main__":
    unittest.main()
