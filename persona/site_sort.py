"""Step CI: which sites of a person's password file are worth a sign-in.

The phone reads the file and sends the domains in it, and nothing else of it: no username,
no password, no address. The model puts each domain in one of three groups. A login leaves
the phone only for a site the person then ticks, and only sites of the first two groups can
be ticked. So a bank's login stays on the phone.

A domain is told back only when the model put it in one group and no other: one it left out
or put in two counts as never. The domains are not stored, printed or logged, and are in no
error.
"""

from __future__ import annotations

import json
import re

MAX_SITES = 150
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}")
MAX_DOMAIN_CHARS = 60

INSTRUCTIONS = """Persona learns what a person likes from their own accounts. The person hands it their password file. Persona then signs in to some of the sites with the person's own login, only reads, and looks for the person's own history there. You are shown the domains of the sites in that file. Put every domain in exactly one of three groups, written as it was given to you.

- "read": a signed-in person has a history of their own there that says what they like or do: orders and saved items at a shop, films, series, music, books or games, rides and food orders, bookings, tickets, courses, recipes. Put the sites that would say the most about a person first.
- "never": a sign-in there could do harm, or what it shows is nobody's business: banks, cards, payments, investing, insurance, loans, crypto; health, doctors, pharmacies; government, taxes, law; mail, phone and internet providers, cloud storage, web hosting, password managers and services that sign a person in to other sites; the accounts of an employer, a school or a client; dating and adult sites.
- "other": everything else, such as social networks, forums, news and tools, and a domain you do not know.

When a domain could belong in "never", put it there."""

SCHEMA_NAME = "sorted_sites"
_LIST = {"type": "array", "items": {"type": "string"}}
SCHEMA = {
    "type": "object",
    "properties": {"read": _LIST, "never": _LIST, "other": _LIST},
    "required": ["read", "never", "other"],
    "additionalProperties": False,
}


def is_domain(value: object) -> bool:
    return isinstance(value, str) and len(value) <= MAX_DOMAIN_CHARS and DOMAIN.fullmatch(value) is not None


def read_request(raw: bytes) -> list[str] | None:
    """The domains of a request, 1 to 150 and each once, or None when it is no such request.
    It never raises."""
    try:
        sites = json.loads(raw)["sites"]
        fits = 1 <= len(sites) <= MAX_SITES and all(map(is_domain, sites)) and len(set(sites)) == len(sites)
    except Exception:
        return None
    return list(sites) if fits and isinstance(sites, list) else None


def messages_for(sites: list[str]) -> list[dict]:
    return [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": json.dumps(sites)}]


def read_reply(text: object, sites: list[str]) -> dict[str, list[str]] | None:
    """The two groups a person can tick from, or None when the reply cannot be used."""
    try:
        data = json.loads(text)
        groups = {name: list(dict.fromkeys(data[name])) for name in ("read", "never", "other")}
    except Exception:
        return None
    placed = [site for group in groups.values() for site in group]
    sure = {site for site in sites if placed.count(site) == 1}
    return {name: [site for site in groups[name] if site in sure] for name in ("read", "other")}
