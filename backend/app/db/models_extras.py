from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base


class WalletHold(Base):
    __tablename__ = "wallet_holds"

    __table_args__ = (
        Index(
            "uq_wallet_hold_booking",
            "operation_key",
            unique=True,
        ),
        CheckConstraint("amount_inr > 0"),
        CheckConstraint("status IN ('ACTIVE', 'CAPTURED', 'RELEASED', 'EXPIRED')"),
        CheckConstraint("status != 'ACTIVE' OR expires_at IS NOT NULL"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"),
        index=True,
    )

    booking_code: Mapped[str] = mapped_column(
        String(80),
        index=True,
    )

    operation_key: Mapped[str] = mapped_column(String(80))

    amount_inr: Mapped[Decimal] = mapped_column(Numeric(14, 2))

    status: Mapped[str] = mapped_column(String(16), default="ACTIVE")

    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )