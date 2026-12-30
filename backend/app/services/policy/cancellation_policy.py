"""Eligibility for an automatic customer cancellation."""


def can_cancel(booking_status: str, seconds_until_start: int) -> bool:
    return booking_status.lower() == "confirmed" and seconds_until_start > 0
