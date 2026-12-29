"""The dream loop: code builds the jobs that may run next, the main slot picks one, the job
runs, and its results and end state are stored and read back.

The main slot is whatever fills the main role in models.toml: a model, or a rule. It is
sent site keys, counts, states and codes only.

A site that is approved for a signed-in read, and that the dream's user has a signed-in
connection to, gets an account_reader job. An approved site with no such connection waits
for the user's sign-in at the welcome and gets no job. Any other site gets a site_mapper job.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from persona.browser import PROFILE_NAME
from persona.dream_store import DreamStore, DreamStoreError
from persona.gateway import ModelCaller
from persona.guards import ReadAddresses, allowed_hosts_ok, kinds_ok
from persona.mapping import MappingResult
from persona.models import Model
from persona.reading import ReadingResult, failed_reading
from persona.spend import SpendCapReached, SpendFileError, SpendGuard

MAPPER_ROLE = "site_mapper"
READER_ROLE = "account_reader"
MAX_ATTEMPTS = 2
# The codes of a failed account_reader job that may be tried once more. Any other code,
# known or not, gets no second attempt.
READER_RETRY_CODES = frozenset(
    {
        "worker_no_result",
        "reader_not_finished",
        "no_page_opened",
        "order_page_not_read",
        "extract_failed",
    }
)
# A job that ended with one of these had no page block: nothing it read is kept.
NO_GUARD_CODES = frozenset({"page_block_lost", "page_block_not_set"})
MAX_READ_ADDRESSES = 20
STOP = "stop"

SLOT_SYSTEM_MESSAGE = """You plan a dreaming phase. You are given the jobs that can run next and the jobs that have run. Pick one eligible job to run next. Prefer untried accounts before retries. Cover all eligible accounts before stopping.

Reply with JSON only: {"choice": "<the id of one candidate>"} or {"choice": "stop"}."""

CHOICE_SCHEMA = {
    "type": "object",
    "properties": {"choice": {"type": "string"}},
    "required": ["choice"],
    "additionalProperties": False,
}

COUNT_NAMES = (
    "steps", "refused_steps", "page_loads", "model_calls", "model_timeouts", "tokens_in",
    "tokens_out", "cost_usd", "pages_read", "items_kept", "items_dropped", "writes_blocked",
)  # fmt: skip
_JOB_KEYS = ("seq", "role", "site", "attempt", "state", "reason_code", "counts")


def _site_list(readback: dict, name: str) -> list[str]:
    """The site keys under one name of the read-back. A missing key is an empty list."""
    sites = readback.get(name)
    if not isinstance(sites, list):
        return []
    return [site for site in sites if isinstance(site, str)]


def _stopped_sites(readback: dict) -> list[str]:
    """The site keys that have a stop for the dream's user."""
    return _site_list(readback, "stopped_sites")


def _waiting_sites(readback: dict) -> list[str]:
    """The approved sites the dream's user has no signed-in connection to."""
    return _site_list(readback, "waiting_sites")


def build_candidates(readback: dict) -> list[dict]:
    """The jobs that may run next, in the order of the dream's sites.

    A site named in stopped_sites is never a candidate for account_reader. A site named
    in waiting_sites is no candidate at all: it waits for the user's sign-in. A second
    attempt at an account_reader job is allowed only when the earlier one ended failed
    with one of READER_RETRY_CODES. Mapper jobs get a second attempt unless the first
    ended done or blocked.
    """
    jobs = readback.get("jobs") or []
    if (
        readback.get("status") != "open"
        or any(job.get("state") == "running" for job in jobs)
        or len(jobs) >= readback.get("max_jobs", 0)
    ):
        return []
    reader_sites = readback.get("reader_sites")  # a missing key is an empty list
    if not isinstance(reader_sites, list):
        reader_sites = []
    stopped_sites = _stopped_sites(readback)
    waiting_sites = _waiting_sites(readback)
    candidates: list[dict] = []
    for site in readback.get("sites") or []:
        if site in waiting_sites:
            continue  # no signed-in connection: nothing signs in during a dream
        role = READER_ROLE if site in reader_sites else MAPPER_ROLE
        if role == READER_ROLE and site in stopped_sites:
            continue  # a stop stays until a founder clears it
        earlier = [job for job in jobs if job.get("site") == site and job.get("role") == role]
        if any(job.get("state") in ("done", "blocked") for job in earlier):
            continue
        if len(earlier) >= MAX_ATTEMPTS:
            continue
        if role == READER_ROLE and not all(
            job.get("state") == "failed" and job.get("reason_code") in READER_RETRY_CODES
            for job in earlier
        ):
            continue  # no blind second try
        candidates.append(
            {
                "id": f"c{len(candidates) + 1}",
                "role": role,
                "site": site,
                "attempt": len(earlier) + 1,
            }
        )
    return candidates


def _counts(counts: object) -> dict:
    """Numbers only, under the known names."""
    if not isinstance(counts, dict):
        return {}
    return {
        name: counts[name]
        for name in COUNT_NAMES
        if isinstance(counts.get(name), (int, float)) and not isinstance(counts[name], bool)
    }


def slot_messages(candidates: list[dict], readback: dict) -> list[dict]:
    """What the main slot is sent, and nothing else: no address, no page text, no site
    record and no job id."""
    jobs = [
        {**{key: job.get(key) for key in _JOB_KEYS}, "counts": _counts(job.get("counts"))}
        for job in readback.get("jobs") or []
    ]
    content = {"candidates": candidates, "jobs": jobs, "max_jobs": readback.get("max_jobs")}
    return [
        {"role": "system", "content": SLOT_SYSTEM_MESSAGE},
        {"role": "user", "content": json.dumps(content)},
    ]


def ask_main_slot(
    guard: SpendGuard, model: Model, caller: ModelCaller, candidates: list[dict], readback: dict
) -> tuple[dict | None, bool]:
    """Return (the candidate to run, or None to stop; whether it was a fallback).

    The call is made inside the spend guard. A reply that is not valid, or a call that
    fails, is a fallback to the first candidate. The spend guard refusing the call is not:
    SpendCapReached and SpendFileError are raised.
    """
    messages = slot_messages(candidates, readback)
    try:
        response = guard.call(model, lambda: caller(model.id, messages, CHOICE_SCHEMA, "choice"))
        reply = json.loads(response.choices[0].message.content)
        if not isinstance(reply, dict) or set(reply) != {"choice"}:
            raise ValueError("the reply is not an object with the one key choice")
        choice = reply["choice"]
        if choice == STOP:
            return None, False
        for candidate in candidates:
            if choice == candidate["id"]:
                return candidate, False
        raise ValueError("the choice is not a candidate's id")
    except (SpendCapReached, SpendFileError):
        raise
    except Exception:
        return candidates[0], True


JobResult = MappingResult | ReadingResult


def job_runner(
    map_site: Callable[[str], MappingResult],
    read_site: Callable[[str, list[str], list[str], str], ReadingResult],
) -> Callable[[dict, dict], JobResult]:
    """The job runner the loop calls with the candidate and the reply to start_job.

    A reader job takes its addresses from that reply. If they are not a list of 1 to 20
    texts, the job ends failed with address_not_approved and nothing is opened. It takes
    its allowed hosts from that reply too. If they are not a host list that can be used,
    the job ends failed with hosts_not_approved and nothing is opened. It takes the name of
    its connection's profile from that reply as well. If that is not a profile name, the
    job ends failed with no_kept_session and nothing is opened. For a site whose pages were
    found after a sign-in the reply says what each address holds (read_kinds). If that does
    not name a kind for each address, the job ends failed with address_not_approved.
    """

    def run_job(candidate: dict, started: dict) -> JobResult:
        if candidate["role"] != READER_ROLE:
            return map_site(candidate["site"])
        addresses = started.get("read_addresses")
        if (
            not isinstance(addresses, list)
            or not 1 <= len(addresses) <= MAX_READ_ADDRESSES
            or not all(isinstance(address, str) for address in addresses)
        ):
            return failed_reading("address_not_approved")
        kinds = started.get("read_kinds")
        if kinds is not None:
            if not kinds_ok(kinds, addresses):
                return failed_reading("address_not_approved")
            addresses = ReadAddresses(addresses, kinds)
        hosts = started.get("allowed_hosts")
        if not allowed_hosts_ok(hosts):
            return failed_reading("hosts_not_approved")
        profile_name = started.get("profile_name")
        if not isinstance(profile_name, str) or not PROFILE_NAME.fullmatch(profile_name):
            return failed_reading("no_kept_session")
        return read_site(candidate["site"], addresses, hosts, profile_name)

    return run_job


def job_line(job: dict) -> str:
    """One line for a job from the read-back: no address, no record text."""
    state = str(job.get("state"))
    if job.get("reason_code"):
        state += f" ({job['reason_code']})"
    counts = _counts(job.get("counts"))
    line = (
        f"Job {job.get('seq')}: {job.get('role')} {job.get('site')}, attempt {job.get('attempt')}, "
        f"chosen by {job.get('chosen_by')}, fallback {'yes' if job.get('fallback') else 'no'}, {state}"
    )
    if counts:
        line += (
            f", steps {counts.get('steps', 0)}, refused {counts.get('refused_steps', 0)}, "
            f"page loads {counts.get('page_loads', 0)}, model calls {counts.get('model_calls', 0)}, "
            f"timed out {counts.get('model_timeouts', 0)}, "
            f"tokens {counts.get('tokens_in', 0)} in {counts.get('tokens_out', 0)} out, "
            f"cost ${counts.get('cost_usd', 0):.6f}"
        )
    if any(name in counts for name in ("pages_read", "items_kept", "items_dropped")):
        line += (
            f", pages read {counts.get('pages_read', 0)}, items kept {counts.get('items_kept', 0)}, "
            f"items dropped {counts.get('items_dropped', 0)}"
        )
    if "writes_blocked" in counts:
        line += f", writes blocked {counts['writes_blocked']}"
    return line


def events_line(readback: dict) -> str:
    """What the finish reply says was stored of a reading job's events: numbers only."""
    stored = readback.get("stored")
    stored = stored if isinstance(stored, dict) else {}

    def number(name: str) -> int:
        value = stored.get(name)
        return value if isinstance(value, int) and not isinstance(value, bool) else 0

    return (
        f"Events: received {number('received')}, inserted {number('inserted')}, "
        f"duplicates {number('duplicates')}"
    )


def _abandoned(readback: dict) -> int:
    marked = readback.get("abandoned_now")
    if isinstance(marked, (list, tuple)):
        return len(marked)
    return marked if isinstance(marked, int) and not isinstance(marked, bool) else 0


def run_dream(
    store: DreamStore,
    run_job: Callable[[dict, dict], JobResult],
    guard: SpendGuard,
    main_model: Model,
    main_caller: ModelCaller,
    dream_id: str,
    user_id: str,
    sites: list[str] | None = None,
    max_jobs: int | None = None,
    stop_after: int | None = None,
    out: Callable[[str], Any] = print,
) -> int:
    """Run a dreaming phase, or pick one up again. Returns the exit code.

    If the process is interrupted or run_job raises, the job is not finished: it stays
    running and the next open marks it abandoned.
    """

    def end(readback: dict, code: int) -> int:
        out(f"Dream status: {readback.get('status')}")
        for job in readback.get("jobs") or []:
            out("  " + job_line(job))
        stopped = _stopped_sites(readback)
        if stopped:
            out(f"Stopped sites: {', '.join(stopped)}")
        waiting = _waiting_sites(readback)
        if waiting:
            out(f"Waiting for a sign-in at the welcome: {', '.join(waiting)}")
        return code

    try:
        readback = store.open(dream_id, user_id, sites, max_jobs)
        abandoned = _abandoned(readback)
        if abandoned:
            out(f"Jobs marked abandoned: {abandoned}")
        if readback.get("status") != "open":
            out(f"The dream is not open: it is {readback.get('status')}.")
            return end(readback, 0)

        jobs_run = 0
        while True:
            candidates = build_candidates(readback)
            if not candidates:
                return end(store.finish(dream_id, "finished"), 0)
            if stop_after is not None and jobs_run >= stop_after:
                out(f"Stopped after {jobs_run} job(s). The dream is left open.")
                return end(readback, 0)
            try:
                guard.check()
                candidate, fallback = ask_main_slot(
                    guard, main_model, main_caller, candidates, readback
                )
            except (SpendCapReached, SpendFileError) as error:
                out(f"{error} The dream is left open.")
                return end(readback, 1)
            if candidate is None:
                return end(store.finish(dream_id, "stopped"), 0)

            started = store.start_job(
                dream_id, candidate["role"], candidate["site"], main_model.id, fallback
            )
            job_id = started.get("job_id")
            if not isinstance(job_id, str) or not job_id:
                raise DreamStoreError(200, "the reply to start_job holds no job_id")
            result = run_job(candidate, started)
            events = getattr(result, "events", None)
            if result.reason_code in NO_GUARD_CODES:
                events = None  # nothing is kept from a job with no guard
            readback = store.finish_job(
                job_id,
                result.state,
                result.reason_code,
                result.counts,
                result.trace_steps,
                result.danger,
                result.site_record,
                events,
            )
            jobs_run += 1
            finished = [job for job in readback["jobs"] if job.get("job_id") == job_id]
            out(job_line(finished[0]) if finished else f"Job finished: {result.state}")
            detail = getattr(result, "detail", None)
            if detail and result.reason_code == "page_block_not_set":
                out(f"Page block not set: {detail}")  # block or tab, fixed words
            elif detail:
                out(f"Kernel did not confirm: {detail}")  # a fixed word, nothing from the reply
            if candidate["role"] == READER_ROLE:
                out(events_line(readback))
    except DreamStoreError as error:
        out(f"The dream endpoint replied {error.status}: {error.text}")
        out("Stopped. Nothing was worked around.")
        return 1
