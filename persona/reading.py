"""One reading job: load the connection's kept session into a restricted browser, check
that it is still signed in, send the account_reader agent over the site's approved
addresses, then give the text of each order page it read to the extractor. The dream loop
calls it.

The job returns the same parts as a mapping job, with events and no site record. The page
texts are held in memory for the job and are gone when it ends.

The job never signs in and never reads a login. The user signed in at the welcome. When
the kept session is no longer signed in, the job ends failed with session_not_signed_in
and the site waits for the user.

The page block is set before any page is opened and stays until the walk ends. If the
browser starts with a tab that already shows a web page, that page loaded before the block
was set: the job ends failed with page_block_not_set and nothing is read. A block that
cannot be set ends the job the same way, and the job's detail says which it was: block or
tab. While the worker runs, the main process asks the page block whether it is still in
place. When it is not, the worker is stopped at once and the job ends failed with
page_block_lost.
When the model chooses to, the orders that are left are read after the worker has ended, two
at a time, each in a fresh browser of its own that loads the same kept session. Each is as
restricted as the first and has its own page block.
Nothing is kept from a read whose page block was not in place when it ended: no extractor
call, no page, no event. That holds in every state. A walk that ended blocked stays blocked.
"""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from functools import partial
from types import SimpleNamespace
from typing import Callable, Iterator

from persona.browser import (
    BrowserConnectError,
    BrowserNotRestricted,
    NoKeptSession,
    kernel_browser,
    open_page,
)
from persona.config import Config
from persona.extract import ROLE as EXTRACTOR_ROLE
from persona.extract import (
    ACCEPTED,
    ACTIVE_SYSTEM_MESSAGE,
    EMPTY,
    INCOMPLETE,
    SAVED_SYSTEM_MESSAGE,
    VIEWED_SYSTEM_MESSAGE,
    WATCHED_SYSTEM_MESSAGE,
    PageCollector,
    active_from_reply,
    extract_page,
    saved_from_reply,
    viewed_from_reply,
    watched_from_reply,
)
from persona.gateway import ModelCaller, ModelCallTimeout, caller_for, job_rule_caller
from persona.guards import (
    active_page,
    allowed_hosts_ok,
    approved_address,
    check_navigate,
    covered,
    history_page,
    host_of,
    order_page,
    read_page,
    saved_page,
    viewed_page,
    watched_page,
)
from persona.mapping import _REASON_CODE, SITES, TRACE_FIELDS
from persona.models import RULE_PREFIX, Models
from persona.page_guard import PageGuardError, page_guard
from persona.page_read import MAX_PAGE_LOADS, MIN_SECONDS_BETWEEN_LOADS
from persona.profile_read import ProfileRead, read_kept_session
from persona.rules import EXTRACT_QUERY, JOB_RULES, WAIT_SECONDS, ReaderPages
from persona.runner import WorkerRun, run_worker
from persona.signin import DANGER_KINDS, SIGNED_IN, check_session, on_site, web_page_open
from persona.spend import SpendGuard

ROLE = "account_reader"
PAGE_REQUEST = "page_request"  # the tool of a trace row for a request the page block failed
# The two ways a job ends page_block_not_set, as the fixed words scripts/dream.py prints.
BLOCK_NOT_SET = "block"  # the page block could not be set on the browser
TAB_OPEN = "tab"  # a tab already showed a web page when the browser started


@dataclass
class ReadingResult:
    state: str  # done, failed or blocked
    reason_code: str | None  # None when done
    counts: dict
    trace_steps: list[dict] = field(default_factory=list)
    danger: list[dict] = field(default_factory=list)
    site_record: None = None  # a reading job stores no site record
    events: list[dict] = field(default_factory=list)
    # A fixed word. browser_not_restricted: what Kernel's reply did not confirm.
    # page_block_not_set: block (the block could not be set) or tab (a tab already showed
    # a web page).
    detail: str | None = None


def _counts(trace: list[dict], page_loads: int = 0, worker: WorkerRun | None = None) -> dict:
    return {
        "steps": len(trace),
        # A request the page block failed is not a step of the agent's.
        "refused_steps": sum(
            1 for row in trace if not row.get("allowed") and row.get("tool") != PAGE_REQUEST
        ),
        "page_loads": page_loads,
        "model_calls": worker.model_calls if worker else 0,
        "model_timeouts": worker.model_timeouts if worker else 0,
        "tokens_in": worker.tokens_in if worker else 0,
        "tokens_out": worker.tokens_out if worker else 0,
        "cost_usd": worker.cost_usd if worker else 0.0,
        "pages_read": 0,
        "items_kept": 0,
        "items_dropped": 0,
        "writes_blocked": 0,
    }


def failed_reading(
    reason_code: str, trace: list[dict] | None = None, detail: str | None = None
) -> ReadingResult:
    """A reading job that ended before the worker ran."""
    trace = trace or []
    return ReadingResult("failed", reason_code, _counts(trace), trace, detail=detail)


_READER_TASK = """Direct a read-only shopping browser. Choose exactly one offered action.
Read the current page when ready. Wait if it is still loading or an index has no links yet.
Visit the remaining approved pages by their IDs, prioritizing order details. When parallel
is offered, prefer it: every remaining order is then read after the walk, two at a time.
Finish when complete. Stop if the page cannot be read. Reply only with JSON {"choice":"action_id"}."""


class ModelReader(ReaderPages):
    """One signed-in walk. Only fixed signals and action IDs cross the model boundary.
    Gateway calls this inside the spend guard. The worker checks the chosen action again.
    """

    def __init__(self, addresses: list[str], collector: PageCollector, caller: ModelCaller) -> None:
        super().__init__(addresses)
        self.collector = collector
        self.caller = caller
        self.waits = 0
        self.expected = addresses[0]
        self.pending_read = False
        self.parallel_orders: list[str] = []  # the orders left to read once the worker has ended

    def _kind(self, address: str) -> str:
        if saved_page(address, self._addresses):
            return "saved"
        if viewed_page(address, self._addresses):
            return "viewed"
        if order_page(address, self._addresses):
            return "order" if self._patterns else "history"
        return "index"

    def __call__(self, model_id, messages, schema, schema_name):
        state, current = self._state(messages)
        held = {url for url, _ in self.collector.pages()}
        if current != self.expected or not approved_address(current, self._addresses):
            raise ValueError("Unexpected reader page")
        if self.pending_read and current not in held:
            raise ValueError("Reader page was not collected")
        self._opened.add(current)
        self._queue_links(state, current)
        targets = {
            f"page{i}": url for i, url in enumerate(self._queue)
            if approved_address(url, self._addresses) and check_navigate(url, host_of(current)).allowed
        }
        choices = {"stop": "fail this walk"}
        if current not in held and self.waits < 2:
            choices["wait"] = "observe again after loading"
        if current not in held and read_page(current, self._addresses):
            choices["read"] = "collect this page"
        else:
            choices.update({key: self._kind(url) for key, url in targets.items()})
            orders = [url for url in targets.values() if self._kind(url) == "order"]
            if len(orders) >= 2:
                choices["parallel"] = "read all remaining orders after the walk, two at a time"
            if (held or self.parallel_orders) and not targets:
                choices["finish"] = "end walk"

        body = state.partition("Interactive elements:")[2]
        observation = {
            "page": self._kind(current), "collected": current in held, "waits": self.waits,
            "loading": bool(re.search(r"\bloading\b|aria-busy=true", body, re.I)),
            "prices": bool(re.search(r"[$£€]\s*\d", body)),
            "rows": body.count("<tr "), "choices": choices,
        }
        prompt = [
            {"role": "system", "content": _READER_TASK},
            {"role": "user", "content": json.dumps(observation)},
        ]
        selection = {
            "type": "object", "required": ["choice"], "additionalProperties": False,
            "properties": {"choice": {"type": "string", "enum": list(choices)}},
        }
        try:
            response = self.caller(model_id, prompt, selection, "reader_choice")
        except ModelCallTimeout:
            raise
        except Exception:
            raise RuntimeError("Reader model call failed") from None

        # Return the actual usage even on malformed answers. Never replay model output
        # as tool arguments, URLs, or browser memory.
        try:
            answer = json.loads(response.choices[0].message.content)
            choice = answer["choice"] if isinstance(answer, dict) and set(answer) == {"choice"} else None
        except (ValueError, TypeError, AttributeError, IndexError):
            choice = None
        if not isinstance(choice, str) or choice not in choices:
            choice = "stop"
        if choice == "parallel":
            # They are read once the worker has ended. The addresses are the code's, never the
            # model's. The walk goes on with the pages that are no order, or ends.
            self.parallel_orders += orders
            self._queue = [url for url in self._queue if url not in orders]
            choice = next((key for key, url in targets.items() if url not in orders), "finish")
        action = self._action(choice, targets)
        message = SimpleNamespace(content=self._reply(action))
        return SimpleNamespace(usage=response.usage, choices=[SimpleNamespace(message=message)])

    def _action(self, choice: str, targets: dict[str, str]) -> dict:
        if choice == "wait":
            self.waits += 1
            action = {"wait": {"seconds": WAIT_SECONDS}}
        elif choice == "read":
            self.pending_read = True
            action = {"extract": {"query": EXTRACT_QUERY}}
        elif choice in targets:
            self.expected = targets[choice]
            self._queue.remove(self.expected)
            self.waits = 0
            self.pending_read = False
            action = {"navigate": {"url": self.expected}}
        else:
            action = {"done": {"data": {"pages_opened": len(self._opened)}, "success": choice == "finish"}}
        return action


def _in_pairs(read: Callable[[str], ProfileRead], addresses: list[str]) -> Iterator[tuple[str, ProfileRead]]:
    """Read the addresses two at a time. Each read but the first starts after the pause every
    page load keeps, and nothing more is started once a read has failed."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        for start in range(0, len(addresses), 2):
            if start:
                time.sleep(MIN_SECONDS_BETWEEN_LOADS)
            pair = addresses[start : start + 2]
            reads = [pool.submit(read, pair[0])]
            if len(pair) == 2:
                time.sleep(MIN_SECONDS_BETWEEN_LOADS)
                if not reads[0].done() or reads[0].result().outcome == SIGNED_IN:
                    reads.append(pool.submit(read, pair[1]))
            done = [(address, future.result()) for address, future in zip(pair, reads)]
            yield from done
            if any(item.outcome != SIGNED_IN for _, item in done):
                return


def _refused_rows(refused: list[tuple[str, str]], first: int) -> list[dict]:
    """One trace row for each request the page block failed, numbered from first."""
    return [
        {
            **{name: None for name in TRACE_FIELDS},
            "step": number,
            "tool": PAGE_REQUEST,
            "args_redacted": {"method": method},
            "url": address,
            "allowed": False,
            "reason_code": "write_blocked",
            "model": None,
        }
        for number, (method, address) in enumerate(refused, start=first)
    ]


def run_reading(
    config: Config,
    guard: SpendGuard,
    models: Models,
    site: str,
    read_addresses: list[str],
    allowed_hosts: list[str],
    profile_name: str,
    run: Callable[..., WorkerRun] = run_worker,
    browser: Callable = kernel_browser,
    page: Callable = open_page,
    check: Callable = check_session,
    block: Callable = page_guard,
    make_caller: Callable[..., ModelCaller] = caller_for,
    today: date | None = None,
    read_order: Callable[..., ProfileRead] = read_kept_session,
) -> ReadingResult:
    """Check the kept session, walk the approved addresses and extract the order pages
    that were read. Returns the job's end state and the parts to store. profile_name is
    the name of the connection's Kernel profile."""
    model = models.model_for(ROLE)
    rule = None
    if model.id.startswith(RULE_PREFIX):
        rule = JOB_RULES.get(model.id.removeprefix(RULE_PREFIX))
        if rule is None:
            return failed_reading("reader_model_not_allowed")
    elif not models.provider_for(ROLE).private:
        return failed_reading("reader_model_not_allowed")

    if not allowed_hosts_ok(allowed_hosts):
        return failed_reading("hosts_not_approved")

    # The check opens the first address, so it has to be an address and not a pattern,
    # and it has to be on the site's own host. If it is not, the site is set up wrong: no
    # browser is started and the connection is not sent back to the user.
    if not read_addresses or not approved_address(read_addresses[0], read_addresses):
        return failed_reading("address_not_approved")
    # A site from the person's own file is named by its domain, and its pages were found on
    # that domain or on a host under it.
    site_host = host_of(SITES[site]) if site in SITES else host_of(read_addresses[0])
    if not on_site(read_addresses[0], site_host) or (
        site not in SITES and not covered(site_host, [site, f"*.{site}"])
    ):
        return failed_reading("address_not_approved")

    collector = PageCollector(read_addresses)
    # One browser for the whole job, restricted to the approved hosts, with the
    # connection's kept session loaded. It is deleted whatever happens.
    with ExitStack() as stack:
        try:
            cdp_url = stack.enter_context(
                browser(config.kernel_api_key, allowed_hosts, profile_name)
            )
        except NoKeptSession:
            return failed_reading("no_kept_session")
        except BrowserNotRestricted as error:
            return failed_reading("browser_not_restricted", detail=getattr(error, "what", None))

        # The page block: from before the first page is opened to the end of the walk, the
        # page can only read. It is left before the browser is deleted.
        try:
            blocked = stack.enter_context(block(cdp_url))
        except PageGuardError:
            return failed_reading("page_block_not_set", detail=BLOCK_NOT_SET)

        try:
            with page(cdp_url) as check_page:
                if web_page_open(check_page):
                    # A tab was already showing a web page: it loaded with the kept session
                    # and before the page block was set. Nothing is read.
                    return failed_reading("page_block_not_set", detail=TAB_OPEN)
                checked = check(check_page, read_addresses[0], site_host)
        except BrowserConnectError:
            return failed_reading("session_error")
        # Playwright has disconnected. The tab stays open.

        trace = [dict(row, step=number) for number, row in enumerate(checked.steps, start=1)]
        block_held = blocked.healthy()
        if checked.outcome != SIGNED_IN or not block_held:
            if checked.danger_kind:
                # A check that ended blocked stays blocked, as a blocked walk does.
                danger = [{"kind": checked.danger_kind, "detail": {}}]
                ended = ReadingResult("blocked", checked.danger_kind, _counts(trace), trace, danger)
            elif not block_held:
                ended = failed_reading("page_block_lost", trace)
            else:
                ended = failed_reading(checked.outcome, trace)
            ended.counts["writes_blocked"] = blocked.refused_count
            return ended

        if rule is not None:
            reader = job_rule_caller(rule(read_addresses))
        else:
            try:
                caller = make_caller(models.provider_for(ROLE), config)
            except Exception:
                code = "reader_not_finished" if blocked.healthy() else "page_block_lost"
                return failed_reading(code, trace)
            reader = ModelReader(read_addresses, collector, caller)
        worker = run(
            config,
            guard,
            models,
            ROLE,
            site,
            read_addresses[0],
            cdp_url=cdp_url,
            role_caller=reader,
            read_addresses=read_addresses,
            pages=collector,
            healthy=blocked.healthy,
        )
        block_held = blocked.healthy() and not worker.guard_lost
        refused, writes_blocked = list(blocked.refused), blocked.refused_count

    result = worker.result
    no_result = result is None
    if no_result:
        result = {}
    rows = result.get("trace_steps") or []
    for number, row in enumerate(rows, start=len(trace) + 1):
        trace.append(
            {**{name: row.get(name) for name in TRACE_FIELDS}, "step": number, "model": model.id}
        )
    # One row for each request the page block failed, after the worker's rows.
    trace += _refused_rows(refused, len(trace) + 1)
    danger = [
        {"kind": row.get("kind"), "detail": row.get("detail") or {}}
        for row in result.get("danger") or []
    ]
    status = result.get("status")
    pages_opened = result.get("pages_opened")
    if isinstance(pages_opened, bool) or not isinstance(pages_opened, int):
        pages_opened = 0
    order_pages_opened = result.get("order_pages_opened")
    if isinstance(order_pages_opened, bool) or not isinstance(order_pages_opened, int):
        order_pages_opened = 0

    if no_result:
        state, code = "failed", "worker_no_result"
    elif status == "blocked":
        kind = str(danger[-1]["kind"]) if danger else ""
        state, code = "blocked", kind if _REASON_CODE.fullmatch(kind) else "blocked"
    elif status == "ok":
        state, code = ("done", None) if pages_opened >= 1 else ("failed", "no_page_opened")
    else:
        state, code = "failed", "reader_not_finished"
    if not block_held and state != "blocked":
        # The page block was not in place when the read ended: a write may have left.
        state, code = "failed", "page_block_lost"

    # The orders the model left for after the walk. The worker's browser is deleted, and a
    # walk that did not end well is not gone on with.
    page_loads = (result.get("counts") or {}).get("page_loads", 0)
    left = reader.parallel_orders if rule is None and state == "done" else []
    if left and page_loads + len(left) > MAX_PAGE_LOADS:
        state, code, left = "failed", "limit_page_loads", []

    def read_one(address: str) -> ProfileRead:
        return read_order(
            config, allowed_hosts, profile_name, site_host, address, orders=read_addresses
        )

    for address, item in _in_pairs(read_one, left):
        page_loads += int(item.loaded)
        order_pages_opened += int(item.loaded)
        reason = None if item.outcome == SIGNED_IN else item.outcome
        if reason is None and not collector.take(address, item.text):
            reason = "order_page_not_read"
        trace.append(
            {
                "step": len(trace) + 1,
                "tool": "parallel_read",
                "args_redacted": {"chars": len(item.text)},
                "url": address,
                "allowed": reason is None,
                "reason_code": reason,
                "latency_ms": item.latency_ms,
                "tokens_in": 0,
                "tokens_out": 0,
                "model": None,
            }
        )
        trace += _refused_rows(item.refused, len(trace) + 1)
        refused += item.refused
        writes_blocked += item.refused_count
        if reason in DANGER_KINDS or reason == "challenge":
            state, code = "blocked", reason
            danger.append({"kind": reason, "detail": {"url": address}})
        elif reason is not None and state != "blocked" and code != "page_block_lost":
            state, code = "failed", reason
        if reason == "page_block_lost":
            block_held = False

    # The browsers are deleted. One extractor call for each page that was held, in the order
    # the pages were taken, whatever state the walk ended in. A read whose page block was
    # not in place at the end is the one exception, in every state: its pages are dropped,
    # no extractor call is made and it returns no events. A walk that ended blocked keeps
    # its state and code. The trace rows stay.
    if not block_held or code == "page_block_lost":
        collector.drop()
    held = collector.pages()
    if rule is None and state == "done" and not held:
        state, code = "failed", "order_page_not_read"
    events: list[dict] = []
    calls = []
    outcomes: list[str] = []  # what the read of each page with purchases came to
    # The page block failed a request to a host the job may read, or may have: a page can
    # say that there are no orders for want of its answer.
    unanswered = writes_blocked > len(refused) or any(
        host_of(address) in allowed_hosts for _, address in refused
    )
    if held:
        extractor = models.model_for(EXTRACTOR_ROLE)
        try:
            caller = make_caller(models.provider_for(EXTRACTOR_ROLE), config)
        except Exception:
            # No caller could be made: each page's call fails, and the walk's parts stand.
            def caller(model_id, messages, schema, schema_name):
                raise RuntimeError("the extractor's caller could not be made")
        today = today or datetime.now(timezone.utc).date()
        for address, text in held:
            if saved_page(address, read_addresses):
                # A list of saved items has its own question and its own check of the reply.
                call = extract_page(
                    guard, extractor, caller, address, text, today,
                    system=SAVED_SYSTEM_MESSAGE, check=saved_from_reply,
                )  # fmt: skip
            elif watched_page(address, read_addresses):
                # So has a watch history: films and series, not products.
                call = extract_page(
                    guard, extractor, caller, address, text, today,
                    system=WATCHED_SYSTEM_MESSAGE,
                    check=partial(watched_from_reply, domain="" if site in SITES else site),
                )  # fmt: skip
            elif active_page(address, read_addresses):
                # So has a list of what the person takes part in: games, courses, groups.
                call = extract_page(
                    guard, extractor, caller, address, text, today,
                    system=ACTIVE_SYSTEM_MESSAGE, check=partial(active_from_reply, domain=site),
                )  # fmt: skip
            elif viewed_page(address, read_addresses):
                # So has a list of items the person looked at.
                call = extract_page(
                    guard, extractor, caller, address, text, today,
                    system=VIEWED_SYSTEM_MESSAGE, check=viewed_from_reply,
                )  # fmt: skip
            else:
                call = extract_page(
                    guard, extractor, caller, address, text, today,
                    history=history_page(address, read_addresses),
                )  # fmt: skip
            calls.append(call)
            worked, reason = call.code is None, call.code
            if worked:
                events.extend(call.extraction.events)
            if worked and call.extraction.outcome:  # None: a list of saved or viewed items
                outcome = call.extraction.outcome
                if outcome == EMPTY and unanswered:
                    outcome = INCOMPLETE
                outcomes.append(outcome)
                reason = None if outcome in (ACCEPTED, EMPTY) else outcome
            # The row holds numbers and the page address: no page text and no item's name.
            trace.append(
                {
                    "step": len(trace) + 1,
                    "tool": "extract_items",
                    "args_redacted": {
                        "items_kept": call.extraction.items_kept,
                        "items_dropped": call.extraction.items_dropped,
                    }
                    if worked
                    else {},
                    "url": address,
                    "allowed": reason is None,
                    "reason_code": reason,
                    "latency_ms": call.latency_ms,
                    "tokens_in": call.tokens_in,
                    "tokens_out": call.tokens_out,
                    "model": extractor.id,
                }
            )
            if call.cap_reached:
                break  # the spend cap: no further page is tried
    if state == "done" and any(call.code for call in calls):
        state, code = "failed", "extract_failed"
    elif state == "done" and order_pages_opened > sum(
        1 for address, _ in held if order_page(address, read_addresses)
    ):
        # The walk opened an order page whose text was never held.
        state, code = "failed", "order_page_not_read"
    elif state == "done" and ACCEPTED not in outcomes:
        # Not one purchase was kept. That is an empty history only when each page was
        # shown to be one: else the job ends with what the first other page came to.
        code = next((outcome for outcome in outcomes if outcome != EMPTY), None)
        state = "failed" if code else "done"

    counts = _counts(trace, page_loads, worker)
    counts["model_calls"] += sum(1 for call in calls if call.answered)
    counts["model_timeouts"] += sum(1 for call in calls if call.timed_out)
    counts["tokens_in"] += sum(call.tokens_in for call in calls)
    counts["tokens_out"] += sum(call.tokens_out for call in calls)
    counts["cost_usd"] += sum(call.cost_usd for call in calls)
    counts["writes_blocked"] = writes_blocked
    counts["pages_read"] = len(held)
    counts["items_kept"] = sum(call.extraction.items_kept for call in calls if call.code is None)
    counts["items_dropped"] = sum(
        call.extraction.items_dropped for call in calls if call.code is None
    )
    return ReadingResult(state, code, counts, trace, danger, events=events)
