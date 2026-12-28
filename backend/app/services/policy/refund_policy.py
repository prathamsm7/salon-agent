def calculate_refund_amount(
    booking_status: str,
    cancel_time_seconds: int,
    total_amount: int,
    cutoff_seconds: int = 43200,
) -> int:
    """Simple refund policy: full refund before cutoff, zero after."""
    if booking_status.lower() in {"cancelled", "completed", "no_show"}:
        return 0
    if cancel_time_seconds > cutoff_seconds:
        return total_amount
    return 0


# Example usage: seconds until booking minus seconds since cancellation request
# calculate_refund_amount(booking['status'], booking['seconds_until_start'], amount)
