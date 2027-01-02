"""Protected operational actions that require salon approval."""

import os
import secrets

from fastapi import APIRouter, Header, HTTPException

from app.db.bookings import approve_cancellation_review
from app.db.errors import VoiceDenied

router = APIRouter()


def _require_admin_token(admin_token: str | None) -> None:
    expected = os.environ.get("WALLET_ADMIN_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Admin approval is not configured.")
    if not admin_token or not secrets.compare_digest(admin_token, expected):
        raise HTTPException(status_code=401, detail="Invalid wallet admin token.")


@router.post("/refunds/{booking_code}/approve")
def approve_refund(
    booking_code: str,
    admin_token: str | None = Header(default=None, alias="X-Wallet-Admin-Token"),
):
    _require_admin_token(admin_token)
    try:
        result = approve_cancellation_review(booking_code)
    except VoiceDenied as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "booking_id": result["booking_id"],
        "status": result["status"],
        "refund_paise": result["wallet_refund_paise"],
        "wallet_refund_inr": f"{result['wallet_refund_paise'] / 100:.2f}",
    }
