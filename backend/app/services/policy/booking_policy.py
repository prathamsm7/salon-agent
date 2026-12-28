import os

def calculate_booking_advance(total_amount: int) -> int:
    """Simple booking advance policy - 30% of total amount, minimum 100 rupees"""
    AMOUNT_PERCENTAGE = os.environ.get("BOOKING_AMOUNT_PERCENTAGE",50)
    AMOUNT_PERCENTAGE = int(AMOUNT_PERCENTAGE)

    advance = max(total_amount * AMOUNT_PERCENTAGE // 100, 100)
    return advance
