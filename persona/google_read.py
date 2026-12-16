"""Asks the backend to read a connected Google account. Step AA: the calendar.

The reading itself is done by the google function, next to ingest and dream: same host,
same x-ingest-token header, same token. This side only asks and is told counts. It never
holds a Google token, and it is never sent an event.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

import httpx

# The function reads up to four pages from Google before it answers, and the platform
# gives it 150 seconds. The 30 seconds of the other endpoints would give up on a read
# that is still being kept.
READ_TIMEOUT_SECONDS = 170

# What the function says when it does not read, and what that means for the caller.
REASONS = {
    "not_connected": "Google is not connected for this user.",
    "needs_sign_in": "Google no longer accepts Persona's access. The user has to connect again.",
    "calendar_not_granted": "The user did not let Persona read the calendar.",
}


# The function's own two 502 replies. Both are sent before anything is written.
NOTHING_KEPT = ("Google did not give the calendar", "the calendar was not kept")


class GoogleReadError(Exception):
    """The read is not known to be kept. Carries the status (0 when no reply came) and a
    reason in fixed words: nothing the function or Google said is passed on as it came.
    `unknown` is True when the request went out and no answer came back: the backend may
    have kept the read all the same."""

    def __init__(self, status: int, reason: str, unknown: bool = False) -> None:
        super().__init__(f"The google endpoint replied {status}: {reason}")
        self.status = status
        self.reason = reason
        self.unknown = unknown


@dataclass(frozen=True)
class CalendarRead:
    events: int
    read_from: str
    read_to: str
    cut_short: bool


def google_url(ingest_url: str) -> str:
    """INGEST_URL with its last path segment replaced by google."""
    parts = urlsplit(ingest_url.strip())
    path = parts.path.rstrip("/").rsplit("/", 1)[0] + "/google"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def http_post(url: str, token: str, body: dict) -> tuple[int, str]:
    """POST the body and return (status code, response text), waiting as long as a read
    can take. trust_env=False: connect directly and use httpx's own certificate bundle."""
    with httpx.Client(trust_env=False, timeout=READ_TIMEOUT_SECONDS) as client:
        response = client.post(
            url,
            json=body,
            headers={"Content-Type": "application/json", "x-ingest-token": token},
        )
    return response.status_code, response.text


def read_calendar(
    url: str,
    token: str,
    user_id: str,
    post: Callable[[str, str, dict], tuple[int, str]] = http_post,
) -> CalendarRead:
    """One read of the user's own Google calendar, done and kept by the backend. Sent
    once: a read that fails is not tried again by code."""
    try:
        status, text = post(url, token, {"op": "read_calendar", "user_id": user_id})
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.InvalidURL, httpx.UnsupportedProtocol) as error:
        # The backend was never reached: nothing was asked for.
        raise GoogleReadError(0, f"the connection failed ({type(error).__name__})") from None
    except httpx.HTTPError as error:
        # The request went out and no answer came: the read may have been kept.
        raise GoogleReadError(0, f"no answer came ({type(error).__name__})", unknown=True) from None
    try:
        reply = json.loads(text)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        reply = {}
    if status != 200:
        code = reply.get("error")
        known = REASONS.get(code) if isinstance(code, str) else None
        # The function says so itself when it kept nothing. Any other failure of the
        # backend (the platform ending a slow read, the function breaking off) can come
        # after the read was kept.
        unknown = status >= 500 and not (status == 502 and code in NOTHING_KEPT)
        raise GoogleReadError(status, known or "the calendar was not read", unknown=unknown)
    events, start, end, cut = (reply.get(key) for key in ("events", "from", "to", "cut_short"))
    if (
        isinstance(events, bool) or not isinstance(events, int) or events < 0
        or not isinstance(start, str) or not isinstance(end, str) or not isinstance(cut, bool)
    ):  # fmt: skip
        raise GoogleReadError(200, "the reply holds no count of a read")
    return CalendarRead(events, start, end, cut)
