"""Reads and stores a persona through the persona endpoint: one function per op.

The endpoint sits beside ingest and dream: same host, same x-ingest-token header, same
token. One try each. The token is never printed or put in an error.
"""

from __future__ import annotations

import json
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

import httpx

from persona.dream_store import http_post


class PersonaStoreError(Exception):
    """The endpoint did not answer 200 with a JSON object. Carries the status (0 when no
    reply came) and the error text, with the token removed."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(f"The persona endpoint replied {status}: {text}")
        self.status = status
        self.text = text


def persona_url(ingest_url: str) -> str:
    """INGEST_URL with its last path segment replaced by persona."""
    parts = urlsplit(ingest_url.strip())
    path = parts.path.rstrip("/").rsplit("/", 1)[0] + "/persona"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


class PersonaStore:
    def __init__(
        self,
        ingest_url: str,
        ingest_token: str,
        post: Callable[[str, str, dict], tuple[int, str]] = http_post,
    ) -> None:
        self._url = persona_url(ingest_url)
        self._token = ingest_token
        self._post = post

    def _clean(self, text: str) -> str:
        return text.replace(self._token, "<token redacted>") if self._token else text

    def _call(self, body: dict) -> dict:
        """One op, one try. A 200 with a JSON object returns it; anything else raises
        PersonaStoreError."""
        try:
            status, text = self._post(self._url, self._token, body)
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            status, text = 0, f"the connection failed ({type(error).__name__})"
        try:
            reply = json.loads(text)
        except ValueError:
            reply = None
        if status != 200:
            if isinstance(reply, dict) and isinstance(reply.get("error"), str):
                text = reply["error"]
            raise PersonaStoreError(status, self._clean(text)[:800])
        if not isinstance(reply, dict):
            raise PersonaStoreError(200, "the reply is not a JSON object")
        return reply

    def compute(self, user_id: str, tz: str) -> dict:
        """Count the behaviour traits inside the database."""
        return self._call({"op": "compute", "user_id": user_id, "tz": tz})

    def inputs(self, user_id: str, tz: str) -> dict:
        """The user's searches for labelling: at most 400, oldest first. Each carries its
        slot, the part of the week it fell in by the clock in tz."""
        return self._call({"op": "inputs", "user_id": user_id, "tz": tz})

    def store(self, user_id: str, maker: str, traits: list) -> dict:
        """Replace every model-made trait of the user with the list sent."""
        return self._call({"op": "store", "user_id": user_id, "maker": maker, "traits": traits})

    def read(self, user_id: str) -> dict:
        """The persona object: sources and traits, each trait with its evidence."""
        return self._call({"op": "read", "user_id": user_id})
