"""Step 8a: import the search history from Amazon's data export as `searched` events.

    python scripts/import_amazon_searches.py --file <csv or zip> --user <uuid>
    python scripts/import_amazon_searches.py --file <csv or zip> --user <uuid> --send

Without --send it is a dry run. The file is personal data: this script prints counts and
statuses only, never a value from a row.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import uuid
import zipfile
import zlib
from pathlib import Path

from persona import ingest
from persona.collectors.amazon_export import ALLOWED_COLUMNS, build_events, missing_headers
from persona.config import ConfigError, load_config

SITE = "amazon"
ZIP_MEMBER_ENDING = "Search Queries.csv"
BATCH_SIZE = 500


class ExportFileError(Exception):
    """The file cannot be used. The message never holds a value from a row."""


def read_export(path: Path) -> tuple[list[str], list[dict]]:
    """Return (headers, rows) from the CSV, or from the one matching member of the zip.

    A zip member is read in memory. Nothing is extracted to disk.
    """
    if not path.is_file():
        raise ExportFileError("The file was not found.")
    try:
        if zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as archive:
                members = [n for n in archive.namelist() if n.endswith(ZIP_MEMBER_ENDING)]
                if len(members) != 1:
                    raise ExportFileError(
                        f"The zip must hold one member whose name ends in "
                        f"{ZIP_MEMBER_ENDING!r}. It holds {len(members)}."
                    )
                data = archive.read(members[0])
        else:
            data = path.read_bytes()
    except (OSError, zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError):
        raise ExportFileError("The file could not be read.") from None

    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ExportFileError("The file is not UTF-8 text.") from None
    try:
        reader = csv.DictReader(io.StringIO(text, newline=""))
        headers = list(reader.fieldnames or [])
        rows = list(reader)
    except csv.Error:
        raise ExportFileError("The file could not be parsed as CSV.") from None
    return headers, rows


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--file", required=True, type=Path, help="the CSV or the export's zip")
    parser.add_argument("--user", required=True, type=uuid_text, help="owner of the events")
    parser.add_argument("--send", action="store_true", help="post the events (default: dry run)")
    args = parser.parse_args(argv)

    try:
        headers, rows = read_export(args.file)
    except ExportFileError as error:
        print(error, file=sys.stderr)
        return 1
    missing = missing_headers(headers)
    if missing:
        print(f"The file lacks these headers: {', '.join(missing)}", file=sys.stderr)
        return 1

    events, skipped = build_events(rows)
    print(f"rows read: {len(rows)}")
    print(f"events built: {len(events)}")
    print(f"rows skipped: {sum(skipped.values())}")
    for reason, count in skipped.items():
        print(f"  {reason}: {count}")
    print(f"columns used: {len(ALLOWED_COLUMNS)} of {len(headers)}")

    if not args.send:
        print("Dry run: nothing was sent. Add --send to post the events.")
        return 0

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1

    run_id = str(uuid.uuid4())
    print(f"Run id: {run_id}")
    totals = {"received": 0, "inserted": 0, "duplicates": 0}
    for number, start in enumerate(range(0, len(events), BATCH_SIZE), start=1):
        batch = events[start : start + BATCH_SIZE]
        body = {"site": SITE, "user_id": args.user, "run_id": run_id, "events": batch}
        status, text = ingest.send(config.ingest_url, config.ingest_token, body)
        print(f"Batch {number}: {len(batch)} events, status {status}")
        if status != 200:
            print(f"Ingest replied {status}: {text}", file=sys.stderr)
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
