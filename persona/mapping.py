"""One mapping job: send the site_mapper agent to a site and turn what the worker returned
into the parts to store. Both scripts/understand_site.py and the dream loop call it.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from persona.config import Config
from persona.guards import host_of
from persona.models import Models
from persona.runner import WorkerRun, run_worker
from persona.site_record import stamp_site_record, validate_site_record
from persona.spend import SpendGuard

# The real sites, from the one list they are added to (persona/sites.toml). On each of them
# a person signs in with a login of their own (steps BS and CI). The welcome opens the
# site's own sign-in page in its browser, code types the login the person handed over from
# their password file, and what the site still asks is the person's to answer, but for a
# code the site mailed. With no login handed over the person does all of it. No login of a
# machine is read for such a site.
OWN_SITES: dict[str, dict] = tomllib.loads((Path(__file__).parent / "sites.toml").read_text(encoding="utf-8"))

SITES = {
    "lambdatest-playground": "https://ecommerce-playground.lambdatest.io/",
    "practicesoftwaretesting": "https://practicesoftwaretesting.com/",
    "automationexercise": "https://www.automationexercise.com/",
    # A real site opens on the host its sign-in is checked on and its pages are read on.
    **{site: f"https://{host_of(entry['check'])}/" for site, entry in OWN_SITES.items()},
}

# For each real site: its sign-in address, and an address that stays open only for someone
# who is signed in.
SIGNIN_PAGES = {site: (entry["signin"], entry["check"]) for site, entry in OWN_SITES.items()}

ROLE = "site_mapper"

TRACE_FIELDS = (
    "step", "tool", "args_redacted", "url", "allowed", "reason_code", "latency_ms", "tokens_in",
    "tokens_out",
)  # fmt: skip

_REASON_CODE = re.compile(r"[a-z0-9_]{1,40}")


@dataclass
class MappingResult:
    state: str  # done, failed or blocked
    reason_code: str | None  # None when done
    counts: dict
    trace_steps: list[dict]  # each with its model
    danger: list[dict]
    site_record: dict | None  # stamped, and present only when it passed validation
    # What the worker said, for the lines a script prints.
    status: str = "failed"
    reason: str = ""
    errors: list[str] = field(default_factory=list)
    clicks_allowed: int = 0
    clicks_refused: int = 0
    log_tail: str = ""  # the end of the worker's output, when it wrote no result
    problems: list[str] = field(default_factory=list)  # why the record failed validation
    rejected_record: object = None  # the record that failed validation


def run_mapping(
    config: Config,
    guard: SpendGuard,
    models: Models,
    site: str,
    today: date | None = None,
    run: Callable[..., WorkerRun] = run_worker,
) -> MappingResult:
    """Run the worker on one site and return the job's end state and the parts to store."""
    start_url = SITES[site]
    host = host_of(start_url)
    model = models.model_for(ROLE)
    today = today or date.today()  # taken once: the record is stamped and checked with it

    worker = run(config, guard, models, ROLE, site, start_url)
    result = worker.result
    no_result = result is None
    if no_result:
        result = {"status": "failed", "reason": "the worker wrote no result"}

    status = result.get("status", "failed")
    worker_counts = result.get("counts") or {}
    rows = result.get("trace_steps") or []
    trace = [{**{name: row.get(name) for name in TRACE_FIELDS}, "model": model.id} for row in rows]
    danger = [
        {"kind": row.get("kind"), "detail": row.get("detail") or {}}
        for row in result.get("danger") or []
    ]

    record, problems, rejected = None, [], None
    if status == "ok":
        candidate = result.get("site_record")
        if isinstance(candidate, dict):
            # The date and the collector order come from code, not from the model.
            candidate = stamp_site_record(candidate, today)
        problems = validate_site_record(candidate, host, today)
        if problems:
            rejected = candidate
        else:
            record = candidate

    if no_result:
        state, code = "failed", "worker_no_result"
    elif status == "ok":
        state, code = ("failed", "record_not_valid") if problems else ("done", None)
    elif status == "blocked":
        kind = str(result.get("reason") or "")
        state, code = "blocked", kind if _REASON_CODE.fullmatch(kind) else "blocked"
    else:
        state, code = "failed", "no_site_record"

    counts = {
        "steps": worker_counts.get("steps", 0),
        "refused_steps": sum(1 for row in rows if not row.get("allowed")),
        "page_loads": worker_counts.get("page_loads", 0),
        "model_calls": worker.model_calls,
        "model_timeouts": worker.model_timeouts,
        "tokens_in": worker.tokens_in,
        "tokens_out": worker.tokens_out,
        "cost_usd": worker.cost_usd,
    }
    return MappingResult(
        state=state,
        reason_code=code,
        counts=counts,
        trace_steps=trace,
        danger=danger,
        site_record=record,
        status=status,
        reason=str(result.get("reason") or ""),
        errors=[str(error) for error in result.get("errors") or []],
        clicks_allowed=worker_counts.get("clicks_allowed", 0),
        clicks_refused=worker_counts.get("clicks_refused", 0),
        log_tail=worker.log_tail if no_result else "",
        problems=problems,
        rejected_record=rejected,
    )
