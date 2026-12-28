"""Cancellation and wallet-refund tools for the Refund Agent."""

from app.db.bookings import booking_for_user
from app.db.wallet import booking_refund


def check_refund_status(
    session: dict,
    booking_id: str | None = None,
    **_,
) -> str:
    code = booking_id or session.get("booking_id")
    user_id = session.get("user_id")
    if not code:
        return "Which booking should I check? Use list_bookings to find the booking code."
    if not user_id:
        return "Sign in before checking a refund."
    booking = booking_for_user(user_id, code)
    if not booking:
        return "That appointment was not found on this account."
    refund_inr = booking_refund(user_id, code)
    if refund_inr is None:
        return "That appointment was not found on this account."
    if refund_inr:
        return f"{refund_inr} rupees have been returned to the salon wallet."
    if booking["status"] == "cancelled":
        return "The appointment is cancelled. No wallet payment was recorded, so no refund was due."
    return "No refund has been issued for this appointment."


REFUND_FUNCTION = {
    "name": "check_refund_status",
    "description": (
        "Check whether a cancelled appointment's wallet refund was recorded. "
        "Use only a booking code returned by list_bookings or this call."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "booking_id": {
                "type": "string",
                "description": "booking_code from this account's list_bookings result.",
            }
        },
        "required": ["booking_id"],
    },
}
