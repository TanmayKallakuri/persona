"""Step I: write a user's persona as one self-contained page.

    python scripts/persona_page.py --user <uuid> [--out out/persona.html]

It reads the stored persona and puts it into the page template. The page holds personal
data: it is written under out/, which is git-ignored. It prints counts only.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

from persona.config import REPO_ROOT, ConfigError, load_config
from persona.page_build import build_page
from persona.persona_store import PersonaStore, PersonaStoreError

TEMPLATE = REPO_ROOT / "persona" / "templates" / "persona_page.html"
DEFAULT_OUT = "out/persona.html"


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
    parser.add_argument("--user", required=True, type=uuid_text, help="owner of the persona")
    parser.add_argument("--out", default=DEFAULT_OUT, help=f"default: {DEFAULT_OUT}")
    args = parser.parse_args(argv)

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    try:
        persona = PersonaStore(config.ingest_url, config.ingest_token).read(args.user)
    except PersonaStoreError as error:
        print(f"The backend refused the call: {error.status}")
        return 1

    page = build_page(TEMPLATE.read_bytes().decode("utf-8"), persona)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(page.encode("utf-8"))

    traits = persona.get("traits")
    sources = persona.get("sources")
    events = sum(
        count(source.get("events"))
        for source in (sources if isinstance(sources, list) else [])
        if isinstance(source, dict)
    )
    print(f"Wrote {out}: {len(traits) if isinstance(traits, list) else 0} traits from {events} events")
    return 0


if __name__ == "__main__":
    sys.exit(main())
