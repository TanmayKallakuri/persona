"""Sends a run's results to the ingest endpoint. The token is never printed."""

from __future__ import annotations

import httpx


def send(ingest_url: str, ingest_token: str, body: dict) -> tuple[int, str]:
    """POST the body and return (status code, response text).

    trust_env=False: connect directly and use httpx's own certificate bundle.
    """
    with httpx.Client(trust_env=False, timeout=30) as client:
        response = client.post(
            ingest_url,
            json=body,
            headers={"Content-Type": "application/json", "x-ingest-token": ingest_token},
        )
    text = response.text
    if ingest_token:
        text = text.replace(ingest_token, "<token redacted>")
    return response.status_code, text
