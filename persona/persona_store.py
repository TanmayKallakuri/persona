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

    def notes(self, user_id: str) -> dict:
        """Make an event of each note the chat kept for the user that is not one yet, so
        that it can stand behind a trait. The reply holds counts only: notes, and made
        for the events this call made."""
        return self._call({"op": "notes", "user_id": user_id})

    def inputs(self, user_id: str, tz: str, maker: str, version: int, page: int) -> dict:
        """One page of the user's searches and purchases for labelling, under the key
        items: 200 a page, pages from 0. The notes of the chat come first, the sensitive
        ones before the others and then the newest first; every other item follows,
        oldest first. Each carries its kind, its slot (the
        part of the week it fell in by the clock in tz, or null for a purchase read with a
        date only), and its label as stored for that maker and version, or null."""
        return self._call(
            {"op": "inputs", "user_id": user_id, "tz": tz, "maker": maker, "version": version, "page": page}
        )

    def labels(self, user_id: str, maker: str, version: int, labels: list) -> dict:
        """Store at most 200 labels for that maker and version. A label for an id replaces
        an earlier one."""
        return self._call(
            {"op": "labels", "user_id": user_id, "maker": maker, "version": version, "labels": labels}
        )

    def publish(self, user_id: str, tz: str, maker: str, version: int, traits: list) -> dict:
        """In one transaction the database counts the behaviour and the buying traits and
        replaces them and the labelled traits sent. If anything is refused, nothing changes."""
        return self._call(
            {"op": "publish", "user_id": user_id, "tz": tz, "maker": maker, "version": version, "traits": traits}
        )

    def read(self, user_id: str) -> dict:
        """The persona object: sources, traits, each trait with its evidence, and how many
        searches were left out."""
        return self._call({"op": "read", "user_id": user_id})
