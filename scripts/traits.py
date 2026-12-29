"""Label a user's stored items and publish their traits.

    python scripts/traits.py --user <uuid> --tz America/Los_Angeles

In order: the notes the chat kept are made events, every page of the notes, searches,
purchases, calendar titles and GitHub projects is read, those with no stored label are
labelled in chunks by a model and each chunk's labels are stored, the same model is asked
once which subjects one broader interest explains, code makes the subject and brand traits,
and one publish counts the behaviour and buying traits and stores them all. It prints counts
only: never a note, a search, an item, a title, a project, a subject or a brand.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from typing import Callable

from persona.config import ConfigError, load_config
from persona.gateway import caller_for
from persona.models import ModelsError, load_models
from persona.persona_store import PersonaStore, PersonaStoreError
from persona.spend import SpendGuard
from persona.traits import (
    CHUNK_ITEMS,
    JOB_SEARCH,
    JOINED_VERSION,
    LABEL_VERSION,
    MAX_BRAND_CHARS,
    NO_TOPIC,
    ROLE,
    JoinCall,
    Labels,
    clean_label,
    join_labels,
    join_subjects,
    label_items,
    most_used,
    traits_from_labels,
)

# The kinds of item that are counted apart, each with its source as the printed lines name it.
OTHER_SOURCES = {"calendar": "the calendar", "github": "GitHub"}
STORED_AT_ONCE = 200  # how many labels the backend takes in one call
# How long one call may take. A reply holds a label for each of up to 40 items, and no worker
# waits for it. Three such calls fit in the time the pickup gives this script.
CALL_SECONDS = 240
# How long the one joining call may take. After a first read of a calendar it is sent several
# times the subjects of any run before. Two label calls at their limit fit beside it, and a
# chunk's labels are stored at once, so a run that is stopped is taken up where it was.
JOIN_SECONDS = 410


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def left_out(value: object) -> int:
    """The searches and purchases left out: a number, or the sum of the numbers of an object."""
    if isinstance(value, dict):
        return sum(count(number) for number in value.values())
    return count(value)


def read_items(store: PersonaStore, user_id: str, tz: str, maker: str, version: int = LABEL_VERSION) -> list[dict]:
    """Every page of inputs, in the backend's order: the user's notes first, the sensitive
    ones leading, then the searches and purchases, oldest first."""
    items: list[dict] = []
    page = 0
    while True:
        reply = store.inputs(user_id, tz, maker, version, page)
        found = reply.get("items")
        if not isinstance(found, list) or not all(
            isinstance(item, dict) and isinstance(item.get("id"), str) for item in found
        ):
            raise PersonaStoreError(200, "the reply holds no list of items")
        items.extend(found)
        page += 1
        if page >= count(reply.get("pages")):
            return items


def stored_label(item: dict) -> tuple[str, str | None, str | None] | None:
    """The item's stored label as state, subject and brand. None when it carries none, one
    that does not fit the label rule, or unknown: that item is labelled again. A reply is
    not the same twice, and one bad reply can leave a whole chunk unknown. A note stored
    as sensitive is labelled again too: a note is no longer left out for that."""
    label = item.get("label")
    if not isinstance(label, dict):
        return None
    state = label.get("state")
    if state == "sensitive":
        return None if item.get("kind") == "said" else (state, None, None)
    subject = clean_label(label.get("subject"))
    if state != "labelled" or subject is None:
        return None
    brand = clean_label(label.get("brand"))
    return state, subject, brand if brand is not None and len(brand) <= MAX_BRAND_CHARS else None


def too_few(items: list[dict], labels: Labels) -> bool:
    """Whether the labels cover less than 80% of the items. Then nothing is published."""
    covered = len(labels.subjects) + len(labels.sensitive)
    if covered * 5 >= len(items) * 4:
        return False
    print(f"Not published: labels cover {covered} of {len(items)} searches and purchases")
    return True


def join(
    store: PersonaStore, user_id: str, tz: str, maker: str, items: list[dict], labels: Labels,
    ask: Callable[[set[str]], JoinCall],
) -> tuple[Labels, int, JoinCall]:  # fmt: skip
    """The labels to publish, their version, and the joining call. The joined labels are
    stored beside the first ones, as a version of their own, so a first label is never
    changed. ask makes the call. It is made only when an item has no joined label yet.
    When it fails, no joined label is written: the joined labels stored before are
    published as they are, and an item without one is left out and asked about on the next
    run. With no interest joined before, the first labels are published."""
    call = JoinCall(None)
    subjects = set(labels.subjects.values()) - {NO_TOPIC, JOB_SEARCH}
    if len(subjects) < 2:
        return labels, LABEL_VERSION, call  # nothing to join
    stored = {item["id"]: stored_label(item) for item in read_items(store, user_id, tz, maker, JOINED_VERSION)}
    before = [stored.get(item["id"]) for item in items]
    # What the last joining that worked made of the items it saw, and their first labels.
    earlier, first = Labels(), Labels()
    for i, label in enumerate(before):
        state, subject, brand = label or ("unknown", None, None)
        if state == "sensitive":
            earlier.sensitive.add(i)
        elif subject is not None and i in labels.subjects:
            earlier.subjects[i], first.subjects[i] = subject, labels.subjects[i]
            if brand is not None:
                earlier.brands[i] = brand
    broader = {first.subjects[i]: name for i, name in earlier.subjects.items() if first.subjects[i] != name}
    # A subject that has the interest's own name carries it as its first label.
    broader.update({name: name for name in set(broader.values()) if name in first.subjects.values()})
    if len(first.subjects) < len(labels.subjects):
        call = ask(set(broader.values()))
        if call.code is not None:
            print(f"Joining failed: {call.code}")
            if not broader:
                return labels, LABEL_VERSION, call
            # Only an interest that its items still support, should some of them be gone.
            still = join_labels(first, broader).subjects
            for i in [i for i, name in earlier.subjects.items() if still[i] != name]:
                del earlier.subjects[i]
                earlier.brands.pop(i, None)
            return earlier, JOINED_VERSION, call
        broader = call.broader
    joined = join_labels(labels, broader)
    to_store = []
    for i, item in enumerate(items):
        state = "labelled" if i in joined.subjects else "sensitive" if i in joined.sensitive else "unknown"
        subject, brand = joined.subjects.get(i), joined.brands.get(i)
        if before[i] != (state, subject, brand):
            to_store.append({"id": item["id"], "state": state, "subject": subject, "brand": brand})
    for start in range(0, len(to_store), STORED_AT_ONCE):
        store.labels(user_id, maker, JOINED_VERSION, to_store[start : start + STORED_AT_ONCE])
    moved = {subject for i, subject in labels.subjects.items() if joined.subjects[i] != subject}
    print(f"Joined: {len(moved)} subjects into {len({broader[subject] for subject in moved})} interests")
    return joined, JOINED_VERSION, call


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="owner of the traits")
    parser.add_argument("--tz", required=True, help="an IANA zone name, such as America/Los_Angeles")
    args = parser.parse_args(argv)

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    try:
        models = load_models()
        model = models.model_for(ROLE)
        provider = models.provider_for(ROLE)
        caller = caller_for(provider, config, CALL_SECONDS)
        joiner = caller_for(provider, config, JOIN_SECONDS)
    except ModelsError as error:
        print(f"Models error: {error}", file=sys.stderr)
        return 1
    guard = SpendGuard(cap_usd=config.daily_cap_usd)
    store = PersonaStore(config.ingest_url, config.ingest_token)
    maker = f"model:{model.id}"

    try:
        # A note the chat kept becomes an event, so that it can stand behind a trait.
        notes = store.notes(args.user)
        print(f"Notes: {count(notes.get('notes'))} kept, {count(notes.get('made'))} made events now")
        items = read_items(store, args.user, args.tz, maker)
        # Every label in hand, by each item's place in the list.
        labels = Labels()
        in_use: dict[str, int] = {}
        to_label: list[int] = []
        for i, item in enumerate(items):
            stored = stored_label(item)
            if stored is None:
                to_label.append(i)
                continue
            state, subject, brand = stored
            if state == "sensitive":
                labels.sensitive.add(i)
            elif state == "labelled":
                labels.subjects[i] = subject
                in_use[subject] = in_use.get(subject, 0) + 1
                if brand is not None:
                    labels.brands[i] = brand
        bought = sum(1 for item in items if item.get("kind") == "purchased")
        print(
            f"Read: {len(items) - bought} searches and {bought} purchases, "
            f"already labelled: {len(items) - len(to_label)}"
        )
        for kind, source in OTHER_SOURCES.items():
            apart = sum(1 for item in items if item.get("kind") == kind)
            if apart:
                print(f"Of the {len(items) - bought}, from {source}: {apart}")

        calls = labelled_now = sensitive_now = unknown_now = 0
        tokens_in = tokens_out = 0
        cost_usd = 0.0
        for start in range(0, len(to_label), CHUNK_ITEMS):
            places = to_label[start : start + CHUNK_ITEMS]
            chunk = [items[i] for i in places]
            call = label_items(guard, model, caller, chunk, most_used(in_use))
            if call.code is not None:
                print(f"Labelling failed: {call.code}")
                return 1
            calls += 1
            tokens_in += call.tokens_in
            tokens_out += call.tokens_out
            cost_usd += call.cost_usd
            to_store = []
            for j, i in enumerate(places):
                entry = {"id": items[i]["id"], "state": "unknown", "subject": None, "brand": None}
                if j in call.labels.sensitive:
                    entry["state"] = "sensitive"
                    labels.sensitive.add(i)
                    sensitive_now += 1
                elif j in call.labels.subjects:
                    subject = call.labels.subjects[j]
                    entry.update(state="labelled", subject=subject, brand=call.labels.brands.get(j))
                    labels.subjects[i] = subject
                    in_use[subject] = in_use.get(subject, 0) + 1
                    if entry["brand"] is not None:
                        labels.brands[i] = entry["brand"]
                    labelled_now += 1
                else:
                    unknown_now += 1
                to_store.append(entry)
            store.labels(args.user, maker, LABEL_VERSION, to_store)
        print(
            f"Labelled now: {labelled_now} in {calls} calls, sensitive: {sensitive_now}, "
            f"not labelled: {unknown_now}"
        )

        if too_few(items, labels):
            return 1
        labels, version, call = join(
            store, args.user, args.tz, maker, items, labels,
            lambda known: join_subjects(guard, model, joiner, in_use, known),
        )  # fmt: skip
        tokens_in += call.tokens_in
        tokens_out += call.tokens_out
        cost_usd += call.cost_usd
        if too_few(items, labels):  # a joining that failed left out too many
            return 1
        traits = traits_from_labels(items, labels)
        interests = sum(1 for trait in traits if trait["kind"] == "interest")
        print(f"Subject traits: {interests}, brand traits: {len(traits) - interests}")
        for kind, source in OTHER_SOURCES.items():
            behind = [trait["value"] for trait in traits if kind in trait["value"]]
            if behind:
                rest = {"searches", "purchases", "watched", *OTHER_SOURCES} - {kind}
                both = sum(1 for value in behind if any(value.get(key) for key in rest))
                print(f"Interests with {source} behind them: {len(behind)}, {both} of them with something else too")
        # An empty list is still published: the new set replaces the old.
        published = store.publish(args.user, args.tz, maker, version, traits)
        print(
            f"Published: {count(published.get('counted'))} counted and "
            f"{count(published.get('stored'))} labelled traits from "
            f"{count(published.get('searches'))} searches and "
            f"{count(published.get('purchases'))} purchases in "
            f"{count(published.get('orders'))} orders, {left_out(published.get('left_out'))} left out"
        )
    except PersonaStoreError as error:
        print(f"The backend refused the call: {error.status}")
        return 1
    print(f"Model: {model.id}, tokens {tokens_in} in {tokens_out} out, cost ${cost_usd:.6f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
