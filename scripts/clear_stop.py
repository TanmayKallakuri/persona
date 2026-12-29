"""Step J: clear the stop on a site for a user. A founder runs this, never a coding agent.

    python scripts/clear_stop.py --user <uuid> --site <key>

A stop is recorded when a signed-in read of the site ends blocked, with a rejected sign-in
or with a lost page block. While it stands, no signed-in read of that site is started for
that user. It prints the number of stops cleared. It never prints a key or a token.
"""

from __future__ import annotations

import argparse
import sys
import uuid

from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, DreamStoreError, dream_url
from persona.mapping import SITES, own_site

CLEARED_BY = "founder"


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def site_key(value: str) -> str:
    if value not in SITES and not own_site(value):
        raise argparse.ArgumentTypeError(f"must be a site's domain or one of {', '.join(sorted(SITES))}")
    return value


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="the user the stop is for")
    parser.add_argument("--site", required=True, type=site_key, help="the site key")
    args = parser.parse_args(argv)

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)
    try:
        cleared = store.clear_stop(args.user, args.site, CLEARED_BY)
    except DreamStoreError as error:
        print(f"The dream endpoint replied {error.status}: {error.text}")
        return 1
    print(f"Cleared: {cleared}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
