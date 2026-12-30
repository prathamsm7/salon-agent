"""Booking payment calculation from the effective backend policy."""

from decimal import Decimal

from app.services.policy.financial_policy import FinancialPolicy


def calculate_booking_advance(total_amount: int) -> Decimal:
    payment_paise = FinancialPolicy.configured().booking_payment(total_amount * 100)
    return Decimal(payment_paise) / 100
