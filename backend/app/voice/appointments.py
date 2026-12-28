"""Book, list, change, cancel, and reschedule the signed-in customer's appointments."""

from __future__ import annotations

from datetime import timedelta

from app.db.bookings import (
    add_services_to_booking,
    booking_for_user,
    cancel_booking,
    confirm_booking,
    reschedule_booking,
    user_bookings,
)
from app.db.errors import VoiceDenied
from app.db.wallet import get_wallet_balance
from app.salon_time import slot_start
from app.voice.catalog import SERVICES_BY_ID, _catalog
from app.voice.session_state import apply_saved_booking, as_bool
from app.voice.text_format import format_cart, format_slots


_CODE_NOTE = "Do not read this booking code aloud. Use it only inside a function call."


def _format_saved(items: list[dict], label: str) -> str:
    """One block of upcoming or past appointments, with ids for later tool calls."""
    if not items:
        return f"{label}: none."
    lines = [f"{label}:"]
    for index, item in enumerate(items, start=1):
        services = ", ".join(service["name"] for service in item["services"]) or "saved services"
        lines.append(
            f"{index}. {item['staff_name']} at {item['time']} on {item['date']} — {services} ({item['status']})\n"
            f"   booking_code: {item['booking_id']}. {_CODE_NOTE}"
        )
    return "\n".join(lines)


def _show_codes(session: dict, rows: list[tuple[str, str]]) -> None:
    """Put booking codes on screen. Tara must not read them."""
    lines = ["Booking code"]
    for label, code in rows:
        lines.append(f"{code}\n{label}" if label else code)
    session["choice_list"] = "\n".join(lines)


def list_bookings(session: dict, show_code: bool = False, **_) -> str:
    """Read this account's upcoming appointments and the five most recent past ones."""
    user_id = session.get("user_id")
    if not user_id:
        return "Sign in before looking up appointments."
    grouped = user_bookings(user_id)
    past = grouped["past"][:5]
    shown = (
        _format_saved(grouped["active"], "Upcoming")
        + "\n\n"
        + _format_saved(past, "Past")
    )
    if not as_bool(show_code):
        return shown + "\nDo not read any booking code aloud."
    rows = [
        (f"{item['staff_name']} at {item['time']} on {item['date']}", item["booking_id"])
        for item in [*grouped["active"], *past]
        if item.get("booking_id")
    ]
    if not rows:
        return "There is no booking code to show."
    _show_codes(session, rows)
    return (
        "The booking codes are on the screen. Do not read them aloud. "
        "Tell the customer they can see the codes in the chat.\n"
        + shown
    )


def book_appointment(
    session: dict,
    slot_id: str | None = None,
    confirmed: bool = False,
    **_,
) -> str:
    """Prepare a summary, then save the cart on a shown slot after a clear yes."""
    confirmed = as_bool(confirmed)
    if session.get("booking_id") and session.get("booking_status") == "confirmed":
        return (
            "This chat already has an appointment. "
            "Call add_services to add a service to it. "
            "The calendar is checked first. "
            "Do not say it was added until that tool answers."
        )
    cart = session.get("selected_services") or []
    if not cart:
        return "The cart is empty. Add a service before booking."
    user_id = session.get("user_id")
    if not user_id:
        return "Sign in before booking with the salon wallet."
    priced_cart = []
    for item in cart:
        service = SERVICES_BY_ID.get(str(item.get("service_id") or ""))
        if not service:
            return "A selected service is no longer available. Search and add it again."
        priced_cart.append(
            {
                "service_id": service["service_id"],
                "name": service["name"],
                "price_inr": int(service.get("price_inr") or 0),
                "duration_min": int(service.get("duration_min") or 0),
            }
        )
    cart = priced_cart
    session["selected_services"] = cart
    total = sum(item["price_inr"] for item in cart)
    if not slot_id:
        return "Which shown slot should I book?\n" + format_slots(session.get("available_slots") or [])
    balance = get_wallet_balance(user_id)
    from app.services.wallet.wallet_service import WalletService
    from app.services.policy.booking_policy import calculate_booking_advance

    ws = WalletService()
    advance_amount = calculate_booking_advance(total)  # Default policy call

    if balance < advance_amount:
        session["pending_slot_id"] = None
        return (
            f"The salon wallet has {balance} rupees, but this booking advance is {advance_amount} rupees. "
            "Add funds before confirming the booking."
        )

    # Reserve the advance amount in the wallet
    try:
        ws.reserve_funds(session.get("user_id"), f"BOOK-{slot_id}", advance_amount)
    except Exception as exc:
        session["pending_slot_id"] = None
        return str(exc)

    # Continue with existing confirmation flow


    shown = {slot.get("slot_id"): slot for slot in session.get("available_slots") or []}
    if shown and slot_id not in shown:
        return "That slot is not in the slots just shown.\n" + format_slots(list(shown.values()))

    ready = confirmed and session.get("pending_slot_id") == slot_id
    if not ready:
        session["pending_cancel_id"] = None
        session["pending_reschedule"] = None
        session["pending_service_add"] = None
        session["pending_slot_id"] = slot_id
        chosen = shown.get(slot_id) or {}
        return (
            "Not booked yet. Read this summary aloud and ask: Shall I confirm this booking?\n"
            f"Staff: {chosen.get('staff_name')}\n"
            f"When: {chosen.get('time')} on {chosen.get('date')}\n"
            f"Cart:\n{format_cart(cart)}\n"
            f"Total: {total} rupees. Salon wallet balance: {balance} rupees. "
            "This amount will be paid from the salon wallet after confirmation."
        )
    session["pending_slot_id"] = None
    try:
        booked = confirm_booking(
            user_id,
            session.get("conversation_id"),
            slot_id,
            cart,
        )
    except VoiceDenied as exc:
        return str(exc)
    if not booked:
        session["booking_status"] = "failed"
        return "That slot was just taken. Please choose another shown slot."

    session["available_slots"] = [
        slot for slot in (session.get("available_slots") or []) if slot.get("slot_id") != slot_id
    ]
    apply_saved_booking(session, booked)
    return (
        f"Booked with {booked.get('staff_name')} "
        f"at {booked.get('time')} on {booked.get('date')}.\n"
        f"Paid {booked.get('paid_inr', total)} rupees from the salon wallet.\n"
        f"booking_code: {booked.get('booking_id')}. {_CODE_NOTE}\n"
        f"Cart:\n{format_cart(cart)}"
    )


def cancel_appointment(
    session: dict,
    booking_id: str | None = None,
    confirmed: bool = False,
    **_,
) -> str:
    """Prepare a cancel summary, then free the slot after the customer says yes."""
    confirmed = as_bool(confirmed)
    code = booking_id or session.get("booking_id")
    if not code:
        return "Which appointment should I cancel?\n" + list_bookings(session)
    user_id = session.get("user_id")
    current = booking_for_user(user_id, code) if user_id else None
    if not current:
        return "That appointment was not found on this account."
    if not current["active"]:
        return "That appointment is already past or cancelled."
    ready = confirmed and session.get("pending_cancel_id") == code
    if not ready:
        session["pending_slot_id"] = None
        session["pending_reschedule"] = None
        session["pending_service_add"] = None
        session["pending_cancel_id"] = code
        services = ", ".join(service["name"] for service in current["services"]) or "the saved services"
        return (
            "Not cancelled yet. Read this summary aloud and ask: Shall I cancel this booking?\n"
            f"Staff: {current['staff_name']}\n"
            f"When: {current['time']} on {current['date']}\n"
            f"Services: {services}\n"
            f"booking_code: {code}. {_CODE_NOTE}"
        )
    session["pending_cancel_id"] = None
    cancelled = cancel_booking(user_id, code)
    if not cancelled:
        return "That appointment could not be cancelled. It may already have started."
    if session.get("booking_id") == code:
        session["booking_status"] = "cancelled"
    return (
        f"Cancelled the appointment with {cancelled.get('staff_name')} "
        f"at {cancelled.get('time')} on {cancelled.get('date')}. The time is open again. "
        + (
            f"{cancelled['wallet_refund_inr']} rupees were returned to the salon wallet.\n"
            if cancelled.get("wallet_refund_inr")
            else "No wallet payment was recorded for this appointment, so no wallet refund was due.\n"
        )
        + f"booking_code: {code}. {_CODE_NOTE}"
    )


def reschedule_appointment(
    session: dict,
    booking_id: str | None = None,
    slot_id: str | None = None,
    confirmed: bool = False,
    **_,
) -> str:
    """Prepare a move summary, then point the same appointment at a new shown slot."""
    confirmed = as_bool(confirmed)
    code = booking_id or session.get("booking_id")
    if not code:
        return "Which appointment should I move?\n" + list_bookings(session)
    if not slot_id:
        return "Which shown slot should I move it to?\n" + format_slots(
            session.get("available_slots") or []
        )
    shown = {slot.get("slot_id"): slot for slot in session.get("available_slots") or []}
    if shown and slot_id not in shown:
        return "That slot is not in the slots just shown.\n" + format_slots(list(shown.values()))
    user_id = session.get("user_id")
    current = booking_for_user(user_id, code) if user_id else None
    if not current:
        return "That appointment was not found on this account."
    if not current["active"]:
        return "Only an upcoming appointment can be moved."
    pending = session.get("pending_reschedule") or {}
    ready = (
        confirmed
        and pending.get("booking_id") == code
        and pending.get("slot_id") == slot_id
    )
    if not ready:
        session["pending_slot_id"] = None
        session["pending_cancel_id"] = None
        session["pending_service_add"] = None
        session["pending_reschedule"] = {"booking_id": code, "slot_id": slot_id}
        chosen = shown.get(slot_id) or {}
        return (
            "Not moved yet. Read this summary aloud and ask: Shall I move this booking?\n"
            f"From: {current['staff_name']} at {current['time']} on {current['date']}\n"
            f"To: {chosen.get('staff_name')} at {chosen.get('time')} on {chosen.get('date')}\n"
            f"booking_code: {code}. {_CODE_NOTE}"
        )
    session["pending_reschedule"] = None
    try:
        moved = reschedule_booking(user_id, code, slot_id)
    except VoiceDenied as exc:
        return str(exc)
    if not moved:
        return "That slot was just taken. Please choose another shown slot."
    session["available_slots"] = [
        slot for slot in (session.get("available_slots") or []) if slot.get("slot_id") != slot_id
    ]
    if session.get("booking_id") in {None, code}:
        apply_saved_booking(session, moved)
    return (
        f"Moved the appointment to {moved.get('staff_name')} "
        f"at {moved.get('time')} on {moved.get('date')}.\n"
        f"booking_code: {moved.get('booking_id')}. {_CODE_NOTE}"
    )


def _spoken_end(date_value: str | None, time_value: str | None, minutes: int) -> str | None:
    if not date_value or not time_value:
        return None
    start = slot_start(date_value, time_value)
    if start is None:
        return None
    end = start + timedelta(minutes=minutes)
    return end.strftime("%I:%M %p").lstrip("0")


def _upcoming_code(session: dict, booking_id: str | None) -> str | None:
    """Use the chat's appointment, or the only upcoming one on the account."""
    if booking_id:
        return booking_id
    if session.get("booking_id"):
        return session["booking_id"]
    user_id = session.get("user_id")
    if not user_id:
        return None
    active = user_bookings(user_id)["active"]
    if len(active) == 1:
        return active[0]["booking_id"]
    return None


def extend_booked_services(
    session: dict,
    service_ids: list[str] | None = None,
    booking_id: str | None = None,
) -> str:
    """Check the calendar first. Update the appointment only when the longer visit fits."""
    ids = [str(item) for item in (service_ids or []) if item]
    if not ids:
        return "Which shown service should I add to the appointment?"
    user_id = session.get("user_id")
    if not user_id:
        return "Sign in before changing an appointment."
    code = _upcoming_code(session, booking_id)
    if not code:
        active = user_bookings(user_id)["active"]
        if not active:
            return (
                "There is no upcoming appointment. "
                "Add the service to the cart and book a new time."
            )
        return (
            "Which upcoming appointment should get this service?\n"
            + _format_saved(active, "Upcoming")
            + "\nCall add_services again with that booking_code. Do not say it was added."
        )
    current = booking_for_user(user_id, code)
    if not current:
        return "That appointment was not found on this account."
    if not current["active"]:
        return "Only an upcoming appointment can take another service."
    catalog = _catalog(session)
    chosen = [catalog[sid] for sid in ids if sid in catalog]
    if not chosen:
        return "Search services first, then add one id from the list just shown."
    already = {item["service_id"] for item in current["services"]}
    fresh = [service for service in chosen if service.get("service_id") not in already]
    if not fresh:
        return "Those services are already on this appointment. Do not add them again."
    try:
        saved = add_services_to_booking(user_id, code, fresh)
    except VoiceDenied as exc:
        return str(exc)
    if session.get("booking_id") in {None, code}:
        apply_saved_booking(session, saved)
    names = ", ".join(item["name"] for item in fresh)
    minutes = sum(int(item.get("duration_min") or 0) for item in (saved.get("services") or []))
    end = _spoken_end(saved.get("date"), saved.get("time"), minutes)
    until = f" The visit now ends at {end}." if end else ""
    return (
        "The calendar check is finished. Tell the customer now that "
        f"{names} was added to the appointment with {saved.get('staff_name')} "
        f"at {saved.get('time')} on {saved.get('date')}.{until} "
        "Do not say you are still checking.\n"
        f"booking_code: {saved.get('booking_id')}. {_CODE_NOTE}\n"
        f"Services:\n{format_cart(saved.get('services') or [])}"
    )


def read_booking(session: dict, show_code: bool = False, **_) -> str:
    """Read the cart and any appointment on this call. Changes nothing."""
    code = session.get("booking_id")
    if as_bool(show_code):
        if not code:
            return (
                "This chat has no booking code. "
                "If they have other appointments, call list_bookings with show_code true."
            )
        staff = session.get("preferred_staff") or "Appointment"
        when = f"{session.get('time')} on {session.get('date')}"
        _show_codes(session, [(f"{staff} at {when}", code)])
        return (
            "The booking code is on the screen. Do not read the code aloud. "
            "Tell the customer they can see it in the chat."
        )
    return (
        f"Cart:\n{format_cart(session.get('selected_services') or [])}\n\n"
        f"Date: {session.get('date')}\n"
        f"Time: {session.get('time')}\n"
        f"Staff: {session.get('preferred_staff')}\n\n"
        f"Shown slots:\n{format_slots(session.get('available_slots') or [])}\n\n"
        f"Booking status: {session.get('booking_status') or 'none'}\n"
        f"booking_code: {code}. {_CODE_NOTE}"
    )


APPOINTMENT_FUNCTIONS = [
    {
        "name": "book_appointment",
        "description": (
            "Book one slot_id copied from the latest shown list. "
            "The first call only prepares a summary. "
            "Set confirmed to true only after the customer says yes to that summary. "
            "Last means the last line of the shown list. Do not guess a slot id. "
            "Cart must already have services. Do not call this when the chat already has an appointment. "
            "To add a service to that appointment, call add_services."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "slot_id": {
                    "type": "string",
                    "description": "Exact slot_id from the latest check_availability result.",
                },
                "confirmed": {
                    "type": "boolean",
                    "description": "True only after the customer agreed to the spoken summary.",
                },
            },
            "required": ["slot_id"],
        },
    },
    {
        "name": "read_booking",
        "description": (
            "Read cart, date, time, staff, shown slots, and booking. Changes nothing. "
            "Set show_code true only when the customer asks to see the booking code. "
            "That puts the code on screen. Never read the code aloud."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "show_code": {
                    "type": "boolean",
                    "description": "True only when they ask to see the booking code.",
                }
            },
            "required": [],
        },
    },
    {
        "name": "list_bookings",
        "description": (
            "List this caller's upcoming and past appointments. Changes nothing. "
            "Set show_code true only when they ask to see a booking code and this chat has none. "
            "Never read a booking code aloud."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "show_code": {
                    "type": "boolean",
                    "description": "True only when they ask to see the booking code.",
                }
            },
            "required": [],
        },
    },
    {
        "name": "cancel_appointment",
        "description": (
            "Cancel one upcoming appointment on this account. "
            "The first call only prepares a summary. "
            "Set confirmed to true only after the customer says yes. "
            "Use the open appointment on this chat when booking_id is omitted."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "booking_id": {
                    "type": "string",
                    "description": "booking_code from list_bookings or this chat.",
                },
                "confirmed": {"type": "boolean"},
            },
            "required": [],
        },
    },
    {
        "name": "reschedule_appointment",
        "description": (
            "Move one upcoming appointment onto a slot_id copied from the latest shown list. "
            "The first call only prepares a summary. "
            "Set confirmed to true only after the customer says yes. "
            "Services stay the same."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "booking_id": {"type": "string"},
                "slot_id": {
                    "type": "string",
                    "description": "Exact slot_id from the latest check_availability result.",
                },
                "confirmed": {"type": "boolean"},
            },
            "required": ["slot_id"],
        },
    },
]
