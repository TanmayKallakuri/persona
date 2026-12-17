"""Step AE: read what a user bought with the banks they connected through Plaid.

    python scripts/sync_plaid.py --user <uuid>

The backend does the reading: the plaid function asks Plaid what was added, changed and
removed since the last read and keeps what was bought as events. This script only asks
for it and prints counts. It never prints a transaction, a token or a key.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid

import httpx

from persona.config import ConfigError, load_config
from persona.google_read import google_url, http_post

REASONS = {
    "not_connected": "No bank is connected for this user.",
    "no bank could be read": "No bank could be read to the end. The next read starts where the last full one stopped.",
}


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def plaid_url(ingest_url: str) -> str:
    """INGEST_URL with its last path segment replaced by plaid."""
    return google_url(ingest_url).rsplit("/", 1)[0] + "/plaid"


def main(argv: list[str] | None = None, post=http_post, out=print, config=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="the user whose banks are read")
    args = parser.parse_args(argv)
    try:
        config = config or load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    try:
        status, text = post(plaid_url(config.ingest_url), config.ingest_token, {"op": "sync", "user_id": args.user})
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        out(f"The plaid endpoint was not reached ({type(error).__name__}).")
        return 1
    try:
        reply = json.loads(text)
    except (ValueError, RecursionError):
        reply = None
    if not isinstance(reply, dict):
        reply = {}
    counts = [reply.get(key) for key in ("banks", "seen", "kept", "new")]
    if status != 200 or not all(isinstance(count, int) and not isinstance(count, bool) and count >= 0 for count in counts):
        code = reply.get("error")
        out(f"The plaid endpoint replied {status}: {REASONS.get(code if isinstance(code, str) else '', 'the banks were not read')}")
        return 1
    banks, seen, kept, new = counts
    out(f"Plaid read: {banks} banks, {seen} transactions seen, {kept} of them purchases, {new} new.")
    changed, removed = (reply.get(key) for key in ("changed", "removed"))
    if all(isinstance(count, int) and not isinstance(count, bool) for count in (changed, removed)) and (changed > 0 or removed > 0):
        out(f"{changed} purchases kept before were changed and {removed} removed.")
    failed = reply.get("failed")
    if isinstance(failed, int) and not isinstance(failed, bool) and failed > 0:
        out(f"{failed} banks could not be read. Nothing was changed for them.")
    if reply.get("cut_short") is True:
        out("A bank holds more than one read takes: run it again for the rest.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
