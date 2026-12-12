"""Stores a dreaming phase through the dream endpoint: one function per op.

The endpoint sits beside ingest: same host, same x-ingest-token header, same token. Every
200 reply is the read-back of the dream, except the reply to clear_stop. The token is
never printed or put in an error.
"""

from __future__ import annotations

import json
import time
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

import httpx

FINISH_JOB_TRIES = 3
FINISH_JOB_WAIT_SECONDS = 2.0


class DreamStoreError(Exception):
    """The endpoint did not answer 200. Carries the status (0 when no reply came) and the
    error text, with the token removed."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(f"The dream endpoint replied {status}: {text}")
        self.status = status
        self.text = text


def dream_url(ingest_url: str) -> str:
    """INGEST_URL with its last path segment replaced by dream."""
    parts = urlsplit(ingest_url.strip())
    path = parts.path.rstrip("/").rsplit("/", 1)[0] + "/dream"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def http_post(url: str, token: str, body: dict) -> tuple[int, str]:
    """POST the body and return (status code, response text). Raises httpx.TransportError
    when the connection fails.

    trust_env=False: connect directly and use httpx's own certificate bundle.
    """
    with httpx.Client(trust_env=False, timeout=30) as client:
        response = client.post(
            url,
            json=body,
            headers={"Content-Type": "application/json", "x-ingest-token": token},
        )
    return response.status_code, response.text


class DreamStore:
    def __init__(
        self,
        url: str,
        token: str,
        post: Callable[[str, str, dict], tuple[int, str]] = http_post,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._url = url
        self._token = token
        self._post = post
        self._sleep = sleep

    def _clean(self, text: str) -> str:
        return text.replace(self._token, "<token redacted>") if self._token else text

    def _send(self, body: dict, tries: int = 1) -> str:
        """One op. A 200 returns the reply's text; anything else raises DreamStoreError."""
        for attempt in range(1, tries + 1):
            try:
                status, text = self._post(self._url, self._token, body)
            except (httpx.HTTPError, httpx.InvalidURL) as error:
                status, text = 0, f"the connection failed ({type(error).__name__})"
            if status == 200:
                break
            if attempt < tries and (status == 0 or status >= 500):
                self._sleep(FINISH_JOB_WAIT_SECONDS)
                continue
            try:
                reply = json.loads(text)
                if isinstance(reply, dict) and isinstance(reply.get("error"), str):
                    text = reply["error"]
            except ValueError:
                pass
            raise DreamStoreError(status, self._clean(text)[:800])
        return text

    def _call(self, body: dict, tries: int = 1) -> dict:
        """One op. A 200 returns the read-back; anything else raises DreamStoreError."""
        text = self._send(body, tries)
        try:
            readback = json.loads(text)
        except ValueError:
            readback = None
        if not isinstance(readback, dict) or not isinstance(readback.get("jobs"), list):
            raise DreamStoreError(200, "the reply is not a read-back of the dream")
        return readback

    def open(
        self,
        dream_id: str,
        user_id: str,
        sites: list[str] | None = None,
        max_jobs: int | None = None,
    ) -> dict:
        """Create the dream, or pick an existing one up again. sites and max_jobs are for
        a new dream."""
        body: dict = {"op": "open", "dream_id": dream_id, "user_id": user_id}
        if sites is not None:
            body["sites"] = sites
        if max_jobs is not None:
            body["max_jobs"] = max_jobs
        return self._call(body)

    def start_job(self, dream_id: str, role: str, site: str, chosen_by: str, fallback: bool) -> dict:
        return self._call(
            {
                "op": "start_job",
                "dream_id": dream_id,
                "role": role,
                "site": site,
                "chosen_by": chosen_by,
                "fallback": fallback,
            }
        )

    def finish_job(
        self,
        job_id: str,
        state: str,
        reason_code: str | None,
        counts: dict,
        trace_steps: list | None = None,
        danger: list | None = None,
        site_record: dict | None = None,
        events: list | None = None,
    ) -> dict:
        """Store what the job produced and its end state. A part with nothing in it is
        left out. Tried again when the connection fails or the status is 500 or above:
        a repeated finish changes nothing."""
        body: dict = {
            "op": "finish_job",
            "job_id": job_id,
            "state": state,
            "reason_code": reason_code,
            "counts": counts,
        }
        if trace_steps:
            body["trace_steps"] = trace_steps
        if danger:
            body["danger"] = danger
        if site_record:
            body["site_record"] = site_record
        if events:
            body["events"] = events
        return self._call(body, tries=FINISH_JOB_TRIES)

    def finish(self, dream_id: str, status: str) -> dict:
        return self._call({"op": "finish", "dream_id": dream_id, "status": status})

    def state(self, dream_id: str) -> dict:
        return self._call({"op": "state", "dream_id": dream_id})

    def clear_stop(self, user_id: str, site: str, cleared_by: str) -> int:
        """Clear the stop on a site for a user. Returns the number of stops cleared."""
        text = self._send(
            {"op": "clear_stop", "user_id": user_id, "site": site, "cleared_by": cleared_by}
        )
        try:
            reply = json.loads(text)
        except ValueError:
            reply = None
        cleared = reply.get("cleared") if isinstance(reply, dict) else None
        if isinstance(cleared, bool) or not isinstance(cleared, int):
            raise DreamStoreError(200, "the reply holds no cleared count")
        return cleared
