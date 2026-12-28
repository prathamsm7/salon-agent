from typing import Optional
from datetime import datetime

from app.services.policy.policy_vector import PolicyVector


class PolicyService:
    def __init__(self) -> None:
        self.vector = PolicyVector()

    def retrieve_booking_policy(self, description: str) -> Optional[dict]:
        return self.vector.query_policy(description)

    def check_cancellation_eligibility(self, booking_date: datetime, now: datetime) -> bool:
        # For now, fall back to a direct time check; later replace with vector policy check.
        cutoff_seconds = 12 * 3600
        seconds_remaining = (booking_date - now).total_seconds()
        return seconds_remaining > cutoff_seconds

    def determine_refund_amount(self, booking_date: datetime, now: datetime, total_amount: int) -> int:
        # For now, simple full refund cutoff logic; later use vector policies for partial rules.
        cutoff_seconds = 12 * 3600
        seconds_remaining = (booking_date - now).total_seconds()
        if seconds_remaining > cutoff_seconds:
            return total_amount
        return 0
