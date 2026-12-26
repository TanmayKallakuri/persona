"""Label a user's stored searches and purchases and publish their traits.

    python scripts/traits.py --user <uuid> --tz America/Los_Angeles

In order: the notes the chat kept are made events, every page of the notes, searches and
purchases is read, those with no stored label are labelled in chunks by a model and each
chunk's labels are stored, code makes the subject and brand traits, and one publish
counts the behaviour and buying traits and stores them all. It prints counts only: never
a note, a search, an item, a subject or a brand.
"""

from __future__ import annotations

import argparse
import sys
import uuid

from persona.config import ConfigError, load_config
from persona.gateway import caller_for
from persona.models import ModelsError, load_models
from persona.persona_store import PersonaStore, PersonaStoreError
from persona.spend import SpendGuard
from persona.traits import (
    CHUNK_ITEMS,
    LABEL_VERSION,
    MAX_BRAND_CHARS,
    ROLE,
    Labels,
    clean_label,
    label_items,
    most_used,
    trait_changes,
    traits_from_labels,
)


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


def read_items(store: PersonaStore, user_id: str, tz: str, maker: str) -> list[dict]:
    """Every page of inputs, in the backend's order: the user's notes first, the sensitive
    ones leading, then the searches and purchases, oldest first."""
    items: list[dict] = []
    page = 0
    while True:
        reply = store.inputs(user_id, tz, maker, LABEL_VERSION, page)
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


def read_persona(store: PersonaStore, user_id: str) -> dict | None:
    """The persona as it is published now, or None: a comparison never stops a publish."""
    try:
        return store.read(user_id)
    except PersonaStoreError:
        return None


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
        caller = caller_for(models.provider_for(ROLE), config)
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

        covered = len(labels.subjects) + len(labels.sensitive)
        if covered * 5 < len(items) * 4:  # less than 80%
            print(f"Not published: labels cover {covered} of {len(items)} searches and purchases")
            return 1
        traits = traits_from_labels(items, labels)
        interests = sum(1 for trait in traits if trait["kind"] == "interest")
        print(f"Subject traits: {interests}, brand traits: {len(traits) - interests}")
        before = read_persona(store, args.user)
        # An empty list is still published: the new set replaces the old.
        published = store.publish(args.user, args.tz, maker, LABEL_VERSION, traits)
        print(
            f"Published: {count(published.get('counted'))} counted and "
            f"{count(published.get('stored'))} labelled traits from "
            f"{count(published.get('searches'))} searches and "
            f"{count(published.get('purchases'))} purchases in "
            f"{count(published.get('orders'))} orders, {left_out(published.get('left_out'))} left out"
        )
        after = read_persona(store, args.user)
        changed = trait_changes(before, after, maker) if before and after else None
        if changed is None:
            print("Since the last publish: not known")
        else:
            print(
                "Since the last publish: {new} new, {more} with more evidence, {less} with less, "
                "{same} unchanged, {gone} gone; {sources} seen on more than one site".format(**changed)
            )
    except PersonaStoreError as error:
        print(f"The backend refused the call: {error.status}")
        return 1
    print(f"Model: {model.id}, tokens {tokens_in} in {tokens_out} out, cost ${cost_usd:.6f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
