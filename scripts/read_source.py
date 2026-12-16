"""Read a source of a user's connected account, once.

    python scripts/read_source.py --source google_calendar --user <uuid>
    python scripts/read_source.py --source gmail --user <uuid>

The backend does the reading: it asks the provider and keeps what it is allowed to keep,
in place of what the last read kept. This script only asks for it, a page at a time. It
prints how much was kept and the days the read covers. It never prints a row, a token or
a key. When no answer comes back it says that it does not know whether the page was
kept.
"""

from __future__ import annotations

import argparse
import sys
import uuid

from persona.config import ConfigError, load_config
from persona.sources import SOURCES, SourceReadError, function_url, read_source

# A line of progress every this many pages of a long read.
EVERY = 20


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def day(moment: str) -> str:
    """The date of a moment the backend named, when it has the shape of one."""
    date = moment[:10]
    return date if len(date) == 10 and date.replace("-", "").isdigit() else "unknown"


def main(argv: list[str] | None = None, read=read_source, out=print, config=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--source", required=True, choices=sorted(SOURCES), help="which source is read")
    parser.add_argument("--user", required=True, type=uuid_text, help="the user whose account is read")
    args = parser.parse_args(argv)
    source = SOURCES[args.source]
    try:
        config = config or load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1

    def progress(calls: int, kept: int) -> None:
        if calls % EVERY == 0:
            out(f"... {kept} {source.counted} kept so far")

    try:
        done = read(source, function_url(config.ingest_url, source.function), config.ingest_token, args.user, progress=progress)
    except SourceReadError as error:
        out(f"The {source.function} endpoint replied {error.status}: {error.reason}")
        if error.kept is not None:
            out(f"The read stopped part way: {error.kept} {source.counted} are kept so far, and it has not ended.")
        if error.unknown:
            out("It is not known whether the last page was kept.")
        elif error.kept is None:
            out("Nothing was changed.")
        return 1
    out(f"Read of {source.name}: {done.kept} {source.counted} kept, {day(done.read_from)} to {day(done.read_to)}")
    if done.cut_short:
        out(f"There is more than one read takes: some {source.counted} are missing.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
