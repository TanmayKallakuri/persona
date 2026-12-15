"""Step L: the welcome sign-in for one site.

    python scripts/welcome.py --user <uuid> --site practicesoftwaretesting

It makes the user's connection to the site, signs in once by code with the saved login,
and keeps the signed-in session in the connection's Kernel profile. Dreams read with that
kept session. A dream never signs in.

The login is the one saved by scripts/set_login.py in this machine's credential store. On
a host with no credential store, PERSONA_LOGINS_FROM=environment makes it the one a person
put in the host's secret store (see persona/logins.py).

It prints the site key, the outcome code, the number of steps and the connection's status.
It never prints a login value, a key, a token or a connection URL.

One pass. When the site blocks the sign-in or rejects the login, the site is stopped for
the user and this script is refused until a founder clears the stop.

A sign-in the app asked for belongs to a pickup (scripts/pickup.py). Run by hand, this
script refuses one that waits for a pickup or that a pickup has taken, so the two never
sign in at once. A pickup starts it with --claimed.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid

from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, DreamStoreError, dream_url
from persona.logins import machine_logins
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
    parser.add_argument("--claimed", action="store_true", help="given by a pickup: this sign-in was handed to it")
    args = parser.parse_args(argv)

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)
    if not args.claimed:
        try:
            held = store.connection_open(args.user, args.site).get("signin")
        except DreamStoreError:
            held = None  # the welcome below says what the endpoint replied
        if held in ("waiting", "taken"):
            print(f"The sign-in for {args.site} belongs to a pickup ({held}). It is not run by hand beside it.")
            print("Run scripts/pickup.py to take what waits.")
            return 1
    # The login leaves this process's environment here, before a browser driver is started.
    return run_welcome(config, store, machine_logins(os.environ, take=True), args.user, args.site)


if __name__ == "__main__":
    sys.exit(main())
