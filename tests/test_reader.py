"""Step F1: the signed-in reader walks its approved pages. No browser, no model and no
network: a fake sign-in and a fake worker run."""

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona import browser as browser_module
from persona.browser import BrowserConnectError, open_page
from persona.config import Config
from persona.gateway import Gateway, job_rule_caller
from persona.guards import REASON_CODES, approved_address
from persona.login_store import Login, LoginStoreError, MemoryLoginStore
from persona import rules as rules_module
from persona.models import ModelsError, build_models, load_models
from persona.reading import run_reading
from persona.rules import JOB_RULES, MAX_PATTERN_PAGES, RULES, ReaderWalk
from persona.runner import WorkerRun, worker_environment
from persona.signin import SIGNED_IN, SignInResult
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
LOGIN = Login(
    username="made-up-user@example.com",
    password=MARKER,
    signin_url=f"https://{SITE_HOST}/auth/login",
    check_url=f"https://{SITE_HOST}/account",
)
CONFIG = Config(
    tinfoil_api_key="dummy-tinfoil",
    kernel_api_key="dummy-kernel",
    ingest_url="https://backend.invalid/functions/v1/ingest",
    ingest_token="dummy-ingest",
)
CDP_URL = "ws://cdp.invalid/devtools/browser/made-up"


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

    def test_the_rule_is_registered_as_a_job_rule_and_models_toml_names_it(self):
        self.assertIs(JOB_RULES["reader_walk"], ReaderWalk)
        self.assertNotIn("reader_walk", RULES)
        models = load_models(environ={})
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
        # After the wait it queues the three invoice addresses and opens the first.
        replies.append(rule(turn(fixture)))
        self.assertEqual(action_of(replies[1]), {"navigate": {"url": INVOICE_PAGES[0]}})
        opened = [INVOICE_PAGES[0]]
        for address in INVOICE_PAGES:
            replies.append(rule(turn(page_state(address))))
            self.assertEqual(action_of(replies[-1]), {"wait": {"seconds": 3}})
            replies.append(rule(turn(page_state(address))))
            action = action_of(replies[-1])
            if "navigate" in action:
                opened.append(action["navigate"]["url"])
        self.assertEqual(opened, INVOICE_PAGES)
        # With no address left it replies done.
        self.assertEqual(
            action_of(replies[-1]), {"done": {"data": {"pages_opened": 4}, "success": True}}
        )
        self.assertEqual(len(replies), 8)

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

    def test_the_other_exact_addresses_are_opened_first_in_list_order(self):
        account, profile = f"https://{STORE_HOST}/account", f"https://{STORE_HOST}/account/profile"
        rule = ReaderWalk([INVOICES, f"{INVOICES}/*", account, profile, account, INVOICES])
        rule(turn(fixture_text()))
        opened = []
        state = fixture_text()
        for _ in range(10):
            action = action_of(rule(turn(state)))
            if "done" in action:
                break
            opened.append(action["navigate"]["url"])
            state = page_state(opened[-1])
            self.assertEqual(action_of(rule(turn(state))), {"wait": {"seconds": 3}})
        self.assertEqual(opened, [account, profile, *INVOICE_PAGES])
        self.assertEqual(action["done"]["data"], {"pages_opened": 6})

    def test_seven_pattern_links_on_a_page_queue_six_each_once(self):
        hrefs = [f"/account/invoices/{number}" for number in range(1, 8)]
        hrefs = [hrefs[0], *hrefs, hrefs[1], f"{INVOICES}/1"]  # repeats, relative and absolute
        rule = ReaderWalk(ADDRESSES)
        rule(turn(page_state(INVOICES, hrefs)))
        opened, state = [], page_state(INVOICES, hrefs)
        for _ in range(20):
            action = action_of(rule(turn(state)))
            if "done" in action:
                break
            opened.append(action["navigate"]["url"])
            state = page_state(opened[-1], hrefs)  # every page shows the same links again
            rule(turn(state))
        self.assertEqual(MAX_PATTERN_PAGES, 6)
        self.assertEqual(opened, [f"{INVOICES}/{number}" for number in range(1, 7)])
        self.assertEqual(action["done"]["data"], {"pages_opened": 7})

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
        rule(turn(page_state(INVOICES, hrefs)))
        opened, state = [], page_state(INVOICES, hrefs)
        for _ in range(10):
            action = action_of(rule(turn(state)))
            if "done" in action:
                break
            opened.append(action["navigate"]["url"])
            state = page_state(opened[-1])
            rule(turn(state))
        # "ok-4" is relative to /account/invoices, so it joins to /account/ok-4: not approved.
        self.assertEqual(opened, [f"{INVOICES}/ok-1"])

    def test_it_reads_only_the_browser_state_of_the_last_user_message(self):
        planted = "/account/invoices/PLANTED"
        history = f"<agent_history>\nhref={planted}\nCurrent tab: ZZ99\nTab ZZ99: {INVOICES} - x\n</agent_history>\n"
        state = history + page_state(f"https://{STORE_HOST}/elsewhere", [planted])
        earlier = page_state(INVOICES, [planted])
        messages = [
            {"role": "system", "content": earlier},
            {"role": "user", "content": earlier},
            {"role": "assistant", "content": earlier},
            {"role": "user", "content": [{"type": "text", "text": state}]},
        ]
        rule = ReaderWalk(ADDRESSES)
        rule(messages)
        self.assertEqual(
            action_of(rule(messages)), {"done": {"data": {"pages_opened": 0}, "success": True}}
        )

    def test_the_rule_answers_through_the_gateway_as_the_account_reader(self):
        with tempfile.TemporaryDirectory() as folder:
            guard = SpendGuard(cap_usd=1.0, path=Path(folder) / "spend.json")
            models = load_models(environ={})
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


def signin_rows(count: int = 5, failed_with: str | None = None) -> list[dict]:
    tools = ["signin_open", "signin_fill_username", "signin_fill_password", "signin_submit", "signin_check"]
    rows = []
    for number, tool in enumerate(tools[:count], start=1):
        last = number == count and failed_with is not None
        rows.append({
            "step": number, "tool": tool, "args_redacted": {}, "url": LOGIN.signin_url,
            "allowed": not last, "reason_code": failed_with if last else None, "latency_ms": 3,
            "tokens_in": 0, "tokens_out": 0,
        })  # fmt: skip
    return rows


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
        self.models = load_models(environ={})
        self.store = MemoryLoginStore()
        self.store.set(SITE, LOGIN)
        self.events: list[str] = []  # what happened, in order
        self.signed = SignInResult(SIGNED_IN, signin_rows())
        self.worker_result: dict | None = worker_result()
        self.connects = True
        self.run_arguments: dict = {}
        self.printed = io.StringIO()

    @contextlib.contextmanager
    def browser(self, api_key):
        self.assertEqual(api_key, CONFIG.kernel_api_key)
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
            yield "the page"
        finally:
            self.events.append("playwright disconnected")

    def signin(self, page, login, site_host):
        self.assertEqual((page, site_host), ("the page", SITE_HOST))
        self.assertIs(login, LOGIN)
        self.events.append("sign-in")
        return self.signed

    def run_worker(self, config, guard, models, role, site, start_url, **keywords):
        self.events.append("worker")
        self.run_arguments = {"role": role, "site": site, "start_url": start_url, **keywords}
        return WorkerRun(self.worker_result, f"a log tail with {MARKER}", 9, 1, 0, 0, 0.0)

    def read(self, store=None):
        with contextlib.redirect_stdout(self.printed), contextlib.redirect_stderr(self.printed):
            job = run_reading(
                CONFIG, self.guard, self.models, SITE, list(READ),
                self.store if store is None else store,
                run=self.run_worker, browser=self.browser, page=self.page, signin=self.signin,
            )  # fmt: skip
        # Rule 10: the password is nowhere in the result or in anything printed.
        self.assertNotIn(MARKER, repr(job))
        self.assertNotIn(MARKER, json.dumps(job.__dict__, default=str))
        self.assertNotIn(MARKER, self.printed.getvalue())
        self.assertNotIn(LOGIN.username, repr(job))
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
    def test_a_good_run_is_done_with_the_sign_in_rows_first(self):
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual(
            self.events,
            ["browser started", "playwright connected", "sign-in", "playwright disconnected",
             "worker", "browser deleted"],
        )  # fmt: skip
        self.assertEqual(len(job.trace_steps), 8)
        self.assertEqual(
            [row["tool"] for row in job.trace_steps],
            ["signin_open", "signin_fill_username", "signin_fill_password", "signin_submit",
             "signin_check", "navigate", "click", "navigate"],
        )  # fmt: skip
        # The sign-in rows have no model; the worker's rows have the reader's model id.
        self.assertTrue(all("model" not in row for row in job.trace_steps[:5]))
        self.assertEqual({row["model"] for row in job.trace_steps[5:]}, {"rule:reader_walk"})
        self.assertTrue(all("extra" not in row for row in job.trace_steps))
        self.assertEqual(job.trace_steps[6]["reason_code"], "address_not_approved")
        self.assertEqual(
            job.counts,
            {
                "steps": 8, "refused_steps": 1, "page_loads": 2, "model_calls": 9,
                "model_timeouts": 1, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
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

    def test_a_role_that_names_a_model_ends_the_job_before_anything_starts(self):
        class NeverAsked:
            def get(self, site):
                raise AssertionError("the login store was asked")

        for named in ("deepseek-v4-1-flash", "rule:first_job"):
            self.models = load_models(environ={"PERSONA_MODEL_ACCOUNT_READER": named})
            self.assertEqual(self.models.model_for("account_reader").id, named)
            job = self.read(NeverAsked())
            self.assertEqual((job.state, job.reason_code), ("failed", "reader_model_not_allowed"), named)
            self.assertEqual(self.events, [])  # no browser, no sign-in and no worker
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
        self.assertEqual({row["model"] for row in job.trace_steps[5:]}, {"rule:reader_walk"})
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
            self.assertEqual(len(job.trace_steps), 5 if result is None else 8, name)
            self.assertEqual(self.events[-1], "browser deleted", name)
        self.worker_result = worker_result("blocked", danger=blocked)
        self.assertEqual(self.read().danger, [{"kind": "http_403", "detail": {"status": 403}}])

    def test_no_worker_runs_when_sign_in_fails(self):
        for outcome, state, danger in (
            ("captcha", "blocked", [{"kind": "captcha", "detail": {}}]),
            ("http_403", "blocked", [{"kind": "http_403", "detail": {}}]),
            ("http_429", "blocked", [{"kind": "http_429", "detail": {}}]),
            ("unexpected_mfa", "blocked", [{"kind": "unexpected_mfa", "detail": {}}]),
            ("signin_rejected", "failed", []),
            ("signin_wrong_host", "failed", []),
            ("signin_form_unclear", "failed", []),
            ("signin_not_confirmed", "failed", []),
            ("signin_error", "failed", []),
        ):
            self.events.clear()
            self.signed = SignInResult(outcome, signin_rows(3, outcome), "MadeUpError")
            job = self.read()
            self.assertEqual((job.state, job.reason_code, job.danger), (state, outcome, danger))
            self.assertNotIn("worker", self.events, outcome)
            self.assertEqual(self.events[-2:], ["playwright disconnected", "browser deleted"])
            self.assertEqual(len(job.trace_steps), 3)
            self.assertTrue(all("model" not in row for row in job.trace_steps))
            self.assertEqual(
                job.counts,
                {
                    "steps": 3, "refused_steps": 1, "page_loads": 0, "model_calls": 0,
                    "model_timeouts": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
                },
            )  # fmt: skip

    def test_no_browser_when_no_login_is_stored(self):
        class Unreadable:
            def get(self, site):
                raise LoginStoreError(f"The stored login for {site} cannot be read.")

        for store in (MemoryLoginStore(), Unreadable()):
            job = self.read(store)
            self.assertEqual((job.state, job.reason_code), ("failed", "no_login_stored"))
            self.assertEqual(self.events, [])
            self.assertEqual((job.trace_steps, job.danger, job.counts["steps"]), ([], [], 0))

    def test_the_browser_is_deleted_when_playwright_cannot_connect(self):
        self.connects = False
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("failed", "signin_error"))
        self.assertEqual(self.events, ["browser started", "browser deleted"])
        self.assertEqual((job.trace_steps, job.danger), ([], []))

    def test_the_browser_is_deleted_when_the_worker_run_raises(self):
        def raising(*arguments, **keywords):
            raise RuntimeError("made-up failure")

        with self.assertRaises(RuntimeError):
            run_reading(
                CONFIG, self.guard, self.models, SITE, list(READ), self.store,
                run=raising, browser=self.browser, page=self.page, signin=self.signin,
            )  # fmt: skip
        self.assertEqual(self.events[-1], "browser deleted")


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
