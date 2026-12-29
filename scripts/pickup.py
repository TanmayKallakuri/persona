"""Step V: take the work the app asked for and run it.

    python scripts/pickup.py              take what waits now, then end
    python scripts/pickup.py --max 1      take one piece at most, then end
    python scripts/pickup.py --every 60   keep looking, every 60 seconds

A user who taps Connect asks for a sign-in, and a user who taps Start dreaming opens a
dream. Each waits in the database until a pickup takes it. The pickup runs
scripts/welcome.py for a sign-in and scripts/dream.py for a dream, one after the other,
each in a process of its own. Work that was taken is never taken again. After a dream it
runs the reads for that user once each, in order: scripts/read_google_calendar.py,
scripts/read_mail.py, scripts/sync_plaid.py and scripts/traits.py.

Before it looks, a pickup tells the backend the list of real sites it came with
(persona/sites.toml), so a site that was merged and deployed is in the app.

A pickup takes sign-ins only for the sites this machine holds a usable login for, so a
machine with a login missing leaves those sign-ins waiting and takes dreams only.

The first form is for a host that starts it on a schedule. The second is for a machine
that stays on. Its own lines name the kind of each piece and how its script ended, and
never a user.
"""

from __future__ import annotations

import argparse
import os
import sys
import time

from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, DreamStoreError, dream_url
from persona.logins import machine_logins, ready_sites
from persona.mapping import OWN_SITES, SIGNIN_PAGES, SITES
from persona.pickup import MAX_PIECES, interrupt_on_stop_signals, run_pickup

SHORTEST_WAIT_SECONDS = 10


def wait_seconds(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < SHORTEST_WAIT_SECONDS:
        raise argparse.ArgumentTypeError(f"must be a whole number of seconds, {SHORTEST_WAIT_SECONDS} or more")
    return number


def pieces(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if not 1 <= number <= MAX_PIECES:
        raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {MAX_PIECES}")
    return number


def sites_to_sign_in(logins=None, out=print) -> list[str]:
    """The sites this machine can sign in to now. A login that is there and cannot be used
    is said in one line, with no value in it."""
    logins = machine_logins(os.environ) if logins is None else logins
    # A site the person signs in to themselves needs no login, and none is looked for.
    typed = sorted(site for site in SITES if site not in SIGNIN_PAGES)
    sites, problems = ready_sites(logins, typed)
    for line in problems:
        out(line)
    if not sites:
        out("This machine holds no usable login: sign-ins by a saved login are left waiting.")
    return sorted({*sites, *SIGNIN_PAGES})


def tell_sites(store: DreamStore, out=print) -> None:
    """Send the list of real sites. The backend writes only what is new in it. One that does
    not take it goes on with the sites it has, and so does the pickup."""
    try:
        store.sites_put([{"site": site, **entry} for site, entry in OWN_SITES.items()])
    except DreamStoreError as error:
        out(f"The list of sites was not taken (the dream endpoint replied {error.status}).")


def main(argv: list[str] | None = None, pickup=run_pickup, sleep=time.sleep, sites=sites_to_sign_in) -> int:
    sys.stdout.reconfigure(errors="replace", line_buffering=True)
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--every", type=wait_seconds, help="keep looking, with this many seconds between two looks")
    parser.add_argument("--max", type=pieces, default=MAX_PIECES, help=f"pieces of work one look takes at most (default {MAX_PIECES})")
    args = parser.parse_args(argv)

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)
    # A pickup that is told to end stops the script it is running first.
    interrupt_on_stop_signals()
    try:
        tell_sites(store)
        if args.every is None:
            return pickup(store, sites(), max_pieces=args.max)
        while True:
            pickup(store, sites(), max_pieces=args.max)  # looked up each time: a login may have been saved since
            sleep(args.every)
    except KeyboardInterrupt:
        # A script that was running has been stopped with everything it started.
        print("Stopped from outside.")
        return 0 if args.every is not None else 1


if __name__ == "__main__":
    sys.exit(main())
