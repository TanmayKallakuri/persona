"""Step I: make a user's traits from their stored searches.

    python scripts/traits.py --user <uuid> --tz America/Los_Angeles

In order: the database counts the behaviour traits, the searches are read, one model call
labels them, code makes the subject and brand traits, and they are stored. It prints
counts only: never a search, a subject or a brand.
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
from persona.traits import ROLE, label_searches, traits_from_labels


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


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

    try:
        counted = store.compute(args.user, args.tz)
        print(f"Counted traits: {count(counted.get('traits'))} from {count(counted.get('searches'))} searches")
        searches = store.inputs(args.user, args.tz).get("searches")
        if not isinstance(searches, list) or not all(
            isinstance(s, dict) and isinstance(s.get("id"), str) for s in searches
        ):
            raise PersonaStoreError(200, "the reply holds no list of searches")
        print(f"Searches read for labelling: {len(searches)}")

        call = label_searches(guard, model, caller, searches)
        if call.code is not None:
            print(f"Labelling failed: {call.code}")
            return 1
        labels = call.labels
        print(
            f"Labelled: {len(labels.subjects)}, left out as sensitive: {len(labels.sensitive)}, "
            f"not labelled: {len(labels.not_labelled)}"
        )
        traits = traits_from_labels(searches, labels)
        interests = sum(1 for trait in traits if trait["kind"] == "interest")
        print(f"Subject traits: {interests}, brand traits: {len(traits) - interests}")
        # An empty list is still stored: the new set replaces the old.
        stored = store.store(args.user, f"model:{model.id}", traits)
        print(f"Stored: {count(stored.get('stored'))} labelled traits")
    except PersonaStoreError as error:
        print(f"The backend refused the call: {error.status}")
        return 1
    print(
        f"Model: {model.id}, tokens {call.tokens_in} in {call.tokens_out} out, "
        f"cost ${call.cost_usd:.6f}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
