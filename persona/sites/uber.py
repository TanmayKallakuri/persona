"""Uber: the replies of the trips pages' own requests in, one event for each trip out.

riders.uber.com reads its trips with three GraphQL operations on /graphql: Activities
(the list, which carries little more than each trip's id), GetTrip (one trip) and
GetReceipt (one trip's receipt, as HTML). The functions here take those replies' JSON,
already captured. They open nothing and send nothing.

A trip is a ride, not a thing bought in a shop, so event() writes it with the type
`booked`, which the events table takes. The event keeps the product ("UberX"), the fare
and the status. It keeps no address and no driver's name: trip_record() holds those for
a caller that is allowed them.

Adapted from PDP-Connect/data-connectors at commit 55b39b8 (connectors/uber/parsers.ts
and types.ts), Apache License 2.0. The streams' schemas are schemas/uber.trips.json and
schemas/uber.receipts.json, copied from the same commit. See NOTICE.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from persona.sites import MAX_NAME_CHARS, utc_iso

MERCHANT = "Uber"
NO_PRODUCT = "Uber trip"  # the event's name when the replies name no product
AMOUNT_LIMIT = 10**12  # cents: the events table keeps numeric(12, 2)

_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_NEGATIVE = re.compile(r"^-|\(.*\)$")
_TRIP_ADDRESS = re.compile(r"/trips/([a-f0-9-]+)", re.IGNORECASE)
_FARE_LINE = re.compile(
    r'data-testid="fare_line_item_label_([a-z0-9_]+)"[^>]*>([^<]+)<[\s\S]*?'
    r'data-testid="fare_line_item_amount_\1"[^>]*>([^<]+)<'
)
_SYMBOL = re.compile(r"\s*(\$|€|£|CHF|¥)")
_CODES = {"$": "USD", "€": "EUR", "£": "GBP", "CHF": "CHF", "¥": "JPY"}
_HOURS = re.compile(r"(\d+)\s*(?:hours?|hrs?)\b", re.IGNORECASE)
_MINUTES = re.compile(r"(\d+)\s*(?:minutes?|mins?)\b", re.IGNORECASE)
_UNITS = {"kilometers": 1000.0, "miles": 1609.344}


def cents(raw: object) -> int | None:
    """ "$18.42", "-$4.50", "(4.50)", "CHF21.31" as whole cents. None when no number
    can be read."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    match = _NUMBER.search(text.replace(",", ""))
    if not match:
        return None
    try:
        amount = int((Decimal(match.group()) * 100).to_integral_value(ROUND_HALF_UP))
    except InvalidOperation:
        return None
    return -amount if _NEGATIVE.search(text) else amount


def currency_code(raw: object) -> str | None:
    """The currency of a fare text, from its sign, by the source's own short table."""
    match = _SYMBOL.match(raw) if isinstance(raw, str) else None
    return _CODES.get(match.group(1)) if match else None


def _inside(body: object, *names: str) -> object:
    for name in names:
        body = body.get(name) if isinstance(body, dict) else None
    return body


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def trip_ids(body: object) -> tuple[list[str], str | None]:
    """The trip ids of one Activities reply, in its order, and the token of the next
    page (None on the last). An id is the row's uuid, else the one in its Details link."""
    page = _inside(body, "data", "activities", "past")
    rows = page.get("activities") if isinstance(page, dict) else None
    ids: list[str] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        found = _text(row.get("uuid"))
        buttons = row.get("buttons") if isinstance(row.get("buttons"), list) else []
        for button in [] if found else buttons:
            match = _TRIP_ADDRESS.search(button.get("url") or "") if isinstance(button, dict) else None
            if match:
                found = match.group(1)
                break
        if found and found not in ids:
            ids.append(found)
    token = page.get("nextPageToken") if isinstance(page, dict) else None
    return ids, token if isinstance(token, str) and token else None


def distance_meters(distance: object, unit: object) -> float | None:
    if not isinstance(distance, str) or not distance.strip() or unit not in _UNITS:
        return None
    try:
        value = float(distance)
    except ValueError:
        return None
    return value * _UNITS[unit] if value == value else None


def duration_seconds(duration: object) -> int | None:
    """ "35 minutes" or "1 hour 12 minutes" as seconds. None when it names neither."""
    if not isinstance(duration, str):
        return None
    hours, minutes = _HOURS.search(duration), _MINUTES.search(duration)
    if not (hours or minutes):
        return None
    return (int(hours.group(1)) if hours else 0) * 3600 + (int(minutes.group(1)) if minutes else 0) * 60


def trip_record(trip_id: str, body: object) -> dict | None:
    """One trip as the source's `trips` stream writes it, from a GetTrip reply. None
    when the reply holds no trip."""
    trip = _inside(body, "data", "getTrip", "trip")
    if not isinstance(trip, dict):
        return None
    summary = _inside(body, "data", "getTrip", "receipt")
    summary = summary if isinstance(summary, dict) else {}
    stops = [stop for stop in trip.get("waypoints") or [] if isinstance(stop, str)]
    distance, unit = summary.get("distance"), summary.get("distanceLabel")
    duration = summary.get("duration")
    return {
        "id": trip_id,
        "status": _text(trip.get("status")),
        "requested_at": utc_iso(trip.get("beginTripTime")),
        "completed_at": utc_iso(trip.get("dropoffTime")),
        "pickup_address": stops[0] if stops else None,
        "dropoff_address": stops[-1] if len(stops) > 1 else None,
        "driver_name": _text(trip.get("driver")),
        "fare_total": _text(trip.get("fare")),
        "fare_total_cents": cents(trip.get("fare")),
        "distance_meters": distance_meters(distance, unit),
        "duration_seconds": duration_seconds(duration),
        "distance_display": (
            f"{distance} {unit}" if isinstance(distance, str) and unit in _UNITS else None
        ),
        "duration_display": duration if isinstance(duration, str) else None,
        "product_type": _text(summary.get("vehicleType")) or _text(trip.get("vehicleDisplayName")),
        "is_surge": trip.get("isSurgeTrip") if isinstance(trip.get("isSurgeTrip"), bool) else None,
    }


def receipt_record(trip_id: str, body: object) -> dict | None:
    """One receipt as the source's `receipts` stream writes it, from a GetReceipt reply.
    The lines are read from the receipt's own data-testid marks, never from its wording.
    None when the receipt shows no fare line at all."""
    html = _inside(body, "data", "getReceipt", "receiptData")
    lines = [
        (slug, label.strip(), amount.strip())
        for slug, label, amount in (_FARE_LINE.findall(html) if isinstance(html, str) else [])
        if label.strip() and amount.strip()
    ]
    if not lines:
        return None
    total = next((amount for slug, _, amount in lines if slug == "fare_total"), None)
    return {
        "id": trip_id,
        "trip_id": trip_id,
        "currency": currency_code(total),
        "fare_total": total,
        "fare_total_cents": cents(total),
        "fare_breakdown": [
            {"label": label, "amount_cents": cents(amount)}
            for slug, label, amount in lines
            if slug != "fare_total"
        ],
    }


def event(trip_id: str, trip_body: object, receipt_body: object = None) -> dict | None:
    """The one event of a trip, from its GetTrip reply and, when there is one, its
    GetReceipt reply. None when the trip has no id or no readable start time.

    The fare is the receipt's total when the receipt has one, else the trip's own."""
    trip = trip_record(trip_id, trip_body) if _text(trip_id) else None
    if trip is None or trip["requested_at"] is None:
        return None
    receipt = receipt_record(trip_id, receipt_body) or {}
    fare = receipt.get("fare_total") or trip["fare_total"]
    amount = cents(fare)
    name = trip["product_type"]
    return {
        "collector": "session",
        "type": "booked",
        "occurred_at": trip["requested_at"],
        "item_ref": trip_id.strip(),
        "merchant": MERCHANT,
        "amount": amount / 100 if amount is not None and abs(amount) < AMOUNT_LIMIT else None,
        "currency": currency_code(fare),
        "payload": {
            "name": name if name and len(name) <= MAX_NAME_CHARS else NO_PRODUCT,
            "quantity": 1,
            "price": fare,
            "status": trip["status"],
        },
        "raw_ref": trip_id.strip(),
    }
