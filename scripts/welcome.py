"""Step L: the welcome sign-in for one site, on a founder's laptop.

    python scripts/welcome.py --user <uuid> --site practicesoftwaretesting

It makes the user's connection to the site, signs in once by code with the login saved by
scripts/set_login.py, and keeps the signed-in session in the connection's Kernel profile.
Dreams read with that kept session. A dream never signs in.

It prints the site key, the outcome code, the number of steps and the connection's status.
It never prints a login value, a key, a token or a connection URL.

One pass. When the site blocks the sign-in or rejects the login, the site is stopped for
the user and this script is refused until a founder clears the stop.
"""

from __future__ import annotations

import argparse
import sys
import uuid

from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, dream_url
from persona.login_store import KeyringLoginStore
from persona.mapping import SITES
from persona.welcome import run_welcome


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="owner of the connection")
    parser.add_argument("--site", required=True, choices=sorted(SITES), help="site key")
    args = parser.parse_args(argv)

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)
    return run_welcome(config, store, KeyringLoginStore(), args.user, args.site)


if __name__ == "__main__":
    sys.exit(main())
