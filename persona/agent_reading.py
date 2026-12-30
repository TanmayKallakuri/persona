"""One reading job of a dream on a site out of a person's password file: the person's agent
reads their own pages there, with the session that was kept at the sign-in.

It is the agent that signed them in (worker/agent.py), and no script says where to go. It is
told which pages were found at the sign-in and goes on from there as it sees fit: the next page
of a list, one order, a list nobody had found yet. Code looks at each step and does it or
refuses it (persona/agent_rules.py).

A dream signs in nowhere. This process holds no login here and the agent has no action that
types one. The page block is set before any page is opened and stays until the visit ends:
every request that is not a read is failed. When it cannot be set, or is not in place at the
end, nothing is kept. When the site no longer has the person signed in, the job ends with
session_not_signed_in and the site waits for them.

Each page the agent has read goes to the extractor at once, so that the agent hears how many
items it gave. The text of a page is held for that one call.
"""

from __future__ import annotations

import threading
from contextlib import ExitStack
from datetime import date, datetime, timezone
from typing import Callable

from persona import extract
from persona.agent import ASKED, openable, trace_row
from persona.agent_rules import READ_KINDS, on_site
from persona.browser import BrowserConnectError, BrowserNotRestricted, NoKeptSession, open_page
from persona.config import Config
from persona.gateway import ModelCaller, caller_for
from persona.guards import allowed_hosts_ok, approved_address, host_of
from persona.mapping import TRACE_FIELDS
from persona.models import Models
from persona.page_guard import PageGuardError, page_guard
from persona.reading import BLOCK_NOT_SET, ROLE, TAB_OPEN, ReadingResult, _counts, _refused_rows, failed_reading
from persona.runner import WorkerRun, run_worker
from persona.signin import DANGER_KINDS, SIGNED_IN, check_session, web_page_open
from persona.spend import SpendGuard

READ_SECONDS = 25 * 60  # after this the agent opens nothing more
MAX_READS = 20  # pages given to the extractor in one visit
MAX_EVENTS = 500  # the backend takes no more from one job
# A purchase has one key when its list is read and another when its order is read. So it is one
# way for a site, the way that worked when its pages were found.
_ONE_WAY = {"orders": "orders_from_the_list", "order": "orders_one_by_one"}


def known_pages(read_addresses: list[str]) -> list[list[str]]:
    """What the agent is told of the pages found at the sign-in: [kind, address] for each. An
    address that ends in /* stands for the page of one order."""
    kinds = getattr(read_addresses, "kinds", {})
    return [["order" if address.endswith("/*") else kinds.get(address, "orders"), address] for address in read_addresses]


class Reads:
    """What the agent can ask the main process for in a dream: the read of the open page, and
    nothing else. The gateway asks it as it asks the hands of a sign-in."""

    login = None  # a dream holds none

    def __init__(
        self,
        site: str,
        known: list[list[str]],
        healthy: Callable[[], bool],
        read: Callable[[str, str, str], extract.PageCall],  # (kind, address, text)
    ) -> None:
        self.site, self.known, self._healthy, self._read = site, known, healthy, read
        self._lock = threading.Lock()
        self._seen: set[tuple[str, str]] = set()
        kinds = {kind for kind, _ in known}
        self._way = next((kind for kind in ("order", "orders") if kind in kinds), "")
        self.events: dict[str, dict] = {}  # by the key an event is stored under
        self.calls: list[extract.PageCall] = []
        self.rows: list[dict] = []  # a trace row for each call of the extractor

    def blanked(self, messages):
        return messages  # no login is here that could be taken out

    def take(self, asked: object) -> dict:
        """Read one page for the agent. Never raises."""
        with self._lock:
            try:
                said = self._page(asked["kind"], asked["url"], asked["text"]) if asked["do"] == "read" else "action_not_available"  # type: ignore[index]
            except Exception:
                said = "check_failed"
        return {"done": False, "why": said} if isinstance(said, str) else {"done": True, **said}

    def _page(self, kind: str, address: str, text: str) -> str | dict:
        if not self._healthy():
            return "page_block_lost"
        if kind not in READ_KINDS or openable(address, self.site) != address:
            return "address_not_approved"
        if kind in _ONE_WAY and self._way and kind != self._way:
            return _ONE_WAY[self._way]
        if kind == "order" and not any(letter.isdigit() for letter in address.rpartition("/")[2]):
            return "order_page_not_read"  # its address does not say which order it is
        if not isinstance(text, str) or not text.strip() or (kind, text) in self._seen:
            return "page_not_taken"
        if len(self._seen) >= MAX_READS or len(self.events) > MAX_EVENTS - extract.MAX_ITEMS:
            return "limit_page_loads"
        self._seen.add((kind, text))
        call = self._read(kind, address, text[: extract.MAX_PAGE_CHARS])
        self.calls.append(call)
        found = call.extraction if call.code is None else None
        self.rows.append(trace_row(
            "extract_items", {"kind": kind, "items_kept": found.items_kept, "items_dropped": found.items_dropped} if found else {},
            address, call.code, call.latency_ms, call.tokens_in, call.tokens_out,
        ))  # fmt: skip
        if found is None:
            return "limit_spend" if call.cap_reached else str(call.code)
        if found.items_kept and kind in _ONE_WAY:
            self._way = kind
        before = len(self.events)
        for event in found.events:
            self.events.setdefault(event["item_ref"], event)
        return {"items": found.items_kept, "new": len(self.events) - before, "page": found.outcome}


def _ended(said: str, reads: Reads, unanswered: bool) -> tuple[str, str | None]:
    """The job's end state and reason code. said is the agent's own word, or why the worker
    ended the visit. Unanswered: the page block failed a request a page may have waited for."""
    if said in DANGER_KINDS or said == "challenge":
        return "blocked", said
    if said in ("puzzle", "phone_code"):
        return "failed", said  # the agent's own word: the person has to look, and nothing is stopped
    if said in ("question", "login_refused", "other_site"):
        return "failed", "session_not_signed_in"
    if said in ("page_block_lost", "limit_spend", "worker_no_result"):
        return "failed", said
    if reads.events:
        return "done", None
    if any(call.code for call in reads.calls):
        return "failed", "extract_failed"
    if said not in ("read", "no_history"):
        return "failed", "reader_not_finished"
    outcomes = {call.extraction.outcome: None for call in reads.calls}  # None: a list of things that are no purchases
    other = next((outcome for outcome in outcomes if outcome not in (None, extract.EMPTY)), None)
    if other or extract.EMPTY not in outcomes:
        return "failed", other or "no_history_found"
    # The site says itself that there is nothing.
    return ("failed", extract.INCOMPLETE) if unanswered else ("done", None)


def run_agent_reading(
    config: Config,
    guard: SpendGuard,
    models: Models,
    site: str,
    read_addresses: list[str],
    allowed_hosts: list[str],
    profile_name: str,
    browser: Callable,
    run: Callable[..., WorkerRun] = run_worker,
    page: Callable = open_page,
    check: Callable = check_session,
    block: Callable = page_guard,
    make_caller: Callable[..., ModelCaller] = caller_for,
    today: date | None = None,
) -> ReadingResult:
    """Load the kept session, see that the person is still signed in, and send the agent.
    Returns the job's end state and the parts to store."""
    provider, model = models.provider_for(ROLE), models.model_for(ROLE)
    if not provider.private:
        return failed_reading("reader_model_not_allowed")
    if not allowed_hosts_ok(allowed_hosts):
        return failed_reading("hosts_not_approved")
    if not read_addresses or not approved_address(read_addresses[0], read_addresses) or not on_site(read_addresses[0], site):
        return failed_reading("address_not_approved")
    first = read_addresses[0]
    today = today or datetime.now(timezone.utc).date()

    with ExitStack() as stack:
        try:
            cdp_url = stack.enter_context(browser(config.kernel_api_key, allowed_hosts, profile_name))
        except NoKeptSession:
            return failed_reading("no_kept_session")
        except BrowserNotRestricted as error:
            return failed_reading("browser_not_restricted", detail=getattr(error, "what", None))
        try:
            blocked = stack.enter_context(block(cdp_url))
        except PageGuardError:
            return failed_reading("page_block_not_set", detail=BLOCK_NOT_SET)
        try:
            with page(cdp_url) as check_page:
                if web_page_open(check_page):
                    # It loaded with the kept session and before the page block was set.
                    return failed_reading("page_block_not_set", detail=TAB_OPEN)
                checked = check(check_page, first, host_of(first))
        except BrowserConnectError:
            return failed_reading("session_error")

        worker = reads = None
        if checked.outcome == SIGNED_IN and blocked.healthy():
            try:
                ask = make_caller(provider, config)
            except Exception:
                return failed_reading("reader_not_finished", _numbered(checked.steps, None))

            def read(kind: str, address: str, text: str) -> extract.PageCall:
                return extract.extract_page(guard, model, ask, address, text, today, **ASKED[kind](site))

            reads = Reads(site, known_pages(read_addresses), blocked.healthy, read)
            worker = run(
                config, guard, models, ROLE, site, first, cdp_url=cdp_url, role_caller=ask,
                healthy=blocked.healthy, hands=reads, seconds=READ_SECONDS,
            )  # fmt: skip
        held = blocked.healthy() and not (worker and worker.guard_lost)
        refused, writes_blocked = list(blocked.refused), blocked.refused_count

    # The browser is deleted.
    trace = _numbered(checked.steps, None)
    if worker is None:
        state, code = ("blocked", checked.danger_kind) if checked.danger_kind else ("failed", checked.outcome)
        if state == "failed" and not held:
            code = "page_block_lost"
        page_loads = 0
    else:
        result = worker.result or {}
        said = str(result.get("outcome") or "")[:60] if worker.result else "worker_no_result"
        unanswered = writes_blocked > len(refused) or any(host_of(address) in allowed_hosts for _, address in refused)
        state, code = _ended(said, reads, unanswered)
        if not held and state != "blocked":
            state, code = "failed", "page_block_lost"
        ended = trace_row("agent_end", {"said": said, "pages": len(reads.calls)}, "", code)
        trace = _numbered([*trace, *(result.get("trace_steps") or []), *reads.rows, ended], model.id, len(trace))
        page_loads = result.get("page_loads")
        page_loads = page_loads if type(page_loads) is int else 0
    trace += _refused_rows(refused, len(trace) + 1)

    calls = reads.calls if reads else []
    events = list(reads.events.values()) if reads and held else []
    counts = _counts(trace, page_loads, worker)
    counts["model_calls"] += sum(1 for call in calls if call.answered)
    counts["model_timeouts"] += sum(1 for call in calls if call.timed_out)
    counts["tokens_in"] += sum(call.tokens_in for call in calls)
    counts["tokens_out"] += sum(call.tokens_out for call in calls)
    counts["cost_usd"] += sum(call.cost_usd for call in calls)
    counts["writes_blocked"] = writes_blocked
    if held:
        counts["pages_read"] = sum(1 for call in calls if call.code is None)
        counts["items_kept"] = len(events)
        counts["items_dropped"] = sum(call.extraction.items_dropped for call in calls if call.code is None)
    danger = [{"kind": code, "detail": {}}] if state == "blocked" else []
    return ReadingResult(state, code, counts, trace, danger, events=events)


def _numbered(rows: list[dict], model: str | None, before: int = 0) -> list[dict]:
    """Trace rows with the fields a row has, numbered from 1. The rows after the first
    `before` name the model."""
    return [
        {**{name: row.get(name) for name in TRACE_FIELDS}, "step": number, "model": model if number > before else row.get("model")}
        for number, row in enumerate(rows, 1)
    ]  # fmt: skip
