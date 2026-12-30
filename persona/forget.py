"""Step N: delete, at Kernel and at Browser Use, the kept sessions of connections that are gone.

When a connection's row is deleted (its user deleted everything), the database queues the
name of the connection's profile. The database cannot reach Kernel or Browser Use, so the
runner does this part: it deletes each queued profile at both and marks it done.

An entry cannot be marked done in its first hour. A welcome that was already running when
the user deleted everything could still write the profile after this run's delete, so the
entry waits and a later run deletes once more.

A profile Kernel does not hold counts as gone. A profile one of the two fails to delete stays
queued for the next run. Nothing but counts is printed: a profile name is not a secret,
but it has no reader either.
"""

from __future__ import annotations

from typing import Any, Callable

from kernel import Kernel, NotFoundError

from persona.browser import PROFILE_NAME
from persona.config import Config
from persona.dream_store import DreamStore, DreamStoreError

MAX_BATCHES = 50  # the queue is read 100 entries at a time


def forget_kept_sessions(
    config: Config,
    store: DreamStore,
    at_browser_use: Callable[[str], bool],
    make_kernel: Callable[..., Any] = Kernel,
    out: Callable[[str], Any] = print,
) -> int:
    """Delete every queued kept session. at_browser_use deletes the ones of a name there and says
    whether none is left. deleted and already gone are Kernel's. Returns the exit code: 1 when a delete
    or a mark failed, an entry was refused or the queue could not be read to its end, and
    0 otherwise. An entry that is waiting out its first hour is not a failure."""
    counts = dict.fromkeys(
        ("deleted", "already gone", "failed", "refused", "done", "waiting", "not marked"), 0
    )
    queued = 0
    after = 0  # the highest id read so far: an entry that stays queued is not read twice
    kernel = None
    unread = False  # the queue was not read to its end
    for _ in range(MAX_BATCHES):
        try:
            pending = store.kept_sessions_pending(after)
        except DreamStoreError as error:
            out(f"The dream endpoint replied {error.status}: {error.text}")
            if not queued:
                return 1
            unread = True
            break
        if not pending:
            break
        queued += len(pending)
        if kernel is None:
            kernel = make_kernel(api_key=config.kernel_api_key)
        before = after
        for entry in pending:
            entry_id = entry.get("id") if isinstance(entry, dict) else None
            name = entry.get("profile_name") if isinstance(entry, dict) else None
            if isinstance(entry_id, bool) or not isinstance(entry_id, int):
                counts["refused"] += 1
                continue
            after = max(after, entry_id)
            if not isinstance(name, str) or not PROFILE_NAME.fullmatch(name):
                counts["refused"] += 1  # never sent to Kernel: only a connection's profile is deleted
                continue
            try:
                kernel.profiles.delete(name)
                counts["deleted"] += 1
            except NotFoundError:
                counts["already gone"] += 1
            except Exception:  # whatever Kernel or the network raised: it stays queued
                counts["failed"] += 1
                continue
            if not at_browser_use(name):
                counts["failed"] += 1
                continue
            try:
                done = store.kept_session_done(entry_id)
            except DreamStoreError:
                counts["not marked"] += 1  # gone at Kernel; the next run finds it already gone
                continue
            counts["done" if done else "waiting"] += 1
        if after == before:
            unread = True  # no id to read on from
            break
    else:
        unread = True
    out(f"Kept sessions queued: {queued}")
    for name, count in counts.items():
        out(f"  {name}: {count}")
    if counts["waiting"]:
        out("A waiting entry is deleted once more by a run after its first hour. Run this again then.")
    if unread:
        out("The queue was not read to its end. Run this again.")
    left = counts["failed"] + counts["not marked"] + counts["refused"]
    return 1 if left or unread else 0
