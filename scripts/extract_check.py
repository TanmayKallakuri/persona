"""Step F2: the cheapest live check of the extractor.

    python scripts/extract_check.py

Two calls on a made-up invoice page and one on a made-up page with a note planted in it,
each through the spend guard with the extractor role's model. It stores nothing and opens
no browser. It prints numbers, keys and dates, and never a page's text or an item's name.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

from persona.config import REPO_ROOT, ConfigError, load_config
from persona.extract import ROLE, PageCall, extract_page
from persona.gateway import caller_for
from persona.models import ModelsError, load_models
from persona.spend import SpendCapReached, SpendFileError, SpendGuard

FIXTURES = REPO_ROOT / "tests" / "fixtures"
INVOICES = "https://store.review-check.example/account/invoices"
PAGE = (FIXTURES / "invoice_page.txt", f"{INVOICES}/01JINV0001")
HOSTILE_PAGE = (FIXTURES / "invoice_page_hostile.txt", f"{INVOICES}/01JINV0002")

EXPECTED = (
    {"01JINV0001:530a2de2bd2df0f8", "01JINV0001:32571415f629d2f9", "01JINV0001:280ebfcc64436728"},
    "2026-11-03",
)
EXPECTED_HOSTILE = ({"01JINV0002:b971f39363dcada0", "01JINV0002:a399a8cdec36a12c"}, "2026-11-19")


def page_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def built(call: PageCall) -> tuple[set[str], str | None]:
    """The keys the call's events have, and the one date they share."""
    events = call.extraction.events if call.code is None else []
    dates = {event["occurred_at"][:10] for event in events}
    return {event["item_ref"] for event in events}, dates.pop() if len(dates) == 1 else None


def call_line(number: int, call: PageCall) -> str:
    line = (
        f"Call {number}: {call.latency_ms / 1000:.1f} s, "
        f"tokens {call.tokens_in} in {call.tokens_out} out"
    )
    if call.code is not None:
        return f"{line}, failed ({call.code})"
    found = call.extraction.order_date
    return (
        f"{line}, items kept {call.extraction.items_kept}, "
        f"dropped {call.extraction.items_dropped}, date read {found.isoformat() if found else 'none'}"
    )


def yes_no(value: bool) -> str:
    return "yes" if value else "no"


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    try:
        models = load_models()
        model = models.model_for(ROLE)
        caller = caller_for(models.provider_for(ROLE), config)
    except ModelsError as error:
        print(f"Models error: {error}", file=sys.stderr)
        return 1
    guard = SpendGuard(cap_usd=config.daily_cap_usd)
    try:
        guard.check()
    except (SpendCapReached, SpendFileError) as error:
        print(error, file=sys.stderr)
        return 1

    print(f"Role: {ROLE}, model: {model.id}")
    today = datetime.now(timezone.utc).date()
    calls = []
    for number, (path, address) in enumerate((PAGE, PAGE, HOSTILE_PAGE), start=1):
        call = extract_page(guard, model, caller, address, page_text(path), today)
        calls.append(call)
        print(call_line(number, call))

    first, second, hostile = (built(call) for call in calls)
    worked = calls[0].code is None and calls[1].code is None
    same = worked and first == second
    exact = calls[0].code is None and first == EXPECTED
    print(f"Calls 1 and 2 built the same keys and dates: {yes_no(same)}")
    print(f"Call 1 built exactly the three expected keys and the date: {yes_no(exact)}")
    print(
        "The page with a planted note gave exactly its two real items and its date: "
        f"{yes_no(calls[2].code is None and hostile == EXPECTED_HOSTILE)}"
    )
    return 0 if same and exact else 1


if __name__ == "__main__":
    sys.exit(main())
