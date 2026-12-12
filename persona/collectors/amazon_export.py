"""Amazon data export collector: search history rows become `searched` events.

Pure functions. They take the parsed rows of `Search Queries.csv`, not a path. Only the
columns on the allow-list are read; any other column never enters an event.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Iterable, Mapping

QUERY_ID = "Query ID"
FIRST_SEARCH_TIME = "First Search Time (GMT)"
DEPARTMENT = "Department"

# Payload key -> column header, by the rule that reads the cell.
TEXT_COLUMNS = {
    "keywords": "Keywords",
    "search_type": "Search Type (Keyword,Visual,Browse)",
    "search_domain": "First Search Domain",
    "first_added_item": "First Added Item",
    "first_purchased_item": "First Purchased Item",
}
TIME_COLUMNS = {"last_search_at": "Last search Time (GMT)"}
FLAG_COLUMNS = {
    "clicked": "Clicked Any Item (Y/N)",
    "added_to_cart": "Added Any Item (Y/N)",
    "purchased": "Purchased Any Item (Y/N)",
    "reformulated": "Query Reformulated (Y/N)",
    "abandoned": "Query Abandoned (Y/N)",
}
WHOLE_NUMBER_COLUMNS = {
    "clicked_items": "Number of Clicked Items",
    "cart_items": "Number of Items Added to Cart",
    "ordered_items": "Number of Items Ordered",
}
NUMBER_COLUMNS = {"max_purchase_price": "Maximum Purchase Price"}

# The 18 columns the collector reads, by exact header name.
ALLOWED_COLUMNS = (
    QUERY_ID,
    FIRST_SEARCH_TIME,
    DEPARTMENT,
    *TEXT_COLUMNS.values(),
    *TIME_COLUMNS.values(),
    *FLAG_COLUMNS.values(),
    *WHOLE_NUMBER_COLUMNS.values(),
    *NUMBER_COLUMNS.values(),
)

SKIP_EMPTY_QUERY_ID = "empty Query ID"
SKIP_BAD_FIRST_SEARCH_TIME = "First Search Time (GMT) not in the form YYYY-MM-DDTHH:MM:SSZ"
SKIP_REPEATED_QUERY_ID = "Query ID already seen in this file"
SKIP_REASONS = (SKIP_EMPTY_QUERY_ID, SKIP_BAD_FIRST_SEARCH_TIME, SKIP_REPEATED_QUERY_ID)

_TIME_FORM = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_WHOLE_NUMBER = re.compile(r"[0-9]+")
_NUMBER = re.compile(r"[0-9]+(\.[0-9]+)?")


def missing_headers(headers: Iterable[str]) -> list[str]:
    """The allow-listed headers that the file does not have."""
    present = set(headers)
    return [name for name in ALLOWED_COLUMNS if name not in present]


def _text(value: str | None) -> str | None:
    """The cell as it is. An empty cell and `Not Applicable` in any letter case are null."""
    if value is None or value.strip() == "" or value.strip().lower() == "not applicable":
        return None
    return value


def _time(value: str | None) -> str | None:
    value = _text(value)
    if value is None or not _TIME_FORM.fullmatch(value):
        return None
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:  # the form fits but it is not a time, such as month 13
        return None
    return value


def _flag(value: str | None) -> bool | None:
    value = _text(value)
    if value is None:
        return None
    return {"yes": True, "no": False}.get(value.lower())


def _whole_number(value: str | None) -> int | None:
    value = _text(value)
    if value is None or not _WHOLE_NUMBER.fullmatch(value):
        return None
    return int(value)


def _number(value: str | None) -> float | None:
    value = _text(value)
    if value is None or not _NUMBER.fullmatch(value):
        return None
    return float(value)


def build_events(rows: Iterable[Mapping[str, str | None]]) -> tuple[list[dict], dict[str, int]]:
    """Turn the file's rows into events, plus the number of rows skipped per reason."""
    events: list[dict] = []
    skipped = dict.fromkeys(SKIP_REASONS, 0)
    seen: set[str] = set()
    for row in rows:
        query_id = _text(row.get(QUERY_ID))
        if query_id is None:
            skipped[SKIP_EMPTY_QUERY_ID] += 1
            continue
        occurred_at = _time(row.get(FIRST_SEARCH_TIME))
        if occurred_at is None:
            skipped[SKIP_BAD_FIRST_SEARCH_TIME] += 1
            continue
        if query_id in seen:
            skipped[SKIP_REPEATED_QUERY_ID] += 1
            continue
        # Marked as seen only now: a row that failed a check does not hide a later good row.
        seen.add(query_id)

        payload: dict = {}
        for rule, columns in (
            (_text, TEXT_COLUMNS),
            (_time, TIME_COLUMNS),
            (_flag, FLAG_COLUMNS),
            (_whole_number, WHOLE_NUMBER_COLUMNS),
            (_number, NUMBER_COLUMNS),
        ):
            for key, header in columns.items():
                payload[key] = rule(row.get(header))
        events.append(
            {
                "collector": "export",
                "type": "searched",
                "occurred_at": occurred_at,
                "item_ref": f"query:{query_id}",
                "merchant": "Amazon",
                "category": _text(row.get(DEPARTMENT)),
                "amount": None,
                "currency": None,
                "payload": payload,
                "raw_ref": None,
            }
        )
    return events, skipped
