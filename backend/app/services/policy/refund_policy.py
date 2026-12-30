"""Refund calculations use accepted booking terms and actual captured payments."""

from datetime import datetime

from app.services.policy.financial_policy import FinancialPolicy


def calculate_refund_amount(
    policy: FinancialPolicy,
    captured_paise: int,
    refunded_paise: int,
    appointment_start: datetime,
    requested_at: datetime,
) -> int | None:
    return policy.cancellation_refund(
        captured_paise, refunded_paise, appointment_start, requested_at
    )
