"""Step AA: read the calendar of a user's connected Google account, once.

    python scripts/read_google_calendar.py --user <uuid>

The backend does the reading: it asks Google for the events of the user's own calendar,
from a year back to two months ahead, and keeps them in place of what the last read kept.
This script only asks for it. It prints how many events were kept and the days the read
covers. It never prints an event, a token or a key. When no answer comes back it says
that it does not know whether the read was kept, and it does not ask again.
"""

from __future__ import annotations

import argparse
import sys
import uuid

from persona.config import ConfigError, load_config
from persona.google_read import GoogleReadError, google_url, read_calendar


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def day(moment: str) -> str:
    """The date of a moment the backend named, when it has the shape of one."""
    date = moment[:10]
    return date if len(date) == 10 and date.replace("-", "").isdigit() else "unknown"


def main(argv: list[str] | None = None, read=read_calendar, out=print, config=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="the user whose calendar is read")
    args = parser.parse_args(argv)
    try:
        config = config or load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    try:
        done = read(google_url(config.ingest_url), config.ingest_token, args.user)
    except GoogleReadError as error:
        out(f"The google endpoint replied {error.status}: {error.reason}")
        out("It is not known whether the read was kept." if error.unknown else "Nothing was changed.")
        return 1
    out(f"Calendar read: {done.events} events kept, {day(done.read_from)} to {day(done.read_to)}")
    if done.cut_short:
        out("The calendar holds more than one read takes: the latest events are missing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
