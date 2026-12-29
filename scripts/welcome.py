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

A pickup (scripts/pickup.py) runs this script too, for a sign-in the app asked for, and
names its claim with --claim. The backend lets one welcome at a time work on a connection,
and lets a pickup's welcome start only while its claim is the current one and no pass was
made. So a run by hand and a pickup's never type at once, and a pickup never makes a
second pass. Run by hand, with no --claim, it is a founder's pass: a founder may make one
after another has ended.

With --code-from-test-mailbox, when the site answers the password with a field
for a mailed code, the code is read from the test mailbox (persona/code_mail.py) and the
app is not asked. Only in a founder's run by hand, and only on a practice site named in
TEST_MAILBOX_SITES. The mailbox is the one TEST_MAILBOX_ADDRESS and
TEST_MAILBOX_APP_PASSWORD in .env name: one made for this, with no person's mail in it.

    python scripts/welcome.py --user <uuid> --site practicesoftwaretesting --code-from-test-mailbox
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid

from persona.code_mail import mailbox_door
from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, dream_url
from persona.guards import host_of
from persona.logins import machine_logins
from persona.mapping import SITES, TEST_MAILBOX_SITES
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
    parser.add_argument("--claim", type=uuid_text, help="given by a pickup: the claim this sign-in was handed out with")
    parser.add_argument(
        "--code-from-test-mailbox", action="store_true",
        help="a founder's run on a practice site: read the mailed sign-in code from the test mailbox",
    )  # fmt: skip
    args = parser.parse_args(argv)
    if args.code_from_test_mailbox and (args.claim or args.site not in TEST_MAILBOX_SITES):
        parser.error("The test mailbox is for a founder's run on a practice site named in TEST_MAILBOX_SITES.")

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    mail_door = None
    if args.code_from_test_mailbox:
        if not config.test_mailbox_address or not config.test_mailbox_app_password:
            print("TEST_MAILBOX_ADDRESS and TEST_MAILBOX_APP_PASSWORD are not both set in .env.", file=sys.stderr)
            return 1
        # Made before anything is typed: mail older than this is never read for a code.
        mail_door = mailbox_door(
            config.test_mailbox_address, config.test_mailbox_app_password, host_of(SITES[args.site])
        )
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)
    # The login leaves this process's environment here, before a browser driver is started.
    return run_welcome(
        config, store, machine_logins(os.environ, take=True), args.user, args.site, claim=args.claim,
        mail_door=mail_door,
    )  # fmt: skip


if __name__ == "__main__":
    sys.exit(main())
