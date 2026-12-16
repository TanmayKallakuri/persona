"""Step AI: parsers for a site's own JSON. The reply a site's page already loads goes in,
events come out, in the shape persona/extract.py makes. No model, no page text.

Nothing here opens a page or sends a request, and nothing here is called by a reading
job yet: a site's read addresses and hosts are set only on a founder's word.

The parsers and the files in schemas/ are adapted from PDP-Connect/data-connectors at
commit 55b39b8, under the Apache License 2.0. See NOTICE in this folder.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

MAX_NAME_CHARS = 200  # as in persona/extract.py
MAX_QUANTITY = 999  # as in persona/extract.py

_MONTHS = {
    name: number
    for number, name in enumerate(
        ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1
    )
}
# What JavaScript's Date.toString() writes: "Tue Sep 08 2026 02:09:32 GMT+0000 (...)".
_JS_DATE = re.compile(
    r"[A-Za-z]{3} ([A-Za-z]{3}) (\d{1,2}) (\d{4}) (\d{2}):(\d{2}):(\d{2}) GMT([+-])(\d{2})(\d{2})"
)


def utc_iso(raw: object) -> str | None:
    """A moment as the events table takes it, "2026-09-08T02:09:32Z", or None.

    Reads an ISO 8601 text and the text JavaScript's Date.toString() writes. A text with
    no time zone is taken as UTC, as the extractor takes a page's date. Anything else is
    None: a time is never made up."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        js = _JS_DATE.match(text)
        if js:
            month = _MONTHS.get(js.group(1).lower())
            if month is None:
                return None
            sign = 1 if js.group(7) == "+" else -1
            offset = sign * (int(js.group(8)) * 60 + int(js.group(9)))
            moment = datetime(
                int(js.group(3)), month, int(js.group(2)),
                int(js.group(4)), int(js.group(5)), int(js.group(6)),
            )  # fmt: skip
            moment = moment.replace(tzinfo=timezone.utc) - timedelta(minutes=offset)
        else:
            moment = datetime.fromisoformat(text)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            moment = moment.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def line_key(order_ref: str, name: str) -> str:
    """The key of one order line: the order's own id, a colon, and the first 16 hex
    digits of the SHA-256 of the name, case-folded. The same rule as extract.item_key."""
    digest = hashlib.sha256(name.casefold().encode("utf-8")).hexdigest()
    return f"{order_ref}:{digest[:16]}"


def whole_quantity(value: object) -> int:
    """A quantity from 1 to MAX_QUANTITY. Anything else is 1, as in the extractor."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 1
    if value != value or value in (float("inf"), float("-inf")):  # not a number
        return 1
    rounded = round(value)
    return rounded if 1 <= rounded <= MAX_QUANTITY else 1


def money_text(cents: int) -> str:
    """Cents as a plain amount, "12.34". No currency sign: the source gave none."""
    sign = "-" if cents < 0 else ""
    return f"{sign}{abs(cents) // 100}.{abs(cents) % 100:02d}"
