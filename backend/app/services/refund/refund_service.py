"""Narrow customer-owned cancellation and refund operations."""

from app.db.bookings import (
    cancel_booking,
    prepare_cancellation,
    preview_refund,
    refund_status_for_user,
)


class RefundService:
    def refund_status(self, user_id: int, booking_code: str) -> dict | None:
        return refund_status_for_user(user_id, booking_code)

    def estimate(self, user_id: int, booking_code: str) -> dict:
        return preview_refund(user_id, booking_code)

    def request_cancellation(self, user_id: int, booking_code: str) -> dict:
        return prepare_cancellation(user_id, booking_code)

    def confirm_cancellation(self, user_id: int, booking_code: str) -> dict | None:
        return cancel_booking(user_id, booking_code)
