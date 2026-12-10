"""One reading job: sign a browser in by code, then send the account_reader agent over the
site's approved addresses. The dream loop calls it.

Nothing is read out of the pages in this step. The job returns the same parts as a mapping
job, with no site record.

The password is typed by sign_in before the worker or the gateway exists. It is in no
result, row, error or printed line.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from persona.browser import BrowserConnectError, kernel_browser, open_page
from persona.config import Config
from persona.gateway import job_rule_caller
from persona.guards import host_of
from persona.login_store import LoginStoreError
from persona.mapping import _REASON_CODE, SITES, TRACE_FIELDS
from persona.models import RULE_PREFIX, Models
from persona.rules import JOB_RULES
from persona.runner import WorkerRun, run_worker
from persona.signin import SIGNED_IN, sign_in
from persona.spend import SpendGuard

ROLE = "account_reader"


@dataclass
class ReadingResult:
    state: str  # done, failed or blocked
    reason_code: str | None  # None when done
    counts: dict
    trace_steps: list[dict] = field(default_factory=list)
    danger: list[dict] = field(default_factory=list)
    site_record: None = None  # a reading job stores no site record


def _counts(trace: list[dict], page_loads: int = 0, worker: WorkerRun | None = None) -> dict:
    return {
        "steps": len(trace),
        "refused_steps": sum(1 for row in trace if not row.get("allowed")),
        "page_loads": page_loads,
        "model_calls": worker.model_calls if worker else 0,
        "model_timeouts": worker.model_timeouts if worker else 0,
        "tokens_in": worker.tokens_in if worker else 0,
        "tokens_out": worker.tokens_out if worker else 0,
        "cost_usd": worker.cost_usd if worker else 0.0,
    }


def failed_reading(reason_code: str, trace: list[dict] | None = None) -> ReadingResult:
    """A reading job that ended before the worker ran."""
    trace = trace or []
    return ReadingResult("failed", reason_code, _counts(trace), trace)


def run_reading(
    config: Config,
    guard: SpendGuard,
    models: Models,
    site: str,
    read_addresses: list[str],
    store,
    run: Callable[..., WorkerRun] = run_worker,
    browser: Callable = kernel_browser,
    page: Callable = open_page,
    signin: Callable = sign_in,
) -> ReadingResult:
    """Sign in and walk the approved addresses. Returns the job's end state and the parts
    to store. store is the login store."""
    model = models.model_for(ROLE)
    rule = None
    if model.id.startswith(RULE_PREFIX):
        rule = JOB_RULES.get(model.id.removeprefix(RULE_PREFIX))
    if rule is None:
        # No model works signed in until the network layer exists. When that changes, this
        # refusal is the one thing to remove.
        return failed_reading("reader_model_not_allowed")

    try:
        login = store.get(site)
    except LoginStoreError:
        login = None  # a saved login that cannot be read is no login
    if login is None:
        return failed_reading("no_login_stored")

    # One browser for the whole job. It is deleted whatever happens.
    with browser(config.kernel_api_key) as cdp_url:
        try:
            with page(cdp_url) as signin_page:
                signed = signin(signin_page, login, host_of(SITES[site]))
        except BrowserConnectError:
            return failed_reading("signin_error")
        # Playwright has disconnected. The tab stays open and signed in.

        trace = [dict(row, step=number) for number, row in enumerate(signed.steps, start=1)]
        if signed.outcome != SIGNED_IN:
            if signed.danger_kind:
                danger = [{"kind": signed.danger_kind, "detail": {}}]
                return ReadingResult("blocked", signed.danger_kind, _counts(trace), trace, danger)
            return failed_reading(signed.outcome, trace)

        worker = run(
            config,
            guard,
            models,
            ROLE,
            site,
            read_addresses[0],
            cdp_url=cdp_url,
            role_caller=job_rule_caller(rule(read_addresses)),
            read_addresses=read_addresses,
        )

    result = worker.result
    no_result = result is None
    if no_result:
        result = {}
    rows = result.get("trace_steps") or []
    for number, row in enumerate(rows, start=len(trace) + 1):
        trace.append(
            {**{name: row.get(name) for name in TRACE_FIELDS}, "step": number, "model": model.id}
        )
    danger = [
        {"kind": row.get("kind"), "detail": row.get("detail") or {}}
        for row in result.get("danger") or []
    ]
    status = result.get("status")
    pages_opened = result.get("pages_opened")
    if isinstance(pages_opened, bool) or not isinstance(pages_opened, int):
        pages_opened = 0

    if no_result:
        state, code = "failed", "worker_no_result"
    elif status == "blocked":
        kind = str(danger[-1]["kind"]) if danger else ""
        state, code = "blocked", kind if _REASON_CODE.fullmatch(kind) else "blocked"
    elif status == "ok":
        state, code = ("done", None) if pages_opened >= 1 else ("failed", "no_page_opened")
    else:
        state, code = "failed", "reader_not_finished"

    worker_counts = result.get("counts") or {}
    counts = _counts(trace, worker_counts.get("page_loads", 0), worker)
    return ReadingResult(state, code, counts, trace, danger)
