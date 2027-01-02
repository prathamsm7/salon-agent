"""Cancellation and wallet-refund tools for the Refund Agent."""

import logging
import re

from app.db.bookings import preview_refund, refund_status_for_user
from app.db.errors import VoiceDenied
from app.services.policy.policy_service import PolicyService

logger = logging.getLogger("uvicorn.error")

_INTERNAL_POLICY_DETAILS = re.compile(
    r"\b(?:policy version|backend|authoritative terms?|knowledge base|"
    r"retrieval|metadata|internal notes?|system instructions?|source passages?)\b",
    re.IGNORECASE,
)


def _customer_policy_answer(answer: str) -> str:
    """Remove machine-oriented labels and Markdown from a generated policy answer."""
    lines = []
    for raw_line in answer.splitlines():
        line = re.sub(r"^\s{0,3}(?:#{1,6}\s*|[-*+]\s+)", "", raw_line).strip()
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        line = re.sub(r"[*_`~]", "", line)
        if line:
            lines.append(line if line.endswith((".", "!", "?", ";", ":")) else f"{line}.")
    text = " ".join(lines)
    sentences = re.split(r"(?<=[.!?])\s+", text)
    public = [sentence.strip() for sentence in sentences if not _INTERNAL_POLICY_DETAILS.search(sentence)]
    result = " ".join(public).strip()
    if not result:
        raise RuntimeError("The generated policy answer was not customer-safe.")
    return result


def _policy_answer(session: dict, topic: str, question: str | None = None) -> str:
    if not session.get("user_id"):
        return "Sign in before checking salon policies."
    try:
        _, answer = PolicyService().answer_policy(
            topic,
            question or f"Explain the salon's {topic} policy to the customer.",
        )
        return _customer_policy_answer(answer)
    except Exception as exc:
        logger.error("Could not retrieve the %s policy (%s).", topic, type(exc).__name__)
        return "The policy is not available right now. Please try again later."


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
    answer = (
        f"If the cancellation were requested now, the estimated wallet refund would be "
        f"{whole}.{paise:02d} rupees. This is only an estimate: the final result uses "
        "the time the cancellation request is received. Nothing has been cancelled."
    )
    if quote.get("requires_approval"):
        answer += (
            " Refunds above 500 rupees require salon approval. If you later choose to "
            "cancel, I can send the eligible refund for review; your booking remains "
            "unchanged until it is approved and you confirm cancellation."
        )
    return answer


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
        amount = result.get("refund_paise")
        if type(amount) is int and amount > 0:
            whole, paise = divmod(amount, 100)
            return (
                f"Your booking qualifies for an estimated refund of {whole}.{paise:02d} rupees. "
                "Because this amount needs salon approval, the request has been sent for review. "
                "Your appointment remains confirmed for now. You will receive the refund in "
                "your salon wallet only after the salon accepts the cancellation."
            )
        return (
            "Your request is with the salon team for review. Your appointment remains "
            "confirmed for now, and the wallet refund is issued only after the salon accepts "
            "the cancellation."
        )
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
