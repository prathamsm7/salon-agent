from datetime import datetime

from app.db.bookings import booking_for_user
from app.db.errors import VoiceDenied
from app.services.policy.policy_service import PolicyService


class RefundPolicyAdapter:
    def __init__(self) -> None:
        self.policy_service = PolicyService()

    def is_cancellation_eligible(self, user_id: int, booking_code: str, cancel_time: datetime) -> bool:
        booking = booking_for_user(user_id, booking_code)
        if not booking:
            raise VoiceDenied("That appointment was not found on this account.")
        booking_date = datetime.strptime(booking["date"], "%Y-%m-%d")
        return self.policy_service.check_cancellation_eligibility(booking_date, cancel_time)

    def calculate_refund(self, user_id: int, booking_code: str, cancel_time: datetime, total_amount: int) -> int:
        booking = booking_for_user(user_id, booking_code)
        if not booking:
            raise VoiceDenied("That appointment was not found on this account.")
        booking_date = datetime.strptime(booking["date"], "%Y-%m-%d")
        return self.policy_service.determine_refund_amount(booking_date, cancel_time, total_amount)
