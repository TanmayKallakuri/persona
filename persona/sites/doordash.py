"""DoorDash: the reply of the orders page's own request in, purchase events out.

The orders page (www.doordash.com/orders) loads its list with a GraphQL request named
getConsumerOrdersWithDetails. events() takes that reply's JSON, already captured, and
returns events in the shape persona/extract.py makes. It opens nothing and sends nothing.

One event for each order line when the reply carries the lines (orderItems). When it does
not, one event for the order, named after the restaurant. An order with no id or no
readable time is left out, and so is one the reply marks cancelled or refunded.

Adapted from PDP-Connect/data-connectors at commit 55b39b8 (connectors/doordash/
parsers.ts and types.ts), Apache License 2.0. The stream's schema is
schemas/doordash.orders.json, copied from the same commit. See NOTICE.
"""

from __future__ import annotations

import re

from persona.sites import MAX_NAME_CHARS, line_key, money_text, utc_iso, whole_quantity

MAX_DEPTH = 6  # how deep the order list is looked for in a reply
NOT_BOUGHT = {"cancelled", "canceled", "refunded"}
AMOUNT_LIMIT = 10**12  # cents: the events table keeps numeric(12, 2)

_DOLLARS = re.compile(r"\$?(\d+|\d{1,3}(?:,\d{3})+)\.(\d{2})")
_ORDER_FIELDS = ("orderUuid", "store", "createdAt", "deliveryStatus")


def cents(value: object) -> int | None:
    """Money as whole cents, or None. DoorDash writes money as {unitAmount: cents,
    displayString}. A bare number is cents. A text is read only in the form "$12.34"."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return round(value) if value == value and abs(value) != float("inf") else None
    if isinstance(value, str):
        match = _DOLLARS.fullmatch(value.strip())
        if not match:
            return None
        return int(match.group(1).replace(",", "")) * 100 + int(match.group(2))
    if isinstance(value, dict):
        unit = value.get("unitAmount")
        if isinstance(unit, (int, float)) and not isinstance(unit, bool):
            return cents(unit)
        return cents(value.get("displayString")) if value.get("displayString") else None
    return None


def _price_text(value: object) -> str | None:
    """A price as the reply shows it, else as plain cents, else None."""
    shown = value.get("displayString") if isinstance(value, dict) else value
    if isinstance(shown, str) and shown.strip():
        return shown.strip()
    amount = cents(value)
    return None if amount is None else money_text(amount)


def _amount(amount_cents: int | None) -> float | None:
    if amount_cents is None or abs(amount_cents) >= AMOUNT_LIMIT:
        return None
    return amount_cents / 100


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _is_order(value: object) -> bool:
    return isinstance(value, dict) and any(name in value for name in _ORDER_FIELDS)


def _is_order_list(values: list) -> bool:
    return _is_order(next((value for value in values if value is not None), None))


def _find(body: object, depth: int, fallback: list) -> list | None:
    """The first list in the reply whose first entry looks like an order. DoorDash has
    moved that list before, so the whole reply is walked, MAX_DEPTH deep."""
    if body is None or depth > MAX_DEPTH:
        return None
    if isinstance(body, list):
        if _is_order_list(body):
            return body
        for entry in body:
            found = _find(entry, depth + 1, fallback)
            if found is not None:
                return found
        return None
    if isinstance(body, dict):
        for value in body.values():
            if isinstance(value, list) and _is_order_list(value):
                return value
        for name, value in body.items():
            if name == "orders" and isinstance(value, list) and value and not fallback:
                fallback.append(value)
            found = _find(value, depth + 1, fallback)
            if found is not None:
                return found
    return None


def find_orders(body: object) -> list[dict]:
    """The orders of one reply: the entries of its order list that carry an id."""
    data = body["data"] if isinstance(body, dict) and "data" in body else body
    fallback: list = []
    rows = _find(data, 0, fallback)
    if rows is None:
        rows = fallback[0] if fallback else []
    return [row for row in rows if isinstance(row, dict) and _text(row.get("orderUuid"))]


def order_record(node: dict) -> dict:
    """One order as the source's `orders` stream writes it. Amounts are whole cents."""
    address = node.get("deliveryAddress") if isinstance(node.get("deliveryAddress"), dict) else {}
    store = node.get("store") if isinstance(node.get("store"), dict) else {}
    items = node.get("orderItems")
    total = cents(node.get("totalCharged"))
    return {
        "id": node["orderUuid"],
        "order_date": utc_iso(node.get("createdAt")),
        "restaurant_name": _text(store.get("name")),
        "status": node.get("deliveryStatus") if isinstance(node.get("deliveryStatus"), str) else None,
        "subtotal_cents": cents(node.get("subtotal")),
        "tax_cents": cents(node.get("tax")),
        "tip_cents": cents(node.get("tip")),
        "delivery_fee_cents": cents(node.get("deliveryFee")),
        "service_fee_cents": cents(node.get("serviceFee")),
        "total_cents": total if total is not None else cents(node.get("grandTotal")),
        "delivery_address": address.get("printableAddress")
        or address.get("formattedAddress")
        or address.get("shortName")
        or None,
        "payment_method_summary": None,  # the reply carries none
        "item_count": len(items) if isinstance(items, list) else None,
    }


def events(body: object) -> list[dict]:
    """The purchase events of one captured reply. It never raises on a reply it cannot
    read: it returns what it could read, and an empty list for a reply with no orders."""
    found: list[dict] = []
    seen: set[str] = set()
    for node in find_orders(body):
        record = order_record(node)
        order_id, at = record["id"].strip(), record["order_date"]
        if order_id in seen or at is None:
            continue
        seen.add(order_id)
        if (record["status"] or "").casefold() in NOT_BOUGHT:
            continue
        restaurant = record["restaurant_name"]
        base = {
            "collector": "session",
            "type": "purchased",
            "occurred_at": at,
            "merchant": restaurant,
            "raw_ref": order_id,
        }

        kept: dict[str, int] = {}  # key -> how many lines of this order share it
        lines = node.get("orderItems") if isinstance(node.get("orderItems"), list) else []
        for item in lines:
            name = _text(item.get("name")) if isinstance(item, dict) else None
            if name is None or len(name) > MAX_NAME_CHARS:
                continue
            key = line_key(order_id, name)
            kept[key] = kept.get(key, 0) + 1
            if kept[key] > 1:
                key = f"{key}:{kept[key]}"
            quantity = whole_quantity(item.get("quantity"))
            unit = cents(item.get("price"))
            found.append(
                {
                    **base,
                    "item_ref": key,
                    "amount": _amount(None if unit is None else unit * quantity),
                    "payload": {
                        "name": name,
                        "quantity": quantity,
                        "price": _price_text(item.get("price")),
                    },
                }
            )
        if kept or restaurant is None or len(restaurant) > MAX_NAME_CHARS:
            continue
        # No lines in the reply: the order itself is the one thing known to be bought.
        total = node.get("totalCharged")
        total = total if total is not None else node.get("grandTotal")
        found.append(
            {
                **base,
                "item_ref": order_id,
                "amount": _amount(record["total_cents"]),
                "payload": {"name": restaurant, "quantity": 1, "price": _price_text(total)},
            }
        )
    return found
