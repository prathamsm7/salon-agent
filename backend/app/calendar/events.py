"""Create and remove a stylist's appointment on Google Calendar."""

from googleapiclient.errors import HttpError

from app.calendar.client import calendar_id, service
from app.calendar.schedule import ensure_free, ensure_hours, window


def _attendees(guest_email: str | None) -> list[dict] | None:
    email = (guest_email or "").strip()
    if not email:
        return None
    return [{"email": email}]


def create_event(
    staff_id: str,
    date_value: str,
    time_value: str,
    duration_min: int,
    title: str,
    description: str | None = None,
    ignore_event_id: str | None = None,
    guest_email: str | None = None,
    event_id: str | None = None,
) -> dict:
    saved_id = calendar_id(staff_id)
    if event_id:
        try:
            existing = service().events().get(calendarId=saved_id, eventId=event_id).execute()
        except HttpError as error:
            if getattr(error, "resp", None) is None or error.resp.status not in {404, 410}:
                raise
        else:
            marker = existing.get("extendedProperties", {}).get("private", {}).get("operation")
            if marker != event_id or existing.get("status") == "cancelled":
                raise RuntimeError("The calendar operation conflicts with an existing event.")
            return existing
    start, end = window(date_value, time_value, duration_min)
    ensure_hours(start, end)
    ensure_free(staff_id, start, end, ignore_event_id)
    event = {
        "summary": title,
        "start": {"dateTime": start.isoformat(), "timeZone": "Asia/Kolkata"},
        "end": {"dateTime": end.isoformat(), "timeZone": "Asia/Kolkata"},
    }
    if event_id:
        event["id"] = event_id
        event["extendedProperties"] = {
            "private": {"operation": event_id, "financial_revision": "0"}
        }
    if description:
        event["description"] = description
    attendees = _attendees(guest_email)
    if attendees:
        event["attendees"] = attendees
    try:
        return service().events().insert(
            calendarId=saved_id,
            body=event,
            sendUpdates="all" if attendees else "none",
        ).execute()
    except HttpError as error:
        if not event_id or getattr(error, "resp", None) is None or error.resp.status != 409:
            raise
        existing = service().events().get(calendarId=saved_id, eventId=event_id).execute()
        marker = existing.get("extendedProperties", {}).get("private", {}).get("operation")
        if marker != event_id or existing.get("status") == "cancelled":
            raise RuntimeError("The calendar operation conflicts with an existing event.") from error
        return existing


def book_on_calendar(
    staff_id: str,
    date_value: str,
    time_value: str,
    duration_min: int,
    title: str,
    description: str | None = None,
    ignore_event_id: str | None = None,
    guest_email: str | None = None,
    event_id: str | None = None,
) -> dict:
    """Create the event and return the ids needed to move or delete it later."""
    event = create_event(
        staff_id,
        date_value,
        time_value,
        duration_min,
        title,
        description,
        ignore_event_id,
        guest_email,
        event_id,
    )
    return {"event_id": event["id"], "calendar_id": calendar_id(staff_id)}


def update_event(
    saved_calendar_id: str,
    event_id: str,
    staff_id: str,
    date_value: str,
    time_value: str,
    duration_min: int,
    title: str,
    guest_email: str | None = None,
    expected_revision: int | None = None,
    new_revision: int | None = None,
    operation_key: str | None = None,
) -> dict:
    """Lengthen or retitle the same event. The current event does not block itself."""
    start, end = window(date_value, time_value, duration_min)
    ensure_hours(start, end)
    ensure_free(staff_id, start, end, event_id)
    body = {
        "summary": title,
        "start": {"dateTime": start.isoformat(), "timeZone": "Asia/Kolkata"},
        "end": {"dateTime": end.isoformat(), "timeZone": "Asia/Kolkata"},
    }
    attendees = _attendees(guest_email)
    if attendees:
        body["attendees"] = attendees
    try:
        etag = None
        if expected_revision is not None:
            if new_revision is None or not operation_key:
                raise ValueError("A calendar revision and operation identity are required.")
            existing = service().events().get(
                calendarId=saved_calendar_id, eventId=event_id
            ).execute()
            private = dict(existing.get("extendedProperties", {}).get("private", {}))
            revision = int(private.get("financial_revision", "0"))
            if revision == new_revision and private.get("financial_operation") == operation_key:
                return existing
            if revision != expected_revision:
                raise RuntimeError("The calendar event changed during the operation.")
            etag = existing.get("etag")
            if not etag:
                raise RuntimeError("The calendar event has no concurrency token.")
            private["financial_revision"] = str(new_revision)
            private["financial_operation"] = operation_key
            body["extendedProperties"] = {"private": private}
        request = service().events().patch(
            calendarId=saved_calendar_id,
            eventId=event_id,
            body=body,
            sendUpdates="all" if attendees else "none",
        )
        if etag:
            request.headers["If-Match"] = etag
        return request.execute()
    except HttpError as error:
        raise RuntimeError("The calendar could not be updated.") from error


def delete_calendar_event(saved_calendar_id: str, event_id: str) -> None:
    """Remove one event. A missing event is already gone."""
    try:
        service().events().delete(
            calendarId=saved_calendar_id,
            eventId=event_id,
            sendUpdates="all",
        ).execute()
    except HttpError as error:
        if getattr(error, "resp", None) is not None and error.resp.status in {404, 410}:
            return
        raise


def delete_event(staff_id: str, event_id: str) -> None:
    delete_calendar_event(calendar_id(staff_id), event_id)
