"""Validated booking terms and currency-safe refund calculations."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
import os


class PolicyConfigurationError(ValueError):
    """The salon's financial policy is missing or invalid."""


def _integer_setting(name: str, minimum: int, maximum: int | None = None) -> int:
    value = os.environ.get(name, "")
    try:
        parsed = int(value)
    except ValueError as exc:
        raise PolicyConfigurationError(f"{name} must be configured as an integer.") from exc
    if parsed < minimum or (maximum is not None and parsed > maximum):
        raise PolicyConfigurationError(f"{name} is outside its permitted range.")
    return parsed


@dataclass(frozen=True)
class FinancialPolicy:
    version: str
    booking_payment_percent: int
    late_refund_percent: int
    hold_ttl_minutes: int

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise PolicyConfigurationError("A policy version is required.")
        if not 1 <= self.booking_payment_percent <= 100:
            raise PolicyConfigurationError("The booking payment percentage is invalid.")
        if not 1 <= self.late_refund_percent <= 99:
            raise PolicyConfigurationError("The late refund percentage is invalid.")
        if self.hold_ttl_minutes <= 0:
            raise PolicyConfigurationError("The wallet hold duration must be positive.")

    @classmethod
    def configured(cls) -> "FinancialPolicy":
        version = os.environ.get("POLICY_VERSION", "").strip()
        if not version:
            raise PolicyConfigurationError("POLICY_VERSION must be configured.")
        _integer_setting("CANCELLATION_CUTOFF_HOURS", 12, 12)
        _integer_setting("RESCHEDULE_CUTOFF_HOURS", 12, 12)
        return cls(
            version=version,
            booking_payment_percent=_integer_setting("BOOKING_PAYMENT_PERCENT", 1, 100),
            late_refund_percent=_integer_setting("LATE_CANCELLATION_REFUND_PERCENT", 1, 99),
            hold_ttl_minutes=_integer_setting("WALLET_HOLD_TTL_MINUTES", 1),
        )

    def booking_payment(self, total_paise: int) -> int:
        if type(total_paise) is not int or total_paise <= 0:
            raise ValueError("The booking total must be positive.")
        amount = Decimal(total_paise) * self.booking_payment_percent / 100
        payment = int(amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if payment <= 0:
            raise ValueError("The booking payment must be at least one paise.")
        return payment

    def cancellation_refund(
        self,
        paid_paise: int,
        refunded_paise: int,
        appointment_start: datetime,
        requested_at: datetime,
        *,
        salon_cancelled: bool = False,
    ) -> int | None:
        """Return paise, or None when the request requires human review."""
        if (
            type(paid_paise) is not int
            or type(refunded_paise) is not int
            or paid_paise < 0
            or refunded_paise < 0
            or refunded_paise > paid_paise
        ):
            raise ValueError("Captured payments and previous refunds are inconsistent.")
        if appointment_start.utcoffset() is None or requested_at.utcoffset() is None:
            raise ValueError("Cancellation times must include time zones.")
        remaining = paid_paise - refunded_paise
        if salon_cancelled:
            return remaining
        time_left = appointment_start - requested_at
        if time_left <= timedelta(0):
            return None
        if time_left >= timedelta(hours=12):
            return remaining
        amount = Decimal(remaining) * self.late_refund_percent / 100
        return int(amount.quantize(Decimal("1"), rounding=ROUND_FLOOR))
