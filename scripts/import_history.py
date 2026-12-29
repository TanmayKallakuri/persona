"""Import the viewing history a person downloaded from a service as `viewed` events.

    python scripts/import_history.py --source netflix --file <csv> --user <uuid>
    python scripts/import_history.py --source netflix --file <csv> --user <uuid> --send

Without --send it is a dry run. `--file -` reads the file from standard input, which is how
it comes on Modal. The file is personal data: this script prints counts and statuses only,
never a title or any other value from a row.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from persona import ingest
from persona.collectors.history import SOURCES, HistoryError, build_events, missing_headers
from persona.config import ConfigError, load_config

BATCH_SIZE = 500


def read_rows(file: str) -> tuple[list[str], list[dict]]:
    """Return (headers, rows) from the CSV. Raises HistoryError when it is none."""
    try:
        data = sys.stdin.buffer.read() if file == "-" else Path(file).expanduser().read_bytes()
    except OSError:
        raise HistoryError("The file could not be read.") from None
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
        return list(reader.fieldnames or []), list(reader)
    except UnicodeDecodeError:
        raise HistoryError("The file is not UTF-8 text.") from None
    except csv.Error:
        raise HistoryError("The file could not be parsed as CSV.") from None


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--source", required=True, choices=sorted(SOURCES), help="the service the file is from")
    parser.add_argument("--file", required=True, help="the CSV, or - for standard input")
    parser.add_argument("--user", required=True, type=uuid_text, help="owner of the events")
    parser.add_argument("--send", action="store_true", help="store the events (default: dry run)")
    args = parser.parse_args(argv)
    source = SOURCES[args.source]

    try:
        headers, rows = read_rows(args.file)
        missing = missing_headers(source, headers)
        if missing:
            raise HistoryError(f"The file lacks these headers: {', '.join(missing)}")
        events, skipped = build_events(rows, source, datetime.now(timezone.utc).date())
    except HistoryError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"rows read: {len(rows)}")
    print(f"events built: {len(events)}")
    print(f"rows that made no event: {sum(skipped.values())}")
    for reason, count in skipped.items():
        print(f"  {reason}: {count}")
    if not args.send:
        print("Dry run: nothing was stored. Add --send to store the events.")
        return 0
    if not events:
        print("Nothing to store.")
        return 0

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    run_id = str(uuid.uuid4())
    print(f"Run id: {run_id}")
    totals = {"received": 0, "inserted": 0, "duplicates": 0}
    for start in range(0, len(events), BATCH_SIZE):
        # The registry row goes with the events: a proposal, which approves no read of the site.
        body = {
            "site": args.source, "user_id": args.user, "run_id": run_id,
            "events": events[start : start + BATCH_SIZE], "site_record": {"summary": source.summary},
        }  # fmt: skip
        status, text = ingest.send(config.ingest_url, config.ingest_token, body)
        if status != 200:
            # The backend's refusal names a rule, never a value from an event.
            print(f"Ingest replied {status}: {text[:300]}", file=sys.stderr)
            return 1
        try:
            reply = json.loads(text)
            for name in totals:
                totals[name] += int(reply[name])
        except (ValueError, KeyError, TypeError):
            print("The reply did not hold the event counts.", file=sys.stderr)
            return 1
    print(
        f"Totals: received {totals['received']}, inserted {totals['inserted']}, "
        f"duplicates {totals['duplicates']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
