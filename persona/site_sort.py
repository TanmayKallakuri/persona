"""Which sites of a person's password file are worth a sign-in (steps CI and CK).

The file is stored before the model is asked anything. A pickup then shows the model the
domains of the stored sites, some at a time, and nothing else of the file: no username, no
password, no address. The model puts each domain in one of three groups, and the backend
keeps what it said. So a call that fails costs only its own sites a second try, and the
person does not have to wait with the app open.

Only sites of the first two groups can be ticked by the person, and only for those is a
login ever handed out. A domain counts only when the model put it in one group and no other:
one it left out or put in two counts as never. The domains are not printed or logged, and
are in no error.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from persona.dream_store import DreamStore
from persona.gateway import ModelCaller
from persona.models import Model
from persona.spend import SpendCapReached, SpendFileError, SpendGuard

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


def sort_stored(
    store: DreamStore, user_id: str, guard: SpendGuard, model: Model, caller: ModelCaller, out: Callable[[str], Any] = print
) -> int:
    """Have the model sort the stored sites of a user until none is handed out any more.
    Returns the exit code: 0 when it has an answer for each. It prints counts only."""
    waiting: set[str] = set()
    done = failed = 0
    shown: list[str] = []
    groups: dict[str, list[str]] = {"read": [], "other": []}
    try:
        guard.check()  # before any site counts as shown
        while sites := store.saved_sites_sort(user_id, shown, groups["read"], groups["other"]):
            waiting.update(sites)
            shown, groups = [], {"read": [], "other": []}
            made = None
            try:
                response = guard.call(model, lambda: caller(model.id, messages_for(sites), SCHEMA, SCHEMA_NAME))
                made = read_reply(response.choices[0].message.content, sites)
            except (SpendCapReached, SpendFileError):
                raise
            except Exception:
                pass  # no answer, or one with no text. Its error may quote the provider
            if made is None:
                failed += 1
                continue
            shown, groups = sites, made
            waiting.difference_update(sites)
            done += len(sites)
            out(f"... {done} sites sorted")
    except SpendCapReached:
        out("The day's spend cap was reached: the sorting stopped there.")
        waiting.add("")
    except SpendFileError:
        out("The day's spend total could not be read, so the model was not asked.")
        waiting.add("")
    out(f"Sites sorted: {done}. Calls with no answer that can be used: {failed}.")
    return 1 if waiting else 0
