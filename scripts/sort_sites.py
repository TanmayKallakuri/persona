"""Step CK: have the model sort the sites of a user's stored password file.

    python scripts/sort_sites.py --user <uuid>

The model is shown the names of the sites, 25 at a time, and nothing of a login. What it says
is kept by the backend after each call. It prints counts and never a site.
"""

from __future__ import annotations

import argparse
import sys
import uuid

from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, DreamStoreError, dream_url
from persona.gateway import caller_for
from persona.models import ModelsError, load_models
from persona.site_sort import sort_stored
from persona.spend import SpendGuard

ROLE = "account_reader"  # one of the private-only roles


def uuid_text(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise argparse.ArgumentTypeError("must be a UUID") from None


def main(argv: list[str] | None = None, sort=sort_stored) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--user", required=True, type=uuid_text, help="the user whose stored sites are sorted")
    args = parser.parse_args(argv)
    try:
        config, models = load_config(), load_models()
        caller = caller_for(models.provider_for(ROLE), config)
    except (ConfigError, ModelsError) as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)
    try:
        return sort(store, args.user, SpendGuard(cap_usd=config.daily_cap_usd), models.model_for(ROLE), caller)
    except DreamStoreError as error:
        print(f"The sorting stopped: the dream endpoint replied {error.status}.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
