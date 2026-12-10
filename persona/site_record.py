"""Checks a proposed site record before it is sent to the ingest endpoint."""

from __future__ import annotations

from datetime import date
from urllib.parse import urlsplit

FIELDS = (
    "summary",
    "signin_url",
    "account_map",
    "forbidden_patterns",
    "agent_policy_quote",
    "agent_policy_checked_at",
    "collector_order",
)


def _on_host(url: object, site_host: str) -> bool:
    if not isinstance(url, str):
        return False
    parts = urlsplit(url.strip())
    return parts.scheme == "https" and (parts.hostname or "").lower() == site_host.lower()


def stamp_site_record(record: dict, checked_at: date) -> dict:
    """Return the record with the two fields that come from code, not from the model."""
    return {
        **record,
        "agent_policy_checked_at": checked_at.isoformat(),
        "collector_order": ["session"],
    }


def validate_site_record(record: object, site_host: str, today: date | None = None) -> list[str]:
    """Return the problems found. An empty list means the record can be sent."""
    if not isinstance(record, dict):
        return ["the site record is not an object"]

    problems = [f"missing field: {name}" for name in FIELDS if name not in record]
    problems += [f"unexpected field: {name}" for name in record if name not in FIELDS]
    if problems:
        return problems

    summary = record["summary"]
    if not isinstance(summary, str) or not summary.strip():
        problems.append("summary is empty")
    elif len(summary.split()) >= 80:
        problems.append("summary is not under 80 words")

    if not _on_host(record["signin_url"], site_host):
        problems.append(f"signin_url is not a URL on {site_host}")

    account_map = record["account_map"]
    if not isinstance(account_map, dict):
        problems.append("account_map is not an object")
    else:
        for name, url in account_map.items():
            if not _on_host(url, site_host):
                problems.append(f"account_map.{name} is not a URL on {site_host}")

    patterns = record["forbidden_patterns"]
    if not isinstance(patterns, list) or not all(isinstance(p, str) and p for p in patterns):
        problems.append("forbidden_patterns is not a list of text fragments")

    quote = record["agent_policy_quote"]
    if quote is not None and (not isinstance(quote, str) or len(quote.split()) >= 15):
        problems.append("agent_policy_quote is not null or under 15 words")
    elif isinstance(quote, str) and ("\n" in quote or "\r" in quote):
        problems.append("agent_policy_quote has a line break")

    if record["agent_policy_checked_at"] != (today or date.today()).isoformat():
        problems.append("agent_policy_checked_at is not today's date")

    if record["collector_order"] != ["session"]:
        problems.append('collector_order is not ["session"]')

    return problems
