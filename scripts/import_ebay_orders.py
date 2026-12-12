"""Step M: import the buyer's own eBay orders, through eBay's Trading API, as `purchased`
events.

    python scripts/import_ebay_orders.py --user <uuid>
    python scripts/import_ebay_orders.py --user <uuid> --send
    python scripts/import_ebay_orders.py --user <uuid> --days 30

Without --send it is a dry run: the orders are read and counted and nothing is stored.
eBay gives a buyer's orders for the last 90 days and no further back.

The token is the account holder's own eBay user token, put in .env as EBAY_USER_TOKEN by
the account holder. It is sent to api.ebay.com in a header and nowhere else. This script
prints counts, statuses and eBay's numeric error codes only: never the token, a title, a
price, an address or any other value from an order.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from typing import Callable

import httpx

from persona import ingest
from persona.collectors.ebay_orders import (
    MAX_DAYS,
    SKIP_REASONS,
    OrdersReplyError,
    build_events,
    orders_request,
    parse_orders,
)
from persona.config import ENV_PATH, ConfigError, load_config, read_env_file

SITE = "ebay"
TOKEN_NAME = "EBAY_USER_TOKEN"
API_URL = "https://api.ebay.com/ws/api.dll"
COMPATIBILITY_LEVEL = "1193"
SITE_ID = "0"  # the United States site
MAX_PAGES = 50
BATCH_SIZE = 500
# The newest moment asked for: eBay advises leaving the last two minutes out.
END_MARGIN = timedelta(minutes=2)


def post_orders(token: str, body: str) -> tuple[int, str]:
    """POST one GetOrders call and return (status code, reply text). Raises
    httpx.HTTPError when the connection fails.

    trust_env=False: connect directly and use httpx's own certificate bundle.
    """
    with httpx.Client(trust_env=False, timeout=60) as client:
        response = client.post(
            API_URL,
            content=body.encode("utf-8"),
            headers={
                "Content-Type": "text/xml",
                "X-EBAY-API-CALL-NAME": "GetOrders",
                "X-EBAY-API-SITEID": SITE_ID,
                "X-EBAY-API-COMPATIBILITY-LEVEL": COMPATIBILITY_LEVEL,
                "X-EBAY-API-IAF-TOKEN": token,
            },
        )
    return response.status_code, response.text


def read_token(environ=os.environ, env_path=ENV_PATH) -> str:
    """The token from the process environment, or from .env. Empty when there is none."""
    value = environ.get(TOKEN_NAME, "").strip()
    return value or read_env_file(env_path).get(TOKEN_NAME, "").strip()


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def days(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if not 1 <= number <= MAX_DAYS:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {MAX_DAYS}")
    return number


def read_orders(
    token: str,
    created_from: datetime,
    created_to: datetime,
    post: Callable[[str, str], tuple[int, str]],
    out: Callable[[str], None],
) -> tuple[list[dict], dict[str, int]] | None:
    """Read every page. Returns (the order lines, the counts), or None after a line that
    says what stopped it."""
    counts = dict.fromkeys(("pages", "orders", *SKIP_REASONS), 0)
    lines: list[dict] = []
    seen: set[str] = set()
    for number in range(1, MAX_PAGES + 1):
        try:
            status, text = post(token, orders_request(created_from, created_to, number))
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            out(f"The connection to eBay failed ({type(error).__name__}). Stopped.")
            return None
        if status != 200:
            out(f"eBay replied HTTP {status} on page {number}. Stopped.")
            return None
        try:
            page = parse_orders(text, seen)
        except OrdersReplyError as error:
            out(f"{error} Page {number}. Stopped.")
            return None
        if not page.ok:
            codes = ", ".join(page.error_codes) or "none given"
            out(f"eBay answered {page.ack or 'with no Ack'} on page {number}. Error codes: {codes}. Stopped.")
            return None
        counts["pages"] += 1
        counts["orders"] += page.orders
        for reason, count in (*page.orders_skipped.items(), *page.skipped.items()):
            counts[reason] += count
        lines.extend(page.lines)
        if not page.has_more:
            return lines, counts
    out(f"eBay still had more orders after {MAX_PAGES} pages. Stopped: nothing is stored from a read that is not whole.")
    return None


def main(
    argv: list[str] | None = None,
    post: Callable[[str, str], tuple[int, str]] = post_orders,
    send: Callable[[str, str, dict], tuple[int, str]] = ingest.send,
    now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="owner of the events")
    parser.add_argument("--days", type=days, default=MAX_DAYS, help=f"how far back, 1 to {MAX_DAYS}")
    parser.add_argument("--send", action="store_true", help="store the events (default: dry run)")
    args = parser.parse_args(argv)

    token = read_token()
    if not token:
        print(f"{TOKEN_NAME} is not set. The account holder puts their eBay user token in .env.", file=sys.stderr)
        return 1

    created_to = now() - END_MARGIN
    # One minute inside the limit, so the clock moving on does not put the start out of range.
    created_from = created_to - timedelta(days=args.days) + timedelta(minutes=3)
    read = read_orders(token, created_from, created_to, post, lambda line: print(line, file=sys.stderr))
    if read is None:
        return 1
    lines, counts = read
    events = build_events(lines)
    print(f"pages read: {counts['pages']}")
    print(f"orders read: {counts['orders']}")
    print(f"events built: {len(events)}")
    print(f"orders and lines skipped: {sum(counts[reason] for reason in SKIP_REASONS)}")
    for reason in SKIP_REASONS:
        print(f"  {reason}: {counts[reason]}")
    if not args.send:
        print("Dry run: nothing was stored. Add --send to store the events.")
        return 0
    if not events:
        print("Nothing to store.")
        return 0

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    run_id = str(uuid.uuid4())
    print(f"Run id: {run_id}")
    totals = {"received": 0, "inserted": 0, "duplicates": 0}
    for number, start in enumerate(range(0, len(events), BATCH_SIZE), start=1):
        batch = events[start : start + BATCH_SIZE]
        body = {"site": SITE, "user_id": args.user, "run_id": run_id, "events": batch}
        status, text = send(config.ingest_url, config.ingest_token, body)
        print(f"Batch {number}: {len(batch)} events, status {status}")
        if status != 200:
            # The backend's refusal names a rule, never a value from an event.
            print(f"Ingest replied {status}: {text.replace(token, '<token redacted>')[:300]}", file=sys.stderr)
            return 1
        try:
            reply = json.loads(text)
            for name in totals:
                totals[name] += int(reply[name])
        except (ValueError, KeyError, TypeError):
            print("The reply did not hold the event counts.", file=sys.stderr)
            return 1
    print(
        f"Totals: received {totals['received']}, inserted {totals['inserted']}, "
        f"duplicates {totals['duplicates']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
