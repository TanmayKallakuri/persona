"""Step AY: have Plaid remove the banks that are gone from Persona.

    python scripts/forget_plaid_items.py

When a user deletes everything, or a bank connection is begun and never finished, the
bank's Item is still valid at Plaid. The database queues it, and the backend does the
rest: the plaid function tells Plaid to remove each queued Item and then deletes its
token. This script only asks for that and prints counts. It names no bank itself, and
it never prints a token or a key. It exits 1 when an Item was not removed.

One call takes 50 Items at most. Nothing runs this on a schedule yet.
"""

from __future__ import annotations

import json
import sys

import httpx

from persona.config import ConfigError, load_config
from persona.google_read import google_url, http_post

BATCH = 50  # what the database hands the function in one call


def plaid_url(ingest_url: str) -> str:
    """INGEST_URL with its last path segment replaced by plaid."""
    return google_url(ingest_url).rsplit("/", 1)[0] + "/plaid"


def main(post=http_post, out=print, config=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        config = config or load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    try:
        status, text = post(plaid_url(config.ingest_url), config.ingest_token, {"op": "forget"})
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        out(f"The plaid endpoint was not reached ({type(error).__name__}).")
        return 1
    try:
        reply = json.loads(text)
    except (ValueError, RecursionError):
        reply = None
    if not isinstance(reply, dict):
        reply = {}
    counts = [reply.get(key) for key in ("queued", "removed", "gone", "failed")]
    if status != 200 or not all(isinstance(count, int) and not isinstance(count, bool) and count >= 0 for count in counts):
        out(f"The plaid endpoint replied {status}: the queue was not worked.")
        return 1
    queued, removed, gone, failed = counts
    out(f"Plaid Items queued: {queued}")
    out(f"  removed: {removed}")
    out(f"  already gone: {gone}")
    out(f"  failed: {failed}")
    if failed:
        out("An Item that was not removed stays queued. Run this again.")
    if queued >= BATCH:
        out("One call takes 50 at most: run this again for the rest.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
