"""Step N: delete, at Kernel and at Browser Use, the kept sessions of users who deleted everything.

    python scripts/forget_kept_sessions.py

It reads the queue the database keeps, deletes each queued profile at both and marks it
done. An entry cannot be marked done in its first hour: it is deleted now, counted as
waiting, and deleted once more by a run after the hour. It prints counts only. It exits 1
when a delete or a mark failed.
"""

from __future__ import annotations

import sys

from persona.cloud_browser import for_forgetting
from persona.config import ConfigError, load_config
from persona.dream_store import DreamStore, dream_url
from persona.forget import forget_kept_sessions


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    try:
        config = load_config()
        at_browser_use = for_forgetting(config)
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1
    store = DreamStore(dream_url(config.ingest_url), config.ingest_token)
    return forget_kept_sessions(config, store, at_browser_use)


if __name__ == "__main__":
    sys.exit(main())
