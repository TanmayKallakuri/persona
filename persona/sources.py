"""Reading a source: one runner for every source, whoever provides it.

A source is a place a user's data comes from: the Google calendar, Gmail, later a bank or
a shop through a bought service. The reading is done by a backend function, next to
ingest and dream: same host, same x-ingest-token header, same token. This side only asks
and is told counts. It never holds a token of the provider, and it is never sent a row.

Every read function answers in one shape: how much is kept so far, the window, whether
the read was cut short, and a cursor for the next page (none when the read is done). This
side hands the cursor back as it came and does not look inside. A source that is read in
one call answers with no cursor at once.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

import httpx

# A read function reads pages from its provider before it answers, and the platform gives
# it 150 seconds. The 30 seconds of the other endpoints would give up on a page that is
# still being kept.
READ_TIMEOUT_SECONDS = 170
# The most calls one read makes. A mailbox of 50,000 mails is 500 pages and a few more.
MAX_CALLS = 2000
# The longest cursor a function may name.
CURSOR_LONGEST = 4096

# What a function says when it does not read, and what that means for the caller.
COMMON = {
    "not_connected": "Google is not connected for this user.",
    "needs_sign_in": "Google no longer accepts Persona's access. The user has to connect again.",
}


@dataclass(frozen=True)
class Source:
    """One source, as the pipeline knows it."""

    name: str  # the name it has in the view source_reads
    provider: str  # who gives the data
    function: str  # the backend function that reads it, beside ingest
    op: str  # what that function is asked for
    counted: str  # what one kept row is, in words
    what: str  # the source, in words
    # The function's own refusals, in fixed words for a person.
    refusals: dict = field(default_factory=dict)
    # The function's own replies that say a page kept nothing. The first is the provider
    # not answering, which a later try may get past. The second is the database refusing.
    not_given: str = ""
    not_kept: str = ""
    # Seconds to wait before a page that failed is asked for again. A page is written
    # over when it is kept twice, so asking again is safe. Empty: never asked again.
    pauses: tuple = ()


SOURCES = {
    "google_calendar": Source(
        name="google_calendar", provider="google", function="google", op="read_calendar",
        counted="events", what="the calendar",
        refusals={**COMMON, "calendar_not_granted": "The user did not let Persona read the calendar."},
        not_given="Google did not give the calendar", not_kept="the calendar was not kept",
    ),
    "gmail": Source(
        name="gmail", provider="google", function="google", op="read_mail",
        counted="mails", what="the mail",
        refusals={
            **COMMON,
            "mail_not_granted": "The user did not let Persona read the mail.",
            "read_replaced": "Another read of this user's mail began. This one stopped.",
        },
        not_given="Google did not give the mail", not_kept="the mail was not kept",
        pauses=(2, 10, 30),
    ),
}  # fmt: skip


class SourceReadError(Exception):
    """The read is not known to be done. Carries the status (0 when no reply came) and a
    reason in fixed words: nothing the function or the provider said is passed on as it
    came. `unknown` is True when the request went out and no answer came back: the
    backend may have kept the page all the same. `kept` is how much the read had kept
    when it stopped, or None when no page of it was answered."""

    def __init__(self, status: int, reason: str, unknown: bool = False, kept: int | None = None) -> None:
        super().__init__(f"The endpoint replied {status}: {reason}")
        self.status = status
        self.reason = reason
        self.unknown = unknown
        self.kept = kept


@dataclass(frozen=True)
class SourceRead:
    kept: int
    read_from: str
    read_to: str
    cut_short: bool
    calls: int = 1


def function_url(ingest_url: str, function: str) -> str:
    """INGEST_URL with its last path segment replaced by the function's name."""
    parts = urlsplit(ingest_url.strip())
    path = parts.path.rstrip("/").rsplit("/", 1)[0] + "/" + function
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def http_post(url: str, token: str, body: dict) -> tuple[int, str]:
    """POST the body and return (status code, response text), waiting as long as a page
    can take. trust_env=False: connect directly and use httpx's own certificate bundle."""
    with httpx.Client(trust_env=False, timeout=READ_TIMEOUT_SECONDS) as client:
        response = client.post(
            url,
            json=body,
            headers={"Content-Type": "application/json", "x-ingest-token": token},
        )
    return response.status_code, response.text


def _ask(source: Source, url: str, token: str, body: dict, post) -> dict:
    """One call. The reply as a dict, or SourceReadError in fixed words."""
    try:
        status, text = post(url, token, body)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.InvalidURL, httpx.UnsupportedProtocol) as error:
        # The backend was never reached: nothing was asked for.
        raise SourceReadError(0, f"the connection failed ({type(error).__name__})") from None
    except httpx.HTTPError as error:
        # The request went out and no answer came: the page may have been kept.
        raise SourceReadError(0, f"no answer came ({type(error).__name__})", unknown=True) from None
    try:
        reply = json.loads(text)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        reply = {}
    if status != 200:
        code = reply.get("error")
        known = source.refusals.get(code) if isinstance(code, str) else None
        # The function says so itself when it kept nothing. Any other failure of the
        # backend (the platform ending a slow page, the function breaking off) can come
        # after the page was kept.
        own = status == 502 and code in (source.not_given, source.not_kept)
        raise SourceReadError(status, known or f"{source.what} was not read", unknown=status >= 500 and not own)
    return reply


def read_source(
    source: Source,
    url: str,
    token: str,
    user_id: str,
    post: Callable[[str, str, dict], tuple[int, str]] = http_post,
    sleep: Callable[[float], None] = time.sleep,
    progress: Callable[[int, int], None] | None = None,
) -> SourceRead:
    """One read of a source for a user, done and kept by the backend, a page a call."""
    body: dict = {"op": source.op, "user_id": user_id}
    kept: int | None = None
    for call in range(1, MAX_CALLS + 1):
        tries = 0
        while True:
            try:
                reply = _ask(source, url, token, body, post)
                break
            except SourceReadError as error:
                error.kept = kept
                # A page is asked for again unless the backend refused it: the provider
                # did not answer, the backend broke off, or it was not reached at all.
                refused = 400 <= error.status < 500
                if refused or tries >= len(source.pauses):
                    raise
                sleep(source.pauses[tries])
                tries += 1
        count, start, end, cut, cursor = (reply.get(key) for key in ("kept", "from", "to", "cut_short", "next"))
        if (
            isinstance(count, bool) or not isinstance(count, int) or count < 0
            or not isinstance(start, str) or not isinstance(end, str) or not isinstance(cut, bool)
            or not (cursor is None or (isinstance(cursor, str) and 0 < len(cursor) <= CURSOR_LONGEST))
        ):  # fmt: skip
            raise SourceReadError(200, "the reply holds no count of a read", kept=kept)
        kept = count
        if cursor is None:
            return SourceRead(count, start, end, cut, call)
        # A read of many pages names itself: the id goes back with every later page.
        read_id = reply.get("read_id")
        try:
            read_id = str(uuid.UUID(read_id)) if isinstance(read_id, str) else None
        except ValueError:
            read_id = None
        if read_id is None:
            raise SourceReadError(200, "the reply names a next page and no read", kept=kept)
        body = {"op": source.op, "user_id": user_id, "read_id": read_id, "next": cursor}
        if progress:
            progress(call, count)
    raise SourceReadError(200, "the read did not come to an end", kept=kept)
