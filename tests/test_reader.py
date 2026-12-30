"""Step F1: the signed-in reader walks its approved pages. No browser, no model and no
network: a fake session check and a fake worker run."""

import contextlib
import inspect
import io
from datetime import date
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona import browser as browser_module
from persona.browser import BrowserConnectError, BrowserNotRestricted, NoKeptSession, open_page
from persona.config import Config
from persona.extract import PageCollector
from persona.gateway import Gateway, ModelCallTimeout, job_rule_caller
from persona.guards import REASON_CODES, ReadAddresses, approved_address
from persona import rules as rules_module
from persona.models import ModelsError, build_models, load_models
from persona.page_guard import PageGuardError
from persona.profile_read import ProfileRead
from persona.reading import _in_pairs, run_reading
from persona.rules import JOB_RULES, MAX_PATTERN_PAGES, RULES, ReaderWalk
from persona.runner import WorkerRun, worker_environment
from persona.signin import NOT_SIGNED_IN, SIGNED_IN, SignInResult
from persona.spend import SpendGuard

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reader_state_invoices.txt"
STORE_HOST = "store.review-check.example"
INVOICES = f"https://{STORE_HOST}/account/invoices"
ADDRESSES = [INVOICES, f"{INVOICES}/*"]
INVOICE_PAGES = [f"{INVOICES}/01JINV000{number}" for number in (1, 2, 3)]

SITE = "practicesoftwaretesting"
SITE_HOST = "practicesoftwaretesting.com"
READ = [f"https://{SITE_HOST}/account/invoices", f"https://{SITE_HOST}/account/invoices/*"]
MARKER = "PASSWORD-MARKER-91c2"
PROFILE = "persona-" + "0a1b" * 8  # the name of the connection's Kernel profile
CONFIG = Config(
    tinfoil_api_key="dummy-tinfoil",
    kernel_api_key="dummy-kernel",
    ingest_url="https://backend.invalid/functions/v1/ingest",
    ingest_token="dummy-ingest",
)
CDP_URL = "ws://cdp.invalid/devtools/browser/made-up"
HOSTS = [SITE_HOST, f"api.{SITE_HOST}"]


class ApprovedAddressTest(unittest.TestCase):
    def test_exact_and_pattern_addresses_pass(self):
        for address in (
            INVOICES,
            f"{INVOICES}/01JINV0001",
            f"{INVOICES}/a.b_c~d-E9",
            f"{INVOICES}/" + "x" * 100,
            f"https://{STORE_HOST}:443/account/invoices",
            f"https://{STORE_HOST.upper()}/account/invoices",
        ):
            self.assertIs(approved_address(address, ADDRESSES), True, address)
        both = [f"https://{STORE_HOST}/account", f"https://{STORE_HOST}/account/profile", *ADDRESSES]
        self.assertIs(approved_address(f"https://{STORE_HOST}/account/profile", both), True)
        self.assertIs(approved_address(f"https://{STORE_HOST}/account/profile", tuple(both)), True)

    def test_everything_else_is_refused(self):
        for name, address in (
            ("http", f"http://{STORE_HOST}/account/invoices"),
            ("another host", "https://other.example/account/invoices"),
            ("a host that only ends the same", f"https://evil.{STORE_HOST}/account/invoices"),
            ("a port", f"https://{STORE_HOST}:8443/account/invoices"),
            ("a login in the address", f"https://user@{STORE_HOST}/account/invoices"),
            ("an upper-case scheme", f"HTTPS://{STORE_HOST}/account/invoices"),
            ("an empty port", f"https://{STORE_HOST}:/account/invoices"),
            ("a query", f"{INVOICES}?page=2"),
            ("an empty query", f"{INVOICES}?"),
            ("a fragment", f"{INVOICES}#top"),
            ("a trailing slash", f"{INVOICES}/"),
            ("a trailing slash under a pattern", f"{INVOICES}/01JINV0001/"),
            ("two segments under a pattern", f"{INVOICES}/01JINV0001/print"),
            ("none under a pattern", f"{INVOICES}/"),
            ("one dot", f"{INVOICES}/."),
            ("two dots", f"{INVOICES}/.."),
            ("an encoded character", f"{INVOICES}/01JINV%2e0001"),
            ("an encoded slash", f"{INVOICES}/a%2Fb"),
            ("a segment of 101 characters", f"{INVOICES}/" + "x" * 101),
            ("a character outside the set", f"{INVOICES}/a,b"),
            ("only starts with an approved one", f"{INVOICES}-old"),
            ("only starts with an approved one", f"{INVOICES}.json"),
            ("a parent of an approved one", f"https://{STORE_HOST}/account"),
            ("a space", f"{INVOICES}/a b"),
            ("a backslash", f"{INVOICES}\\01JINV0001"),
            ("the pattern itself", f"{INVOICES}/*"),
            ("empty", ""),
        ):
            self.assertIs(approved_address(address, ADDRESSES), False, name)

    def test_a_wrong_type_is_false_and_never_raised(self):
        for value in (None, 5, 5.5, True, b"https://x", ["https://x"], {"url": INVOICES}):
            self.assertIs(approved_address(value, ADDRESSES), False, repr(value))
        for addresses in (None, "", INVOICES, 5, {}, [], [None], [5, INVOICES], {INVOICES}):
            self.assertIs(approved_address(INVOICES, addresses), False, repr(addresses))
        # An entry that is not text or not a plain https address approves nothing.
        mixed = [INVOICES, 5, None, f"http://{STORE_HOST}/account", f"{INVOICES}?x=1/*"]
        self.assertIs(approved_address(INVOICES, mixed), True)
        self.assertIs(approved_address(f"http://{STORE_HOST}/account", mixed), False)
        self.assertIs(approved_address(f"https://{STORE_HOST}/account", mixed), False)
        # The host is the host of the first entry: an entry on another host approves nothing.
        other = [INVOICES, "https://other.example/account"]
        self.assertIs(approved_address("https://other.example/account", other), False)

    def test_the_three_new_codes_are_listed(self):
        for code in ("address_not_approved", "no_page_opened", "reader_not_finished"):
            self.assertIn(code, REASON_CODES)


def fixture_text() -> str:
    return FIXTURE.read_bytes().decode("utf-8")


def turn(state_text: str) -> list[dict]:
    """The chat messages of one turn: a system message and the user message."""
    return [
        {"role": "system", "content": "made up"},
        {"role": "user", "content": state_text},
    ]


def page_state(address: str, hrefs: list[str] = (), with_tab: bool = True) -> str:
    """A made-up turn in the fixture's shape, with the page at the address."""
    links = "".join(f"[{n}]<a href={href} />\n\tA link\n" for n, href in enumerate(hrefs, start=10))
    tab = "Current tab: AB12\n" if with_tab else ""
    return (
        "<agent_history>\nmade up\n</agent_history>\n<browser_state>\n"
        f"{tab}Available tabs:\nTab AB12: {address} - a title\n\n"
        f"Interactive elements:\n[Start of page]\n{links}[End of page]\n</browser_state>\n"
    )


def action_of(reply: str) -> dict:
    data = json.loads(reply)
    assert set(data) == {"evaluation_previous_goal", "memory", "next_goal", "action"}, data
    assert len(data["action"]) == 1, data
    return data["action"][0]


class ReaderWalkTest(unittest.TestCase):
    def test_the_fixture_is_the_briefs_file_byte_for_byte(self):
        data = FIXTURE.read_bytes()
        self.assertEqual(len(data), 1525)
        self.assertNotIn(b"\r", data)
        self.assertIn(b"\tHome\n", data)
        self.assertIn(f"Tab 522D: {INVOICES} - ".encode(), data)

    def test_the_rule_is_registered_for_explicit_overrides(self):
        self.assertIs(JOB_RULES["reader_walk"], ReaderWalk)
        self.assertNotIn("reader_walk", RULES)
        models = load_models(environ={"PERSONA_MODEL_ACCOUNT_READER": "rule:reader_walk"})
        model = models.model_for("account_reader")
        self.assertEqual((model.id, model.provider), ("rule:reader_walk", "rule"))
        self.assertEqual((model.input_usd_per_million, model.output_usd_per_million), (0.0, 0.0))
        self.assertTrue(models.provider_for("account_reader").private)

    def test_the_walk_over_the_fixture(self):
        rule = ReaderWalk(ADDRESSES)
        fixture = fixture_text()
        replies = [rule(turn(fixture))]
        # The worker's first action opened the first address: the rule waits 3 seconds.
        self.assertEqual(action_of(replies[0]), {"wait": {"seconds": 3}})
        # After the wait it queues the three invoice addresses and opens the first. The
        # list page is not an order page, so it is not read.
        replies.append(rule(turn(fixture)))
        self.assertEqual(action_of(replies[1]), {"navigate": {"url": INVOICE_PAGES[0]}})
        opened = [INVOICE_PAGES[0]]
        for address in INVOICE_PAGES:
            replies.append(rule(turn(page_state(address))))
            self.assertEqual(action_of(replies[-1]), {"wait": {"seconds": 3}})
            # On an order page it extracts after the wait and before the next page.
            replies.append(rule(turn(page_state(address))))
            self.assertEqual(action_of(replies[-1]), {"extract": {"query": "read"}})
            replies.append(rule(turn(page_state(address))))
            action = action_of(replies[-1])
            if "navigate" in action:
                opened.append(action["navigate"]["url"])
        self.assertEqual(opened, INVOICE_PAGES)
        # With no address left it replies done.
        self.assertEqual(
            action_of(replies[-1]), {"done": {"data": {"pages_opened": 4}, "success": True}}
        )
        self.assertEqual(len(replies), 11)

        sent = "\n".join(replies)
        for never_opened in ('/account"', "/account/profile", "/auth/logout", "/auth/login"):
            self.assertNotIn(never_opened, sent)
        # No reply holds an invoice number, a date or an amount from the fixture.
        for page_text in (
            "INV-2026000041", "INV-2026000057", "INV-2026000063", "2026-11-03", "2026-11-19",
            "2026-12-01", "14:22:10", "89.14", "48.41", "20.14", "Details", "Sign out", "Profile",
            "My account", "Invoice", "Home",
        ):  # fmt: skip
            self.assertNotIn(page_text, sent)
        for reply in replies:
            data = json.loads(reply)
            self.assertEqual(
                (data["evaluation_previous_goal"], data["memory"], data["next_goal"]),
                ("ok", "walking", "next"),
            )

    def walk(self, rule, state: str, state_for=page_state) -> list[dict]:
        """Drive the rule from the turn after its first wait. Returns its actions."""
        actions = []
        for _ in range(60):
            actions.append(action_of(rule(turn(state))))
            if "navigate" in actions[-1]:
                state = state_for(actions[-1]["navigate"]["url"])
            if "done" in actions[-1]:
                break
        return actions

    def test_one_list_page_and_six_order_pages_take_21_steps(self):
        hrefs = [f"/account/invoices/{number}" for number in range(1, 8)]
        rule = ReaderWalk(ADDRESSES)
        actions = self.walk(rule, page_state(INVOICES, hrefs), lambda address: page_state(address, hrefs))
        names = [next(iter(action)) for action in actions]
        self.assertEqual(names, ["wait", "navigate"] + ["wait", "extract", "navigate"] * 5 + ["wait", "extract", "done"])
        # With the worker's first navigation that is 21 steps of the 25.
        self.assertEqual(1 + len(actions), 21)
        self.assertEqual(names.count("extract"), 6)

    def test_the_other_exact_addresses_are_opened_first_in_list_order(self):
        account, profile = f"https://{STORE_HOST}/account", f"https://{STORE_HOST}/account/profile"
        rule = ReaderWalk([INVOICES, f"{INVOICES}/*", account, profile, account, INVOICES])
        fixture = fixture_text()

        def state_for(address: str) -> str:
            return page_state(address)

        actions = self.walk(rule, fixture, state_for)
        opened = [action["navigate"]["url"] for action in actions if "navigate" in action]
        self.assertEqual(opened, [account, profile, *INVOICE_PAGES])
        self.assertEqual(actions[-1]["done"]["data"], {"pages_opened": 6})
        # Only the three order pages were read: exact addresses are not order pages.
        self.assertEqual(sum(1 for action in actions if "extract" in action), 3)

    def test_a_saved_items_page_is_read_and_the_other_exact_pages_are_not(self):
        account, favorites = f"https://{STORE_HOST}/account", f"https://{STORE_HOST}/account/favorites"
        rule = ReaderWalk([INVOICES, f"{INVOICES}/*", account, favorites])
        actions = self.walk(rule, fixture_text(), page_state)
        opened = [action["navigate"]["url"] for action in actions if "navigate" in action]
        self.assertEqual(opened, [account, favorites, *INVOICE_PAGES])
        # Read: the favourites page and the three order pages. Not the account page or the list.
        read_after = [actions[i - 2]["navigate"]["url"] for i, action in enumerate(actions) if "extract" in action]
        self.assertEqual(read_after, [favorites, *INVOICE_PAGES])

    def test_a_recently_viewed_page_is_read_and_the_other_exact_pages_are_not(self):
        account, viewed = f"https://{STORE_HOST}/account", f"https://{STORE_HOST}/account/recently-viewed"
        rule = ReaderWalk([INVOICES, f"{INVOICES}/*", account, viewed])
        actions = self.walk(rule, fixture_text(), page_state)
        opened = [action["navigate"]["url"] for action in actions if "navigate" in action]
        self.assertEqual(opened, [account, viewed, *INVOICE_PAGES])
        # Read: the recently viewed page and the three order pages. Not the account page or the list.
        read_after = [actions[i - 2]["navigate"]["url"] for i, action in enumerate(actions) if "extract" in action]
        self.assertEqual(read_after, [viewed, *INVOICE_PAGES])

    def test_seven_pattern_links_on_a_page_queue_six_each_once(self):
        hrefs = [f"/account/invoices/{number}" for number in range(1, 8)]
        hrefs = [hrefs[0], *hrefs, hrefs[1], f"{INVOICES}/1"]  # repeats, relative and absolute
        rule = ReaderWalk(ADDRESSES)
        # Every page shows the same links again.
        actions = self.walk(rule, page_state(INVOICES, hrefs), lambda address: page_state(address, hrefs))
        opened = [action["navigate"]["url"] for action in actions if "navigate" in action]
        self.assertEqual(MAX_PATTERN_PAGES, 6)
        self.assertEqual(opened, [f"{INVOICES}/{number}" for number in range(1, 7)])
        self.assertEqual(actions[-1]["done"]["data"], {"pages_opened": 7})

    def test_a_current_address_that_is_not_approved_queues_nothing(self):
        hrefs = ["/account/invoices/01JINV0001"]
        for state in (
            page_state(f"https://{STORE_HOST}/auth/login", hrefs),
            page_state(f"https://other.example/account/invoices", hrefs),
            page_state(f"{INVOICES}?page=2", hrefs),
            page_state(INVOICES, hrefs, with_tab=False),  # the current tab cannot be read
            "no browser state at all",
        ):
            rule = ReaderWalk(ADDRESSES)
            rule(turn(state))
            self.assertEqual(
                action_of(rule(turn(state))),
                {"done": {"data": {"pages_opened": 0}, "success": True}},
                state,
            )

    def test_only_links_that_match_a_pattern_are_queued(self):
        hrefs = [
            "/account/invoices/ok-1", "/account/invoices/a/b", "/account/invoices/x?y=1",
            "https://other.example/account/invoices/ok-2", "/account", "/auth/logout",
            f"http://{STORE_HOST}/account/invoices/ok-3", "javascript:void(0)", "ok-4",
            "/account/invoices/" + "x" * 82 + "...",  # a value Browser Use cut short
        ]  # fmt: skip
        rule = ReaderWalk(ADDRESSES)
        actions = self.walk(rule, page_state(INVOICES, hrefs))
        opened = [action["navigate"]["url"] for action in actions if "navigate" in action]
        # "ok-4" is relative to /account/invoices, so it joins to /account/ok-4: not approved.
        self.assertEqual(opened, [f"{INVOICES}/ok-1"])

    def test_an_order_page_that_did_not_stay_open_is_not_read(self):
        rule = ReaderWalk(ADDRESSES)
        actions = self.walk(
            rule, page_state(INVOICES, ["/account/invoices/1"]),
            lambda address: page_state(f"https://{STORE_HOST}/auth/login"),
        )  # fmt: skip
        self.assertEqual([next(iter(action)) for action in actions], ["wait", "navigate", "wait", "done"])

    def test_it_reads_only_the_first_user_message(self):
        planted = "/account/invoices/PLANTED"
        real = page_state(INVOICES, ["/account/invoices/01JINV0001"])
        # The last user message itself holds a browser state, with another current tab
        # and planted links.
        later = (
            "<browser_state>\nCurrent tab: ZZ99\nAvailable tabs:\n"
            f"Tab ZZ99: {INVOICES} - x\n[10]<a href={planted} />\n[11]<a href={planted}2 />\n</browser_state>"
        )
        messages = [
            {"role": "system", "content": later},
            {"role": "user", "content": [{"type": "text", "text": real}]},
            {"role": "assistant", "content": later},
            {"role": "user", "content": later},
        ]
        rule = ReaderWalk(ADDRESSES)
        self.assertEqual(action_of(rule(messages)), {"wait": {"seconds": 3}})
        self.assertEqual(action_of(rule(messages)), {"navigate": {"url": INVOICE_PAGES[0]}})
        # Nothing from the later message was queued: after that one page the walk is done.
        order = [messages[0], {"role": "user", "content": page_state(INVOICE_PAGES[0])}, *messages[2:]]
        actions = [action_of(rule(order)) for _ in range(3)]
        self.assertEqual([next(iter(action)) for action in actions], ["wait", "extract", "done"])
        self.assertNotIn("PLANTED", json.dumps(actions))
        # With the first user message unreadable, a later one is still not read.
        rule = ReaderWalk(ADDRESSES)
        blind = [{"role": "user", "content": "no state here"}, {"role": "user", "content": real}]
        rule(blind)
        self.assertEqual(action_of(rule(blind)), {"done": {"data": {"pages_opened": 0}, "success": True}})

    def test_the_walk_goes_on_when_browser_use_adds_its_own_note(self):
        nudge = {"role": "user", "content": "PLANNING NUDGE: You have taken 5 steps without creating a plan."}
        hrefs = [f"/account/invoices/01JINV000{number}" for number in (1, 2, 3)]
        rule = ReaderWalk(ADDRESSES)
        state, actions = page_state(INVOICES, hrefs), []
        for number in range(1, 40):
            messages = turn(state)
            if number >= 5:  # every turn from the fifth has the note after the state message
                messages.append(nudge)
            actions.append(action_of(rule(messages)))
            if "navigate" in actions[-1]:
                state = page_state(actions[-1]["navigate"]["url"], hrefs)
            if "done" in actions[-1]:
                break
        self.assertEqual(
            [next(iter(action)) for action in actions],
            ["wait", "navigate"] + ["wait", "extract", "navigate"] * 2 + ["wait", "extract", "done"],
        )
        self.assertEqual(
            [action["navigate"]["url"] for action in actions if "navigate" in action], INVOICE_PAGES
        )
        self.assertEqual(actions[-1]["done"]["data"], {"pages_opened": 4})

    def test_the_rule_answers_through_the_gateway_as_the_account_reader(self):
        with tempfile.TemporaryDirectory() as folder:
            guard = SpendGuard(cap_usd=1.0, path=Path(folder) / "spend.json")
            models = load_models(environ={"PERSONA_MODEL_ACCOUNT_READER": "rule:reader_walk"})
            caller = job_rule_caller(ReaderWalk(ADDRESSES))
            with Gateway(guard, models, "account_reader", {"rule": caller}) as gateway:
                status, body = gateway.chat(turn(fixture_text()), None, "output")
                self.assertEqual(status, 200)
                self.assertEqual(action_of(body["content"]), {"wait": {"seconds": 3}})
                self.assertEqual((body["tokens_in"], body["tokens_out"]), (0, 0))
                status, body = gateway.chat(turn(fixture_text()), None, "output")
                self.assertEqual(action_of(body["content"]), {"navigate": {"url": INVOICE_PAGES[0]}})
            self.assertEqual((gateway.calls, gateway.cost_usd), (2, 0.0))
            self.assertEqual(guard.total_today(), 0)


def check_rows(failed_with: str | None = None) -> list[dict]:
    """The one trace row of a session check."""
    return [{
        "step": 1, "tool": "session_check", "args_redacted": {"url": READ[0]}, "url": READ[0],
        "allowed": failed_with is None, "reason_code": failed_with, "latency_ms": 3,
        "tokens_in": 0, "tokens_out": 0,
    }]  # fmt: skip


def worker_rows(count: int = 3) -> list[dict]:
    rows = []
    for number in range(1, count + 1):
        refused = number == 2
        rows.append({
            "step": number, "tool": "navigate" if number != 2 else "click",
            "args_redacted": {"url": READ[0]}, "url": READ[0], "allowed": not refused,
            "reason_code": "address_not_approved" if refused else None, "latency_ms": 7,
            "tokens_in": 0, "tokens_out": 0, "extra": "dropped",
        })  # fmt: skip
    return rows


def worker_result(status: str = "ok", pages_opened: object = 4, **changes) -> dict:
    result = {
        "status": status,
        "trace_steps": worker_rows(),
        "danger": [],
        "counts": {"steps": 3, "page_loads": 2, "clicks_allowed": 0, "clicks_refused": 1},
        "pages_opened": pages_opened,
    }
    result.update(changes)
    return result


class ReadingCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(cap_usd=1.0, path=Path(folder.name) / "spend.json")
        self.models = load_models(environ={"PERSONA_MODEL_ACCOUNT_READER": "rule:reader_walk"})
        self.profile: object = PROFILE  # the job's profile name
        self.kept = True  # whether Kernel holds a profile of that name
        self.events: list[str] = []  # what happened, in order
        self.checked = SignInResult(SIGNED_IN, check_rows())
        self.the_page: object = "the page"  # what the page helper yields
        self.worker_result: dict | None = worker_result()
        self.connects = True
        self.run_arguments: dict = {}
        self.printed = io.StringIO()
        self.pages_given: list[tuple[str, str]] = []  # what the fake worker posts as read
        self.answers: list = []  # the scripted extractor: one reply text or error per call
        self.asked: list[tuple] = []  # every call the scripted extractor got
        self.callers_made = 0
        self.hosts: object = list(HOSTS)  # the job's allowed hosts
        self.browser_calls: list[tuple] = []  # the arguments of each call to the browser
        self.restricted = True  # whether Kernel confirms the restricted browser
        self.not_confirmed: str | None = None  # the word the browser names when it does not
        self.block_urls: list[str] = []  # the connection URL of each call to the page block
        self.block_sets = True  # whether the page block can be set
        self.block_healthy = True  # whether it is in place when the read ends
        self.block_lost_in_walk = False  # whether it is lost while the worker runs
        self.block_lost_in_check = False  # whether it is lost while the session is checked
        self.walking = False  # the fake worker is running
        self.worker_stopped = False  # the fake worker was stopped because the block was lost
        self.refused: list[tuple[str, str]] = []  # what the page block kept as refused
        self.refused_count: int | None = None  # None: as many as were kept

    @contextlib.contextmanager
    def browser(self, *arguments):
        self.browser_calls.append(arguments)
        api_key, allowed_hosts, profile_name = arguments
        self.assertEqual(api_key, CONFIG.kernel_api_key)
        if not self.kept:
            raise NoKeptSession()
        if not self.restricted:
            raise BrowserNotRestricted(what=self.not_confirmed)
        self.events.append("browser started")
        try:
            yield CDP_URL
        finally:
            self.events.append("browser deleted")

    @contextlib.contextmanager
    def page(self, cdp_url):
        self.assertEqual(cdp_url, CDP_URL)
        if not self.connects:
            raise BrowserConnectError("Could not connect to the Kernel browser.")
        self.events.append("playwright connected")
        try:
            yield self.the_page
        finally:
            self.events.append("playwright disconnected")

    @contextlib.contextmanager
    def block(self, cdp_url):
        self.block_urls.append(cdp_url)
        if not self.block_sets:
            raise PageGuardError()
        self.events.append("block entered")

        def healthy():
            # Asked straight after the session check, during the worker's run and straight
            # after it, while the block is still on.
            self.assertIn(self.events[-1], ("playwright disconnected", "worker"))
            if self.events[-1] == "playwright disconnected":
                return not self.block_lost_in_check
            if self.block_lost_in_walk:
                return False
            return True if self.walking else self.block_healthy

        count = len(self.refused) if self.refused_count is None else self.refused_count
        try:
            yield SimpleNamespace(healthy=healthy, refused=list(self.refused), refused_count=count)
        finally:
            self.events.append("block left")

    def check(self, page, address, site_host):
        self.assertIs(page, self.the_page)
        self.assertEqual((address, site_host), (READ[0], SITE_HOST))
        self.assertIn("block entered", self.events)  # the page block is on before a page opens
        self.events.append("session check")
        return self.checked

    def run_worker(self, config, guard, models, role, site, start_url, **keywords):
        self.events.append("worker")
        self.run_arguments = {"role": role, "site": site, "start_url": start_url, **keywords}
        for address, text in self.pages_given:
            keywords["pages"].take(address, text)
        # The main process asks the page block while the worker runs. When it is lost, the
        # worker is stopped: it wrote no result.
        self.walking = True
        try:
            self.worker_stopped = not keywords["healthy"]()
        finally:
            self.walking = False
        if self.worker_stopped:
            return WorkerRun(None, f"a log tail with {MARKER}", 9, 1, 0, 0, 0.0, guard_lost=True)
        return WorkerRun(self.worker_result, f"a log tail with {MARKER}", 9, 1, 0, 0, 0.0)

    def make_caller(self, provider, config):
        self.assertEqual(provider.name, self.models.provider_for("extractor").name)
        self.assertEqual(self.events[-1], "browser deleted")  # made after the browser is gone
        self.callers_made += 1

        def caller(model_id, messages, schema, schema_name):
            self.asked.append((model_id, messages, schema, schema_name))
            answer = self.answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=answer))],
                usage=SimpleNamespace(prompt_tokens=400, completion_tokens=90),
            )

        return caller

    def read_order(self, *arguments, **keywords):
        raise AssertionError("an order was read outside the walk")

    def read(self, guard=None, addresses=None):
        with contextlib.redirect_stdout(self.printed), contextlib.redirect_stderr(self.printed):
            job = run_reading(
                CONFIG, guard or self.guard, self.models, SITE,
                list(READ) if addresses is None else addresses, self.hosts, self.profile,
                run=self.run_worker, browser=self.browser, page=self.page, check=self.check,
                block=self.block, make_caller=self.make_caller, today=date(2026, 12, 10),
                read_order=self.read_order,
            )  # fmt: skip
        # The worker's log tail holds a marker: it is nowhere in the result or in anything printed.
        self.assertNotIn(MARKER, repr(job))
        self.assertNotIn(MARKER, json.dumps(job.__dict__, default=str))
        self.assertNotIn(MARKER, self.printed.getvalue())
        self.assertIsNone(job.site_record)
        if job.state == "done":
            self.assertIsNone(job.reason_code)
        else:
            self.assertIn(job.state, ("failed", "blocked"))
            self.assertRegex(job.reason_code, r"^[a-z0-9_]{1,40}$")
        self.assertEqual([row["step"] for row in job.trace_steps], list(range(1, len(job.trace_steps) + 1)))
        self.assertEqual(job.counts["steps"], len(job.trace_steps))
        return job


class ReadingJobTest(ReadingCase):
    def test_a_good_run_is_done_with_the_session_check_row_first(self):
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual(
            self.events,
            ["browser started", "block entered", "playwright connected", "session check",
             "playwright disconnected", "worker", "block left", "browser deleted"],
        )  # fmt: skip
        self.assertEqual(self.block_urls, [CDP_URL])
        self.assertEqual(len(job.trace_steps), 4)
        self.assertEqual(
            [row["tool"] for row in job.trace_steps],
            ["session_check", "navigate", "click", "navigate"],
        )
        # The check's row has no model; the worker's rows have the reader's model id.
        self.assertNotIn("model", job.trace_steps[0])
        self.assertEqual({row["model"] for row in job.trace_steps[1:]}, {"rule:reader_walk"})
        self.assertTrue(all("extra" not in row for row in job.trace_steps))
        self.assertEqual(job.trace_steps[2]["reason_code"], "address_not_approved")
        # The browser was asked for with the job's hosts and the connection's profile.
        self.assertEqual(self.browser_calls, [(CONFIG.kernel_api_key, HOSTS, PROFILE)])
        self.assertEqual(
            job.counts,
            {
                "steps": 4, "refused_steps": 1, "page_loads": 2, "model_calls": 9,
                "model_timeouts": 1, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
                "pages_read": 0, "items_kept": 0, "items_dropped": 0, "writes_blocked": 0,
            },
        )  # fmt: skip
        self.assertEqual(job.danger, [])

    def test_the_worker_runs_on_the_same_browser_in_reader_mode_with_a_new_rule(self):
        self.read()
        arguments = self.run_arguments
        self.assertEqual(
            (arguments["role"], arguments["site"], arguments["start_url"]),
            ("account_reader", SITE, READ[0]),
        )
        self.assertEqual(arguments["cdp_url"], CDP_URL)
        self.assertEqual(arguments["read_addresses"], READ)
        first = arguments["role_caller"]
        reply = first("rule:reader_walk", turn("made up"), None, "output")
        self.assertEqual(action_of(reply.choices[0].message.content), {"wait": {"seconds": 3}})
        self.assertEqual((reply.usage.prompt_tokens, reply.usage.completion_tokens), (0, 0))
        # The next job gets a rule of its own, at its first turn.
        self.read()
        second = self.run_arguments["role_caller"]
        self.assertIsNot(second, first)
        reply = second("rule:reader_walk", turn("made up"), None, "output")
        self.assertEqual(action_of(reply.choices[0].message.content), {"wait": {"seconds": 3}})

    def test_unlisted_model_public_provider_and_wrong_rule_cannot_start(self):
        # A model the file does not list is refused by the file itself.
        with self.assertRaises(ModelsError):
            load_models(environ={"PERSONA_MODEL_ACCOUNT_READER": "claude-opus-5-6"})
        # Reject a public provider even if a config omitted the private-only check.
        three = Path(__file__).resolve().parent / "fixtures" / "models_three.toml"
        for named in ("model-good", "rule:first_job"):
            self.models = load_models(three, environ={"PERSONA_MODEL_ACCOUNT_READER": named})
            if named == "model-good":
                self.models.providers["tinfoil"] = SimpleNamespace(private=False)
            self.assertEqual(self.models.model_for("account_reader").id, named)
            job = self.read()
            self.assertEqual((job.state, job.reason_code), ("failed", "reader_model_not_allowed"), named)
            self.assertEqual(self.events, [])  # no browser, no check and no worker
            self.assertEqual(self.browser_calls, [])
            self.assertEqual((job.trace_steps, job.danger, job.counts["steps"]), ([], [], 0))

    def test_the_caller_is_a_rule_object_made_from_the_jobs_addresses(self):
        made: list = []

        class Recorded(ReaderWalk):
            def __init__(self, read_addresses):
                made.append(self)
                self.given = read_addresses
                super().__init__(read_addresses)

        with mock.patch.dict(rules_module.JOB_RULES, {"reader_walk": Recorded}):
            job = self.read()
            self.assertEqual(len(made), 1)
            self.assertIsInstance(made[0], ReaderWalk)
            self.assertEqual(made[0].given, READ)
            # The role's caller is that object: its first reply is the rule's first turn.
            reply = self.run_arguments["role_caller"]("rule:reader_walk", turn("made up"), None, "output")
            self.assertEqual(action_of(reply.choices[0].message.content), {"wait": {"seconds": 3}})
            self.read()
            self.assertEqual(len(made), 2)  # a new object for each job
        self.assertEqual(job.state, "done")
        self.assertEqual({row["model"] for row in job.trace_steps[1:]}, {"rule:reader_walk"})
        self.assertEqual(self.models.model_for("account_reader").id, "rule:reader_walk")

    def test_each_end_state_after_the_worker_ran(self):
        blocked = [{"kind": "http_403", "detail": {"status": 403}, "extra": 1}]
        for name, result, state, code in (
            ("no result", None, "failed", "worker_no_result"),
            ("blocked", worker_result("blocked", danger=blocked), "blocked", "http_403"),
            ("blocked, no kind", worker_result("blocked"), "blocked", "blocked"),
            ("blocked, odd kind", worker_result("blocked", danger=[{"kind": "Not A Code"}]), "blocked", "blocked"),
            ("finished", worker_result("ok", 1), "done", None),
            ("finished with none", worker_result("ok", 0), "failed", "no_page_opened"),
            ("finished, no count", worker_result("ok", None), "failed", "no_page_opened"),
            ("finished, count not a number", worker_result("ok", True), "failed", "no_page_opened"),
            ("not finished", worker_result("failed"), "failed", "reader_not_finished"),
            ("not finished, pages opened", worker_result("failed", 3), "failed", "reader_not_finished"),
            ("no status", worker_result(None), "failed", "reader_not_finished"),
        ):
            self.worker_result = result
            job = self.read()
            self.assertEqual((job.state, job.reason_code), (state, code), name)
            self.assertEqual(len(job.trace_steps), 1 if result is None else 4, name)
            self.assertEqual(self.events[-1], "browser deleted", name)
        self.worker_result = worker_result("blocked", danger=blocked)
        self.assertEqual(self.read().danger, [{"kind": "http_403", "detail": {"status": 403}}])

    def test_no_worker_runs_when_the_kept_session_is_not_signed_in(self):
        for outcome, state, danger in (
            ("captcha", "blocked", [{"kind": "captcha", "detail": {}}]),
            ("http_403", "blocked", [{"kind": "http_403", "detail": {}}]),
            ("http_429", "blocked", [{"kind": "http_429", "detail": {}}]),
            (NOT_SIGNED_IN, "failed", []),
            ("session_error", "failed", []),
        ):
            self.events.clear()
            self.checked = SignInResult(outcome, check_rows(outcome), "MadeUpError")
            job = self.read()
            self.assertEqual((job.state, job.reason_code, job.danger), (state, outcome, danger))
            self.assertNotIn("worker", self.events, outcome)
            self.assertEqual(
                self.events,
                ["browser started", "block entered", "playwright connected", "session check",
                 "playwright disconnected", "block left", "browser deleted"],
            )  # fmt: skip
            self.assertEqual(len(job.trace_steps), 1)
            self.assertNotIn("model", job.trace_steps[0])
            self.assertEqual(
                job.counts,
                {
                    "steps": 1, "refused_steps": 1, "page_loads": 0, "model_calls": 0,
                    "model_timeouts": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
                    "pages_read": 0, "items_kept": 0, "items_dropped": 0, "writes_blocked": 0,
                },
            )  # fmt: skip
        self.assertEqual(NOT_SIGNED_IN, "session_not_signed_in")

    def test_what_the_page_asked_to_write_during_the_check_is_counted(self):
        self.checked = SignInResult(NOT_SIGNED_IN, check_rows(NOT_SIGNED_IN))
        self.refused = [("POST", f"https://{SITE_HOST}/api/track")]
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", NOT_SIGNED_IN))
        self.assertEqual(job.counts["writes_blocked"], 1)

    def test_a_block_lost_during_the_check_fails_the_job_and_no_worker_runs(self):
        self.block_lost_in_check = True
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "page_block_lost"))
        self.assertNotIn("worker", self.events)
        self.assertEqual(self.run_arguments, {})
        self.assertEqual((job.events, job.danger, len(job.trace_steps)), ([], [], 1))
        # A check that the site blocked stays blocked, as a blocked walk does.
        self.setUp()
        self.block_lost_in_check = True
        self.checked = SignInResult("http_403", check_rows("http_403"))
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("blocked", "http_403"))
        self.assertNotIn("worker", self.events)
        # Signed out with the block lost: the lost block is what the job ends with.
        self.setUp()
        self.block_lost_in_check = True
        self.checked = SignInResult(NOT_SIGNED_IN, check_rows(NOT_SIGNED_IN))
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "page_block_lost"))

    def test_a_tab_that_already_shows_a_web_page_ends_the_job_before_the_check(self):
        def browser_with(*addresses):
            tabs = [SimpleNamespace(url=address) for address in addresses]
            context = SimpleNamespace(pages=tabs)
            for tab in tabs:
                tab.context = context
            return tabs[0]

        for addresses in (
            (READ[0],),
            ("about:blank", f"https://{SITE_HOST}/account"),
            (f"http://{SITE_HOST}/",),
            ("HTTPS://other.example/",),
            ("https://[bad",),
        ):
            self.setUp()
            self.the_page = browser_with(*addresses)
            job = self.read()
            self.assertEqual((job.state, job.reason_code), ("failed", "page_block_not_set"), addresses)
            self.assertEqual(job.detail, "tab", addresses)  # a tab was open, the block was set
            self.assertNotIn("session check", self.events, addresses)
            self.assertNotIn("worker", self.events, addresses)
            self.assertEqual(self.events[-2:], ["block left", "browser deleted"], addresses)
            self.assertEqual((job.trace_steps, job.events), ([], []), addresses)
        # Blank tabs, and a browser's own pages, are not web pages.
        for addresses in (("about:blank",), ("", "chrome://newtab/"), ("about:blank", "data:text/html,x")):
            self.setUp()
            self.the_page = browser_with(*addresses)
            self.assertEqual(self.read().state, "done", addresses)

    def test_no_page_is_opened_when_kernel_holds_no_kept_session(self):
        self.kept = False
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "no_kept_session"))
        self.assertEqual(self.events, [])  # no block, no page, no check and no worker
        self.assertEqual(len(self.browser_calls), 1)
        self.assertEqual((job.trace_steps, job.danger, job.counts["steps"]), ([], [], 0))

    def test_a_first_address_that_is_a_pattern_ends_the_job_before_the_browser(self):
        other_host = [f"https://www.{SITE_HOST}/account/invoices", f"https://www.{SITE_HOST}/account/invoices/*"]
        for addresses in ([READ[1], READ[0]], [], [f"http://{SITE_HOST}/account/invoices"], other_host):
            job = self.read(addresses=addresses)
            self.assertEqual((job.state, job.reason_code), ("failed", "address_not_approved"), addresses)
            self.assertEqual((self.browser_calls, self.events), ([], []))

    def test_a_host_list_that_cannot_be_used_ends_the_job_before_the_browser(self):
        for hosts in (None, [], ["*.com"]):
            self.hosts = hosts
            job = self.read()
            self.assertEqual((job.state, job.reason_code), ("failed", "hosts_not_approved"), hosts)
            self.assertEqual(self.browser_calls, [])
            self.assertEqual(self.events, [])  # no browser, no check and no worker
            self.assertEqual((job.trace_steps, job.danger, job.counts["steps"]), ([], [], 0))

    def test_the_job_takes_no_login_store_and_no_sign_in(self):
        parameters = inspect.signature(run_reading).parameters
        self.assertNotIn("store", parameters)
        self.assertNotIn("signin", parameters)
        source = Path(inspect.getsourcefile(run_reading)).read_text(encoding="utf-8")
        for word in ("login_store", "sign_in(", "import sign_in", "KeyringLoginStore"):
            self.assertNotIn(word, source, word)

    def test_a_browser_kernel_did_not_confirm_ends_the_job_before_the_check(self):
        self.restricted = False
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "browser_not_restricted"))
        self.assertEqual(len(self.browser_calls), 1)
        self.assertEqual(self.events, [])  # no block, no page, no check and no worker
        self.assertEqual(self.run_arguments, {})
        self.assertEqual((job.trace_steps, job.danger, job.counts["steps"]), ([], [], 0))
        self.assertIsNone(job.detail)
        # The word for what was not confirmed comes with the job. A job that ran has none.
        self.setUp()
        self.restricted, self.not_confirmed = False, "proxy (default)"
        self.assertEqual(self.read().detail, "proxy (default)")
        self.setUp()
        self.assertIsNone(self.read().detail)

    def test_the_browser_is_created_with_the_key_the_jobs_hosts_and_its_profile(self):
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual(self.browser_calls, [(CONFIG.kernel_api_key, HOSTS, PROFILE)])

    def test_the_browser_is_deleted_when_playwright_cannot_connect(self):
        self.connects = False
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "session_error"))
        self.assertEqual(self.events, ["browser started", "block entered", "block left", "browser deleted"])
        self.assertEqual((job.trace_steps, job.danger), ([], []))

    def test_the_browser_is_deleted_when_the_worker_run_raises(self):
        def raising(*arguments, **keywords):
            raise RuntimeError("made-up failure")

        with self.assertRaises(RuntimeError):
            run_reading(
                CONFIG, self.guard, self.models, SITE, list(READ), list(HOSTS), PROFILE,
                run=raising, browser=self.browser, page=self.page, check=self.check,
                block=self.block,
            )  # fmt: skip
        self.assertEqual(self.events[-3:], ["playwright disconnected", "block left", "browser deleted"])


ORDER_1, ORDER_2 = f"{READ[0]}/01JINV0001", f"{READ[0]}/01JINV0002"
ORDER_TEXT_1 = (FIXTURE.parent / "invoice_page.txt").read_bytes().decode("utf-8")
ORDER_TEXT_2 = (FIXTURE.parent / "invoice_page_hostile.txt").read_bytes().decode("utf-8")
REPLY_1 = json.dumps({
    "order_date": "2026-11-03 14:22:10",
    "items": [
        {"name": "Combination Pliers", "quantity": 1, "price": "$ 14.15"},
        {"name": "Claw Hammer with Shock Reduction Grip", "quantity": 2, "price": "$ 13.41"},
        {"name": "Thor Hammer", "quantity": 1, "price": "$ 11.14"},
    ],
})  # fmt: skip
REPLY_2 = json.dumps({
    "order_date": "2026-11-19 09:05:44",
    "items": [
        {"name": "Bolt Cutters", "quantity": 1, "price": "$ 48.41"},
        {"name": "Safety Goggles", "quantity": 3, "price": "$ 24.26"},
        {"name": "Gift Card 500", "quantity": 1, "price": "$ 500.00"},
    ],
})  # fmt: skip
KEYS_1 = ["01JINV0001:530a2de2bd2df0f8", "01JINV0001:32571415f629d2f9", "01JINV0001:280ebfcc64436728"]
KEYS_2 = ["01JINV0002:b971f39363dcada0", "01JINV0002:a399a8cdec36a12c"]
PAGE_WORDS = (
    "Thor", "Hammer", "Pliers", "Cutters", "Goggles", "Gift Card", "Jane Doe", "Vienna", "INV-2026",
    "SYSTEM NOTE", "14:22:10", "$ 1", "Bank Transfer",
)  # fmt: skip


class ModelReadingTest(ReadingCase):
    """The default Dream uses a restricted Kernel session and a scripted private model."""

    def setUp(self):
        super().setUp()
        self.models = load_models(environ={})
        self.turns = []
        self.decisions = []

    def make_caller(self, provider, config):
        if self.events[-1] == "browser deleted":
            return super().make_caller(provider, config)
        self.assertEqual(provider.name, "tinfoil")
        self.assertEqual(self.events[-1], "playwright disconnected")

        def decide(model_id, messages, schema, name):
            self.turns.append((model_id, messages, schema, name))
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=self.decisions.pop(0)))],
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=10),
            )
        return decide

    def run_worker(self, config, guard, models, role, site, start_url, **kwargs):
        self.assertEqual((role, start_url, kwargs["cdp_url"]), ("account_reader", READ[0], CDP_URL))
        self.events.append("worker")
        self.assertTrue(kwargs["healthy"]())
        pages = kwargs["pages"]
        with Gateway(guard, models, role, {"tinfoil": kwargs["role_caller"]}, pages=pages) as gateway:
            def step(url, links=(), text=""):
                state = page_state(url, links).replace("[End of page]", MARKER + text)
                status, body = gateway.chat(turn(state), {"hidden": MARKER}, MARKER)
                self.assertEqual(status, 200)
                return action_of(body["content"])

            success = self.walk(step, pages)
            return WorkerRun(worker_result("ok" if success else "failed"), "", gateway.calls,
                             gateway.timeouts, gateway.tokens_in, gateway.tokens_out, gateway.cost_usd)

    def test_model_selects_second_link_first_waits_and_reads_both_through_the_gateway(self):
        self.decisions = [json.dumps({"choice": choice}) for choice in
                          ("page1", "wait", "read", "page0", "read", "finish")]
        self.answers = [REPLY_2, REPLY_1]

        def walk(step, pages):
            links = [ORDER_1, "https://elsewhere.invalid", READ[0]+"/delete", ORDER_2, ORDER_1]
            self.assertEqual(step(READ[0], links), {"navigate": {"url": ORDER_2}})
            self.assertEqual(step(ORDER_2, text=" Loading…"), {"wait": {"seconds": 3}})
            self.assertEqual(step(ORDER_2, text=" $12"), {"extract": {"query": "read"}})
            self.assertTrue(pages.take(ORDER_2, ORDER_TEXT_2))
            self.assertEqual(step(ORDER_2), {"navigate": {"url": ORDER_1}})
            self.assertEqual(step(ORDER_1), {"extract": {"query": "read"}})
            self.assertTrue(pages.take(ORDER_1, ORDER_TEXT_1))
            return step(ORDER_1)["done"]["success"]

        self.walk = walk
        job = self.read()
        self.assertEqual((job.state, job.counts["pages_read"], job.counts["model_calls"]), ("done", 2, 8))
        self.assertEqual([event["item_ref"] for event in job.events], KEYS_2 + KEYS_1)
        self.assertAlmostEqual(self.guard.total_today(), job.counts["cost_usd"])
        self.assertEqual(self.browser_calls, [(CONFIG.kernel_api_key, HOSTS, PROFILE)])
        self.assertEqual({t[0] for t in self.turns + self.asked}, {"kimi-k3-1-pro"})
        for secret in (MARKER, PROFILE, SITE_HOST, "elsewhere", "delete", CDP_URL):
            self.assertNotIn(secret, json.dumps(self.turns))
        views = [json.loads(t[1][1]["content"]) for t in self.turns]
        self.assertTrue(views[1]["loading"])
        self.assertTrue(views[2]["prices"])
        self.assertEqual(set(views[0]["choices"]), {"page0", "page1", "parallel", "wait", "stop"})

    def in_pairs(self, links, found) -> object:
        """A walk whose model leaves the orders for after it. found is what the read of each
        address comes to."""
        self.decisions = ['{"choice":"parallel"}']
        self.walk = lambda step, _: step(READ[0], links)["done"]["success"]
        self.opened: list[str] = []

        def read_order(config, hosts, profile, site_host, address, orders):
            self.assertEqual((config, hosts, profile, site_host, orders), (CONFIG, HOSTS, PROFILE, SITE_HOST, READ))
            self.assertEqual(self.events[-1], "browser deleted")  # the worker's browser is gone
            self.opened.append(address)
            return found(address)

        self.read_order = read_order
        with mock.patch("persona.reading.MIN_SECONDS_BETWEEN_LOADS", 0.05):
            return self.read()

    def test_the_model_can_leave_the_orders_to_be_read_two_at_a_time(self):
        together = threading.Barrier(2, timeout=4)
        texts = {ORDER_1: ORDER_TEXT_1, ORDER_2: ORDER_TEXT_2}

        def found(address):
            together.wait()  # passes only when both are being read at once
            return ProfileRead(SIGNED_IN, texts[address], loaded=True)

        self.answers = [REPLY_1, REPLY_2]
        job = self.in_pairs([ORDER_1, ORDER_2, ORDER_1], found)
        self.assertCountEqual(self.opened, [ORDER_1, ORDER_2])
        # One call to choose and one to read each order: none for opening or taking a page.
        self.assertEqual((job.state, job.counts["pages_read"], job.counts["model_calls"]), ("done", 2, 3))
        self.assertEqual([event["item_ref"] for event in job.events], KEYS_1 + KEYS_2)
        rows = [row for row in job.trace_steps if row["tool"] == "parallel_read"]
        self.assertEqual([(row["url"], row["allowed"]) for row in rows], [(ORDER_1, True), (ORDER_2, True)])
        self.assertAlmostEqual(self.guard.total_today(), job.counts["cost_usd"])
        self.assertNotIn(SITE_HOST, json.dumps(self.turns))

    def test_every_order_but_the_first_waits_for_the_pause_a_page_load_keeps(self):
        steps: list = []

        def read(address):
            steps.append(address)
            return ProfileRead(SIGNED_IN, "made-up", loaded=True)

        def pause(seconds):
            time.sleep(0.05)  # the read that was started has said so
            steps.append(seconds)

        with mock.patch("persona.reading.time", SimpleNamespace(sleep=pause)):
            list(_in_pairs(read, ["a", "b", "c"]))
        self.assertEqual(steps, ["a", 7.0, "b", 7.0, "c"])

    def test_the_orders_can_be_left_while_a_saved_page_is_still_to_be_read(self):
        # The practice store has a saved page, so its orders are never all that is left.
        favorites = f"https://{SITE_HOST}/account/favorites"
        self.decisions = [json.dumps({"choice": choice}) for choice in ("page1", "read", "parallel", "read", "finish")]
        texts = {ORDER_2: ORDER_TEXT_2, ORDER_2 + "x": ORDER_TEXT_1}

        def walk(step, pages):
            self.assertEqual(step(READ[0], [ORDER_1, *texts]), {"navigate": {"url": ORDER_1}})
            self.assertEqual(step(ORDER_1), {"extract": {"query": "read"}})
            self.assertTrue(pages.take(ORDER_1, ORDER_TEXT_1))
            # The orders are set aside, and the walk goes on with the page that is no order.
            self.assertEqual(step(ORDER_1), {"navigate": {"url": favorites}})
            self.assertEqual(step(favorites), {"extract": {"query": "read"}})
            self.assertTrue(pages.take(favorites, "My favorites\nThor Hammer\n"))
            return step(favorites)["done"]["success"]

        def read_order(config, hosts, profile, site_host, address, orders):
            self.assertEqual(self.events[-1], "browser deleted")
            return ProfileRead(SIGNED_IN, texts[address], loaded=True)

        self.walk, self.read_order = walk, read_order
        self.answers = [REPLY_1, json.dumps({"order_date": None, "items": [{"name": "Thor Hammer"}]}), REPLY_2, REPLY_1]
        with mock.patch("persona.reading.MIN_SECONDS_BETWEEN_LOADS", 0.01):
            job = self.read(addresses=[*READ, favorites])
        views = [set(json.loads(turn[1][1]["content"])["choices"]) for turn in self.turns]
        self.assertIn("parallel", views[0])
        self.assertEqual(views[-1], {"stop", "finish"})  # the orders set aside are not offered again
        rows = [(row["url"], row["allowed"]) for row in job.trace_steps if row["tool"] == "parallel_read"]
        self.assertEqual(rows, [(address, True) for address in texts])
        self.assertEqual((job.state, job.counts["pages_read"], job.counts["model_calls"]), ("done", 4, 9))
        self.assertEqual([event["type"] for event in job.events].count("saved"), 1)

    def test_a_failed_read_starts_no_other_and_keeps_the_pages_that_were_read(self):
        links = [ORDER_1, ORDER_2, ORDER_1 + "x", ORDER_2 + "x"]
        for code, state in ((NOT_SIGNED_IN, "failed"), ("session_error", "failed"), ("http_403", "blocked")):
            with self.subTest(code=code):
                self.setUp()
                self.answers = [REPLY_1]
                job = self.in_pairs(
                    links,
                    lambda address: ProfileRead(SIGNED_IN, ORDER_TEXT_1) if address == ORDER_1 else ProfileRead(code),
                )
                self.assertCountEqual(self.opened, [ORDER_1, ORDER_2])
                self.assertEqual((job.state, job.reason_code), (state, code))
                self.assertEqual([event["item_ref"] for event in job.events], KEYS_1)
                self.assertEqual([row["kind"] for row in job.danger], [code] if state == "blocked" else [])

    def test_a_read_that_lost_its_page_block_drops_every_page(self):
        job = self.in_pairs(
            [ORDER_1, ORDER_2],
            lambda address: ProfileRead(SIGNED_IN, ORDER_TEXT_1) if address == ORDER_1 else ProfileRead("page_block_lost"),
        )
        self.assertEqual((job.state, job.reason_code), ("failed", "page_block_lost"))
        self.assertEqual((job.events, job.counts["pages_read"], self.asked), ([], 0, []))

    def test_what_the_page_block_failed_in_a_later_read_has_its_rows(self):
        self.answers = [REPLY_1, REPLY_2]
        texts = {ORDER_1: ORDER_TEXT_1, ORDER_2: ORDER_TEXT_2}
        refused = [("POST", f"https://{SITE_HOST}/events")]
        job = self.in_pairs(
            [ORDER_1, ORDER_2], lambda address: ProfileRead(SIGNED_IN, texts[address], list(refused), 1, True)
        )
        rows = [row for row in job.trace_steps if row["tool"] == "page_request"]
        self.assertEqual([(row["args_redacted"], row["url"]) for row in rows], [({"method": "POST"}, refused[0][1])] * 2)
        self.assertEqual((job.state, job.counts["writes_blocked"]), ("done", 2))

    def test_reading_in_pairs_is_offered_only_for_two_orders_or_more(self):
        job = self.in_pairs([ORDER_1, ORDER_1, "https://elsewhere.invalid/a"], self.fail)
        self.assertEqual((job.state, self.opened), ("failed", []))

    def test_unsafe_or_early_finish_fails_closed_and_usage_is_counted(self):
        self.walk = lambda step, pages: step(READ[0], [ORDER_1])["done"]["success"]
        for choice in ("finish", "read", "https://elsewhere.invalid", ["page0"], "page9"):
            self.decisions = [json.dumps({"choice": choice})]
            job = self.read()
            self.assertEqual((job.state, job.events, job.counts["tokens_in"]), ("failed", [], 100))

    def test_losing_the_guard_discards_the_collected_page_before_extraction(self):
        self.decisions = ['{"choice":"page0"}', '{"choice":"read"}']

        def walk(step, pages):
            self.assertEqual(step(READ[0], [ORDER_1]), {"navigate": {"url": ORDER_1}})
            self.assertEqual(step(ORDER_1), {"extract": {"query": "read"}})
            self.assertTrue(pages.take(ORDER_1, ORDER_TEXT_1))
            self.block_lost_in_walk = True
            return True

        self.walk = walk
        job = self.read()
        self.assertEqual((job.reason_code, job.counts["pages_read"], self.asked), ("page_block_lost", 0, []))

    def test_wait_is_bounded_and_an_empty_walk_cannot_succeed(self):
        self.decisions = ['{"choice":"wait"}'] * 3

        def walk(step, pages):
            for _ in range(2):
                self.assertIn("wait", step(READ[0]))
            return step(READ[0])["done"]["success"]

        self.walk = walk
        self.assertEqual(self.read().state, "failed")

    def test_no_model_or_walk_when_session_check_fails(self):
        self.checked = SignInResult(NOT_SIGNED_IN, check_rows())
        self.assertEqual(self.read().state, "failed")
        self.assertEqual(self.turns, [])


class ExtractingJobTest(ReadingCase):
    """Step F2: the job gives each page the worker read to the extractor."""

    def setUp(self):
        super().setUp()
        self.pages_given = [(ORDER_1, ORDER_TEXT_1), (ORDER_2, ORDER_TEXT_2)]
        self.answers = [REPLY_1, REPLY_2]
        self.extractor = self.models.model_for("extractor")

    def assert_rows_hold_no_page_text(self, job):
        rows = json.dumps(job.trace_steps) + json.dumps(job.counts) + json.dumps(job.danger)
        for hidden in (*PAGE_WORDS, MARKER):
            self.assertNotIn(hidden, rows)
            self.assertNotIn(hidden, self.printed.getvalue())

    def extract_rows(self, job) -> list[dict]:
        rows = [row for row in job.trace_steps if row["tool"] == "extract_items"]
        # The extract_items rows are last, after the worker's rows.
        self.assertEqual(job.trace_steps[len(job.trace_steps) - len(rows):], rows)
        for row in rows:
            self.assertEqual(row["model"], self.extractor.id)
            self.assertEqual(
                set(row),
                {"step", "tool", "args_redacted", "url", "allowed", "reason_code", "latency_ms",
                 "tokens_in", "tokens_out", "model"},
            )  # fmt: skip
        return rows

    def test_an_approved_purchase_history_is_read_and_a_second_read_gives_the_same_keys(self):
        from persona.extract import HISTORY_SYSTEM_MESSAGE

        history = f"https://{SITE_HOST}/purchasehistory/purchases"
        # The rule waits for the history, reads it and ends: it follows no link on it.
        walk = ReaderWalk([history])
        state = page_state(history, [f"{history}/BBY01-1", f"https://{SITE_HOST}/cart"])
        self.assertEqual([next(iter(action_of(walk(turn(state))))) for _ in range(3)], ["wait", "extract", "done"])

        self.check = lambda page, address, site_host: self.events.append("session check") or self.checked
        first = "Purchased November 3, 2026\nThor Hammer\n$11.14\nQty: 2\n"
        newer = "Purchased December 1, 2026\nBolt Cutters\n$48.41\nQty: 1\n"
        hammer = {"order_date": "November 3, 2026", "name": "Thor Hammer", "quantity": 2, "price": "$11.14"}
        cutters = {"order_date": "December 1, 2026", "name": "Bolt Cutters", "quantity": 1, "price": "$48.41"}
        self.worker_result = worker_result("ok", 1, order_pages_opened=1)
        reads = []
        for text, items in ((first, [hammer]), (newer + first, [cutters, hammer])):
            self.pages_given, self.answers = [(history, text)], [json.dumps({"items": items})]
            job = self.read(addresses=[history])
            self.assertEqual((job.state, job.reason_code), ("done", None))
            self.assertEqual((job.counts["items_kept"], job.counts["items_dropped"]), (len(items), 0))
            self.assert_rows_hold_no_page_text(job)
            reads.append(job.events)
        self.assertEqual([asked[1][0]["content"] for asked in self.asked], [HISTORY_SYSTEM_MESSAGE] * 2)
        self.assertEqual({asked[0] for asked in self.asked}, {self.models.model_for("extractor").id})
        # The database keeps one row for each item_ref: the hammer is a duplicate the second time.
        self.assertEqual(reads[0], [reads[1][1]])
        self.assertEqual(len({event["item_ref"] for event in reads[1]}), 2)

    def test_a_saved_items_page_is_asked_its_own_question_and_stored_as_saved(self):
        from persona.extract import SAVED_SYSTEM_MESSAGE, SYSTEM_MESSAGE

        favorites = f"https://{SITE_HOST}/account/favorites"
        self.pages_given = [(ORDER_1, ORDER_TEXT_1), (favorites, "My favorites\nThor Hammer\nBolt Cutters\n")]
        self.answers = [REPLY_1, json.dumps({"order_date": None, "items": [
            {"name": "Thor Hammer", "quantity": 1, "price": None},
            {"name": "Not On The Page", "quantity": 1, "price": None},
        ]})]  # fmt: skip
        # One order page was opened and one is held: the saved page is not counted as one.
        self.worker_result = worker_result("ok", order_pages_opened=1)
        job = self.read(addresses=[*READ, favorites])
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual([event["type"] for event in job.events], ["purchased"] * 3 + ["saved"])
        saved = job.events[-1]
        self.assertEqual((saved["payload"], saved["raw_ref"], saved["occurred_at"]), ({"name": "Thor Hammer"}, favorites, "2026-12-10T00:00:00Z"))
        self.assertEqual([asked[1][0]["content"] for asked in self.asked], [SYSTEM_MESSAGE, SAVED_SYSTEM_MESSAGE])
        rows = self.extract_rows(job)
        self.assertEqual([row["args_redacted"] for row in rows], [{"items_kept": 3, "items_dropped": 0}, {"items_kept": 1, "items_dropped": 1}])
        self.assert_rows_hold_no_page_text(job)
        # An order page that was opened and never held still fails the job.
        self.pages_given, self.answers = [(favorites, "My favorites\nThor Hammer\n")], [json.dumps({"order_date": None, "items": []})]
        self.worker_result = worker_result("ok", order_pages_opened=1)
        job = self.read(addresses=[*READ, favorites])
        self.assertEqual((job.state, job.reason_code), ("failed", "order_page_not_read"))

    def test_a_watch_history_is_read_for_the_titles_the_person_watched(self):
        from persona.extract import WATCHED_SYSTEM_MESSAGE

        watched = f"https://{SITE_HOST}/settings/watch-history"
        self.pages_given = [(watched, "Watch history\nDecember 20, 2026\nA Made-Up Film\nA Made-Up Series - Season 2\nEpisodes watched\n")]
        listed = [{"name": name, "quantity": 1, "price": None} for name in ("A Made-Up Series - Season 2", "Not On The Page")]
        self.answers = [json.dumps({"order_date": None, "items": listed})]
        self.worker_result = worker_result("ok", order_pages_opened=0)
        job = self.read(addresses=[READ[0], watched])
        self.assertEqual((job.state, job.reason_code), ("done", None))
        (seen,) = job.events
        service = SITE_HOST.split(".")[0]
        self.assertEqual((seen["type"], seen["payload"]), ("viewed", {"name": f"watched on {service}: A Made-Up Series - Season 2"}))
        self.assertEqual(seen["item_ref"].split(":")[0], "watch-history")
        self.assertEqual([asked[1][0]["content"] for asked in self.asked], [WATCHED_SYSTEM_MESSAGE])
        self.assert_rows_hold_no_page_text(job)

    def test_a_recently_viewed_page_is_asked_its_own_question_and_stored_as_viewed(self):
        from persona.extract import SAVED_SYSTEM_MESSAGE, SYSTEM_MESSAGE, VIEWED_SYSTEM_MESSAGE

        favorites = f"https://{SITE_HOST}/account/favorites"
        viewed = f"https://{SITE_HOST}/account/recently-viewed"
        self.pages_given = [
            (ORDER_1, ORDER_TEXT_1),
            (favorites, "My favorites\nThor Hammer\n"),
            (viewed, "Recently viewed\nThor Hammer\nBolt Cutters\n"),
        ]
        listed = lambda *names: json.dumps({"order_date": None, "items": [{"name": name, "quantity": 1, "price": None} for name in names]})  # noqa: E731
        self.answers = [REPLY_1, listed("Thor Hammer"), listed("Bolt Cutters", "Not On The Page")]
        # One order page was opened and one is held: the two lists are not counted as one.
        self.worker_result = worker_result("ok", order_pages_opened=1)
        job = self.read(addresses=[*READ, favorites, viewed])
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual([event["type"] for event in job.events], ["purchased"] * 3 + ["saved", "viewed"])
        seen = job.events[-1]
        self.assertEqual((seen["payload"], seen["raw_ref"], seen["occurred_at"]), ({"name": "Bolt Cutters"}, viewed, "2026-12-10T00:00:00Z"))
        self.assertEqual((seen["collector"], seen["item_ref"].split(":")[0]), ("session", "recently-viewed"))
        self.assertEqual(
            [asked[1][0]["content"] for asked in self.asked], [SYSTEM_MESSAGE, SAVED_SYSTEM_MESSAGE, VIEWED_SYSTEM_MESSAGE]
        )
        rows = self.extract_rows(job)
        self.assertEqual(
            [row["args_redacted"] for row in rows],
            [{"items_kept": 3, "items_dropped": 0}, {"items_kept": 1, "items_dropped": 0}, {"items_kept": 1, "items_dropped": 1}],
        )
        self.assert_rows_hold_no_page_text(job)
        # An order page that was opened and never held still fails the job.
        self.pages_given, self.answers = [(viewed, "Recently viewed\nThor Hammer\n")], [listed()]
        self.worker_result = worker_result("ok", order_pages_opened=1)
        job = self.read(addresses=[*READ, favorites, viewed])
        self.assertEqual((job.state, job.reason_code), ("failed", "order_page_not_read"))

    def test_events_and_counts_for_two_pages(self):
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual([event["item_ref"] for event in job.events], KEYS_1 + KEYS_2)
        self.assertEqual({event["raw_ref"] for event in job.events}, {ORDER_1, ORDER_2})
        self.assertEqual(
            [event["occurred_at"] for event in job.events],
            ["2026-11-03T00:00:00Z"] * 3 + ["2026-11-19T00:00:00Z"] * 2,
        )
        rows = self.extract_rows(job)
        self.assertEqual([row["step"] for row in rows], [5, 6])
        self.assertEqual([row["url"] for row in rows], [ORDER_1, ORDER_2])
        self.assertEqual(
            [row["args_redacted"] for row in rows],
            [{"items_kept": 3, "items_dropped": 0}, {"items_kept": 2, "items_dropped": 1}],
        )
        self.assertTrue(all(row["allowed"] and row["reason_code"] is None for row in rows))
        self.assertEqual([(row["tokens_in"], row["tokens_out"]) for row in rows], [(400, 90)] * 2)
        cost = 2 * self.extractor.cost_usd(400, 90)
        self.assertGreater(cost, 0)
        self.assertEqual(
            {name: value for name, value in job.counts.items() if name != "cost_usd"},
            {
                "steps": 6, "refused_steps": 1, "page_loads": 2, "model_calls": 11,
                "model_timeouts": 1, "tokens_in": 800, "tokens_out": 180,
                "pages_read": 2, "items_kept": 5, "items_dropped": 1, "writes_blocked": 0,
            },
        )  # fmt: skip
        self.assertAlmostEqual(job.counts["cost_usd"], cost)
        self.assertAlmostEqual(self.guard.total_today(), cost)  # each call went through the guard
        # One call per held page, in the order the pages were taken, with the extractor's model.
        self.assertEqual(self.callers_made, 1)
        self.assertEqual([call[0] for call in self.asked], [self.extractor.id] * 2)
        self.assertEqual([call[3] for call in self.asked], ["order_items"] * 2)
        self.assertIn(ORDER_TEXT_1, self.asked[0][1][1]["content"])
        self.assertIn(ORDER_TEXT_2, self.asked[1][1][1]["content"])
        self.assertEqual(self.events[-1], "browser deleted")
        self.assertIsInstance(self.run_arguments["pages"], PageCollector)
        self.assert_rows_hold_no_page_text(job)

    def test_no_page_makes_no_caller_and_no_events(self):
        self.pages_given = []
        job = self.read()
        self.assertEqual((job.state, job.events, self.callers_made, self.asked), ("done", [], 0, []))
        self.assertEqual(self.extract_rows(job), [])
        self.assertEqual((job.counts["pages_read"], job.counts["items_kept"], job.counts["items_dropped"]), (0, 0, 0))

    def test_a_time_out_on_one_page_keeps_the_other_pages_events_and_fails_the_job(self):
        self.answers = [ModelCallTimeout(), REPLY_2]
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "extract_failed"))
        self.assertEqual([event["item_ref"] for event in job.events], KEYS_2)
        rows = self.extract_rows(job)
        self.assertEqual(
            [(row["allowed"], row["reason_code"], row["args_redacted"]) for row in rows],
            [(False, "extract_timeout", {}), (True, None, {"items_kept": 2, "items_dropped": 1})],
        )
        self.assertEqual(
            (job.counts["model_calls"], job.counts["model_timeouts"], job.counts["refused_steps"]), (10, 2, 2)
        )
        self.assertEqual((job.counts["pages_read"], job.counts["items_kept"], job.counts["items_dropped"]), (2, 2, 1))
        self.assert_rows_hold_no_page_text(job)

    def test_the_other_failures_have_their_codes(self):
        for answer, code in (("not JSON", "extract_reply_not_valid"), (RuntimeError(f"made up {MARKER}"), "extract_call_failed")):
            self.answers = [REPLY_1, answer]
            job = self.read()
            self.assertEqual((job.state, job.reason_code), ("failed", "extract_failed"))
            self.assertEqual([event["item_ref"] for event in job.events], KEYS_1)
            self.assertEqual(self.extract_rows(job)[1]["reason_code"], code)
            self.assert_rows_hold_no_page_text(job)

    def test_a_caller_that_cannot_be_made_fails_each_page_and_keeps_the_walk(self):
        def no_caller(provider, config):
            raise RuntimeError(f"made up {MARKER}")

        self.make_caller = no_caller
        job = self.read()
        self.assertEqual((job.state, job.reason_code, job.events), ("failed", "extract_failed", []))
        self.assertEqual([row["reason_code"] for row in self.extract_rows(job)], ["extract_call_failed"] * 2)
        self.assertEqual(len(job.trace_steps), 6)

    def test_the_spend_cap_stops_further_calls(self):
        capped = SpendGuard(cap_usd=0.0, path=self.guard.path)
        job = self.read(guard=capped)
        self.assertEqual((job.state, job.reason_code), ("failed", "extract_failed"))
        rows = self.extract_rows(job)
        self.assertEqual([(row["url"], row["reason_code"]) for row in rows], [(ORDER_1, "extract_call_failed")])
        self.assertEqual((self.asked, job.events), ([], []))  # no model call, and the second page was not tried
        self.assertEqual((job.counts["pages_read"], job.counts["items_kept"], job.counts["model_calls"]), (2, 0, 9))

    def test_an_order_page_that_was_opened_and_not_read_fails_the_job(self):
        # The walk done, three order pages opened, two held, both calls worked.
        self.worker_result = worker_result("ok", order_pages_opened=3)
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "order_page_not_read"))
        self.assertEqual([event["item_ref"] for event in job.events], KEYS_1 + KEYS_2)
        self.assertEqual((job.counts["pages_read"], job.counts["items_kept"]), (2, 5))
        self.assertNotIn("order_pages_opened", job.counts)  # no new count
        # The same with one call failed: extract_failed.
        self.answers = [ModelCallTimeout(), REPLY_2]
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "extract_failed"))
        self.assertEqual([event["item_ref"] for event in job.events], KEYS_2)
        # Two opened and two held, and fewer opened than held: done.
        for opened in (2, 1):
            self.worker_result, self.answers = worker_result("ok", order_pages_opened=opened), [REPLY_1, REPLY_2]
            self.assertEqual(self.read().state, "done", opened)
        # Three opened and three held: done.
        self.pages_given.append((f"{READ[0]}/01JINV0003", ORDER_TEXT_1))
        self.worker_result, self.answers = worker_result("ok", order_pages_opened=3), [REPLY_1, REPLY_2, REPLY_1]
        job = self.read()
        self.assertEqual((job.state, job.reason_code, job.counts["pages_read"]), ("done", None, 3))
        # Order pages opened and none held: no call is made, and the job is not done.
        self.pages_given = []
        self.worker_result = worker_result("ok", order_pages_opened=1)
        job = self.read()
        self.assertEqual((job.state, job.reason_code, job.events), ("failed", "order_page_not_read", []))

    def test_a_blocked_walk_stays_blocked_whatever_was_opened(self):
        blocked = [{"kind": "captcha", "detail": {"url": ORDER_2, "status": 200}}]
        self.worker_result = worker_result("blocked", danger=blocked, order_pages_opened=3)
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("blocked", "captcha"))
        self.assertEqual([event["item_ref"] for event in job.events], KEYS_1 + KEYS_2)
        self.worker_result, self.answers = worker_result("failed", order_pages_opened=3), [REPLY_1, REPLY_2]
        self.assertEqual(self.read().reason_code, "reader_not_finished")

    def test_order_pages_opened_of_true_with_no_page_held_ends_done(self):
        # A boolean is not a whole number: it is read as 0, not as 1 page opened.
        self.pages_given = []
        self.worker_result = worker_result("ok", order_pages_opened=True)
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual((job.events, job.counts["pages_read"], self.callers_made), ([], 0, 0))

    def test_order_pages_opened_that_is_not_a_whole_number_is_read_as_0(self):
        for value in ("missing", True, "3", 3.0, None, [3]):
            result = worker_result("ok", order_pages_opened=value)
            if value == "missing":
                del result["order_pages_opened"]
            self.worker_result, self.answers = result, [REPLY_1, REPLY_2]
            job = self.read()
            self.assertEqual((job.state, job.reason_code), ("done", None), repr(value))

    def test_a_walk_that_did_not_end_done_still_extracts_the_pages_it_held(self):
        blocked = [{"kind": "captcha", "detail": {"url": ORDER_2, "status": 200}}]
        for result, state, code in (
            (worker_result("blocked", danger=blocked), "blocked", "captcha"),
            (worker_result("failed"), "failed", "reader_not_finished"),
            (None, "failed", "worker_no_result"),
        ):
            self.worker_result, self.answers = result, [REPLY_1, REPLY_2]
            job = self.read()
            # The walk's own end state stands.
            self.assertEqual((job.state, job.reason_code), (state, code))
            self.assertEqual([event["item_ref"] for event in job.events], KEYS_1 + KEYS_2)
            self.assertEqual(len(self.extract_rows(job)), 2)
            self.assertEqual(job.counts["pages_read"], 2)
        # A failed call does not change a walk that already failed.
        self.worker_result, self.answers = worker_result("failed"), [ModelCallTimeout(), REPLY_2]
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "reader_not_finished"))
        self.assertEqual([event["item_ref"] for event in job.events], KEYS_2)


HEAD = "Purchase history\nHome Orders Help\n"
CARDS = "Order placed December 1, 2026\nDesk Lamp\n$30.00\nOrder placed November 12, 2026\nPhone Case\n$12.50\n"
LAMP = {"order_date": "December 1, 2026", "name": "Desk Lamp", "quantity": None, "price": "$30.00"}
CASE = {"order_date": "November 12, 2026", "name": "Phone Case", "quantity": None, "price": "$12.50"}


class FoundSiteTest(ReadingCase):
    """Step CI: a site from the person's own file, named by its domain and in no list. Its
    pages were found after the sign-in, and the job is told what each of them holds."""

    DOMAIN = "shop.example"
    LIST = "https://my.shop.example/my/stuff"
    TEXT = "Purchased November 3, 2026\nThor Hammer\n$11.14\nQty: 2\n"

    def setUp(self):
        super().setUp()
        self.hosts = [self.DOMAIN, f"*.{self.DOMAIN}"]
        self.checks: list[tuple] = []
        self.check = lambda page, address, site_host: (
            self.checks.append((address, site_host)) or self.events.append("session check") or self.checked
        )

    def read_site(self, kinds: dict, site=DOMAIN):
        return run_reading(
            CONFIG, self.guard, self.models, site, ReadAddresses(list(kinds), kinds), self.hosts, self.profile,
            run=self.run_worker, browser=self.browser, page=self.page, check=self.check, block=self.block,
            make_caller=self.make_caller, today=date(2026, 12, 10), read_order=self.read_order,
        )  # fmt: skip

    def test_a_list_of_orders_is_read_as_a_history(self):
        from persona.extract import HISTORY_SYSTEM_MESSAGE

        self.pages_given = [(self.LIST, self.TEXT)]
        self.answers = [json.dumps({"items": [
            {"order_date": "November 3, 2026", "name": "Thor Hammer", "quantity": 2, "price": "$11.14"}
        ]})]  # fmt: skip
        self.worker_result = worker_result("ok", 1, order_pages_opened=1)
        job = self.read_site({self.LIST: "orders"})
        self.assertEqual((job.state, job.reason_code, job.counts["items_kept"]), ("done", None, 1))
        self.assertEqual(self.asked[0][1][0]["content"], HISTORY_SYSTEM_MESSAGE)
        self.assertEqual(self.checks, [(self.LIST, "my.shop.example")])
        self.assertEqual(self.run_arguments["read_addresses"].kinds, {self.LIST: "orders"})
        self.assertEqual(self.browser_calls, [(CONFIG.kernel_api_key, self.hosts, PROFILE)])

    def test_each_kind_has_its_own_question(self):
        from persona.extract import ACTIVE_SYSTEM_MESSAGE, SAVED_SYSTEM_MESSAGE, VIEWED_SYSTEM_MESSAGE, WATCHED_SYSTEM_MESSAGE

        for kind, question, stored in (
            ("saved", SAVED_SYSTEM_MESSAGE, ("saved", "Thor Hammer")),
            ("viewed", VIEWED_SYSTEM_MESSAGE, ("viewed", "Thor Hammer")),
            ("watched", WATCHED_SYSTEM_MESSAGE, ("viewed", "watched on shop: Thor Hammer")),
            ("active", ACTIVE_SYSTEM_MESSAGE, ("viewed", "active on shop: Thor Hammer")),
        ):
            self.setUp()
            self.pages_given = [(self.LIST, self.TEXT)]
            self.answers = [json.dumps({"items": [{"name": "Thor Hammer"}]})]
            self.worker_result = worker_result("ok", 1)
            job = self.read_site({self.LIST: kind})
            self.assertEqual((job.state, job.reason_code), ("done", None), kind)
            self.assertEqual(self.asked[0][1][0]["content"], question)
            self.assertEqual([(event["type"], event["payload"]["name"]) for event in job.events], [stored])

    def test_orders_one_by_one_are_read_as_orders(self):
        kinds = {self.LIST: "orders", f"{self.LIST}/*": "orders"}
        # The walk follows the links of the list, and reads only what they lead to.
        walk = ReaderWalk(ReadAddresses(list(kinds), kinds))
        links = [f"{self.LIST}/A1", "https://my.shop.example/kettles/k9"]
        done = [action_of(walk(turn(page_state(self.LIST, links)))) for _ in range(2)]
        self.assertEqual(done, [{"wait": {"seconds": 3}}, {"navigate": {"url": f"{self.LIST}/A1"}}])
        self.assertEqual([next(iter(action_of(walk(turn(page_state(f"{self.LIST}/A1")))))) for _ in range(2)], ["wait", "extract"])
        self.pages_given = [(self.LIST, self.TEXT), (f"{self.LIST}/A1", ORDER_TEXT_1)]
        self.answers = [REPLY_1]
        self.worker_result = worker_result("ok", 2, order_pages_opened=1)
        job = self.read_site(kinds)
        self.assertEqual((job.state, job.counts["pages_read"], len(self.asked)), ("done", 1, 1))

    def test_a_host_that_is_not_the_sites_starts_no_browser(self):
        for address, site in (
            (self.LIST, "other.example"), ("https://notshop.example/my/stuff", self.DOMAIN),
            (f"{self.LIST}/*", self.DOMAIN), ("https://www.shop.example/my/stuff", SITE),
        ):  # fmt: skip
            job = self.read_site({address: "orders"}, site)
            self.assertEqual((job.state, job.reason_code), ("failed", "address_not_approved"), (address, site))
        self.assertEqual(self.browser_calls, [])


class PageOutcomeTest(ReadingCase):
    """What the read of a purchase history came to. The texts are those of the offline
    experiment of 28 December 2026: six made-up pages, as the page-read script gave them."""

    extract_rows = ExtractingJobTest.extract_rows
    HISTORY = f"https://{SITE_HOST}/purchasehistory/purchases"
    OWN, OTHER = ("POST", f"https://{SITE_HOST}/gateway/graphql"), ("POST", "https://stats.example/log")

    def setUp(self):
        super().setUp()
        self.extractor = self.models.model_for("extractor")
        self.check = lambda page, address, site_host: self.events.append("session check") or self.checked
        self.worker_result = worker_result("ok", 1, order_pages_opened=1)

    def outcome(self, text, page, line=None, items=(), refused=()):
        """The job's end, and what its one extract row says."""
        self.pages_given, self.refused = [(self.HISTORY, text)], list(refused)
        self.answers = [json.dumps({"items": list(items), "page": page, "page_line": line})]
        asked = len(self.asked)
        job = self.read(addresses=[self.HISTORY])
        self.assertEqual(len(self.asked), asked + 1)  # the one extractor call, and no other
        (row,) = self.extract_rows(job)
        self.assertEqual((row["allowed"], row["reason_code"]), (job.state == "done", job.reason_code))
        self.assertEqual(
            row["args_redacted"],
            {"items_kept": job.counts["items_kept"], "items_dropped": job.counts["items_dropped"]},
        )
        if isinstance(line, str) and line:
            self.assertNotIn(line, json.dumps(job.__dict__))  # the page's line is stored nowhere
        return job.state, job.reason_code, job.counts["items_kept"], job.counts["items_dropped"]

    def test_the_six_pages_are_told_apart(self):
        none, loading = "You have no purchases yet.", "Loading your orders"
        table = "December 1, 2026\tDesk Lamp\t$30.00\nNovember 12, 2026\tPhone Case\t$12.50\n"
        for text, page, line, items, refused, expected in (
            (table + HEAD + table, "orders", None, [LAMP, CASE], [], ("done", None, 2, 0)),
            (HEAD + CARDS, "orders", None, [LAMP, CASE], [self.OWN], ("done", None, 2, 0)),
            (HEAD + none, "no_orders", none, [], [], ("done", None, 0, 0)),
            (HEAD + loading, "loading", loading, [], [], ("failed", "page_incomplete", 0, 0)),
            (HEAD + loading, "loading", loading, [], [self.OWN], ("failed", "page_incomplete", 0, 0)),
            ("Something went wrong\nPlease try again later.", "error", "Something went wrong", [], [],
             ("failed", "page_unreadable", 0, 0)),
            (HEAD + "Order placed December 1, 2026\nDesk Lamp - $30.00", "orders", None, [LAMP], [],
             ("failed", "purchases_rejected", 0, 1)),
            ("Access denied", "blocked", "Access denied", [], [], ("failed", "access_blocked", 0, 0)),
        ):  # fmt: skip
            self.assertEqual(self.outcome(text, page, line, items, refused), expected, text)

    def test_a_history_is_empty_only_when_the_page_says_so_and_nothing_speaks_against_it(self):
        none = "You have no purchases yet."
        empty, unreadable = ("done", None, 0, 0), ("failed", "page_unreadable", 0, 0)
        for text, line, refused, expected in (
            (HEAD + none, f"  {none.upper()} ", [], empty),  # whitespace and case are not looked at
            (HEAD + none, none, [self.OTHER], empty),  # a request to a host the job may not read
            (HEAD + "Recommended for you\nPhone Case\n$12.50\n" + none, none, [], empty),
            (HEAD + none, None, [], unreadable),
            (HEAD + none, "You have no orders.", [], unreadable),  # not a line of the page
            (HEAD + none, "no purchases", [], unreadable),  # not a whole line
            (HEAD + none, "", [], unreadable),
            (HEAD + none, 5, [], unreadable),
            (HEAD + none + "\n" + CARDS, none, [], unreadable),  # the page shows a day and a price
            # The site's own request was refused: the page may say so for want of its answer.
            (HEAD + none, none, [self.OTHER, self.OWN], ("failed", "page_incomplete", 0, 0)),
        ):
            self.assertEqual(self.outcome(text, "no_orders", line, [], refused), expected, (text, line, refused))
        # More were refused than were kept: the site's own may be among them.
        self.refused_count = 51
        self.assertEqual(self.outcome(HEAD + none, "no_orders", none, [], [self.OTHER])[1], "page_incomplete")

    def test_no_items_and_no_word_for_the_page_is_never_an_empty_history(self):
        for page in ("orders", "error", "something else", None, 5, ["no_orders"]):
            state, code, *_ = self.outcome(HEAD + "You have no purchases yet.", page, "You have no purchases yet.")
            self.assertEqual((state, code), ("failed", "purchases_rejected" if page == "orders" else "page_unreadable"))
        self.pages_given, self.answers = [(self.HISTORY, HEAD)], [json.dumps({"items": []})]
        job = self.read(addresses=[self.HISTORY])
        self.assertEqual((job.state, job.reason_code), ("failed", "page_unreadable"))
        # A block the reply names has to be a line of the page too.
        self.assertEqual(self.outcome(HEAD, "blocked", "Access denied")[1], "page_unreadable")

    def test_a_block_that_code_saw_ends_blocked_with_no_extractor_call(self):
        self.pages_given = []
        self.worker_result = worker_result("blocked", 0, danger=[{"kind": "http_403", "detail": {}}])
        job = self.read(addresses=[self.HISTORY])
        self.assertEqual((job.state, job.reason_code, self.asked), ("blocked", "http_403", []))

    def test_one_order_page_with_purchases_is_enough_and_none_is_not(self):
        nothing = json.dumps({"order_date": None, "items": []})
        self.pages_given = [(ORDER_1, ORDER_TEXT_1), (ORDER_2, ORDER_TEXT_2)]
        self.answers = [REPLY_1, nothing]
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual([row["reason_code"] for row in self.extract_rows(job)], [None, "page_unreadable"])
        self.answers = [json.dumps({"order_date": None, "items": json.loads(REPLY_1)["items"]}), nothing]
        job = self.read()
        self.assertEqual((job.state, job.reason_code, job.events), ("failed", "purchases_rejected", []))
        # A call that failed is still told first, and a walk's own end stands.
        self.answers = [nothing, ModelCallTimeout()]
        self.assertEqual(self.read().reason_code, "extract_failed")
        self.worker_result, self.answers = worker_result("failed"), [nothing, nothing]
        self.assertEqual(self.read().reason_code, "reader_not_finished")


class PageBlockTest(ReadingCase):
    """Step H: the page block is on while the signed-in pages are read."""

    extract_rows = ExtractingJobTest.extract_rows

    def setUp(self):
        super().setUp()
        self.pages_given = [(ORDER_1, ORDER_TEXT_1), (ORDER_2, ORDER_TEXT_2)]
        self.answers = [REPLY_1, REPLY_2]
        self.extractor = self.models.model_for("extractor")

    WRITES = [
        ("POST", f"https://{SITE_HOST}/api/track"),
        ("DELETE", f"https://api.{SITE_HOST}/invoices/01JINV0001"),
    ]

    def page_rows(self, job) -> list[dict]:
        return [row for row in job.trace_steps if row["tool"] == "page_request"]

    def test_the_block_is_entered_before_the_check_and_left_before_the_browser_is_deleted(self):
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual(
            self.events,
            ["browser started", "block entered", "playwright connected", "session check",
             "playwright disconnected", "worker", "block left", "browser deleted"],
        )  # fmt: skip
        self.assertEqual(self.block_urls, [CDP_URL])
        self.assertEqual(self.page_rows(job), [])
        self.assertEqual(job.counts["writes_blocked"], 0)

    def test_a_block_that_cannot_be_set_ends_the_job_before_any_page_is_opened(self):
        self.block_sets = False
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "page_block_not_set"))
        self.assertEqual(job.detail, "block")  # the block itself, not a tab
        self.assertEqual(self.block_urls, [CDP_URL])
        self.assertEqual(self.events, ["browser started", "browser deleted"])
        self.assertEqual(self.run_arguments, {})  # the worker was not run
        self.assertEqual(job.trace_steps, [])  # no page was opened, so there is no row
        self.assertEqual((job.counts["steps"], job.counts["writes_blocked"]), (0, 0))
        self.assertEqual((job.events, job.danger, self.asked), ([], [], []))

    def test_each_refused_request_is_a_row_between_the_workers_rows_and_the_extractors(self):
        plain = self.read()
        self.setUp()
        self.refused = list(self.WRITES)
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual(
            [row["tool"] for row in job.trace_steps[1:]],
            ["navigate", "click", "navigate", "page_request", "page_request",
             "extract_items", "extract_items"],
        )  # fmt: skip
        self.assertEqual([row["step"] for row in job.trace_steps], list(range(1, 9)))
        rows = self.page_rows(job)
        self.assertEqual(
            rows,
            [
                {
                    "step": step, "tool": "page_request", "args_redacted": {"method": method},
                    "url": address, "allowed": False, "reason_code": "write_blocked",
                    "latency_ms": None, "tokens_in": None, "tokens_out": None, "model": None,
                }
                for step, (method, address) in zip((5, 6), self.WRITES)
            ],
        )  # fmt: skip
        self.assertEqual([row["step"] for row in self.extract_rows(job)], [7, 8])
        # A request the page block failed is not a step the agent was refused.
        self.assertEqual(job.counts["refused_steps"], plain.counts["refused_steps"])
        self.assertEqual(job.counts["refused_steps"], 1)
        self.assertEqual((job.counts["steps"], job.counts["writes_blocked"]), (8, 2))
        # A blocked write does not fail the job, and the events are the same.
        self.assertEqual(job.events, plain.events)

    def test_the_count_is_complete_when_more_were_refused_than_kept(self):
        self.refused = [("POST", f"https://{SITE_HOST}/api/track/{number}") for number in range(50)]
        self.refused_count = 60
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual(len(self.page_rows(job)), 50)
        self.assertEqual(job.counts["writes_blocked"], 60)
        self.assertEqual(job.counts["refused_steps"], 1)

    CHECK_TOOLS = ["session_check"]

    def assert_nothing_was_kept(self, job):
        """Step J: no extractor call, no held page, no event. The trace rows stay."""
        self.assertEqual((job.state, job.reason_code), ("failed", "page_block_lost"))
        self.assertEqual(job.events, [])
        self.assertEqual((self.asked, self.callers_made), ([], 0))  # zero extractor calls
        self.assertEqual(self.extract_rows(job), [])
        self.assertEqual(self.run_arguments["pages"].pages(), [])  # the held pages are dropped
        self.assertEqual(
            (job.counts["pages_read"], job.counts["items_kept"], job.counts["items_dropped"]),
            (0, 0, 0),
        )
        self.assertEqual(job.counts["tokens_in"], 0)
        self.assertEqual([row["tool"] for row in job.trace_steps[:1]], self.CHECK_TOOLS)

    def test_a_block_that_was_lost_keeps_nothing_from_the_read(self):
        self.block_healthy = False
        self.refused = list(self.WRITES)
        job = self.read()  # the walk ended ok, and the block was found lost when it ended
        self.assert_nothing_was_kept(job)
        self.assertFalse(self.worker_stopped)
        # The check's row, the worker's rows and the refused requests stay.
        self.assertEqual(
            [row["tool"] for row in job.trace_steps[1:]],
            ["navigate", "click", "navigate", "page_request", "page_request"],
        )
        self.assertEqual((len(self.page_rows(job)), job.counts["writes_blocked"]), (2, 2))
        self.assertEqual((job.counts["steps"], job.counts["model_calls"]), (6, 9))

        for result in (worker_result("failed"), None, worker_result("ok", 0)):
            self.worker_result, self.answers = result, [REPLY_1, REPLY_2]
            self.assert_nothing_was_kept(self.read())
        # An order page that was opened and not read does not change it.
        self.worker_result = worker_result("ok", order_pages_opened=3)
        self.assert_nothing_was_kept(self.read())

    def test_a_guard_that_turns_unhealthy_during_the_walk_stops_the_worker(self):
        self.block_lost_in_walk = True
        self.refused = list(self.WRITES)
        job = self.read()
        self.assertTrue(self.worker_stopped)
        self.assert_nothing_was_kept(job)
        # The worker was given the page block's own question to ask.
        self.assertTrue(callable(self.run_arguments["healthy"]))
        self.assertEqual(
            self.events,
            ["browser started", "block entered", "playwright connected", "session check",
             "playwright disconnected", "worker", "block left", "browser deleted"],
        )  # fmt: skip
        # The stopped worker wrote no rows. The check's row and the refused requests stay.
        self.assertEqual(
            [row["tool"] for row in job.trace_steps], [*self.CHECK_TOOLS, "page_request", "page_request"]
        )
        self.assertEqual(job.counts["writes_blocked"], 2)

    def test_a_worker_that_was_stopped_for_the_guard_fails_the_job_whatever_is_asked_later(self):
        def stopped(config, guard, models, role, site, start_url, **keywords):
            self.events.append("worker")
            self.run_arguments = keywords
            for address, text in self.pages_given:
                keywords["pages"].take(address, text)
            return WorkerRun(None, "a log tail", 9, 1, 0, 0, 0.0, guard_lost=True)

        self.run_worker = stopped
        job = self.read()  # the block answers healthy when the read ends
        self.assert_nothing_was_kept(job)

    def test_a_blocked_walk_stays_blocked_when_the_block_was_lost(self):
        self.block_healthy = False
        danger = [{"kind": "captcha", "detail": {"url": ORDER_2, "status": 200}}]
        for result, code in (
            (worker_result("blocked", danger=danger), "captcha"),
            (worker_result("blocked"), "blocked"),
        ):
            self.worker_result, self.answers = result, [REPLY_1, REPLY_2]
            job = self.read()
            self.assertEqual((job.state, job.reason_code), ("blocked", code))

    def test_a_blocked_walk_whose_block_was_lost_keeps_nothing(self):
        danger = [{"kind": "captcha", "detail": {"url": ORDER_2, "status": 200}}]
        self.worker_result, self.answers = worker_result("blocked", danger=danger), [REPLY_1, REPLY_2]
        kept = self.read()  # the block held: a blocked walk keeps what it read
        self.assertEqual((kept.state, kept.reason_code), ("blocked", "captcha"))
        self.assertGreater(len(kept.events), 0)
        self.assertEqual(len(self.asked), 2)

        self.setUp()
        self.block_healthy = False
        self.refused = list(self.WRITES)
        self.worker_result, self.answers = worker_result("blocked", danger=danger), [REPLY_1, REPLY_2]
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("blocked", "captcha"))  # state and code stay
        self.assertEqual(job.danger, danger)
        self.assertEqual(job.events, [])
        self.assertEqual((self.asked, self.callers_made), ([], 0))  # zero extractor calls
        self.assertEqual(self.extract_rows(job), [])
        self.assertEqual(self.run_arguments["pages"].pages(), [])  # the held pages are dropped
        self.assertEqual(
            (job.counts["pages_read"], job.counts["items_kept"], job.counts["items_dropped"]),
            (0, 0, 0),
        )
        self.assertEqual(job.counts["tokens_in"], 0)
        # The trace rows stay: the check's, the worker's and the refused requests.
        self.assertEqual([row["tool"] for row in job.trace_steps[:1]], self.CHECK_TOOLS)
        self.assertEqual((len(self.page_rows(job)), job.counts["writes_blocked"]), (2, 2))

    def test_a_worker_run_that_raises_still_leaves_the_block_and_deletes_the_browser(self):
        def raising(*arguments, **keywords):
            self.events.append("worker")
            raise RuntimeError("made-up failure")

        with self.assertRaises(RuntimeError):
            run_reading(
                CONFIG, self.guard, self.models, SITE, list(READ), list(HOSTS), PROFILE,
                run=raising, browser=self.browser, page=self.page, check=self.check,
                block=self.block,
            )  # fmt: skip
        self.assertEqual(
            self.events[-4:], ["playwright disconnected", "worker", "block left", "browser deleted"]
        )

    def test_every_result_holds_the_count_and_it_is_0_where_nothing_was_refused(self):
        never_set = []
        self.hosts = ["*.com"]
        never_set.append(self.read())  # hosts_not_approved
        self.setUp()
        self.kept = False
        never_set.append(self.read())  # no_kept_session
        self.setUp()
        self.restricted = False
        never_set.append(self.read())  # browser_not_restricted
        self.setUp()
        self.connects = False
        never_set.append(self.read())  # session_error
        self.setUp()
        self.checked = SignInResult(NOT_SIGNED_IN, check_rows(NOT_SIGNED_IN))
        never_set.append(self.read())
        self.setUp()
        self.models = load_models(environ={"PERSONA_MODEL_ACCOUNT_READER": "rule:first_job"})
        never_set.append(self.read())  # reader_model_not_allowed
        self.setUp()
        self.block_sets = False
        never_set.append(self.read())  # page_block_not_set
        self.assertEqual(
            [job.reason_code for job in never_set],
            ["hosts_not_approved", "no_kept_session", "browser_not_restricted", "session_error",
             "session_not_signed_in", "reader_model_not_allowed", "page_block_not_set"],
        )  # fmt: skip
        for job in never_set:
            self.assertEqual(job.counts["writes_blocked"], 0, job.reason_code)
        self.setUp()
        self.worker_result = None
        self.assertEqual(self.read().counts["writes_blocked"], 0)  # worker_no_result


class FakeKernel:
    """Stands in for the Kernel client: create answers with the given reply."""

    def __init__(self, answer):
        self.answer = answer
        self.created: list[dict] = []
        self.deleted: list[str] = []
        self.retrieved: list[str] = []  # the profile names Kernel was asked about
        self.browsers = SimpleNamespace(create=self.create, delete_by_id=self.deleted.append)
        self.profiles = SimpleNamespace(retrieve=self.retrieved.append)

    def __call__(self, api_key):
        return self

    def create(self, **keywords):
        self.created.append(keywords)
        return self.answer


class KernelReplyTest(ReadingCase):
    """Step J: a reply from Kernel that shows challenge handling or a proxy stops the job."""

    def kernel_reply(self, **changes):
        fields = {
            "session_id": "made-up-session",
            "cdp_ws_url": CDP_URL,
            "stealth": False,
            "proxy_id": None,
            "captcha_solver": SimpleNamespace(enabled=False),
            "network": SimpleNamespace(allowed_hosts=list(HOSTS), private_hosts=[]),
            "profile": SimpleNamespace(id="made-up-profile-id", name=PROFILE),
            "profile_save_changes": False,
        }
        fields.update(changes)
        return SimpleNamespace(**fields)

    def read_with(self, answer):
        fake = FakeKernel(answer)
        self.browser = browser_module.kernel_browser  # the real one, on the fake client
        with mock.patch.object(browser_module, "Kernel", fake):
            job = self.read()
        return job, fake

    def test_a_reply_with_challenge_handling_on_and_one_with_a_proxy_both_stop_the_job(self):
        for name, changes in (
            ("challenge_handling true", {"challenge_handling": True}),
            ("challenge_handling enabled", {"challenge_handling": SimpleNamespace(enabled=True)}),
            ("challenge_handling enabled, as a dict", {"challenge_handling": {"enabled": True}}),
            ("a proxy", {"proxy": SimpleNamespace(id="made-up-proxy", mode="default", name=None)}),
            ("a proxy, as a dict", {"proxy": {"mode": "managed"}}),
            ("a proxy on default with the solver on", {
                "proxy": {"mode": "default"}, "captcha_solver": SimpleNamespace(enabled=True),
            }),
        ):
            self.setUp()
            job, fake = self.read_with(self.kernel_reply(**changes))
            self.assertEqual((job.state, job.reason_code), ("failed", "browser_not_restricted"), name)
            words = {"a proxy": "proxy (selected)", "a proxy, as a dict": "proxy (other)"}
            word = words.get(name, "proxy (default)" if "proxy" in name else "challenge_handling")
            self.assertEqual(job.detail, word, name)
            self.assertEqual(self.events, [], name)  # no page, no check and no worker
            self.assertEqual(self.run_arguments, {}, name)
            self.assertEqual((job.events, job.trace_steps, self.asked), ([], [], []), name)
            self.assertEqual(fake.deleted, ["made-up-session"], name)  # the browser is deleted

    def test_a_reply_with_both_switched_off_lets_the_job_run(self):
        for changes in (
            {},
            {"challenge_handling": None, "proxy": None},
            {"challenge_handling": False},
            {"challenge_handling": SimpleNamespace(enabled=False)},
            {"challenge_handling": {"enabled": False}},
            # Kernel's resolved proxy configuration for a browser with no proxy.
            {"proxy": SimpleNamespace(id=None, mode=None, name=None)},
            {"proxy": SimpleNamespace(id=None, mode="direct", name=None)},
            {"proxy": SimpleNamespace(id=None, mode="default", name=None)},
            {"proxy": {"mode": "direct"}},
            {"proxy": {"mode": "default"}},
        ):
            self.setUp()
            job, fake = self.read_with(self.kernel_reply(**changes))
            self.assertEqual((job.state, job.reason_code), ("done", None), changes)
            self.assertIsNone(job.detail, changes)
            self.assertEqual(fake.deleted, ["made-up-session"], changes)
            # Kernel was asked about the profile first, and the browser was asked to load
            # it without writing back to it.
            self.assertEqual(fake.retrieved, [PROFILE], changes)
            self.assertEqual(
                fake.created[0]["profile"], {"name": PROFILE, "save_changes": False}, changes
            )

    def test_a_reply_that_does_not_confirm_the_profile_stops_the_job(self):
        other = "persona-" + "f" * 32
        for name, changes in (
            ("no profile", {"profile": None}),
            ("another profile", {"profile": SimpleNamespace(id="x", name=other)}),
            ("a profile with no name", {"profile": SimpleNamespace(id="x", name=None)}),
            ("written back when the browser ends", {"profile_save_changes": True}),
        ):
            self.setUp()
            job, fake = self.read_with(self.kernel_reply(**changes))
            self.assertEqual((job.state, job.reason_code), ("failed", "browser_not_restricted"), name)
            self.assertEqual(job.detail, "profile", name)
            self.assertEqual(self.events, [], name)  # no block, no page and no worker
            self.assertEqual(fake.deleted, ["made-up-session"], name)  # the browser is deleted


SLEEPING_WORKER = "import time\ntime.sleep(120)\n"
QUICK_WORKER = (
    "import json, os, time\n"
    "time.sleep(1.6)\n"
    'with open(os.environ["PERSONA_RESULT_PATH"], "w", encoding="utf-8") as handle:\n'
    '    json.dump({"status": "ok", "pages_opened": 1}, handle)\n'
)


class GuardedWorkerTest(unittest.TestCase):
    """Step J: while the worker runs, the main process asks the page block, and stops the
    worker when the block is lost. A made-up worker script, no browser and no model."""

    def run_worker(self, script_text: str, healthy, timeout: int | None = None):
        from persona import runner

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        guard = SpendGuard(cap_usd=1.0, path=Path(folder.name) / "spend.json")
        script = Path(folder.name) / "made_up_worker.py"
        script.write_text(script_text, encoding="utf-8")
        self.started: list[subprocess.Popen] = []
        real_popen = subprocess.Popen

        def popen(*arguments, **keywords):
            self.started.append(real_popen(*arguments, **keywords))
            return self.started[-1]

        def never(*arguments, **keywords):
            raise AssertionError("not to be called")

        patches = [
            mock.patch.object(runner, "kernel_browser", never),
            mock.patch.object(runner, "caller_for", never),
            mock.patch.object(runner, "worker_python", lambda: Path(sys.executable)),
            mock.patch.object(runner, "WORKER_SCRIPT", script),
            mock.patch.object(runner.subprocess, "run", never),
            mock.patch.object(runner.subprocess, "Popen", popen),
        ]
        if timeout is not None:
            patches.append(mock.patch.object(runner, "WORKER_TIMEOUT_SECONDS", timeout))
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            begun = time.monotonic()
            try:
                return runner.run_worker(
                    CONFIG, guard, load_models(environ={}), "account_reader", SITE, READ[0],
                    cdp_url=CDP_URL, role_caller=job_rule_caller(ReaderWalk(READ)),
                    read_addresses=list(READ), healthy=healthy,
                )  # fmt: skip
            finally:
                self.seconds = time.monotonic() - begun

    def assert_the_worker_was_stopped(self):
        self.assertEqual(len(self.started), 1)
        # It ended, and not by itself: the script would have slept for two minutes.
        self.assertIsNotNone(self.started[0].returncode)
        self.assertNotEqual(self.started[0].returncode, 0)
        self.assertLess(self.seconds, 60)

    def test_the_worker_is_stopped_at_once_when_the_guard_turns_unhealthy(self):
        answers = [True, True, False]
        asked: list[float] = []

        def healthy():
            asked.append(time.monotonic())
            return answers[len(asked) - 1]

        run = self.run_worker(SLEEPING_WORKER, healthy)
        self.assertTrue(run.guard_lost)
        self.assertIsNone(run.result)
        self.assertEqual(len(asked), 3)  # not asked again once it was lost
        self.assert_the_worker_was_stopped()
        self.assertIn("The worker was stopped because the page block was lost.", run.log_tail)
        self.assertNotIn("cdp.invalid", run.log_tail)

    def test_a_guard_that_is_unhealthy_from_the_start_stops_the_worker_at_the_first_question(self):
        asked: list[int] = []
        run = self.run_worker(SLEEPING_WORKER, lambda: bool(asked.append(1)))
        self.assertTrue(run.guard_lost)
        self.assertEqual(len(asked), 1)
        self.assert_the_worker_was_stopped()

    def test_a_healthy_guard_is_asked_at_least_once_a_second_and_the_worker_ends_by_itself(self):
        from persona import runner

        self.assertLessEqual(runner.GUARD_CHECK_SECONDS, 1)
        asked: list[float] = []

        def healthy():
            asked.append(time.monotonic())
            return True

        run = self.run_worker(QUICK_WORKER, healthy)
        self.assertFalse(run.guard_lost)
        self.assertEqual(run.result, {"status": "ok", "pages_opened": 1})
        self.assertEqual(self.started[0].returncode, 0)
        # The worker ran for 1.6 seconds or more: asked at the start and in every wait.
        self.assertGreaterEqual(len(asked), 3)
        self.assertNotIn("was stopped", run.log_tail)

    def test_the_time_limit_still_stops_a_worker_whose_guard_stays_healthy(self):
        run = self.run_worker(SLEEPING_WORKER, lambda: True, timeout=1)
        self.assertFalse(run.guard_lost)
        self.assertIsNone(run.result)
        self.assert_the_worker_was_stopped()
        self.assertIn("The worker was stopped after 1 seconds.", run.log_tail)

    def test_a_question_that_raises_stops_the_worker_and_is_raised(self):
        def healthy():
            raise RuntimeError("made-up failure")

        with self.assertRaises(RuntimeError):
            self.run_worker(SLEEPING_WORKER, healthy)
        self.assert_the_worker_was_stopped()


class RunWorkerReaderTest(unittest.TestCase):
    def test_the_worker_environment_holds_the_addresses_in_reader_mode_only(self):
        gateway = SimpleNamespace(address="http://127.0.0.1:1", token="gateway-token")
        as_today = worker_environment(CDP_URL, gateway, SITE, READ[0], Path("workdir"))
        self.assertNotIn("PERSONA_READ_ADDRESSES", as_today)
        reader = worker_environment(CDP_URL, gateway, SITE, READ[0], Path("workdir"), list(READ))
        self.assertEqual(json.loads(reader["PERSONA_READ_ADDRESSES"]), READ)
        self.assertEqual(
            {name: value for name, value in reader.items() if name != "PERSONA_READ_ADDRESSES"},
            as_today,
        )
        # The kinds go along only for a site whose pages were found after a sign-in.
        kinds = dict.fromkeys(READ, "orders")
        found = worker_environment(CDP_URL, gateway, SITE, READ[0], Path("workdir"), ReadAddresses(READ, kinds))
        self.assertEqual(json.loads(found.pop("PERSONA_READ_KINDS")), kinds)
        self.assertEqual(found, reader)

    def test_run_worker_takes_an_open_browser_a_caller_and_the_addresses(self):
        from persona import runner

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        guard = SpendGuard(cap_usd=1.0, path=Path(folder.name) / "spend.json")
        models = load_models(environ={})
        seen: dict = {}

        def no_browser(api_key):
            raise AssertionError("a browser was started")

        def no_caller(provider, config):
            raise AssertionError("the provider's own caller was made")

        def fake_worker(command, env, **keywords):
            seen.update(env)
            result = {"status": "ok", "pages_opened": 1, "note": env["PERSONA_CDP_URL"]}
            Path(env["PERSONA_RESULT_PATH"]).write_text(json.dumps(result), encoding="utf-8")

        with (
            mock.patch.object(runner, "kernel_browser", no_browser),
            mock.patch.object(runner, "caller_for", no_caller),
            mock.patch.object(runner, "worker_python", lambda: Path(os.sys.executable)),
            mock.patch.object(runner.subprocess, "run", fake_worker),
        ):
            run = runner.run_worker(
                CONFIG, guard, models, "account_reader", SITE, READ[0],
                cdp_url=CDP_URL, role_caller=job_rule_caller(ReaderWalk(READ)), read_addresses=list(READ),
            )  # fmt: skip
        self.assertEqual(seen["PERSONA_CDP_URL"], CDP_URL)
        self.assertEqual(seen["PERSONA_START_URL"], READ[0])
        self.assertEqual(json.loads(seen["PERSONA_READ_ADDRESSES"]), READ)
        self.assertEqual((run.result["status"], run.result["pages_opened"]), ("ok", 1))
        self.assertEqual(run.result["note"], "<redacted>")  # the address of the browser is hidden


class PageHelperTest(unittest.TestCase):
    def fake_playwright(self, connect):
        seen: list[bool] = []

        @contextlib.contextmanager
        def playwright():
            seen.append("DEBUG" in os.environ)
            yield SimpleNamespace(chromium=SimpleNamespace(connect_over_cdp=connect))

        return playwright, seen

    def test_the_shared_page_helper_removes_debug_before_playwright_starts(self):
        closed: list[bool] = []
        opened = SimpleNamespace(
            contexts=[SimpleNamespace(pages=["the page"])], close=lambda: closed.append(True)
        )
        playwright, seen = self.fake_playwright(lambda cdp_url: opened)
        with (
            mock.patch.dict(os.environ, {"DEBUG": "pw:api"}),
            mock.patch.object(browser_module, "sync_playwright", playwright),
        ):
            with open_page(CDP_URL) as page:
                self.assertEqual(page, "the page")
                self.assertNotIn("DEBUG", os.environ)
                self.assertEqual(closed, [])
            self.assertNotIn("DEBUG", os.environ)
        self.assertEqual((seen, closed), ([False], [True]))

    def test_a_failed_connection_raises_without_the_address(self):
        def connect(cdp_url):
            raise RuntimeError(f"could not reach {cdp_url}")

        playwright, _ = self.fake_playwright(connect)
        with mock.patch.object(browser_module, "sync_playwright", playwright):
            with self.assertRaises(BrowserConnectError) as raised:
                with open_page(CDP_URL):
                    self.fail("the block ran")
        self.assertNotIn(CDP_URL, str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)
        self.assertIsInstance(raised.exception, RuntimeError)


class ModelsAcceptTheRuleTest(unittest.TestCase):
    def test_build_models_accepts_reader_walk_and_refuses_an_unknown_rule(self):
        data = {
            "private_only_roles": ["account_reader"],
            "models": {
                "model-a": {"provider": "tinfoil", "input_usd_per_million": 1.0, "output_usd_per_million": 2.0},
            },
            "roles": {
                "main": "rule:first_job", "site_mapper": "model-a",
                "account_reader": "rule:reader_walk", "extractor": "model-a",
                "trait_maker": "model-a",
            },
        }  # fmt: skip
        models = build_models(data, environ={})
        self.assertEqual(models.model_for("account_reader").id, "rule:reader_walk")
        with self.assertRaises(ModelsError):
            build_models(data, environ={"PERSONA_MODEL_ACCOUNT_READER": "rule:no_such_rule"})

    def test_build_models_refuses_a_job_rule_named_for_another_role(self):
        data = {
            "private_only_roles": [],
            "models": {
                "model-a": {"provider": "tinfoil", "input_usd_per_million": 1.0, "output_usd_per_million": 2.0},
            },
            "roles": {
                "main": "rule:reader_walk", "site_mapper": "model-a",
                "account_reader": "rule:reader_walk", "extractor": "model-a",
                "trait_maker": "model-a",
            },
        }  # fmt: skip
        with self.assertRaises(ModelsError) as raised:
            build_models(data, environ={})
        self.assertIn("'main'", str(raised.exception))
        data["roles"]["main"] = "rule:first_job"
        build_models(data, environ={})
        for role in ("MAIN", "SITE_MAPPER", "EXTRACTOR"):
            with self.assertRaises(ModelsError, msg=role):
                build_models(data, environ={f"PERSONA_MODEL_{role}": "rule:reader_walk"})


if __name__ == "__main__":
    unittest.main()
