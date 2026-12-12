"""eBay collector: the buyer's own orders, from eBay's Trading API call GetOrders, become
`purchased` events.

Pure functions. They build the request body and read the reply's text; they make no call.
Only the elements named below are read. The reply also carries the buyer's address, names
and email addresses: none of those ever enters an event or a count.

An order line becomes an event only when its order is Completed. One event per order line.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

NAMESPACE = "urn:ebay:apis:eBLBaseComponents"
ENTRIES_PER_PAGE = 100  # the most GetOrders gives on one page
MAX_DAYS = 90  # GetOrders goes back 90 days and no further
TITLE_CHARS = 300

ACK_OK = ("Success", "Warning")
COMPLETED = "Completed"

SKIP_NOT_COMPLETED = "order not completed"
SKIP_NO_ORDER_ID = "order with no id"
SKIP_BAD_TIME = "order time not in the form YYYY-MM-DDTHH:MM:SS(.sss)Z"
SKIP_NO_LINE_ID = "line with no id"
SKIP_NO_TITLE = "line with no title"
SKIP_BAD_QUANTITY = "quantity not a whole number of 1 or more"
SKIP_BAD_PRICE = "price not an amount with a three-letter currency"
SKIP_REPEATED_LINE = "line already seen in this run"
SKIP_REASONS = (
    SKIP_NOT_COMPLETED, SKIP_NO_ORDER_ID, SKIP_BAD_TIME, SKIP_NO_LINE_ID, SKIP_NO_TITLE,
    SKIP_BAD_QUANTITY, SKIP_BAD_PRICE, SKIP_REPEATED_LINE,
)  # fmt: skip

_TIME_FORM = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\.[0-9]{1,6})?Z")
_LINE_ID = re.compile(r"[0-9A-Za-z-]{1,60}")
_WHOLE_NUMBER = re.compile(r"[0-9]{1,6}")
_AMOUNT = re.compile(r"[0-9]{1,9}(\.[0-9]{1,4})?")
_CURRENCY = re.compile(r"[A-Z]{3}")
_CODE = re.compile(r"[0-9]{1,10}")


class OrdersReplyError(Exception):
    """The reply cannot be read as a GetOrders reply. The message holds nothing from it."""


@dataclass
class OrdersPage:
    ack: str  # Success, Warning, Failure, PartialFailure, or "" when the reply names none
    error_codes: list[str] = field(default_factory=list)  # eBay's numeric codes, nothing else
    has_more: bool = False
    orders: int = 0
    lines: list[dict] = field(default_factory=list)  # one per order line that passed every check
    skipped: dict[str, int] = field(default_factory=dict)  # order lines skipped, per reason
    orders_skipped: dict[str, int] = field(default_factory=dict)  # whole orders skipped, per reason

    @property
    def ok(self) -> bool:
        return self.ack in ACK_OK


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def orders_request(created_from: datetime, created_to: datetime, page: int) -> str:
    """The body of a GetOrders call for the buyer's orders created in the window. It holds
    no token: the token goes in a header."""
    if created_from.tzinfo is None or created_to.tzinfo is None:
        raise ValueError("the window needs times with a time zone")
    if not created_from < created_to:
        raise ValueError("the window is empty")
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise ValueError("the page number starts at 1")
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        f'<GetOrdersRequest xmlns="{NAMESPACE}">\n'
        f"  <CreateTimeFrom>{_stamp(created_from)}</CreateTimeFrom>\n"
        f"  <CreateTimeTo>{_stamp(created_to)}</CreateTimeTo>\n"
        "  <OrderRole>Buyer</OrderRole>\n"
        "  <OrderStatus>All</OrderStatus>\n"
        "  <Pagination>\n"
        f"    <EntriesPerPage>{ENTRIES_PER_PAGE}</EntriesPerPage>\n"
        f"    <PageNumber>{page}</PageNumber>\n"
        "  </Pagination>\n"
        "</GetOrdersRequest>\n"
    )


def _name(tag: str) -> str:
    return f"{{{NAMESPACE}}}{tag}"


def _text(parent, *path: str) -> str | None:
    """The trimmed text of the element at the path under parent, or None."""
    element = parent
    for tag in path:
        if element is None:
            return None
        element = element.find(_name(tag))
    if element is None or element.text is None or not element.text.strip():
        return None
    return element.text.strip()


def _time(value: str | None) -> str | None:
    """The time to the second, as YYYY-MM-DDTHH:MM:SSZ, or None when it is not a time."""
    match = _TIME_FORM.fullmatch(value or "")
    if match is None:
        return None
    try:
        datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%S")
    except ValueError:  # the form fits but it is not a time, such as month 13
        return None
    return match.group(1) + "Z"


def parse_orders(reply: str, seen: set[str] | None = None) -> OrdersPage:
    """Read one page of a GetOrders reply. seen holds the line ids of earlier pages and is
    added to. Raises OrdersReplyError when the text is not a GetOrders reply."""
    seen = set() if seen is None else seen
    try:
        root = ET.fromstring(reply)
    except (ET.ParseError, ValueError, TypeError):
        raise OrdersReplyError("The reply is not XML.") from None
    if root.tag != _name("GetOrdersResponse"):
        raise OrdersReplyError("The reply is not a GetOrders reply.")

    page = OrdersPage(ack=_text(root, "Ack") or "")
    page.skipped = dict.fromkeys(SKIP_REASONS[3:], 0)
    page.orders_skipped = dict.fromkeys(SKIP_REASONS[:3], 0)
    for error in root.findall(_name("Errors")):
        code = _text(error, "ErrorCode") or ""
        page.error_codes.append(code if _CODE.fullmatch(code) else "unknown")
    page.has_more = (_text(root, "HasMoreOrders") or "").lower() == "true"

    array = root.find(_name("OrderArray"))
    for order in array.findall(_name("Order")) if array is not None else []:
        page.orders += 1
        if _text(order, "OrderStatus") != COMPLETED:
            page.orders_skipped[SKIP_NOT_COMPLETED] += 1
            continue
        if _text(order, "OrderID") is None:
            page.orders_skipped[SKIP_NO_ORDER_ID] += 1
            continue
        created = _time(_text(order, "CreatedTime"))
        if created is None:
            page.orders_skipped[SKIP_BAD_TIME] += 1
            continue
        transactions = order.find(_name("TransactionArray"))
        for line in transactions.findall(_name("Transaction")) if transactions is not None else []:
            reason, made = _line(line, created, seen)
            if reason is not None:
                page.skipped[reason] += 1
            else:
                page.lines.append(made)
    return page


def _line(line, created: str, seen: set[str]) -> tuple[str | None, dict | None]:
    """(the reason the order line is skipped, None) or (None, its values)."""
    line_id = _text(line, "OrderLineItemID")
    if line_id is None or not _LINE_ID.fullmatch(line_id):
        return SKIP_NO_LINE_ID, None
    title = _text(line, "Item", "Title")
    if title is None:
        return SKIP_NO_TITLE, None
    quantity = _text(line, "QuantityPurchased") or ""
    if not _WHOLE_NUMBER.fullmatch(quantity) or int(quantity) < 1:
        return SKIP_BAD_QUANTITY, None
    price = line.find(_name("TransactionPrice"))
    amount = (price.text or "").strip() if price is not None else ""
    currency = price.get("currencyID", "") if price is not None else ""
    if not _AMOUNT.fullmatch(amount) or not _CURRENCY.fullmatch(currency):
        return SKIP_BAD_PRICE, None
    try:
        unit = Decimal(amount)
    except InvalidOperation:
        return SKIP_BAD_PRICE, None
    if line_id in seen:
        return SKIP_REPEATED_LINE, None
    # Marked as seen only now: a line that failed a check does not hide a later good one.
    seen.add(line_id)
    return None, {
        "line_id": line_id,
        "created": created,
        "title": title[:TITLE_CHARS],
        "quantity": int(quantity),
        "unit_price": unit,
        "currency": currency,
    }


def build_events(lines: list[dict]) -> list[dict]:
    """One `purchased` event per order line. amount is the line's price: the price of one
    unit times the quantity, without shipping or tax and with no rounding. The payload's
    price is the price of one unit, as eBay wrote it."""
    events = []
    for line in lines:
        total = line["unit_price"] * line["quantity"]
        events.append(
            {
                "collector": "api",
                "type": "purchased",
                "occurred_at": line["created"],
                "item_ref": f"line:{line['line_id']}",
                "merchant": "eBay",
                "category": None,
                "amount": float(total),
                "currency": line["currency"],
                "payload": {
                    "name": line["title"],
                    "quantity": line["quantity"],
                    "price": str(line["unit_price"]),
                },
                "raw_ref": None,
            }
        )
    return events
