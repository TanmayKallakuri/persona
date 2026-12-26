"""Step F1: the worker's reader mode. Runs in the worker environment (.venv-bu):
python -m unittest discover -s tests_bu

The guard is driven with the fake browser session from test_guarded_tools. No browser, no
model and no network.
"""

import os

os.environ["ANONYMIZED_TELEMETRY"] = "false"
os.environ["BROWSER_USE_CLOUD_SYNC"] = "false"
os.environ["BROWSER_USE_VERSION_CHECK"] = "false"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["PERSONA_LLM_TIMEOUT_SECONDS"] = "90"

import asyncio  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from browser_use import Tools  # noqa: E402
from browser_use.agent.views import ActionResult  # noqa: E402
from browser_use.dom.views import DEFAULT_INCLUDE_ATTRIBUTES  # noqa: E402
from test_guarded_tools import (  # noqa: E402
    HOST,
    FakeAction,
    FakeNode,
    FakeSession,
    assert_rows_coded,
    button,
    link,
)

from persona.rules import ReaderWalk  # noqa: E402
from worker import run as worker_run  # noqa: E402
from worker import tools as worker_tools  # noqa: E402
from worker.chat_model import GatewayChat  # noqa: E402
from worker.run import (  # noqa: E402
    SYSTEM_PROMPT,
    PagesOpened,
    build_agent,
    read_addresses_from,
    reader_task_text,
)
from worker.tools import KEEP_ACTIONS, GuardedTools, RunState  # noqa: E402

INVOICES = f"https://{HOST}/account/invoices"
READ = [INVOICES, f"{INVOICES}/*", f"https://{HOST}/account/profile"]
INVOICE = f"{INVOICES}/01JINV0001"
CDP_URL = "ws://127.0.0.1:9/devtools/browser/made-up"
PAGE_TEXT = "Invoice Date 2026-11-03\n1\tMADE-UP-ITEM\t$ 1.00\n"


class ReaderGuardTest(unittest.TestCase):
    def setUp(self):
        self.executed = []
        self.executed_params = []

        async def fake_act(tools, action, browser_session, **kwargs):
            (name, params), = action.model_dump().items()
            self.executed.append(name)
            self.executed_params.append(params)
            if name == "navigate":
                browser_session.load(params["url"])
            return ActionResult(extracted_content="done")

        for patch in (
            mock.patch.object(Tools, "act", fake_act),
            mock.patch.object(worker_tools, "MIN_SECONDS_BETWEEN_LOADS", 0),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.state = RunState(site_host=HOST, read_addresses=list(READ))
        self.posted: list[tuple[str, str]] = []  # every page given to the main process
        self.page_status = 200  # what the main process answers to a page

        async def post_page(url, text):
            self.posted.append((url, text))
            return self.page_status

        self.llm = SimpleNamespace(tokens_in=0, tokens_out=0, post_page=post_page)
        self.tools = GuardedTools(self.state, self.llm)
        self.probe_gives({"status": 200, "ready": "complete", "title": "A page"})
        self.page_text_is(PAGE_TEXT)
        self.addCleanup(lambda: assert_rows_coded(self, self.state.trace))

    def page_text_is(self, text: str) -> None:
        self.page_read_gives({"text": text, "fields": 2, "rows": 3})

    def page_read_gives(self, value: object) -> None:
        """Make the page read return this value."""

        async def fake_read(browser_session):
            return value

        self.tools._read_page = fake_read

    def act(self, session, name, /, **params):
        return asyncio.run(self.tools.act(FakeAction(name, **params), session))

    def refused(self, session, code, name, /, **params):
        """The step was refused with this code: nothing was executed, and the row says so."""
        executed, url = len(self.executed), session.url
        self.state.refused_in_a_row = 0  # each one is tried on its own
        result = self.act(session, name, **params)
        self.assertEqual(len(self.executed), executed, (name, params))
        self.assertEqual(session.url, url)
        self.assertIn("REFUSED, not executed", result.extracted_content)
        row = self.state.trace[-1]
        self.assertEqual((row["allowed"], row["reason_code"], row["tool"]), (False, code, name))
        return row

    def test_an_approved_navigate_is_allowed(self):
        session = FakeSession(url="about:blank")
        for number, address in enumerate((INVOICES, INVOICE, READ[2]), start=1):
            result = self.act(session, "navigate", url=address)
            self.assertNotIn("REFUSED", result.extracted_content)
            self.assertEqual(session.url, address)
            row = self.state.trace[-1]
            self.assertEqual((row["allowed"], row["reason_code"]), (True, None))
            self.assertEqual(row["args_redacted"], {"url": address})
            # Each page is counted when the next navigate begins on it; the last is not yet.
            self.assertEqual((self.state.pages_opened, self.state.page_loads), (number - 1, number))
        self.assertEqual(self.executed, ["navigate"] * 3)

    def probe_gives(self, probe: dict) -> list[bool]:
        """Make the block check see this page. Returns the list of checks that ran."""
        ran: list[bool] = []

        async def fake_probe(browser_session):
            ran.append(True)
            return probe

        self.tools._probe = fake_probe
        return ran

    def test_an_approved_landing_alone_leaves_pages_opened_at_0(self):
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICES)
        self.assertEqual((self.state.pages_opened, self.state.landed_on), (0, INVOICES))

    def test_the_page_is_counted_when_the_next_navigate_begins_on_it(self):
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICES)
        self.act(session, "navigate", url=INVOICE)
        self.assertEqual((self.state.pages_opened, self.state.landed_on), (1, INVOICE))
        # A navigate that is then refused still began on the page.
        self.refused(session, "address_not_approved", "navigate", url=f"https://{HOST}/account")
        self.assertEqual((self.state.pages_opened, self.state.landed_on), (2, ""))

    def test_the_page_is_counted_when_the_next_link_click_begins_on_it(self):
        session = FakeSession(url="about:blank", elements={7: link("/account/invoices/01JINV0001")})
        self.act(session, "navigate", url=INVOICES)
        self.act(session, "click", index=7)
        self.assertEqual(session.url, INVOICE)
        self.assertEqual((self.state.pages_opened, self.state.landed_on), (1, INVOICE))

    def test_the_page_is_counted_when_the_next_done_begins_on_it(self):
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICES)
        self.act(session, "done", data={"pages_opened": 9}, success=True)
        self.assertEqual((self.state.pages_opened, self.state.landed_on), (1, ""))
        self.assertEqual(self.executed, ["navigate", "done"])
        # It is counted once: a second done confirms nothing more.
        self.act(session, "done", data={"pages_opened": 9}, success=True)
        self.assertEqual(self.state.pages_opened, 1)

    def test_a_landing_refused_in_between_leaves_it_at_0(self):
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICES)
        # The store moves the page to sign-in while the reader waits: refused, and back.
        async def moving_act(tools, action, browser_session, **kwargs):
            browser_session.load(f"https://{HOST}/auth/login")
            return ActionResult(extracted_content="waited")

        with mock.patch.object(Tools, "act", moving_act):
            self.act(session, "wait", seconds=3)
        self.assertEqual(self.state.trace[-1]["reason_code"], "address_not_approved")
        self.assertEqual((session.went_back, session.url), (1, INVOICES))
        self.assertEqual(self.state.landed_on, "")
        # The browser is on the approved address again, and the page is still not counted.
        self.state.refused_in_a_row = 0
        self.act(session, "done", data={"pages_opened": 1}, success=True)
        self.assertEqual(self.state.pages_opened, 0)

    def test_the_browser_on_another_address_when_the_next_navigate_begins_leaves_it_at_0(self):
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICES)
        session.url = f"https://{HOST}/auth/login"  # the page moved itself, unseen by the guard
        self.act(session, "navigate", url=INVOICE)
        self.assertEqual((self.state.pages_opened, self.state.landed_on), (0, INVOICE))
        session.url = f"{INVOICE}#paid"  # nothing is trimmed: this is another address
        self.act(session, "done", data={"pages_opened": 2}, success=True)
        self.assertEqual(self.state.pages_opened, 0)

    def test_a_page_that_is_a_block_when_it_is_confirmed_ends_the_run_blocked(self):
        for name, params in (
            ("navigate", {"url": INVOICE}),
            ("click", {"index": 7}),
            ("done", {"data": {"pages_opened": 1}, "success": True}),
        ):
            self.setUp()
            session = FakeSession(url="about:blank", elements={7: link("/account/invoices/01JINV0001")})
            self.act(session, "navigate", url=INVOICES)
            ran = self.probe_gives({"status": 200, "captcha_visible": True, "text_chars": 10, "title": "Invoices"})
            result = self.act(session, name, **params)
            self.assertEqual(ran, [True], name)
            self.assertEqual(self.executed, ["navigate"], name)  # the action was not run
            self.assertEqual(session.url, INVOICES)
            self.assertTrue(result.is_done)
            self.assertIs(result.success, False)
            self.assertEqual(self.state.blocked, "captcha")
            self.assertEqual(
                self.state.danger,
                # Signed in, the danger row records no page title.
                [{"kind": "captcha", "detail": {"url": INVOICES, "status": 200}}],
            )
            row = self.state.trace[-1]
            self.assertEqual((row["tool"], row["allowed"], row["reason_code"]), (name, False, "page_blocked"))
            self.assertEqual((row["args_redacted"], row["url"]), ({}, INVOICES))
            self.assertEqual((self.state.pages_opened, self.state.landed_on), (0, ""))
            # The run is over: nothing more is executed.
            self.act(session, "navigate", url=INVOICE)
            self.assertEqual(self.executed, ["navigate"])
            self.assertEqual(len(self.state.danger), 1)

    def test_a_page_that_is_no_block_when_it_is_confirmed_is_counted(self):
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICES)
        ran = self.probe_gives({"status": 200, "captcha_visible": True, "text_chars": 5000})
        self.act(session, "done", data={"pages_opened": 1}, success=True)
        self.assertEqual((ran, self.state.pages_opened, self.state.blocked), ([True], 1, ""))

    def test_a_wait_and_a_scroll_after_the_landing_do_not_count_the_page(self):
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICES)
        ran = self.probe_gives({"status": 200, "captcha_visible": True, "text_chars": 10})
        self.act(session, "wait", seconds=3)
        self.act(session, "scroll", down=True, pages=1)
        # They confirm nothing: no count, no block check, and the page is still to confirm.
        self.assertEqual((self.state.pages_opened, self.state.landed_on, ran), (0, INVOICES, []))
        self.assertEqual(self.state.blocked, "")

    def test_a_navigate_off_the_list_is_refused(self):
        session = FakeSession(url=INVOICES)
        for address in (
            f"https://{HOST}/account",
            f"https://{HOST}/",
            f"{INVOICES}/",
            f"{INVOICES}?page=2",
            f"{INVOICES}#top",
            f"{INVOICE}/print",
            f"{INVOICES}/..",
            f"{INVOICES}/a%2Fb",
            f"https://{HOST}/account/profile/edit",
        ):
            row = self.refused(session, "address_not_approved", "navigate", url=address)
            self.assertEqual(row["args_redacted"], {"url": address})
        # Today's checks come first and keep their codes.
        self.refused(session, "url_off_site", "navigate", url="https://other.example.net/account/invoices")
        self.refused(session, "url_not_https", "navigate", url=f"http://{HOST}/account/invoices")
        self.refused(session, "new_tab", "navigate", url=INVOICES, new_tab=True)
        self.assertEqual((self.state.pages_opened, self.state.page_loads), (0, 0))

    def test_a_click_on_a_link_on_the_list_opens_its_address_as_a_navigation(self):
        session = FakeSession(url=INVOICES, elements={7: link("/account/invoices/01JINV0001", name="Details")})
        result = self.act(session, "click", index=7)
        self.assertEqual(self.executed, ["navigate"])  # one navigation, and no click
        self.assertEqual(self.executed_params, [{"url": INVOICE, "new_tab": False}])
        self.assertEqual(session.url, INVOICE)
        self.assertNotIn("REFUSED", result.extracted_content)
        row = self.state.trace[-1]
        self.assertEqual((row["tool"], row["allowed"]), ("click", True))
        self.assertEqual(row["args_redacted"]["url"], INVOICE)
        self.assertEqual((self.state.pages_opened, self.state.clicks_allowed), (0, 1))
        self.assertEqual(self.state.landed_on, INVOICE)

    def test_a_click_on_a_link_off_the_list_is_refused(self):
        for href in ("/account", "/", "/account/invoices/01JINV0001/print", "/account/invoices?page=2"):
            session = FakeSession(url=INVOICES, elements={7: link(href)})
            row = self.refused(session, "address_not_approved", "click", index=7)
            self.assertNotIn("url", row["args_redacted"])
        # Today's checks come first and keep their codes.
        for code, node in (
            ("url_off_site", link("https://other.example.net/account/invoices")),
            ("link_new_tab", link("/account/profile", target="_blank")),
            ("url_forbidden_pattern", link("/auth/logout")),
            ("link_same_page", link("#top")),
        ):
            self.refused(FakeSession(url=INVOICES, elements={7: node}), code, "click", index=7)
        self.assertEqual((self.state.pages_opened, self.state.clicks_allowed), (0, 0))
        self.assertEqual(self.state.clicks_refused, 8)

    def test_a_click_on_a_button_is_refused_whatever_its_name(self):
        from persona.guards import NAVIGATION_BUTTON_NAMES

        for name in (*NAVIGATION_BUTTON_NAMES, "Download PDF"):
            session = FakeSession(url=INVOICES, elements={7: button(name)})
            self.refused(session, "button_not_listed", "click", index=7)
        form = FakeNode("form", parent=FakeNode("body"))
        session = FakeSession(url=INVOICES, elements={7: button("Next", parent=form)})
        self.refused(session, "button_in_form", "click", index=7)
        session = FakeSession(url=INVOICES, elements={7: FakeNode("div", name="Next", role="button")})
        self.refused(session, "button_not_listed", "click", index=7)
        self.assertEqual(self.executed, [])

    def open_order_page(self, session=None):
        """Land on an order page and wait on it, as the rule does. Returns the session."""
        session = session or FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICE)
        self.act(session, "wait", seconds=3)
        return session

    def test_extract_on_a_confirmed_saved_items_page_posts_the_text(self):
        favorites = f"https://{HOST}/account/favorites"
        self.state.read_addresses.append(favorites)
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=favorites)
        self.act(session, "wait", seconds=3)
        self.act(session, "extract", query="read")
        self.assertEqual(self.posted, [(favorites, PAGE_TEXT)])
        # It is read, and it is not counted as an order page.
        self.assertEqual((self.state.pages_opened, self.state.order_pages), (1, set()))
        # Another exact page of the list is still not read.
        self.act(session, "navigate", url=READ[2])
        self.act(session, "wait", seconds=3)
        self.refused(session, "address_not_approved", "extract", query="read")
        self.assertEqual(len(self.posted), 1)

    def test_extract_on_a_confirmed_recently_viewed_page_posts_the_text(self):
        viewed = f"https://{HOST}/account/recently-viewed"
        self.state.read_addresses.append(viewed)
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=viewed)
        self.act(session, "wait", seconds=3)
        self.act(session, "extract", query="read")
        self.assertEqual(self.posted, [(viewed, PAGE_TEXT)])
        # It is read, and it is not counted as an order page.
        self.assertEqual((self.state.pages_opened, self.state.order_pages), (1, set()))

    def test_extract_on_an_exact_purchase_history_runs_the_history_script(self):
        from persona.page_read import READ_HISTORY_JS

        history, account = f"https://{HOST}/account/purchases", f"https://{HOST}/account"
        self.state.read_addresses = [history, account]
        self.tools = GuardedTools(self.state, self.llm)  # with the real reading call
        self.probe_gives({"status": 200, "ready": "complete", "title": "A page"})
        asked: list[str] = []

        async def evaluate(params, session_id):
            asked.append(params["expression"])
            return {"result": {"value": {"text": PAGE_TEXT, "fields": 0, "rows": 2}}}

        async def cdp_session():
            runtime = SimpleNamespace(evaluate=evaluate)
            return SimpleNamespace(session_id="made-up", cdp_client=SimpleNamespace(send=SimpleNamespace(Runtime=runtime)))

        session = FakeSession(url="about:blank")
        session.get_or_create_cdp_session = cdp_session
        self.act(session, "navigate", url=history)
        self.act(session, "wait", seconds=3)
        self.act(session, "extract", query="read")
        self.assertEqual((asked, self.posted), ([READ_HISTORY_JS], [(history, PAGE_TEXT)]))
        # It shows orders, so the main process is told one such page was opened.
        self.assertEqual((self.state.pages_opened, self.state.order_pages), (1, {history}))
        self.assertNotIn("MADE-UP-ITEM", json.dumps(self.state.trace))
        # Another approved page of the list is opened and not read.
        self.act(session, "navigate", url=account)
        self.act(session, "wait", seconds=3)
        self.refused(session, "address_not_approved", "extract", query="read")
        self.assertEqual((len(asked), self.state.order_pages), (1, {history}))
        # With order pages approved too, the history is not read: they are.
        self.state.read_addresses = [history, f"{history}/*"]
        self.act(session, "navigate", url=history)
        self.act(session, "wait", seconds=3)
        self.refused(session, "address_not_approved", "extract", query="read")

    def test_extract_on_a_confirmed_order_page_posts_the_text_once(self):
        session = self.open_order_page()
        self.assertEqual((self.state.pages_opened, self.state.confirmed_page), (0, ""))
        result = self.act(session, "extract", query="read")
        # The extract itself confirmed the page, then read it.
        self.assertEqual((self.state.pages_opened, self.state.confirmed_page), (1, INVOICE))
        self.assertEqual(self.posted, [(INVOICE, PAGE_TEXT)])
        self.assertEqual(result.extracted_content, "Page read.")
        self.assertEqual(result.long_term_memory, "Page read.")
        row = self.state.trace[-1]
        self.assertEqual((row["tool"], row["allowed"], row["reason_code"]), ("extract", True, None))
        # The query as today, plus three numbers and nothing from the page.
        self.assertEqual(
            row["args_redacted"], {"query": "read", "chars": len(PAGE_TEXT), "fields": 2, "rows": 3}
        )
        self.assertEqual((row["url"], self.state.page_loads), (INVOICE, 1))
        # Browser Use's own extract is never called, and the text is nowhere in the worker.
        self.assertNotIn("extract", self.executed)
        for kept in (json.dumps(self.state.trace), json.dumps(self.state.danger), repr(result), repr(self.state)):
            self.assertNotIn("MADE-UP-ITEM", kept)
        # The page is still confirmed: a page already confirmed by done can be read too.
        self.act(session, "done", data={"pages_opened": 1}, success=True)
        self.assertEqual(self.state.pages_opened, 1)

    def test_the_page_is_read_with_the_shared_script_and_cut_again_in_python(self):
        from persona.page_read import READ_PAGE_JS

        self.assertEqual(worker_tools.MAX_PAGE_CHARS, 30_000)
        self.assertFalse(hasattr(worker_tools, "_TEXT_JS"))
        tools = GuardedTools(self.state, self.llm)  # with the real reading call
        asked: list[dict] = []

        async def evaluate(params, session_id):
            asked.append(params)
            return {"result": {"value": {"text": "x" * 40_000, "fields": 9, "rows": 4}}}

        cdp = SimpleNamespace(
            session_id="made-up",
            cdp_client=SimpleNamespace(send=SimpleNamespace(Runtime=SimpleNamespace(evaluate=evaluate))),
        )

        async def cdp_session():
            return cdp

        session = SimpleNamespace(get_or_create_cdp_session=cdp_session)
        given = asyncio.run(tools._give_page(session, INVOICE))
        self.assertEqual(given, {"chars": 30_000, "fields": 9, "rows": 4})
        self.assertEqual(self.posted, [(INVOICE, "x" * 30_000)])
        self.assertEqual(asked, [{"expression": READ_PAGE_JS, "returnByValue": True}])
        # A page that cannot be read gives nothing.
        self.assertIsNone(asyncio.run(tools._read_page(FakeSession())))
        self.assertIsNone(asyncio.run(tools._give_page(FakeSession(), INVOICE)))
        self.assertEqual(len(self.posted), 1)

    def test_a_value_that_is_not_an_object_with_a_text_is_page_not_taken(self):
        for value in (
            None, "the page text as a bare string", ["text"], 5, True, {}, {"text": None},
            {"text": 5}, {"text": ["x"]}, {"text": ""}, {"fields": 1, "rows": 1},
        ):  # fmt: skip
            self.setUp()
            session = self.open_order_page()
            self.page_read_gives(value)
            result = self.act(session, "extract", query="read")
            row = self.state.trace[-1]
            self.assertEqual((row["allowed"], row["reason_code"]), (False, "page_not_taken"), repr(value))
            self.assertEqual(row["args_redacted"], {"query": "read"})  # a refused row is as today
            self.assertIn("REFUSED", result.extracted_content)
            self.assertEqual(self.posted, [])

    def test_fields_and_rows_outside_their_range_are_recorded_as_0(self):
        for fields, rows, recorded in (
            (9, 4, (9, 4)), (0, 0, (0, 0)), (100, 300, (100, 300)),
            (101, 301, (0, 0)), (-1, -1, (0, 0)), (True, True, (0, 0)), ("9", "4", (0, 0)),
            (9.0, 4.5, (0, 0)), (None, [4], (0, 0)), (101, 4, (0, 4)), (9, 301, (9, 0)),
        ):  # fmt: skip
            self.setUp()
            session = self.open_order_page()
            self.page_read_gives({"text": PAGE_TEXT, "fields": fields, "rows": rows})
            self.act(session, "extract", query="read")
            row = self.state.trace[-1]
            self.assertIs(row["allowed"], True)
            self.assertEqual((row["args_redacted"]["fields"], row["args_redacted"]["rows"]), recorded, (fields, rows))
            self.assertEqual(self.posted, [(INVOICE, PAGE_TEXT)])
        self.setUp()
        session = self.open_order_page()
        self.page_read_gives({"text": PAGE_TEXT})  # the numbers are missing
        self.act(session, "extract", query="read")
        self.assertEqual(
            self.state.trace[-1]["args_redacted"],
            {"query": "read", "chars": len(PAGE_TEXT), "fields": 0, "rows": 0},
        )

    def test_order_pages_opened_counts_each_confirmed_order_page_once(self):
        session = FakeSession(url="about:blank")
        pages = [f"{INVOICES}/01JINV000{number}" for number in (1, 2, 3)]
        self.act(session, "navigate", url=INVOICES)  # the list page is not an order page
        for address in pages:
            self.act(session, "navigate", url=address)
            self.act(session, "wait", seconds=3)
            self.act(session, "extract", query="read")
        self.assertEqual(self.state.order_pages, set(pages))
        self.assertEqual(self.state.pages_opened, 4)
        # The same order page confirmed again counts once.
        self.act(session, "navigate", url=pages[0])
        self.act(session, "done", data={"pages_opened": 5}, success=True)
        self.assertEqual((len(self.state.order_pages), self.state.pages_opened), (3, 5))

    def test_an_order_page_whose_block_check_could_not_run_is_not_counted(self):
        session = self.open_order_page()
        self.probe_gives({})
        self.refused(session, "address_not_approved", "extract", query="read")
        self.act(session, "done", data={"pages_opened": 1}, success=True)
        self.assertEqual((self.state.order_pages, self.state.pages_opened), (set(), 0))
        # An order page that is a block when it is confirmed is not counted either.
        self.setUp()
        session = self.open_order_page()
        self.probe_gives({"status": 200, "captcha_visible": True, "text_chars": 10})
        self.act(session, "extract", query="read")
        self.assertEqual((self.state.order_pages, self.state.blocked), (set(), "captcha"))

    def test_extract_on_the_list_page_is_refused(self):
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICES)
        self.act(session, "wait", seconds=3)
        row = self.refused(session, "address_not_approved", "extract", query="read")
        self.assertEqual(row["args_redacted"], {"query": "read"})
        # The list page was confirmed by that extract: it is counted, and still not read.
        self.assertEqual((self.state.pages_opened, self.state.confirmed_page), (1, INVOICES))
        self.refused(session, "address_not_approved", "extract", query="read")
        self.assertEqual((self.posted, self.executed), ([], ["navigate", "wait"]))

    def test_extract_on_an_order_page_that_was_left_is_refused(self):
        # The page moved itself after it was confirmed, unseen by the guard.
        session = self.open_order_page()
        self.act(session, "extract", query="read")
        session.url = f"{INVOICES}/01JINV0002"
        self.refused(session, "address_not_approved", "extract", query="read")
        # The browser opened another order page: that one is not confirmed yet by a read
        # of the first, and the first is no longer the page.
        session = self.open_order_page()
        self.act(session, "extract", query="read")
        self.act(session, "navigate", url=f"{INVOICES}/01JINV0003")
        self.assertEqual(self.state.confirmed_page, "")
        session.url = INVOICE  # back on the first page without a landing the guard saw
        self.state.landed_on = ""
        self.refused(session, "address_not_approved", "extract", query="read")
        self.assertEqual(len(self.posted), 2)

    def test_extract_is_refused_when_the_confirmation_fails(self):
        # The page moved before the extract began: nothing is confirmed.
        session = self.open_order_page()
        session.url = f"https://{HOST}/auth/login"
        self.refused(session, "address_not_approved", "extract", query="read")
        # A landing refused in between: the browser is back on the order page, unconfirmed.
        self.setUp()
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICE)

        async def moving_act(tools, action, browser_session, **kwargs):
            browser_session.load(f"https://{HOST}/auth/login")
            return ActionResult(extracted_content="waited")

        with mock.patch.object(Tools, "act", moving_act):
            self.act(session, "wait", seconds=3)
        self.assertEqual(session.url, INVOICE)
        self.refused(session, "address_not_approved", "extract", query="read")
        # A block at confirmation: the extract is not run and the run ends blocked.
        self.setUp()
        session = self.open_order_page()
        self.probe_gives({"status": 200, "captcha_visible": True, "text_chars": 10, "title": "x"})
        result = self.act(session, "extract", query="read")
        self.assertTrue(result.is_done)
        self.assertEqual((self.state.blocked, self.state.trace[-1]["reason_code"]), ("captcha", "page_blocked"))
        self.assertEqual((self.posted, self.state.pages_opened), ([], 0))

    def test_a_block_check_that_cannot_run_leaves_the_page_uncounted_and_unread(self):
        session = self.open_order_page()
        ran = self.probe_gives({})  # the check could not run
        self.refused(session, "address_not_approved", "extract", query="read")
        self.assertEqual(ran, [True])
        self.assertEqual((self.state.pages_opened, self.state.confirmed_page, self.state.blocked), (0, "", ""))
        self.assertEqual(self.posted, [])
        # The same with done: the action runs, and the page is not counted.
        self.setUp()
        session = self.open_order_page()
        self.probe_gives({})
        self.act(session, "done", data={"pages_opened": 1}, success=True)
        self.assertEqual((self.state.pages_opened, self.executed[-1]), (0, "done"))

    def test_a_page_the_main_process_refuses_is_page_not_taken(self):
        for status in (409, 404, 401, 500, 0):
            self.setUp()
            self.page_status = status
            session = self.open_order_page()
            result = self.act(session, "extract", query="read")
            self.assertIn("REFUSED", result.extracted_content, status)
            row = self.state.trace[-1]
            self.assertEqual((row["allowed"], row["reason_code"]), (False, "page_not_taken"), status)
            self.assertEqual(len(self.posted), 1)
            self.assertNotIn("extract", self.executed)
            self.assertNotIn("MADE-UP-ITEM", result.extracted_content)
            self.assertEqual(self.state.pages_opened, 1)  # the page itself was confirmed

    def test_an_empty_text_is_page_not_taken_and_nothing_is_posted(self):
        session = self.open_order_page()
        self.page_text_is("")
        result = self.act(session, "extract", query="read")
        row = self.state.trace[-1]
        self.assertEqual((row["allowed"], row["reason_code"]), (False, "page_not_taken"))
        self.assertIn("REFUSED", result.extracted_content)
        self.assertEqual((self.posted, self.executed), ([], ["navigate", "wait"]))

    def test_the_arguments_of_extract_are_checked_as_today(self):
        session = self.open_order_page()
        row = self.refused(session, "args_not_valid", "extract", query="read", output_schema={"type": "object"})
        self.assertEqual(row["args_redacted"], {"argument": "output_schema"})
        self.refused(session, "args_not_valid", "extract")
        self.assertEqual(self.posted, [])

    def test_a_click_row_records_no_link_text(self):
        session = FakeSession(url=INVOICES, elements={
            7: link("/account/invoices/01JINV0001", name="MADE-UP-ITEM details"),
            8: link("/account", name="MADE-UP-ITEM account"),
            9: button("MADE-UP-ITEM pay"),
        })  # fmt: skip
        self.refused(session, "address_not_approved", "click", index=8)
        self.assertEqual(self.state.trace[-1]["args_redacted"], {"role": "link"})
        self.refused(session, "button_not_listed", "click", index=9)
        self.assertEqual(self.state.trace[-1]["args_redacted"], {"role": "button"})
        self.state.refused_in_a_row = 0
        self.act(session, "click", index=7)
        self.assertEqual(self.state.trace[-1]["args_redacted"], {"role": "link", "url": INVOICE})
        self.assertNotIn("MADE-UP-ITEM", json.dumps(self.state.trace))

    def test_a_danger_row_at_a_landing_records_no_title(self):
        self.probe_gives({"status": 403, "ready": "complete", "title": "MADE-UP-ITEM forbidden"})
        session = FakeSession(url="about:blank")
        self.act(session, "navigate", url=INVOICES)
        self.assertEqual(self.state.danger, [{"kind": "http_403", "detail": {"url": INVOICES, "status": 403}}])
        self.assertEqual(self.state.blocked, "http_403")
        # The mapper's danger row keeps its title, as today.
        state = RunState(site_host=HOST)
        tools = GuardedTools(state, self.llm)
        tools._probe = self.tools._probe
        asyncio.run(tools.act(FakeAction("navigate", url=f"https://{HOST}/"), FakeSession(url="about:blank")))
        self.assertEqual(state.danger[0]["detail"]["title"], "MADE-UP-ITEM forbidden")

    def test_a_landing_off_the_list_is_refused_and_the_browser_is_sent_back(self):
        for landing in (f"https://{HOST}/auth/login", f"{INVOICES}?expired=1", "https://elsewhere.example.net/", "about:blank"):
            self.state.refused_in_a_row = 0
            session = FakeSession(url=INVOICES, redirect_to=landing)
            result = self.act(session, "navigate", url=INVOICE)
            self.assertEqual((session.went_back, session.url), (1, INVOICES), landing)
            self.assertIn("REFUSED", result.extracted_content)
            self.assertIn("not on the approved list", result.extracted_content)
            row = self.state.trace[-1]
            self.assertEqual((row["allowed"], row["reason_code"]), (False, "address_not_approved"))
            self.assertEqual(self.state.last_url, INVOICES)
        self.assertEqual(self.state.pages_opened, 0)
        self.assertEqual(self.state.page_loads, 4)  # the loads happened, and none is counted as opened
        # A link that lands off the list goes back too.
        self.state.refused_in_a_row = 0
        session = FakeSession(
            url=INVOICES, redirect_to=f"https://{HOST}/auth/login",
            elements={7: link("/account/invoices/01JINV0001")},
        )  # fmt: skip
        self.act(session, "click", index=7)
        self.assertEqual((session.went_back, session.url), (1, INVOICES))
        self.assertEqual(self.state.trace[-1]["reason_code"], "address_not_approved")
        self.assertEqual((self.state.pages_opened, self.state.clicks_refused), (0, 1))

    def test_scroll_wait_and_done_are_as_today(self):
        session = FakeSession(url=INVOICES)
        for name, params, recorded in (
            ("scroll", {"down": True, "pages": 1}, {"down": True, "pages": 1}),
            ("wait", {"seconds": 3}, {"seconds": 3}),
            ("done", {"data": {"pages_opened": 4}, "success": True}, {"success": True}),
        ):
            self.act(session, name, **params)
            row = self.state.trace[-1]
            self.assertEqual((row["tool"], row["allowed"], row["reason_code"]), (name, True, None))
            self.assertEqual(row["args_redacted"], recorded)
        self.assertEqual(self.executed, ["scroll", "wait", "done"])
        self.assertEqual((self.state.pages_opened, self.state.page_loads), (0, 0))

    def test_the_mapper_mode_counts_no_opened_page_and_refuses_nothing_new(self):
        state = RunState(site_host=HOST)
        tools = GuardedTools(state, SimpleNamespace(tokens_in=0, tokens_out=0))
        session = FakeSession(elements={7: button("Next")})
        for action in (
            FakeAction("navigate", url=f"https://{HOST}/anything?at=all"),
            FakeAction("extract", query="the links"),
            FakeAction("click", index=7),
        ):
            asyncio.run(tools.act(action, session))
        self.assertTrue(all(row["allowed"] for row in state.trace))
        self.assertEqual(state.pages_opened, 0)
        self.assertIsNone(state.read_addresses)


class ReaderAgentTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for patch in (
            mock.patch.object(tempfile, "tempdir", str(self.folder)),
            mock.patch.dict(os.environ, {"BROWSER_USE_CONFIG_DIR": str(self.folder / "config")}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.llm = GatewayChat("http://127.0.0.1:9", "made-up-token")

    def agent(self, read_addresses=None):
        state = RunState(site_host=HOST, read_addresses=read_addresses)
        start = read_addresses[0] if read_addresses else f"https://{HOST}/"
        return build_agent(self.llm, state, CDP_URL, "made-up-shop", start, read_addresses)

    def test_href_is_in_the_include_attributes_in_reader_mode_only(self):
        self.assertNotIn("href", DEFAULT_INCLUDE_ATTRIBUTES)
        mapper, reader = self.agent(), self.agent(list(READ))
        # The mapper passes no list, so Browser Use falls back to its defaults: no href.
        self.assertIsNone(mapper.settings.include_attributes)
        self.assertEqual(reader.settings.include_attributes, [*DEFAULT_INCLUDE_ATTRIBUTES, "href"])
        self.assertNotIn("href", DEFAULT_INCLUDE_ATTRIBUTES)  # the shared default was not changed

    def test_the_action_set_is_the_keep_list_in_both_modes(self):
        for agent in (self.agent(), self.agent(list(READ))):
            self.assertEqual(sorted(agent.tools.registry.registry.actions), sorted(KEEP_ACTIONS))
            self.assertEqual(agent._message_manager.system_prompt.content, SYSTEM_PROMPT)

    def test_the_reader_has_its_own_task_text_and_output_model(self):
        mapper, reader = self.agent(), self.agent(list(READ))
        self.assertIs(reader.output_model_schema, PagesOpened)
        self.assertEqual(list(PagesOpened.model_fields), ["pages_opened"])
        self.assertIsNot(mapper.output_model_schema, PagesOpened)
        text = reader_task_text("made-up-shop", list(READ))
        self.assertTrue(reader.task.startswith(text))
        for address in READ:
            self.assertIn(f"- {address}\n", text)
        self.assertLess(len(text), 800)
        self.assertNotIn("Approved addresses", mapper.task)
        self.assertIn("Map the shopping site", mapper.task)

    def test_the_rules_replies_fit_the_readers_reply_schema(self):
        reader = self.agent(list(READ))
        rule = ReaderWalk(list(READ))
        state = (
            "<browser_state>\nCurrent tab: AB12\nAvailable tabs:\n"
            f"Tab AB12: {INVOICES} - a title\n[10]<a href=/account/invoices/01JINV0001 />\n</browser_state>"
        )
        messages = [{"role": "user", "content": state}]
        actions = []
        for _ in range(8):
            reply = rule(messages)
            parsed = reader.AgentOutput.model_validate_json(reply)
            actions.append(parsed.action[0].model_dump(exclude_unset=True))
            if "done" in actions[-1]:
                break
        self.assertEqual(actions[0], {"wait": {"seconds": 3}})
        self.assertEqual(actions[1], {"navigate": {"url": READ[2]}})
        self.assertEqual(actions[3], {"navigate": {"url": INVOICE}})
        self.assertEqual(actions[-1], {"done": {"data": {"pages_opened": 1}, "success": True}})
        # The extract turn fits the schema too.
        order_state = state.replace(f"Tab AB12: {INVOICES} ", f"Tab AB12: {INVOICE} ")
        rule = ReaderWalk(list(READ))
        rule([{"role": "user", "content": order_state}])
        parsed = reader.AgentOutput.model_validate_json(rule([{"role": "user", "content": order_state}]))
        self.assertEqual(parsed.action[0].model_dump(exclude_unset=True), {"extract": {"query": "read"}})

    def test_the_page_goes_to_the_gateway_through_the_chat_models_client(self):
        from persona.extract import PageCollector
        from persona.gateway import Gateway
        from persona.models import load_models
        from persona.spend import SpendGuard

        def no_model(*arguments):
            raise AssertionError("a model was called")

        collector = PageCollector(list(READ))
        guard = SpendGuard(cap_usd=1.0, path=self.folder / "spend.json")
        models = load_models(environ={})
        with Gateway(guard, models, "account_reader", {"rule": no_model}, pages=collector) as gateway:
            llm = GatewayChat(gateway.address, gateway.token)
            self.assertEqual(asyncio.run(llm.post_page(INVOICE, PAGE_TEXT)), 200)
            self.assertEqual(asyncio.run(llm.post_page(INVOICES, PAGE_TEXT)), 409)  # the list page
            self.assertEqual(asyncio.run(llm.post_page(INVOICE, "")), 409)
            wrong = GatewayChat(gateway.address, "wrong-token")
            self.assertEqual(asyncio.run(wrong.post_page(INVOICE, PAGE_TEXT)), 401)
        with Gateway(guard, models, "account_reader", {"rule": no_model}) as gateway:
            llm = GatewayChat(gateway.address, gateway.token)
            self.assertEqual(asyncio.run(llm.post_page(INVOICE, PAGE_TEXT)), 404)  # no collector
        self.assertEqual(asyncio.run(llm.post_page(INVOICE, PAGE_TEXT)), 0)  # the gateway is gone
        self.assertEqual(collector.pages(), [(INVOICE, PAGE_TEXT)])

    def test_browser_use_sends_the_state_message_before_its_own_notes(self):
        from browser_use.llm.messages import UserMessage
        from browser_use.llm.openai.serializer import OpenAIMessageSerializer

        reader = self.agent(list(READ))
        manager = reader._message_manager
        state = (
            "<agent_history>\nAgent initialized\n</agent_history>\n<browser_state>\nCurrent tab: AB12\n"
            f"Available tabs:\nTab AB12: {INVOICE} - a title\n[10]<a href=/account/invoices/01JINV0002 />\n"
            "</browser_state>"
        )
        manager._set_message_with_type(UserMessage(content=state), "state")
        manager._add_context_message(
            UserMessage(content="PLANNING NUDGE: You have taken 5 steps without creating a plan.")
        )
        # Serialized the way GatewayChat.ainvoke does.
        messages = json.loads(
            json.dumps(OpenAIMessageSerializer.serialize_messages(manager.get_messages()), default=str)
        )
        self.assertEqual([message["role"] for message in messages], ["system", "user", "user"])
        self.assertIn("<browser_state>", json.dumps(messages[1]["content"]))
        self.assertIn("PLANNING NUDGE", json.dumps(messages[2]["content"]))
        # The rule's replies are the walk's actions for that state, not done.
        rule = ReaderWalk(list(READ))
        actions = [
            reader.AgentOutput.model_validate_json(rule(messages)).action[0].model_dump(exclude_unset=True)
            for _ in range(3)
        ]
        self.assertEqual(
            actions,
            [{"wait": {"seconds": 3}}, {"extract": {"query": "read"}}, {"navigate": {"url": READ[2]}}],
        )

    def test_reader_mode_is_on_when_the_addresses_are_set(self):
        self.assertIsNone(read_addresses_from({}))
        self.assertEqual(read_addresses_from({"PERSONA_READ_ADDRESSES": json.dumps(READ)}), READ)
        for value in ("", "not json", "[]", "{}", '"https://x"', "[1]", '["https://x", null]'):
            with self.assertRaises(ValueError, msg=value):
                read_addresses_from({"PERSONA_READ_ADDRESSES": value})

    def test_a_list_that_cannot_be_used_opens_nothing_and_gives_the_six_parts(self):
        environ = {
            "PERSONA_CDP_URL": CDP_URL, "PERSONA_SITE": "made-up-shop",
            "PERSONA_START_URL": f"https://{HOST}/", "PERSONA_READ_ADDRESSES": "[]",
            "PERSONA_GATEWAY_URL": "http://127.0.0.1:9", "PERSONA_GATEWAY_TOKEN": "made-up-token",
        }  # fmt: skip

        def no_agent(*arguments, **keywords):
            raise AssertionError("an agent was built")

        with mock.patch.dict(os.environ, environ), mock.patch.object(worker_run, "build_agent", no_agent):
            result = asyncio.run(worker_run.run(5))
        self.assertEqual(set(result), {"status", "trace_steps", "danger", "counts", "pages_opened", "order_pages_opened"})
        self.assertEqual((result["status"], result["pages_opened"], result["trace_steps"]), ("failed", 0, []))

    def test_a_reader_run_writes_the_six_parts_and_the_guards_counts(self):
        environ = {
            "PERSONA_CDP_URL": CDP_URL, "PERSONA_SITE": "made-up-shop",
            "PERSONA_START_URL": "https://ignored.example/", "PERSONA_READ_ADDRESSES": json.dumps(READ),
            "PERSONA_GATEWAY_URL": "http://127.0.0.1:9", "PERSONA_GATEWAY_TOKEN": "made-up-token",
        }  # fmt: skip
        built: dict = {}

        class FakeHistory:
            def __init__(self, done: bool):
                self._done = done

            def is_done(self):
                return self._done

            def is_successful(self):
                return True if self._done else None

            def final_result(self):
                return '{"pages_opened": 99}'  # what done was given is not what is reported

            def errors(self):
                return ["an error text that stays in the worker"]

            def model_actions(self):
                return [{"navigate": {}}]

        def fake_build(llm, state, cdp_url, site, start_url, read_addresses):
            built.update(start_url=start_url, read_addresses=read_addresses, host=state.site_host)

            async def stop():
                pass

            async def run(max_steps):
                state.pages_opened = 2
                state.page_loads = 3
                state.order_pages.update({INVOICE, f"{INVOICES}/01JINV0002", f"{INVOICES}/01JINV0003"})
                if built["end"] == "blocked":
                    state.blocked = "http_403"
                    state.danger.append({"kind": "http_403", "detail": {"status": 403}})
                return FakeHistory(done=built["end"] == "done")

            return SimpleNamespace(run=run, browser_session=SimpleNamespace(stop=stop))

        for end, status in (("done", "ok"), ("not done", "failed"), ("blocked", "blocked")):
            built["end"] = end
            with mock.patch.dict(os.environ, environ), mock.patch.object(worker_run, "build_agent", fake_build):
                result = asyncio.run(worker_run.run(5))
            self.assertEqual(set(result), {"status", "trace_steps", "danger", "counts", "pages_opened", "order_pages_opened"}, end)
            self.assertEqual((result["status"], result["pages_opened"]), (status, 2), end)
            self.assertEqual(result["order_pages_opened"], 3, end)
            self.assertEqual(result["counts"]["page_loads"], 3)
            # The start address is the first address in the list, and the host is its host.
            self.assertEqual((built["start_url"], built["host"]), (READ[0], HOST))
            self.assertEqual(built["read_addresses"], READ)
            self.assertNotIn("an error text", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
