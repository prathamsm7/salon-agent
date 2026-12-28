import os
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.auth import current_user
from app.db.errors import VoiceDenied, WalletCreditConflict
from app.db.models import User
from app.db.wallet import credit_wallet, get_wallet_balance

router = APIRouter()


class WalletCreditRequest(BaseModel):
    user_id: int = Field(gt=0)
    amount_inr: int = Field(gt=0)
    reference: str = Field(min_length=1, max_length=80)


@router.get("/wallet")
def wallet(user: User = Depends(current_user)):
    return {"balance_inr": get_wallet_balance(user.id)}


@router.post("/wallet/credit")
def wallet_credit(
    body: WalletCreditRequest,
    admin_token: str | None = Header(default=None, alias="X-Wallet-Admin-Token"),
):
    expected_token = os.environ.get("WALLET_ADMIN_TOKEN")

    if not expected_token:
        raise HTTPException(status_code=503, detail="Wallet credit is not configured.")
    if not admin_token or not secrets.compare_digest(admin_token, expected_token):
        raise HTTPException(status_code=401, detail="Invalid wallet admin token.")

    try:
        return credit_wallet(body.user_id, body.amount_inr, body.reference)
    except VoiceDenied as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except WalletCreditConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
