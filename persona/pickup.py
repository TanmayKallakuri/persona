"""Takes the work the app asked for and runs it.

A pickup asks the dream endpoint for one piece of work at a time. The database marks a
piece as taken when it hands it out and never hands it out again. For each piece the
pickup runs the script a founder would run by hand, in a process of its own:
scripts/welcome.py for a sign-in and scripts/dream.py for a dream.

Nothing is tried twice here. When a script fails or is stopped at its deadline, the pickup
goes on to the next piece, and the database closes what was left open (see pickup_claim in
supabase/migrations).

It prints the kind of each piece and how its script ended. It never prints a user, a
dream id, a login value, a key or a token.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import uuid
from typing import Any, Callable, Mapping

from persona.config import REPO_ROOT
from persona.dream_store import DreamStore, DreamStoreError
from persona.login_store import LOGIN_PREFIX, login_variables

SCRIPTS = REPO_ROOT / "scripts"

# A sign-in is a few page loads. The database closes a claimed sign-in with no outcome
# after 15 minutes, so this stays below that.
WELCOME_SECONDS = 10 * 60
# A job runs for 20 minutes at most and a dream has 50 jobs at most.
DREAM_SECONDS = 3 * 60 * 60
# One run takes this many pieces at most, so a run always ends.
MAX_PIECES = 50

# CLAUDE.md rule 9: a command that runs Persona code connects directly.
DIRECT_VARIABLES = (
    "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
    "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
)  # fmt: skip

_SITE = re.compile(r"[a-z0-9][a-z0-9-]{0,59}")


def _uuid(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def command_for(work: dict, python: str = sys.executable) -> list[str] | None:
    """The script for a piece of work and its arguments, or None when the piece holds a
    value no script takes."""
    user = _uuid(work["user_id"])
    if user is None:
        return None
    if work["kind"] == "welcome":
        if not _SITE.fullmatch(work["site"]):
            return None
        return [python, str(SCRIPTS / "welcome.py"), "--user", user, "--site", work["site"]]
    dream = _uuid(work["dream_id"])
    if dream is None:
        return None
    return [python, str(SCRIPTS / "dream.py"), "--user", user, "--dream", dream]


def child_environment(environ: Mapping[str, str], work: dict) -> dict[str, str]:
    """What a script's process starts with: this process's variables without the proxy and
    certificate variables of rule 9 and without any part of a login. A welcome is given
    the login of its own site, and nothing else is given one."""
    own = set(login_variables(work["site"]).values()) if work["kind"] == "welcome" else set()
    kept = {}
    for name, value in environ.items():
        upper = name.upper()
        if upper in DIRECT_VARIABLES:
            continue
        if upper.startswith(LOGIN_PREFIX) and name not in own:
            continue
        kept[name] = value
    return kept


def run_pickup(
    store: DreamStore,
    run: Callable[..., Any] = subprocess.run,
    environ: Mapping[str, str] | None = None,
    out: Callable[[str], Any] = print,
    max_pieces: int = MAX_PIECES,
) -> int:
    """Take and run the waiting work until none is left. Returns the exit code: 0 when
    every piece that was taken ran and its script ended with 0."""
    environ = os.environ if environ is None else environ
    taken = 0
    not_well = 0
    while taken < max_pieces:
        try:
            work = store.claim()
        except DreamStoreError as error:
            out(f"The dream endpoint replied {error.status}: {error.text}")
            out("Stopped. The claim is not sent again.")
            return 1
        if work is None:
            break
        taken += 1
        kind = work["kind"]
        command = command_for(work)
        if command is None:
            out(f"Took a {kind} that holds a value no script takes. It is not run.")
            not_well += 1
            continue
        seconds = WELCOME_SECONDS if kind == "welcome" else DREAM_SECONDS
        out(f"Took a {kind}.")
        try:
            ended = run(
                command,
                env=child_environment(environ, work),
                cwd=str(REPO_ROOT),
                stdin=subprocess.DEVNULL,
                timeout=seconds,
            )
        except subprocess.TimeoutExpired:
            out(f"The {kind} was stopped at its deadline of {seconds // 60} minutes. It is not run again.")
            not_well += 1
            continue
        except OSError as error:
            out(f"The {kind} could not be started ({type(error).__name__}). It is not run again.")
            not_well += 1
            continue
        out(f"The {kind} ended with exit code {ended.returncode}.")
        if ended.returncode != 0:
            not_well += 1
    if taken == 0:
        out("Nothing waits.")
    else:
        out(f"Pieces of work taken: {taken}. Not ended well: {not_well}.")
    return 1 if not_well else 0
