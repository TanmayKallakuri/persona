"""The person's agent in a dream, without a browser: what the main process does before it,
for it and after it. No worker, no model and no network. The whole of it runs in
tests_browser/test_agent_browser.py."""

import contextlib
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from persona import agent_reading, extract
from persona.agent_reading import Reads, known_pages, run_agent_reading
from persona.browser import BrowserConnectError, BrowserNotRestricted, NoKeptSession
from persona.config import Config
from persona.guards import REASON_CODES, ReadAddresses
from persona.models import load_models
from persona.page_guard import PageGuardError
from persona.runner import WorkerRun
from persona.signin import DANGER_KINDS, SIGNED_IN, SignInResult
from persona.spend import SpendGuard

SITE, WWW = "shop.example", "https://www.shop.example"
ORDERS, GAMES = f"{WWW}/my/orders", f"{WWW}/my/games"
FOUND = ReadAddresses([ORDERS, GAMES], {ORDERS: "orders", GAMES: "active"})
HOSTS = [SITE, f"*.{SITE}", "api.shopcdn.example"]
PROFILE = "persona-" + "9c3d" * 8
CDP_URL = "wss://browser.invalid/?key=MARKER-LEAK"
CONFIG = Config(tinfoil_api_key="t", kernel_api_key="k", ingest_url="https://backend.invalid/functions/v1/ingest", ingest_token="i")

HISTORY = "Your orders\nOrder placed 3 May 2026\nTeapot\t$12.00\nOrder placed 9 April 2026\nLamp\t$30.00"
MORE = "Your orders\nOrder placed 1 March 2026\nKettle\t$22.00"
LIBRARY = "Your games\nChess\nGo"


def bought(*items: tuple[str, str, str]) -> str:
    rows = [{"name": name, "price": price, "quantity": None, "order_date": day} for name, price, day in items]
    return json.dumps({"page": "orders", "page_line": None, "order_date": None, "items": rows})


def listed(*names: str) -> str:
    return json.dumps({"items": [{"name": name} for name in names]})


NOTHING = json.dumps({"page": "no_orders", "page_line": "You have no orders", "order_date": None, "items": []})


def step(tool: str, code: str | None = None) -> dict:
    return {
        "step": 1, "tool": tool, "args_redacted": {}, "url": ORDERS, "allowed": code is None, "reason_code": code,
        "latency_ms": 1, "tokens_in": 0, "tokens_out": 0,
    }  # fmt: skip


class AgentReadingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(cap_usd=1.0, path=Path(folder.name) / "spend.json")
        self.models = load_models(environ={})
        self.order: list[str] = []  # what happened, in order
        self.start: Exception | None = None  # what the browser raises instead of starting
        self.can_block, self.sound, self.lost_in_walk = True, True, False
        self.tab = "about:blank"
        self.checked = SignInResult(SIGNED_IN, [step("session_check")])
        self.asks: list[dict] = []  # what the agent asks for while it runs
        self.told: list[dict] = []  # what it hears back
        self.replies: list[str] = []  # the extractor's
        self.said: str | None = "read"  # how the agent ends its visit. None: the worker wrote nothing
        self.refused: list[tuple[str, str]] = []
        self.ran: dict = {}

    @contextlib.contextmanager
    def browser(self, api_key, hosts, profile_name):
        self.assertEqual((api_key, hosts, profile_name), ("k", HOSTS, PROFILE))
        if self.start:
            raise self.start
        self.order.append("browser")
        yield CDP_URL
        self.order.append("browser deleted")

    @contextlib.contextmanager
    def block(self, cdp_url):
        if not self.can_block:
            raise PageGuardError()
        self.order.append("block")
        yield SimpleNamespace(healthy=lambda: self.sound, refused=list(self.refused), refused_count=len(self.refused))
        self.order.append("block off")

    @contextlib.contextmanager
    def page(self, cdp_url):
        self.order.append("page")
        yield SimpleNamespace(url=self.tab, context=SimpleNamespace(pages=[SimpleNamespace(url=self.tab)]))

    def check(self, _page, address, site_host):
        self.assertEqual((address, site_host), (ORDERS, "www.shop.example"))
        return self.checked

    def run_worker(self, config, guard, models, role, site, start_url, **keywords):
        self.order.append("agent")
        self.ran = {"role": role, "site": site, "start_url": start_url, **keywords}
        self.told = [keywords["hands"].take(asked) for asked in self.asks]
        self.sound = self.sound and not self.lost_in_walk
        result = None if self.said is None else {"outcome": self.said, "trace_steps": [step("navigate"), step("read_page")], "page_loads": 4}
        return WorkerRun(result, "MARKER-LEAK", 6, 0, 600, 60, 0.004, guard_lost=self.lost_in_walk)

    def make_caller(self, provider, config):
        def caller(model_id, messages, schema, schema_name):
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
                                   usage=SimpleNamespace(prompt_tokens=400, completion_tokens=90))  # fmt: skip

        return caller

    def read(self, addresses=FOUND, hosts=HOSTS):
        job = run_agent_reading(
            CONFIG, self.guard, self.models, SITE, addresses, hosts, PROFILE, self.browser, run=self.run_worker,
            page=self.page, check=self.check, block=self.block, make_caller=self.make_caller, today=date(2026, 12, 30),
        )  # fmt: skip
        self.assertNotIn("MARKER-LEAK", repr(job))
        self.assertEqual([row["step"] for row in job.trace_steps], list(range(1, len(job.trace_steps) + 1)))
        if job.reason_code is not None:
            self.assertIn(job.reason_code, (*REASON_CODES, *DANGER_KINDS, "challenge", "worker_no_result"))
        self.assertEqual(job.reason_code is None, job.state == "done")
        return job

    def asks_for(self, *pages: tuple[str, str, str]) -> None:
        self.asks = [{"do": "read", "kind": kind, "url": address, "text": text} for kind, address, text in pages]

    def names(self, job) -> list[str]:
        return [event["payload"]["name"] for event in job.events]

    def test_the_agent_reads_the_persons_pages_and_what_it_read_is_kept(self):
        self.asks_for(("orders", ORDERS, HISTORY), ("orders", ORDERS, MORE), ("active", GAMES, LIBRARY))
        self.replies = [
            bought(("Teapot", "$12.00", "2026-05-03"), ("Lamp", "$30.00", "2026-04-09")),
            bought(("Kettle", "$22.00", "2026-03-01")), listed("Chess", "Go"),
        ]  # fmt: skip
        job = self.read()
        self.assertEqual((job.state, job.reason_code), ("done", None))
        self.assertEqual(self.names(job), ["Teapot", "Lamp", "Kettle", "active on shop: Chess", "active on shop: Go"])
        self.assertEqual([told["new"] for told in self.told], [2, 1, 2])
        self.assertEqual(self.order, ["browser", "block", "page", "agent", "block off", "browser deleted"])
        # It is told where to begin. No login is there, and nothing it could type with.
        self.assertEqual(self.ran["hands"].known, [["orders", ORDERS], ["active", GAMES]])
        self.assertIsNone(self.ran["hands"].login)
        self.assertEqual((self.ran["role"], self.ran["site"], self.ran["start_url"]), ("account_reader", SITE, ORDERS))
        counts = job.counts
        self.assertEqual((counts["pages_read"], counts["items_kept"], counts["items_dropped"], counts["page_loads"]), (3, 5, 0, 4))
        self.assertEqual((counts["model_calls"], counts["tokens_in"], counts["tokens_out"]), (9, 1800, 330))
        self.assertEqual([row["tool"] for row in job.trace_steps],
                         ["session_check", "navigate", "read_page", *["extract_items"] * 3, "agent_end"])  # fmt: skip
        self.assertEqual({row["model"] for row in job.trace_steps[1:]}, {"kimi-k3-1-pro"})

    def test_the_same_items_on_a_second_page_are_kept_once(self):
        self.asks_for(("orders", ORDERS, HISTORY), ("orders", ORDERS, HISTORY + "\nHelp"))
        self.replies = [bought(("Teapot", "$12.00", "2026-05-03"))] * 2
        self.assertEqual(self.names(self.read()), ["Teapot"])
        self.assertEqual([told["new"] for told in self.told], [1, 0])

    def test_purchases_are_read_in_one_way_for_a_site(self):
        single = f"{WWW}/my/orders/A-1001"
        self.asks_for(("order", single, "Order A-1001"), ("orders", ORDERS, HISTORY))
        self.replies = [bought(("Teapot", "$12.00", "2026-05-03"))]
        self.read()
        self.assertEqual(self.told[0], {"done": False, "why": "orders_from_the_list"})
        self.replies = []
        self.read(ReadAddresses([ORDERS, f"{ORDERS}/*"], {ORDERS: "orders", f"{ORDERS}/*": "orders"}))
        self.assertEqual(self.told[1], {"done": False, "why": "orders_one_by_one"})

    def test_what_is_not_read(self):
        reads = Reads(SITE, [["active", GAMES]], lambda: True, lambda *_: self.fail("the extractor was asked"))
        for asked, why in (
            ({"do": "type", "what": "password", "target": "T", "node": 1, "enter": True}, "action_not_available"),
            ({"do": "signed_in"}, "action_not_available"), ({"do": "read"}, "check_failed"), (None, "check_failed"),
            ({"do": "read", "kind": "messages", "url": GAMES, "text": "x"}, "address_not_approved"),
            ({"do": "read", "kind": "active", "url": "https://other.example/games", "text": "x"}, "address_not_approved"),
            ({"do": "read", "kind": "active", "url": f"{WWW}/", "text": "x"}, "address_not_approved"),
            ({"do": "read", "kind": "order", "url": f"{ORDERS}/latest", "text": "x"}, "order_page_not_read"),
            ({"do": "read", "kind": "active", "url": GAMES, "text": " "}, "page_not_taken"),
        ):  # fmt: skip
            self.assertEqual(reads.take(asked), {"done": False, "why": why}, asked)
            self.assertTrue(why in REASON_CODES or why == "check_failed")

    def test_no_more_is_read_than_one_visit_may_hold(self):
        call = lambda kind, address, text: extract.PageCall(address, None, extract.Extraction(True, [  # noqa: E731
            {"item_ref": f"{text}:{number}"} for number in range(extract.MAX_ITEMS)], extract.MAX_ITEMS))  # fmt: skip
        reads = Reads(SITE, [], lambda: True, call)
        told = [reads.take({"do": "read", "kind": "active", "url": GAMES, "text": str(page)}) for page in range(12)]
        self.assertEqual([one["done"] for one in told], [True] * 10 + [False] * 2)
        self.assertEqual((told[-1]["why"], len(reads.events)), ("limit_page_loads", agent_reading.MAX_EVENTS))

    def test_no_agent_runs_when_the_job_cannot_start(self):
        for change, expected in (
            ({"start": NoKeptSession()}, ("failed", "no_kept_session")),
            ({"start": BrowserNotRestricted(what="profile")}, ("failed", "browser_not_restricted")),
            ({"can_block": False}, ("failed", "page_block_not_set")),
            ({"tab": f"{WWW}/"}, ("failed", "page_block_not_set")),
            ({"checked": SignInResult("session_not_signed_in", [step("session_check", "session_not_signed_in")])}, ("failed", "session_not_signed_in")),
            ({"checked": SignInResult("http_403", [step("session_check", "http_403")])}, ("blocked", "http_403")),
            ({"sound": False}, ("failed", "page_block_lost")),
        ):  # fmt: skip
            with self.subTest(change):
                self.setUp()
                for name, value in change.items():
                    setattr(self, name, value)
                job = self.read()
                self.assertEqual((job.state, job.reason_code), expected)
                self.assertNotIn("agent", self.order)
                self.assertEqual(job.events, [])

    def test_a_job_that_is_set_up_wrong_starts_no_browser(self):
        elsewhere = "https://other.example/orders"
        for addresses, hosts, code in (
            (FOUND, ["*"], "hosts_not_approved"), ([], HOSTS, "address_not_approved"), ([f"{ORDERS}/*"], HOSTS, "address_not_approved"),
            (ReadAddresses([elsewhere], {elsewhere: "orders"}), HOSTS, "address_not_approved"),
        ):  # fmt: skip
            self.assertEqual(self.read(addresses, hosts).reason_code, code)
        self.assertEqual(self.order, [])

    def test_a_browser_that_cannot_be_reached_is_no_word_about_the_session(self):
        @contextlib.contextmanager
        def page(_cdp_url):
            raise BrowserConnectError("x")
            yield

        self.page = page
        self.assertEqual(self.read().reason_code, "session_error")

    def test_nothing_is_kept_of_a_visit_whose_page_block_was_lost(self):
        self.asks_for(("orders", ORDERS, HISTORY))
        for said in ("read", None):
            self.setUp()
            self.asks_for(("orders", ORDERS, HISTORY))
            self.replies = [bought(("Teapot", "$12.00", "2026-05-03"))]
            self.lost_in_walk, self.said = True, said
            job = self.read()
            self.assertEqual((job.state, job.reason_code, job.events), ("failed", "page_block_lost", []))
            self.assertEqual((job.counts["pages_read"], job.counts["items_kept"]), (0, 0))

    def test_how_a_visit_ends(self):
        teapot = (("orders", ORDERS, HISTORY), bought(("Teapot", "$12.00", "2026-05-03")))
        empty = (("orders", ORDERS, "You have no orders"), NOTHING)
        for said, pages, refused, expected, kept in (
            ("not_finished", [teapot], [], ("done", None), 1),  # its time was up: what it read stands
            ("not_finished", [], [], ("failed", "reader_not_finished"), 0),
            ("no_history", [], [], ("failed", "no_history_found"), 0),
            ("read", [empty], [], ("done", None), 0),
            ("read", [empty], [("POST", "https://api.shopcdn.example/orders")], ("failed", "page_incomplete"), 0),
            ("read", [(teapot[0], json.dumps({"page": "error", "page_line": None, "items": []}))], [], ("failed", "page_unreadable"), 0),
            ("read", [(("saved", f"{WWW}/my/list", "Nothing here"), listed())], [], ("failed", "no_history_found"), 0),
            ("read", [(teapot[0], "no JSON")], [], ("failed", "extract_failed"), 0),
            ("question", [teapot], [], ("failed", "session_not_signed_in"), 1),
            ("puzzle", [], [], ("failed", "puzzle"), 0),
            ("http_429", [teapot], [], ("blocked", "http_429"), 1),
            ("challenge", [], [], ("blocked", "challenge"), 0),
            (None, [teapot], [], ("failed", "worker_no_result"), 1),
        ):
            with self.subTest(said=said, pages=len(pages), refused=refused):
                self.setUp()
                self.asks_for(*(page for page, _ in pages))
                self.replies, self.said, self.refused = [reply for _, reply in pages], said, refused
                job = self.read()
                self.assertEqual(((job.state, job.reason_code), len(job.events)), (expected, kept))
                self.assertEqual([one["kind"] for one in job.danger], [expected[1]] if expected[0] == "blocked" else [])
                self.assertEqual(sum(row["tool"] == "page_request" for row in job.trace_steps), len(refused))

    def test_the_kinds_of_the_pages_reach_the_agent(self):
        each = ReadAddresses([ORDERS, f"{ORDERS}/*", GAMES], {ORDERS: "orders", f"{ORDERS}/*": "orders", GAMES: "watched"})
        self.assertEqual(known_pages(each), [["orders", ORDERS], ["order", f"{ORDERS}/*"], ["watched", GAMES]])


if __name__ == "__main__":
    unittest.main()
