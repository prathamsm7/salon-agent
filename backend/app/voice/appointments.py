"""Book, list, change, cancel, and reschedule the signed-in customer's appointments."""

from __future__ import annotations

import secrets
from datetime import timedelta

from app.db.bookings import (
    add_services_to_booking,
    AUTO_REFUND_LIMIT_PAISE,
    booking_for_user,
    booking_operation_status,
    cancel_booking,
    confirm_booking,
    prepare_cancellation,
    reschedule_booking,
    user_bookings,
    withdraw_cancellation,
)
from app.db.errors import VoiceDenied
from app.db.wallet import has_available_wallet_funds
from app.salon_time import slot_start
from app.services.policy.financial_policy import FinancialPolicy, PolicyConfigurationError
from app.voice.catalog import SERVICES_BY_ID, _catalog
from app.voice.session_state import apply_saved_booking, as_bool
from app.voice.text_format import format_cart, format_slots


_CODE_NOTE = "Do not read this booking code aloud. Use it only inside a function call."


def _rupees(paise: int) -> str:
    whole, fraction = divmod(paise, 100)
    return f"{whole}.{fraction:02d}"


def _format_saved(items: list[dict], label: str) -> str:
    """One block of upcoming or past appointments, with ids for later tool calls."""
    if not items:
        return f"{label}: none."
    lines = [f"{label}:"]
    for index, item in enumerate(items, start=1):
        services = ", ".join(service["name"] for service in item["services"]) or "saved services"
        financial = ""
        total_paise = item.get("total_paise")
        paid_paise = item.get("paid_paise")
        if type(total_paise) is int and total_paise >= 0 and type(paid_paise) is int:
            remaining_paise = max(0, total_paise - paid_paise)
            financial = (
                f"\n   Total: {_rupees(total_paise)} rupees. "
                f"Paid: {_rupees(paid_paise)} rupees."
            )
            if item.get("status") == "confirmed" or item.get("stored_status") == "pending":
                financial += f" Remaining at the salon: {_rupees(remaining_paise)} rupees."
        lines.append(
            f"{index}. {item['staff_name']} at {item['time']} on {item['date']} — {services} ({item['status']})\n"
            f"   booking_code: {item['booking_id']}. {_CODE_NOTE}{financial}"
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
    if session.get("booking_operation_key"):
        return "The booking is still processing. Check its status before making another request."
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
    try:
        policy = FinancialPolicy.configured()
        payment_paise = policy.booking_payment(total * 100)
    except (PolicyConfigurationError, ValueError):
        return "The booking policy or price is not available. Please try again later."

    shown = {slot.get("slot_id"): slot for slot in session.get("available_slots") or []}
    if slot_id not in shown:
        return "That slot is not in the slots just shown.\n" + format_slots(list(shown.values()))
    terms = {
        "slot_id": slot_id,
        "services": cart,
        "policy_version": policy.version,
        "booking_payment_percent": policy.booking_payment_percent,
        "late_refund_percent": policy.late_refund_percent,
        "hold_ttl_minutes": policy.hold_ttl_minutes,
        "payment_paise": payment_paise,
    }
    pending = session.get("pending_booking") or {}
    ready = confirmed and pending.get("terms") == terms
    if not ready:
        session["pending_cancel_id"] = None
        session["pending_reschedule"] = None
        session["pending_service_add"] = None
        session["pending_slot_id"] = slot_id
        session["pending_booking"] = {
            "terms": terms,
            "operation_key": f"booking:{secrets.token_hex(16)}",
        }
        chosen = shown.get(slot_id) or {}
        return (
            "Not booked yet. Read this summary aloud and ask: Shall I confirm this booking?\n"
            f"Staff: {chosen.get('staff_name')}\n"
            f"When: {chosen.get('time')} on {chosen.get('date')}\n"
            f"Cart:\n{format_cart(cart)}\n"
            f"Total: {total} rupees. Booking payment: {_rupees(payment_paise)} rupees "
            f"from the salon wallet. Remaining at the salon: "
            f"{_rupees(total * 100 - payment_paise)} rupees. "
            f"Policy version: {policy.version}."
        )
    try:
        booked = confirm_booking(
            user_id,
            session.get("conversation_id"),
            slot_id,
            cart,
            policy,
            pending["operation_key"],
        )
    except VoiceDenied as exc:
        return str(exc)
    if not booked:
        session["pending_booking"] = None
        session["pending_slot_id"] = None
        session["booking_status"] = "failed"
        return "That slot was just taken. Please choose another shown slot."

    if booked["operation_status"] == "FAILED":
        session["pending_booking"] = None
        session["pending_slot_id"] = None
        return "The booking could not be completed. No wallet payment was captured."
    if booked["operation_status"] != "COMPLETED" or booked["stored_status"] != "confirmed":
        session["booking_operation_key"] = pending["operation_key"]
        return "The booking is still being processed. Do not say it is confirmed or paid yet."

    session["pending_booking"] = None
    session["pending_slot_id"] = None
    session["available_slots"] = [
        slot for slot in (session.get("available_slots") or []) if slot.get("slot_id") != slot_id
    ]
    apply_saved_booking(session, booked)
    return (
        f"Booked with {booked.get('staff_name')} "
        f"at {booked.get('time')} on {booked.get('date')}.\n"
        f"Paid {_rupees(booked['paid_paise'])} rupees from the salon wallet. "
        f"Remaining at the salon: {_rupees(total * 100 - booked['paid_paise'])} rupees.\n"
        f"booking_code: {booked.get('booking_id')}. {_CODE_NOTE}\n"
        f"Cart:\n{format_cart(cart)}"
    )


def check_wallet_funds(session: dict, **_) -> str:
    """Check the current booking payment without exposing the stored balance."""
    user_id = session.get("user_id")
    if not user_id:
        return "Sign in before checking salon wallet funds."
    pending = session.get("pending_booking") or {}
    payment_paise = (pending.get("terms") or {}).get("payment_paise")
    if payment_paise is None:
        cart = session.get("selected_services") or []
        if not cart:
            return "Add a service first so I can calculate the required booking payment."
        total = sum(int(item.get("price_inr") or 0) for item in cart)
        try:
            payment_paise = FinancialPolicy.configured().booking_payment(total * 100)
        except (PolicyConfigurationError, ValueError):
            return "The booking payment cannot be checked right now."
    try:
        enough = has_available_wallet_funds(user_id, int(payment_paise))
    except VoiceDenied as exc:
        return str(exc)
    required = _rupees(int(payment_paise))
    if enough:
        return (
            f"The salon wallet has enough funds for the required {required} "
            "rupee booking payment."
        )
    return (
        f"The salon wallet does not have enough funds for the required {required} "
        "rupee booking payment. Add funds before confirming the appointment."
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
    if current["stored_status"] == "cancelled":
        from app.db.wallet import booking_refund

        refund = booking_refund(user_id, code)
        return f"That appointment was already cancelled. The recorded wallet refund is {refund} rupees."
    ready = confirmed and session.get("pending_cancel_id") == code
    if not ready:
        session["pending_slot_id"] = None
        session["pending_reschedule"] = None
        session["pending_service_add"] = None
        try:
            request = prepare_cancellation(user_id, code)
        except VoiceDenied as exc:
            return str(exc)
        if request["status"] == "UNDER_REVIEW":
            session["pending_cancel_id"] = None
            amount = request.get("refund_paise")
            if amount is not None and amount > AUTO_REFUND_LIMIT_PAISE:
                return (
                    f"Your booking qualifies for an estimated refund of {_rupees(amount)} rupees. "
                    "Because refunds above 500 rupees need salon approval, the request has been "
                    "sent for review. Your appointment remains confirmed for now. You will "
                    "receive the refund in your salon wallet only after the salon accepts "
                    "the cancellation."
                )
            return (
                "This request needs human review. The appointment has not been cancelled "
                "and no refund has been issued."
            )
        if request["status"] == "WAITING":
            session["pending_cancel_id"] = None
            return (
                "The cancellation request has been received, but an appointment update is still "
                "processing. Check again before confirming the refund."
            )
        if request["status"] == "COMPLETED":
            return "This cancellation has already been completed."
        session["pending_cancel_id"] = code
        services = ", ".join(service["name"] for service in current["services"]) or "the saved services"
        return (
            "Not cancelled yet. Read this summary aloud and ask: Shall I cancel this booking?\n"
            f"Staff: {current['staff_name']}\n"
            f"When: {current['time']} on {current['date']}\n"
            f"Services: {services}\n"
            f"Refund to the salon wallet: {_rupees(request['refund_paise'])} rupees.\n"
            f"booking_code: {code}. {_CODE_NOTE}"
        )
    session["pending_cancel_id"] = None
    try:
        cancelled = cancel_booking(user_id, code)
    except VoiceDenied as exc:
        return str(exc)
    if not cancelled:
        return "That appointment could not be cancelled. It may already have started."
    if session.get("booking_id") == code:
        session["booking_status"] = "cancelled"
    return (
        f"Cancelled the appointment with {cancelled.get('staff_name')} "
        f"at {cancelled.get('time')} on {cancelled.get('date')}. "
        + f"{_rupees(cancelled['wallet_refund_paise'])} rupees were returned to the salon wallet.\n"
        + f"booking_code: {code}. {_CODE_NOTE}"
    )


def withdraw_cancellation_request(session: dict, booking_id: str | None = None, **_) -> str:
    code = booking_id or session.get("pending_cancel_id") or session.get("booking_id")
    user_id = session.get("user_id")
    if not code or not user_id:
        return "Choose an appointment before withdrawing its cancellation request."
    try:
        withdrawn = withdraw_cancellation(user_id, code)
    except VoiceDenied as exc:
        return str(exc)
    session["pending_cancel_id"] = None
    if not withdrawn:
        return "There is no pending cancellation request to withdraw."
    return "The cancellation request was withdrawn. The appointment is unchanged."


def check_booking_status(session: dict, **_) -> str:
    key = session.get("booking_operation_key")
    user_id = session.get("user_id")
    if not key or not user_id:
        return "There is no pending booking request in this chat."
    booking = booking_operation_status(user_id, key)
    if booking is None:
        return "The booking request could not be found."
    if booking["operation_status"] == "COMPLETED" and booking["stored_status"] == "confirmed":
        apply_saved_booking(session, booking)
        session["booking_operation_key"] = None
        session["pending_booking"] = None
        session["pending_slot_id"] = None
        remaining = booking["total_paise"] - booking["paid_paise"]
        return (
            f"Booking confirmed with {booking['staff_name']} at {booking['time']} "
            f"on {booking['date']}. Paid {_rupees(booking['paid_paise'])} rupees "
            f"from the wallet. Remaining at the salon: {_rupees(remaining)} rupees.\n"
            f"booking_code: {booking['booking_id']}. {_CODE_NOTE}"
        )
    if booking["operation_status"] == "FAILED":
        session["booking_operation_key"] = None
        session["pending_booking"] = None
        session["pending_slot_id"] = None
        return "The booking could not be completed. No wallet payment was captured."
    if booking["operation_status"] == "UNDER_REVIEW":
        return "The booking request needs human review. Do not claim it was confirmed."
    return "The booking is still being processed. It is not confirmed or paid yet."


def reschedule_appointment(
    session: dict,
    booking_id: str | None = None,
    slot_id: str | None = None,
    confirmed: bool = False,
    **_,
) -> str:
    """Prepare a move summary, then point the same appointment at a new shown slot."""
    confirmed = as_bool(confirmed)
    if session.get("reschedule_operation_key"):
        return "The reschedule is still processing. Check its status before making another request."
    code = booking_id or session.get("booking_id")
    if not code:
        return "Which appointment should I move?\n" + list_bookings(session)
    if not slot_id:
        return "Which shown slot should I move it to?\n" + format_slots(
            session.get("available_slots") or []
        )
    shown = {slot.get("slot_id"): slot for slot in session.get("available_slots") or []}
    if slot_id not in shown:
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
        and pending.get("old_slot_id") == current["slot_id"]
        and pending.get("revision") == current["calendar_revision"]
    )
    if not ready:
        session["pending_slot_id"] = None
        session["pending_cancel_id"] = None
        session["pending_service_add"] = None
        session["pending_reschedule"] = {
            "booking_id": code,
            "slot_id": slot_id,
            "old_slot_id": current["slot_id"],
            "revision": current["calendar_revision"],
            "operation_key": f"reschedule:{secrets.token_hex(16)}",
        }
        chosen = shown.get(slot_id) or {}
        return (
            "Not moved yet. Read this summary aloud and ask: Shall I move this booking?\n"
            f"From: {current['staff_name']} at {current['time']} on {current['date']}\n"
            f"To: {chosen.get('staff_name')} at {chosen.get('time')} on {chosen.get('date')}\n"
            f"booking_code: {code}. {_CODE_NOTE}"
        )
    try:
        moved = reschedule_booking(
            user_id, code, slot_id, pending["operation_key"],
            pending["old_slot_id"], pending["revision"],
        )
    except VoiceDenied as exc:
        return str(exc)
    if not moved:
        session["pending_reschedule"] = None
        return "That slot was just taken. Please choose another shown slot."
    if moved["operation_status"] != "COMPLETED":
        session["reschedule_operation_key"] = pending["operation_key"]
        return "The reschedule is still processing. Do not say the appointment has moved yet."
    session["pending_reschedule"] = None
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


def check_reschedule_status(session: dict, **_) -> str:
    key = session.get("reschedule_operation_key")
    user_id = session.get("user_id")
    if not key or not user_id:
        return "There is no pending reschedule in this chat."
    result = booking_operation_status(user_id, key, kind="RESCHEDULE")
    if result is None:
        return "The reschedule request could not be found."
    if result["operation_status"] == "COMPLETED":
        apply_saved_booking(session, result)
        session["reschedule_operation_key"] = None
        session["pending_reschedule"] = None
        return (
            f"The appointment was moved to {result['staff_name']} "
            f"at {result['time']} on {result['date']}."
        )
    if result["operation_status"] in {"FAILED", "UNDER_REVIEW"}:
        return "The reschedule needs review. Do not claim that the appointment moved."
    return "The reschedule is still processing. The move is not confirmed yet."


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
    confirmed: bool = False,
) -> str:
    """Quote an additional service, then reserve its payment after confirmation."""
    if session.get("service_operation_key"):
        return "The service update is still processing. Check its status before making another request."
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
    if len(set(ids)) != len(ids) or any(sid not in catalog or sid not in SERVICES_BY_ID for sid in ids):
        return "Search services first, then add one id from the list just shown."
    chosen = [
        {
            "service_id": sid,
            "name": SERVICES_BY_ID[sid]["name"],
            "price_inr": int(SERVICES_BY_ID[sid].get("price_inr") or 0),
            "duration_min": int(SERVICES_BY_ID[sid].get("duration_min") or 0),
        }
        for sid in ids
    ]
    already = {item["service_id"] for item in current["services"]}
    fresh = [service for service in chosen if service.get("service_id") not in already]
    if not fresh:
        return "Those services are already on this appointment. Do not add them again."
    if len(fresh) != len(chosen):
        return "Some selected services are already booked. Please choose only new services."
    if current["total_paise"] is None or current["policy_version"] is None:
        return "This appointment's accepted policy needs human review before it can be changed."
    try:
        policy = FinancialPolicy(
            current["policy_version"],
            current["booking_payment_percent"],
            current["late_refund_percent"],
            current["hold_ttl_minutes"],
        )
        added_paise = sum(item["price_inr"] for item in fresh) * 100
        payment_paise = policy.booking_payment(added_paise)
    except (PolicyConfigurationError, ValueError, TypeError):
        return "This appointment's accepted policy needs human review before it can be changed."
    total_paise = current["total_paise"] + added_paise
    withdrawn = withdraw_cancellation(user_id, code)
    if withdrawn:
        session["pending_cancel_id"] = None
    terms = {
        "booking_id": code,
        "services": fresh,
        "revision": current["calendar_revision"],
        "payment_paise": payment_paise,
        "total_paise": total_paise,
        "paid_paise": current["paid_paise"],
    }
    pending = session.get("pending_service_add") or {}
    if not (as_bool(confirmed) and pending.get("terms") == terms):
        session["pending_cancel_id"] = None
        session["pending_reschedule"] = None
        session["pending_slot_id"] = None
        session["pending_service_add"] = {
            "terms": terms,
            "operation_key": f"service:{secrets.token_hex(16)}",
        }
        minutes = sum(
            int(item.get("duration_min") or 0)
            for item in [*current["services"], *fresh]
        )
        end = _spoken_end(current["date"], current["time"], minutes)
        end_text = f"The visit would end at {end}. " if end else ""
        names = ", ".join(item["name"] for item in fresh)
        return (
            f"Not added yet. New services: {names}. Additional service price: "
            f"{_rupees(added_paise)} rupees. Additional wallet payment after confirmation: "
            f"{_rupees(payment_paise)} rupees. New visit total: {_rupees(total_paise)} rupees. "
            f"Remaining at the salon: {_rupees(total_paise - current['paid_paise'] - payment_paise)} rupees. "
            f"{end_text}Ask whether to confirm this exact change."
        )
    try:
        saved = add_services_to_booking(
            user_id,
            code,
            fresh,
            pending["operation_key"],
            terms["revision"],
            payment_paise,
            total_paise,
        )
    except VoiceDenied as exc:
        return str(exc)
    if saved["operation_status"] == "FAILED":
        session["pending_service_add"] = None
        return "The service could not be added. No additional wallet payment was captured."
    if saved["operation_status"] != "COMPLETED":
        session["service_operation_key"] = pending["operation_key"]
        return "The service update is still processing. Do not say it was added or paid yet."
    session["pending_service_add"] = None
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
        f"An additional {_rupees(saved['paid_paise'])} rupees was paid from the wallet.\n"
        f"booking_code: {saved.get('booking_id')}. {_CODE_NOTE}\n"
        f"Services:\n{format_cart(saved.get('services') or [])}"
    )


def check_service_update_status(session: dict, **_) -> str:
    key = session.get("service_operation_key")
    user_id = session.get("user_id")
    if not key or not user_id:
        return "There is no pending service update in this chat."
    result = booking_operation_status(user_id, key, kind="SERVICE_ADD")
    if result is None:
        return "The service update could not be found."
    if result["operation_status"] == "COMPLETED":
        apply_saved_booking(session, result)
        session["service_operation_key"] = None
        session["pending_service_add"] = None
        return (
            "The service update is confirmed. "
            f"An additional {_rupees(result['paid_paise'])} rupees was paid from the wallet."
        )
    if result["operation_status"] == "FAILED":
        session["service_operation_key"] = None
        session["pending_service_add"] = None
        return "The service was not added and no additional wallet payment was captured."
    if result["operation_status"] == "UNDER_REVIEW":
        return "The service update needs human review. Do not claim it was completed."
    return "The service update is still processing. It is not confirmed or paid yet."


def read_booking(session: dict, show_code: bool = False, **_) -> str:
    """Read the cart and any appointment on this call. Changes nothing."""
    code = session.get("booking_id")
    user_id = session.get("user_id")
    current = booking_for_user(user_id, code) if user_id and code else None
    if current:
        session["selected_services"] = current.get("services") or []
        session["date"] = current.get("date")
        session["time"] = current.get("time")
        session["preferred_staff"] = current.get("staff_name")
    if as_bool(show_code):
        if not code:
            return (
                "This chat has no booking code. "
                "If they have other appointments, call list_bookings with show_code true."
            )
        staff = (current or {}).get("staff_name") or session.get("preferred_staff") or "Appointment"
        when = (
            f"{(current or {}).get('time') or session.get('time')} on "
            f"{(current or {}).get('date') or session.get('date')}"
        )
        _show_codes(session, [(f"{staff} at {when}", code)])
        return (
            "The booking code is on the screen. Do not read the code aloud. "
            "Tell the customer they can see it in the chat."
        )
    if not current:
        return (
            f"Cart:\n{format_cart(session.get('selected_services') or [])}\n\n"
            f"Date: {session.get('date')}\n"
            f"Time: {session.get('time')}\n"
            f"Staff: {session.get('preferred_staff')}\n\n"
            f"Shown slots:\n{format_slots(session.get('available_slots') or [])}\n\n"
            f"Booking status: {session.get('booking_status') or 'none'}\n"
            f"booking_code: {code}. {_CODE_NOTE}"
        )
    total_paise = current.get("total_paise")
    paid_paise = current.get("paid_paise")
    if type(total_paise) is not int or type(paid_paise) is not int:
        return "The booking financial details need review. Do not guess a total or payment."
    return (
        f"Cart:\n{format_cart(session.get('selected_services') or [])}\n\n"
        f"Date: {current.get('date')}\n"
        f"Time: {current.get('time')}\n"
        f"Staff: {current.get('staff_name')}\n"
        f"Total: {_rupees(total_paise)} rupees.\n"
        f"Paid: {_rupees(paid_paise)} rupees.\n"
        f"Remaining at the salon: {_rupees(max(0, total_paise - paid_paise))} rupees.\n"
        f"Booking status: {current.get('status') or 'none'}\n"
        f"booking_code: {code}. {_CODE_NOTE}"
    )


APPOINTMENT_FUNCTIONS = [
    {
        "name": "check_wallet_funds",
        "description": (
            "Check whether the signed-in customer's salon wallet can cover the current "
            "required booking payment. Returns yes or no without revealing the balance."
        ),
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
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
        "name": "check_booking_status",
        "description": "Check the outcome of this chat's pending booking without making another payment.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "check_service_update_status",
        "description": "Check a pending service addition without creating another payment.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "check_reschedule_status",
        "description": "Check whether this chat's pending reschedule has completed.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "read_booking",
        "description": (
            "Read the current stored cart, date, time, staff, total, paid amount, "
            "remaining amount, and booking status. Changes nothing. "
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
        "name": "withdraw_cancellation",
        "description": "Withdraw an unconfirmed cancellation request when the customer decides to keep the appointment.",
        "parameters": {
            "type": "object",
            "properties": {"booking_id": {"type": "string"}},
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
