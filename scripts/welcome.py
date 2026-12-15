"""Step L: the welcome sign-in for one site.

    python scripts/welcome.py --user <uuid> --site practicesoftwaretesting

It makes the user's connection to the site, signs in once by code with the saved login,
and keeps the signed-in session in the connection's Kernel profile. Dreams read with that
kept session. A dream never signs in.

The login is the one saved by scripts/set_login.py in this machine's credential store. On
a host with no credential store, PERSONA_LOGINS_FROM=environment makes it the one a person
put in the host's secret store (see EnvLoginStore).

It prints the site key, the outcome code, the number of steps and the connection's status.
It never prints a login value, a key, a token or a connection URL.

One pass. When the site blocks the sign-in or rejects the login, the site is stopped for
the user and this script is refused until a founder clears the stop.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from typing import Mapping

from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, dream_url
from persona.guards import host_of
from persona.login_store import LOGINS_FROM, EnvLoginStore, KeyringLoginStore
from persona.mapping import SITES
from persona.welcome import run_welcome


def login_store(environ: Mapping[str, str]):
    """The store this machine's logins are in."""
    if environ.get(LOGINS_FROM, "") == "environment":
        return EnvLoginStore(environ, {site: host_of(address) for site, address in SITES.items()})
    return KeyringLoginStore()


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
    return run_welcome(config, store, login_store(os.environ), args.user, args.site)


if __name__ == "__main__":
    sys.exit(main())
