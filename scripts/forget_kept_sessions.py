"""Step N: delete, at Kernel, the kept sessions of users who deleted everything.

    python scripts/forget_kept_sessions.py

It reads the queue the database keeps, deletes each queued Kernel profile and marks it
done. It prints counts only. It exits 1 when anything is left queued.
"""

from __future__ import annotations

import sys

from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, dream_url
from persona.forget import forget_kept_sessions


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)
    return forget_kept_sessions(config, store)


if __name__ == "__main__":
    sys.exit(main())
