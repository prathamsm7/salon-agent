"""Read-only adapter for backend-calculated refund estimates."""

from app.db.bookings import preview_refund


class RefundPolicyAdapter:
    def estimate(self, user_id: int, booking_code: str) -> dict:
        return preview_refund(user_id, booking_code)
