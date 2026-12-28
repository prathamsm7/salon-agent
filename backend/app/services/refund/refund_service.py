from datetime import datetime
from typing import Optional

from app.db.bookings import booking_for_user
from app.db.errors import VoiceDenied
from app.db.wallet import refund_booking
from app.services.policy.cancellation_policy import can_cancel
from app.services.policy.refund_policy import calculate_refund_amount


class RefundService:
    def __init__(self) -> None:
        self.policy_adapter = RefundPolicyAdapter()

    def refund_status(self, user_id: int, booking_code: str) -> int | None:
        return refund_booking(user_id, booking_code)

    def is_eligible_for_cancellation(
        self, user_id: int, booking_code: str, cancel_time: datetime
    ) -> bool:
        booking = booking_for_user(user_id, booking_code)
        if not booking:
            raise VoiceDenied("Appointment is not found on this account.")
        seconds_until_start = (datetime.strptime(booking["date"], "%Y-%m-%d") - cancel_time.date()).total_seconds()
        return can_cancel(booking["status"], seconds_until_start)

    def calculate_refund(
        self, user_id: int, booking_code: str, cancel_time: datetime, total_amount: int
    ) -> int:
        booking = booking_for_user(user_id, booking_code)
        if not booking:
            raise VoiceDenied("Appointment is not found on this account.")
        seconds_until_start = (datetime.strptime(booking["date"], "%Y-%m-%d") - cancel_time.date()).total_seconds()
        return calculate_refund_amount(booking["status"], seconds_until_start, total_amount)

    def create_refund_request(
        self, user_id: int, booking_code: str, cancel_time: datetime, total_amount: int
    ) -> dict:
        if not self.is_eligible_for_cancellation(user_id, booking_code, cancel_time):
            raise VoiceDenied("This booking is not eligible for cancellation or refund.")
        refund_amount = self.calculate_refund(user_id, booking_code, cancel_time, total_amount)
        # Create refund request record logic would go here (placeholder).
        return {
            "booking_code": booking_code,
            "requested_amount": total_amount,
            "refund_amount": refund_amount,
            "status": "REQUESTED",
        }
