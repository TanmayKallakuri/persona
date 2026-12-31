"""Step V: take the work the app asked for and run it.

    python scripts/pickup.py              take what waits now, then end
    python scripts/pickup.py --max 1      take one piece at most, then end
    python scripts/pickup.py --every 60   keep looking, every 60 seconds
    python scripts/pickup.py --at-once 4  run up to four sign-ins side by side

A user who taps Connect asks for a sign-in, and a user who taps Start dreaming opens a
dream. Each waits in the database until a pickup takes it. The pickup runs
scripts/welcome.py for a sign-in and scripts/dream.py for a dream, one after the other,
each in a process of its own. With --at-once sign-ins run side by side, and a round of them
is one piece of --max; a dream always runs alone. Work that was taken is never taken again. After a dream it
runs the reads for that user once each, in order: scripts/read_google_calendar.py,
scripts/read_mail.py, scripts/sync_plaid.py and scripts/traits.py.

A pickup takes sign-ins on a practice site only when this machine holds a usable login for
it. It takes those on a site out of a person's password file with none: the person handed
their own login over.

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
from persona.dream_store import DreamStore, dream_url
from persona.logins import machine_logins, ready_sites
from persona.pickup import MAX_PIECES, MOST_AT_ONCE, interrupt_on_stop_signals, run_pickup
from persona.spend import SHARED

SHORTEST_WAIT_SECONDS = 10


def wait_seconds(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < SHORTEST_WAIT_SECONDS:
        raise argparse.ArgumentTypeError(f"must be a whole number of seconds, {SHORTEST_WAIT_SECONDS} or more")
    return number


def up_to(most: int):
    def number(value: str) -> int:
        try:
            found = int(value)
        except ValueError:
            found = 0
        if not 1 <= found <= most:
            raise argparse.ArgumentTypeError(f"must be a whole number from 1 to {most}")
        return found

    return number


def sites_to_sign_in(logins=None, out=print) -> list[str]:
    """The sites this machine can sign in to now. A login that is there and cannot be used
    is said in one line, with no value in it."""
    logins = machine_logins(os.environ) if logins is None else logins
    sites, problems = ready_sites(logins)
    for line in problems:
        out(line)
    if not sites:
        out("This machine holds no usable login: sign-ins on a practice site are left waiting.")
    return sites


def main(argv: list[str] | None = None, pickup=run_pickup, sleep=time.sleep, sites=sites_to_sign_in) -> int:
    sys.stdout.reconfigure(errors="replace", line_buffering=True)
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--every", type=wait_seconds, help="keep looking, with this many seconds between two looks")
    parser.add_argument("--max", type=up_to(MAX_PIECES), default=MAX_PIECES, help=f"pieces of work one look takes at most (default {MAX_PIECES})")
    parser.add_argument("--at-once", type=up_to(MOST_AT_ONCE), default=1, help=f"sign-ins that may run side by side, {MOST_AT_ONCE} at most (default 1)")
    args = parser.parse_args(argv)
    if args.at_once > 1 and not SHARED:
        parser.error("--at-once: this system has no lock for the day's spend total, so scripts run one after another here")

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)
    # A pickup that is told to end stops the script it is running first.
    interrupt_on_stop_signals()
    try:
        if args.every is None:
            return pickup(store, sites(), max_pieces=args.max, at_once=args.at_once)
        while True:
            # Looked up each time: a login may have been saved since.
            pickup(store, sites(), max_pieces=args.max, at_once=args.at_once)
            sleep(args.every)
    except KeyboardInterrupt:
        # What was running has been stopped with everything it started.
        print("Stopped from outside.")
        return 0 if args.every is not None else 1


if __name__ == "__main__":
    sys.exit(main())
