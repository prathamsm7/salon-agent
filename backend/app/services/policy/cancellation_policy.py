def can_cancel(booking_status: str, cancel_time_seconds: int, cutoff_seconds: int = 43200) -> bool:
    """Simple cancellation policy: allow if not past cutoff, and if not already completed or cancelled."""
    if booking_status.lower() in {"cancelled", "completed", "no_show"}:
        return False
    return cancel_time_seconds > cutoff_seconds


# Example usage: seconds until booking minus seconds since cancellation request
# can_cancel(booking['status'], booking['seconds_until_start'] - seconds_since_request)
