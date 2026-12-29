"""Step GH: read what a user made and starred on the GitHub account they connected.

    python scripts/read_github.py --user <uuid>

The backend does the reading: the github function asks GitHub for the person's public
projects and stars and keeps them as events. This script only asks for it and prints
counts. It never prints a project, a token or a key.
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
    "not_connected": "No GitHub account is connected for this user.",
    "needs_sign_in": "GitHub no longer takes the connection. The user has to connect GitHub again in the app.",
}


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def github_url(ingest_url: str) -> str:
    """INGEST_URL with its last path segment replaced by github."""
    return google_url(ingest_url).rsplit("/", 1)[0] + "/github"


def main(argv: list[str] | None = None, post=http_post, out=print, config=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="the user whose GitHub account is read")
    args = parser.parse_args(argv)
    try:
        config = config or load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    try:
        status, text = post(github_url(config.ingest_url), config.ingest_token, {"op": "read", "user_id": args.user})
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        out(f"The github endpoint was not reached ({type(error).__name__}).")
        return 1
    try:
        reply = json.loads(text)
    except (ValueError, RecursionError):
        reply = None
    if not isinstance(reply, dict):
        reply = {}
    counts = [reply.get(key) for key in ("starred", "made", "new")]
    if status != 200 or not all(isinstance(count, int) and not isinstance(count, bool) and count >= 0 for count in counts):
        code = reply.get("error")
        out(f"The github endpoint replied {status}: {REASONS.get(code if isinstance(code, str) else '', 'the account was not read')}")
        return 1
    starred, made, new = counts
    out(f"GitHub read: {starred} starred projects and {made} of their own, {new} new.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
