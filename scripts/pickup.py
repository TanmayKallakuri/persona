"""Step V: take the work the app asked for and run it.

    python scripts/pickup.py              take what waits now, then end
    python scripts/pickup.py --max 1      take one piece at most, then end
    python scripts/pickup.py --every 60   keep looking, every 60 seconds

A user who taps Connect asks for a sign-in, and a user who taps Start dreaming opens a
dream. Each waits in the database until a pickup takes it. The pickup runs
scripts/welcome.py for a sign-in and scripts/dream.py for a dream, one after the other,
each in a process of its own. Work that was taken is never taken again.

The first form is for a host that starts it on a schedule. The second is for a machine
that stays on. It prints the kind of each piece and how its script ended, and nothing
that names a user.
"""

from __future__ import annotations

import argparse
import sys
import time

from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, dream_url
from persona.pickup import MAX_PIECES, run_pickup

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


def main(argv: list[str] | None = None, pickup=run_pickup, sleep=time.sleep) -> int:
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
    if args.every is None:
        return pickup(store, max_pieces=args.max)
    try:
        while True:
            pickup(store, max_pieces=args.max)
            sleep(args.every)
    except KeyboardInterrupt:
        print("Stopped by hand.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
