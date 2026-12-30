"""Takes the work the app asked for and runs it.

A pickup asks the dream endpoint for one piece of work at a time. The database marks a
piece as taken when it hands it out and never hands it out again. For each piece the
pickup runs the script a founder would run by hand, in a process of its own:
scripts/sort_sites.py for a password file whose sites the model has not looked at yet,
scripts/welcome.py for a sign-in and scripts/dream.py for a dream.

After a dream the pickup starts the reads for that dream's user itself (step AJ), each
once and in this order: the calendar, the receipts in the mail, the banks, the GitHub
account, the traits. They are scripts a founder can start by hand too. A read that fails or
is stopped at its deadline is not run again, and the next one still runs.

Each read is marked in the database as it starts and as it ends (step BJ), so the app can
show how far a dream is. The answer to a start says whether to run the read at all: not
once the person skipped the dream. While a read runs the pickup asks every few seconds
whether it is still wanted, and stops it, with everything it started, when it is not.
When the last one has ended, the backend mails the person that the dream is ready (step CL).

A sign-in that a waiting dream stands behind is handed out with the word alone, unless its
person wants to be asked: its welcome then waits for nobody (step CL).

A pickup is handed sign-ins for the practice sites it names, the ones this machine holds a
usable login for, and for every site out of a person's password file: no machine holds a
login for those (step CI).

Nothing is tried twice here. When a script fails or is stopped at its deadline, the pickup
goes on to the next piece, and the database closes what was left open (see pickup_claim in
supabase/migrations). A script is stopped together with everything it started: its worker
and its browser do not outlive it.

The pickup's own lines name the kind of each piece and how its script ended, and never a
user, a dream, a login value, a key or a token. The scripts print below them what they
print when a founder runs them: the dream script names its dream id, as always.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
import uuid
from typing import Any, Callable, Mapping, Sequence

from persona.config import REPO_ROOT
from persona.dream_store import DreamStore, DreamStoreError
from persona.login_store import LOGIN_PREFIX, login_variables
from persona.mapping import own_site

SCRIPTS = REPO_ROOT / "scripts"

# None of these is there to hurry the model (a founder's word of 30 December 2026): each ends
# a script that hangs.
# A call for 25 sites at a time, and three tries for those that got no answer.
SORT_SECONDS = 60 * 60
# A sign-in is a few page loads, the model's steps where the form is not a plain one, seven
# minutes for the person where the site wants them, and the search for the pages of their
# history. The database closes a started sign-in with no outcome after 60 minutes, so this
# stays below that.
WELCOME_SECONDS = 55 * 60
# A job runs for 50 minutes at most and a dream has 50 jobs at most.
DREAM_SECONDS = 6 * 60 * 60
# What the pickup runs after a dream, for the dream's user, in this order: the name the
# database knows the read by, the name the pickup's lines use, the script, the arguments
# after --user, and the deadline in seconds. With the
# dream and each script's stop, one start stays below the ten hours the host gives it
# (deploy/modal_app.py): 360 + 5 + 60 + 5 + 3 + 120 minutes, and at most a minute to stop each.
TRAITS_TZ = "America/Los_Angeles"  # the zone a founder gave scripts/traits.py by hand
READS = (
    ("calendar", "calendar read", "read_google_calendar.py", (), 5 * 60),
    ("mail", "mail read", "read_mail.py", (), 60 * 60),
    ("bank", "bank read", "sync_plaid.py", (), 5 * 60),
    ("github", "GitHub read", "read_github.py", (), 3 * 60),
    ("traits", "traits run", "traits.py", ("--tz", TRAITS_TZ), 2 * 60 * 60),
)
# How often a running read's pickup asks whether the read is still wanted. A skip stops
# a read within this long, and the stop itself takes GRACE_SECONDS at most.
WANTED_SECONDS = 10
# What run_script returns for a script it stopped because it was no longer wanted. No
# script ends with this: an exit code is 0 to 255, or the negative number of a signal.
UNWANTED = -4096
# One run takes this many pieces at most, so a run always ends.
MAX_PIECES = 50
# How long a script that is being stopped has to close its browser before it is killed.
GRACE_SECONDS = 30
LOOK_SECONDS = 0.5  # how often a running script's pickup looks for a stop signal

# CLAUDE.md rule 9: a command that runs Persona code connects directly.
DIRECT_VARIABLES = (
    "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE",
    "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
)  # fmt: skip

_SITE = re.compile(r"[a-z0-9][a-z0-9.-]{0,59}")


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
    if work["kind"] == "sort":
        return [python, str(SCRIPTS / "sort_sites.py"), "--user", user]
    if work["kind"] == "welcome":
        if not _SITE.fullmatch(work["site"]):
            return None
        claim = _uuid(work["claim"])
        if claim is None:
            return None
        # The claim binds the welcome to this handing-out: the backend refuses its start
        # once the sign-in was closed, asked for again or run by hand.
        alone = ["--alone"] if work.get("alone") else []
        return [python, str(SCRIPTS / "welcome.py"), "--user", user, "--site", work["site"], "--claim", claim, *alone]
    dream = _uuid(work["dream_id"])
    if dream is None:
        return None
    return [python, str(SCRIPTS / "dream.py"), "--user", user, "--dream", dream]


def child_environment(environ: Mapping[str, str], work: dict) -> dict[str, str]:
    """What a script's process starts with: this process's variables without the proxy and
    certificate variables of rule 9 and without any part of a login. A welcome is given
    the login of its own practice site, and nothing else is given one. A welcome for a site
    out of a person's password file is given none, whatever this machine holds for it."""
    typed = work["kind"] == "welcome" and not own_site(work["site"])
    own = set(login_variables(work["site"]).values()) if typed else set()
    kept = {}
    for name, value in environ.items():
        upper = name.upper()
        if upper in DIRECT_VARIABLES:
            continue
        if upper.startswith(LOGIN_PREFIX) and name not in own:
            continue
        kept[name] = value
    return kept


def _signal_group(group: int, sign: int) -> None:
    try:
        os.killpg(group, sign)
    except (ProcessLookupError, PermissionError):
        pass  # nothing of the group is left


# What ends a process from outside, besides Ctrl+C (SIGINT).
STOP_SIGNALS = tuple(
    getattr(signal, name) for name in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, name)
)


class _Stop:
    """What interrupt_on_stop_signals keeps between two signals."""

    asked = False  # a stop signal has come: every later one is taken and does nothing
    holding = False  # a script is being run: a signal is noted, and raised once it is stopped
    noted = False  # one came while holding


def _raise_noted() -> None:
    if _Stop.noted:
        _Stop.noted = False
        raise KeyboardInterrupt


def interrupt_on_stop_signals() -> None:
    """Make every signal that ends this process do what Ctrl+C does, once.

    A script runs in a process group of its own and does not get the pickup's signals, so
    the pickup has to live long enough to stop it: a pickup that died at once would leave
    its script running with no deadline. The first signal interrupts the pickup. A second
    one does nothing, so that an impatient Ctrl+C or a terminal that hangs up twice does
    not cut the stop short. While a script is being run the signal is only noted: run_script
    looks for it, stops the script, and raises the interrupt after.

    Called once, from the main thread, by scripts/pickup.py."""

    def stop(signum, frame):
        if _Stop.asked:
            return
        _Stop.asked = True
        if _Stop.holding:
            _Stop.noted = True
        else:
            raise KeyboardInterrupt

    for sign in (signal.SIGINT, *STOP_SIGNALS):
        signal.signal(sign, stop)


class StopFailed(RuntimeError):
    """A script could not be stopped, so it may still be running with no deadline. The
    pickup ends with this: it takes no more work beside a script it lost hold of."""


def _stop_tree(process: subprocess.Popen, grace: float) -> None:
    try:
        _signal_tree(process, grace)
    except OSError as error:
        raise StopFailed(type(error).__name__) from None


def _signal_tree(process: subprocess.Popen, grace: float) -> None:
    if os.name == "posix":
        # The script leads a process group of its own (see run_script), and its worker and
        # its browser driver are in it. An interrupt is what Ctrl+C sends: the script unwinds.
        _signal_group(process.pid, signal.SIGINT)
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
        _signal_group(process.pid, signal.SIGKILL)
    else:
        # Windows has no signal that a script in the background turns into a clean exit.
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )  # fmt: skip
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass


def run_script(
    command: list[str],
    env: dict[str, str],
    seconds: float,
    grace: float = GRACE_SECONDS,
    wanted: Callable[[], bool] | None = None,
    wanted_every: float = WANTED_SECONDS,
) -> int | None:
    """Run one script to its end and return its exit code. At its deadline it is stopped
    with everything it started, and None is returned. When the pickup is told to end, the
    script is stopped the same way and the interrupt is raised: the script does not run
    on without it. wanted is asked every wanted_every seconds while the script runs: once
    it says no, the script is stopped the same way and UNWANTED is returned."""
    # From before the start to the end a stop signal is noted and not raised. An interrupt
    # raised between two lines here could leave a script running that nobody stops.
    _Stop.holding = True
    try:
        process = subprocess.Popen(
            command,
            env=env,
            cwd=str(REPO_ROOT),
            stdin=subprocess.DEVNULL,
            start_new_session=os.name == "posix",  # a process group of its own, to stop as one
        )
        try:
            code = _wait(process, seconds, wanted, wanted_every)
        except BaseException:
            _stop_tree(process, grace)
            raise
        if code is None or code == UNWANTED:
            _stop_tree(process, grace)
        return code
    finally:
        _Stop.holding = False
        _raise_noted()  # told to end meanwhile: the script is dealt with, now the pickup


def _wait(
    process: subprocess.Popen, seconds: float, wanted: Callable[[], bool] | None = None, wanted_every: float = WANTED_SECONDS
) -> int | None:
    """The script's exit code, None at its deadline or once a stop signal is noted, or
    UNWANTED once wanted says the script is not wanted any more."""
    end = time.monotonic() + seconds
    ask_at = time.monotonic() + wanted_every
    while not _Stop.noted:
        left = end - time.monotonic()
        if left <= 0:
            break
        try:
            return process.wait(timeout=min(LOOK_SECONDS, left))
        except subprocess.TimeoutExpired:
            pass
        if wanted is not None and time.monotonic() >= ask_at:
            if not wanted():
                return UNWANTED
            ask_at = time.monotonic() + wanted_every
    return None


def _still_wanted(store: DreamStore, dream: str, key: str) -> Callable[[], bool]:
    """What a running read's pickup asks. A question that gets no answer counts as yes:
    a read is not stopped because the backend could not be reached for a moment."""

    def wanted() -> bool:
        try:
            return store.read_wanted(dream, key)
        except DreamStoreError:
            return True

    return wanted


def run_reads(
    work: dict,
    store: DreamStore,
    run: Callable[..., int | None],
    environ: Mapping[str, str],
    out: Callable[[str], Any],
    reads: Sequence[tuple] = READS,
    python: str = sys.executable,
) -> tuple[int, int]:
    """Run each read once for the user of a dream, in order. Returns how many were run and
    how many of those did not end well. A read is given what a dream is given: no part of
    any login. A read the database says not to start (the person skipped the dream) is
    not run, and one that is skipped while it runs is stopped."""
    user = _uuid(work["user_id"])
    dream = _uuid(work["dream_id"])
    ran = 0
    not_well = 0
    for key, name, script, arguments, seconds in reads:
        marked = True
        try:
            if not store.read_start(dream, key):
                out(f"The {name} is not run: the dream was skipped.")
                continue
        except DreamStoreError as error:
            # The read matters more than its mark. It runs as it did before step BJ, and
            # a skip cannot stop it.
            out(f"The {name}'s start could not be marked (the dream endpoint replied {error.status}). It runs unmarked.")
            marked = False
        ran += 1
        command = [python, str(SCRIPTS / script), "--user", user, *arguments]
        env = child_environment(environ, work)
        try:
            code = run(command, env, seconds, wanted=_still_wanted(store, dream, key)) if marked else run(command, env, seconds)
        except OSError as error:
            out(f"The {name} could not be started ({type(error).__name__}). It is not run again.")
            code = 1
        else:
            if code is None:
                out(
                    f"The {name} was stopped at its deadline of {seconds // 60} minutes,"
                    " with everything it started. It is not run again."
                )
            elif code == UNWANTED:
                out(f"The {name} was stopped, with everything it started: the dream was skipped.")
            else:
                out(f"The {name} ended with exit code {code}.")
        not_well += code not in (0, UNWANTED)  # a read the person skipped did not fail
        if marked:
            try:
                store.read_end(dream, key, code == 0)
            except DreamStoreError as error:
                out(f"The {name}'s end could not be marked (the dream endpoint replied {error.status}).")
    return ran, not_well


# What the backend may say about the mail at the end of a dream.
TOLD = ("sent", "not_sent", "not_wanted", "not_set_up")


def _tell(store: DreamStore, dream: str, out: Callable[[str], Any]) -> None:
    """Have the person told that their dream is ready. A dream is no less ready when that
    does not work: it is said in one line and not tried again."""
    try:
        told = store.dream_ready(dream)
    except DreamStoreError as error:
        out(f"The person could not be told (the dream endpoint replied {error.status}).")
        return
    out(f"The mail that the dream is ready: {told if told in TOLD else 'unknown'}.")


def run_pickup(
    store: DreamStore,
    signin_sites: Sequence[str],
    run: Callable[..., int | None] = run_script,
    environ: Mapping[str, str] | None = None,
    out: Callable[[str], Any] = print,
    max_pieces: int = MAX_PIECES,
    reads: Sequence[tuple] = READS,
) -> int:
    """Take and run the waiting work until none is left. signin_sites are the sites this
    machine can sign in to. Returns the exit code: 0 when every piece that was taken ran
    and its script ended with 0. After a dream that was started, the reads are run for its
    user, unless the person skipped the dream. How they end is said in the lines and does
    not change the exit code: a user who connected no bank or no mail has a read that ends
    with 1 on every dream."""
    environ = os.environ if environ is None else environ
    taken = 0
    not_well = 0
    reads_run = 0
    reads_not_well = 0
    while taken < max_pieces:
        try:
            work = store.claim(list(signin_sites))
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
        seconds = {"sort": SORT_SECONDS, "welcome": WELCOME_SECONDS}.get(kind, DREAM_SECONDS)
        out(f"Took a {kind}.")
        try:
            code = run(command, child_environment(environ, work), seconds)
        except OSError as error:
            out(f"The {kind} could not be started ({type(error).__name__}). It is not run again.")
            not_well += 1
            continue
        if code is None:
            out(
                f"The {kind} was stopped at its deadline of {seconds // 60} minutes,"
                " with everything it started. It is not run again."
            )
            not_well += 1
        else:
            out(f"The {kind} ended with exit code {code}.")
            if code != 0:
                not_well += 1
        if kind == "dream" and reads:
            ran, failed = run_reads(work, store, run, environ, out, reads)
            reads_run += ran
            reads_not_well += failed
            _tell(store, work["dream_id"], out)
    if taken == 0:
        out("Nothing waits.")
    else:
        out(f"Pieces of work taken: {taken}. Not ended well: {not_well}.")
    if reads_run:
        out(f"Reads run after dreams: {reads_run}. Not ended well: {reads_not_well}.")
    return 1 if not_well else 0
