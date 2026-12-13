"""Step N: delete, at Kernel, the kept sessions of users who deleted everything.

When a user deletes everything, the database removes their rows and queues the names of
their connections' Kernel profiles. The database cannot reach Kernel, so the runner does
this part: it deletes each queued profile at Kernel and marks it done.

A profile Kernel no longer holds counts as deleted. A profile Kernel fails to delete stays
queued for the next run. Nothing but counts is printed: a profile name is not a secret,
but it has no reader either.
"""

from __future__ import annotations

from typing import Any, Callable

from kernel import APIError, Kernel, NotFoundError

from persona.browser import PROFILE_NAME
from persona.config import Config
from persona.dream_store import DreamStore, DreamStoreError


def forget_kept_sessions(
    config: Config,
    store: DreamStore,
    make_kernel: Callable[..., Any] = Kernel,
    out: Callable[[str], Any] = print,
) -> int:
    """Delete every queued kept session at Kernel. Returns the exit code: 0 when none is
    left queued, 1 otherwise."""
    try:
        pending = store.kept_sessions_pending()
    except DreamStoreError as error:
        out(f"The dream endpoint replied {error.status}: {error.text}")
        return 1
    counts = {"deleted": 0, "already gone": 0, "failed": 0, "not marked": 0, "refused": 0}
    kernel = make_kernel(api_key=config.kernel_api_key) if pending else None
    for entry in pending:
        entry_id = entry.get("id") if isinstance(entry, dict) else None
        name = entry.get("profile_name") if isinstance(entry, dict) else None
        if (
            isinstance(entry_id, bool)
            or not isinstance(entry_id, int)
            or not isinstance(name, str)
            or not PROFILE_NAME.fullmatch(name)
        ):
            counts["refused"] += 1  # never sent to Kernel: only a connection's profile is deleted
            continue
        try:
            kernel.profiles.delete(name)
            outcome = "deleted"
        except NotFoundError:
            outcome = "already gone"
        except APIError:
            counts["failed"] += 1
            continue
        try:
            store.kept_session_done(entry_id)
        except DreamStoreError:
            counts["not marked"] += 1  # gone at Kernel; the next run finds it already gone
            continue
        counts[outcome] += 1
    out(f"Kept sessions queued: {len(pending)}")
    for name, count in counts.items():
        out(f"  {name}: {count}")
    left = counts["failed"] + counts["not marked"] + counts["refused"]
    return 0 if left == 0 else 1
