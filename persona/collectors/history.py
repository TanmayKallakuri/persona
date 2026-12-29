"""History exports: what a person watched, from the file a service gives them, becomes
`viewed` events.

Pure functions. They take the parsed rows of the file, not a path. A service is one entry
in SOURCES: which column holds the title, which the date, and what the person did there.
Only those two columns are read; any other never enters an event or a count. What a title
is about is for the trait maker to say: no list of shows, genres or words is kept here.

One event stands for one title in one month, and a season of a series is one title. A
season watched in a week then weighs as much as a film, and a second import of a newer
file adds only what is new.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Iterable, Mapping


@dataclass(frozen=True)
class Source:
    summary: str  # the site's line in the registry
    # How an event's name begins: the trait maker sees it, so that a film called "Drive" is
    # not taken for something in a shop. It has to begin with WATCHED of persona/traits.py.
    did: str
    title: str  # the column with the title
    date: str  # the column with the day


SOURCES = {
    "netflix": Source(
        summary="What a person watched, from the viewing history file they downloaded from Netflix themselves.",
        did="watched on Netflix",
        title="Title",
        date="Date",
    ),
}

MAX_TITLE_CHARS = 300

SKIP_EMPTY = "no title or no date"
SKIP_OLD = "watched more than a year ago"
SKIP_SAME = "same title in the same month"
SKIP_REASONS = (SKIP_EMPTY, SKIP_OLD, SKIP_SAME)

# A service writes its dates in the order of the account's language. Each form is tried on
# the whole file, with / for whatever stands between the numbers.
DATE_FORMS = ("%m/%d/%y", "%m/%d/%Y", "%d/%m/%y", "%d/%m/%Y", "%Y/%m/%d")
_BETWEEN = re.compile(r"[./\-\s]+")


class HistoryError(Exception):
    """The file cannot be used. The message never holds a value from a row."""


def missing_headers(source: Source, headers: Iterable[str]) -> list[str]:
    present = set(headers)
    return [name for name in (source.title, source.date) if name not in present]


def read_dates(values: list[str], today: date) -> list[date]:
    """The days of the file, in its order. All of them have to fit one form, and none may
    lie ahead. Raises HistoryError when none fits, or when two fit and give different days:
    a day is never guessed."""
    plain = [_BETWEEN.sub("/", value.strip()).strip("/") for value in values]
    latest = today + timedelta(days=1)  # it can be tomorrow already where the person is
    readings: list[list[date]] = []
    for form in DATE_FORMS:
        try:
            days = [datetime.strptime(value, form).date() for value in plain]
        except ValueError:
            continue
        if all(day <= latest for day in days) and days not in readings:
            readings.append(days)
    if not readings:
        raise HistoryError("The file's dates are in a form that is not known.")
    if len(readings) > 1:
        raise HistoryError("The file's dates can be read as day and month or as month and day.")
    return readings[0]


def watched_title(title: str) -> str:
    """The film, or the series with its season. An episode is written "series: season:
    episode", and each of the three can hold a ": " of its own. A title of three parts or
    more is cut after the first part that ends in a number, as "Season 2" does in most
    languages, or else before its last part. It looks at the one title only, so that a
    later file gives the same name."""
    parts = title.split(": ")
    if len(parts) < 3:
        return title
    for place, part in enumerate(parts[1:-1], start=2):
        if part[-1:].isdigit():
            return ": ".join(parts[:place])
    return ": ".join(parts[:-1])


def build_events(
    rows: Iterable[Mapping[str, str | None]], source: Source, today: date
) -> tuple[list[dict], dict[str, int]]:
    """Turn the file's rows into events, oldest first, plus the number of rows that made
    none, per reason. Raises HistoryError when the dates cannot be read."""
    skipped = dict.fromkeys(SKIP_REASONS, 0)
    kept: list[tuple[str, str]] = []
    for row in rows:
        title = " ".join((row.get(source.title) or "").split())
        day = (row.get(source.date) or "").strip()
        if title and day:
            kept.append((title, day))
        else:
            skipped[SKIP_EMPTY] += 1
    if not kept:
        return [], skipped

    # A year back, as for the calendar, and from the first day of that month: a month that
    # is imported is always imported whole.
    since = date(today.year - 1, today.month, 1)
    found: set[tuple[date, str]] = set()
    for (title, _), day in zip(kept, read_dates([day for _, day in kept], today)):
        if day < since:
            skipped[SKIP_OLD] += 1
            continue
        key = (day.replace(day=1), watched_title(title)[:MAX_TITLE_CHARS])
        if key in found:
            skipped[SKIP_SAME] += 1
        found.add(key)

    events = []
    for month, title in sorted(found):
        events.append(
            {
                "collector": "export",
                "type": "viewed",
                # The first of the month stands for the month: the day of a title can
                # differ between two files, and the event has to stay the same one.
                "occurred_at": f"{month.isoformat()}T00:00:00Z",
                "item_ref": f"{hashlib.sha256(title.encode()).hexdigest()[:32]}:{month:%Y-%m}",
                "merchant": None,
                "category": None,
                "amount": None,
                "currency": None,
                "payload": {"name": f"{source.did}: {title}"},
                "raw_ref": None,
            }
        )
    return events, skipped
