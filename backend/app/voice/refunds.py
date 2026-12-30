"""Cancellation and wallet-refund tools for the Refund Agent."""

import logging

from app.db.bookings import preview_refund, refund_status_for_user
from app.db.errors import VoiceDenied
from app.services.policy.policy_service import PolicyService

logger = logging.getLogger("uvicorn.error")


def _policy_answer(session: dict, topic: str, question: str | None = None) -> str:
    if not session.get("user_id"):
        return "Sign in before checking salon policies."
    try:
        _, answer = PolicyService().answer_policy(
            topic,
            question or f"Explain the salon's {topic} policy to the customer.",
        )
    except Exception as exc:
        logger.error("Could not retrieve the %s policy (%s).", topic, type(exc).__name__)
        return "The policy is not available right now. Please try again later."
    return answer


def get_cancellation_policy(
    session: dict,
    topic: str = "cancellation",
    question: str | None = None,
    **_,
) -> str:
    if topic not in {"cancellation", "refund"}:
        return "Choose the cancellation or refund policy."
    return _policy_answer(session, topic, question)


def get_booking_policy(session: dict, question: str | None = None, **_) -> str:
    return _policy_answer(session, "booking", question)


def get_refund_quote(session: dict, booking_id: str | None = None, **_) -> str:
    code = booking_id or session.get("booking_id")
    user_id = session.get("user_id")
    if not user_id:
        return "Sign in before checking a refund estimate."
    if not code:
        return "Which appointment should I check? Use list_bookings to identify it."
    try:
        quote = preview_refund(user_id, code)
    except VoiceDenied as exc:
        return str(exc)
    whole, paise = divmod(quote["refund_paise"], 100)
    return (
        f"If the cancellation were requested now, the estimated wallet refund would be "
        f"{whole}.{paise:02d} rupees. This is only an estimate: the final result uses "
        "the time the cancellation request is received. Nothing has been cancelled."
    )


def check_refund_status(
    session: dict,
    booking_id: str | None = None,
    **_,
) -> str:
    code = booking_id or session.get("booking_id")
    user_id = session.get("user_id")
    if not code:
        return "Which booking should I check? Use list_bookings to find the booking code."
    if not user_id:
        return "Sign in before checking a refund."
    result = refund_status_for_user(user_id, code)
    if result is None:
        return "That appointment was not found on this account."
    if result["status"] == "COMPLETED":
        whole, paise = divmod(result["refund_paise"], 100)
        return f"The completed wallet refund is {whole}.{paise:02d} rupees."
    if result["status"] == "UNDER_REVIEW":
        return "This refund needs team review. Do not claim it has been completed."
    if result["status"] == "REQUESTED":
        return "The cancellation request has not been confirmed. No refund has been issued."
    return "No completed refund has been recorded for this appointment."


REFUND_FUNCTION = {
    "name": "check_refund_status",
    "description": (
        "Check whether a cancelled appointment's wallet refund was recorded. "
        "Use only a booking code returned by list_bookings or this call."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "booking_id": {
                "type": "string",
                "description": "booking_code from this account's list_bookings result.",
            }
        },
        "required": ["booking_id"],
    },
}

CANCELLATION_POLICY_FUNCTION = {
    "name": "get_cancellation_policy",
    "description": (
        "Explain the currently configured cancellation and wallet refund policy. "
        "This does not calculate an individual refund or cancel an appointment."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "topic": {"type": "string", "enum": ["cancellation", "refund"]},
            "question": {
                "type": "string",
                "description": "The customer's exact cancellation or refund policy question.",
            },
        },
        "required": [],
    },
}

BOOKING_POLICY_FUNCTION = {
    "name": "get_booking_policy",
    "description": "Retrieve the configured booking policy without creating or changing a booking.",
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "The customer's exact booking policy question.",
            },
        },
        "required": [],
    },
}

REFUND_QUOTE_FUNCTION = {
    "name": "get_refund_quote",
    "description": "Get a backend-calculated refund estimate without cancelling the appointment.",
    "parameters": {
        "type": "object",
        "properties": {"booking_id": {"type": "string"}},
        "required": [],
    },
}
