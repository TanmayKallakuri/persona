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

A site can also be a domain out of a person's password file (step CI). For it no login of
this machine is read: the person handed theirs over in the app and their agent signs them in
(persona/agent.py), or they sign in themselves.

When the site's page asks for a code, and the site mailed it to the user's connected Gmail,
the model reads it there and it is typed once (persona/code_mail.py). A code sent to a
phone is the user's to type.

A pickup (scripts/pickup.py) runs this script too, for a sign-in the app asked for, and
names its claim with --claim. The backend lets one welcome at a time work on a connection,
and lets a pickup's welcome start only while its claim is the current one and no pass was
made. So a run by hand and a pickup's never type at once, and a pickup never makes a
second pass. Run by hand, with no --claim, it is a founder's pass: a founder may make one
after another has ended.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid

from persona.agent import for_welcome as agent_for
from persona.browser import signin_browser
from persona.cloud_browser import for_reading
from persona.cloud_browser import for_welcome as browser_for
from persona.code_mail import for_welcome
from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, dream_url
from persona.logins import machine_logins
from persona.mapping import SITES, own_site
from persona.models import ModelsError
from persona.welcome import run_welcome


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
    parser.add_argument("--user", required=True, type=uuid_text, help="owner of the connection")
    parser.add_argument("--site", required=True, type=site_key, help="site key: a practice site's, or a domain")
    parser.add_argument("--claim", type=uuid_text, help="given by a pickup: the claim this sign-in was handed out with")
    parser.add_argument("--alone", action="store_true", help="given by a pickup: wait for nobody, and end where only the person can go on")
    args = parser.parse_args(argv)

    try:
        config = load_config()
        # Made before the sign-in begins: only a mail that comes after this is looked in.
        mail_code = for_welcome(config, args.user, SITES.get(args.site) or f"https://{args.site}/")
        agent = agent_for(config) if own_site(args.site) else None
        browser = browser_for(config) if own_site(args.site) else signin_browser
        kept_browser = for_reading(config)(args.site)
    except (ConfigError, ModelsError) as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)
    # The login leaves this process's environment here, before a browser driver is started.
    return run_welcome(
        config, store, machine_logins(os.environ, take=True), args.user, args.site, claim=args.claim,
        mail_code=mail_code, agent=agent, browser=browser, kept_browser=kept_browser, alone=args.alone,
    )  # fmt: skip


if __name__ == "__main__":
    sys.exit(main())
