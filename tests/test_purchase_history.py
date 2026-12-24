"""Step BX: an approved purchase history with no approved order page, from the walk to a trait.

No browser, no model, no network and no real account: every page, name and reply is made up.
The listings are the text READ_HISTORY_JS gave for two made-up pages in a real browser
(tests_browser/test_purchase_history_page.py checks that it still does).
"""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
import uuid
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_dream import FakeBackend  # noqa: E402
from test_pickup import Endpoint  # noqa: E402

from persona.config import Config  # noqa: E402
from persona.dream import job_line  # noqa: E402
from persona.dream_store import DreamStore  # noqa: E402
from persona.extract import PageCollector, events_from_reply, item_key  # noqa: E402
from persona.guards import (  # noqa: E402
    REASON_CODES,
    approved_address,
    history_page,
    order_page,
    read_page,
)
from persona.history import MAX_LISTED_ITEMS, items_text, purchases_from_reply, read_listing  # noqa: E402
from persona.mapping import SITES  # noqa: E402
from persona.models import load_models  # noqa: E402
from persona.pickup import run_pickup  # noqa: E402
from persona.reading import run_reading  # noqa: E402
from persona.runner import WorkerRun  # noqa: E402
from persona.signin import NOT_SIGNED_IN, SIGNED_IN, SignInResult  # noqa: E402
from persona.spend import SpendGuard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
SITE = "bestbuy"  # the scenario's site key: nothing here opens the site
HOST = "https://www.bestbuy.com"
HISTORY = f"{HOST}/purchasehistory/purchases"
TODAY = date(2026, 12, 10)
USER = "11111111-2222-4333-8444-555555555555"
CONFIG = Config("dummy", "dummy", "https://backend.invalid/functions/v1/ingest", "FAKE-INGEST-TOKEN-123")
LAMP, TEA, SOCKS = "Made-up Desk Lamp", "Made-up Green Tea, 40 bags", "Made-up Running Socks"
BOUGHT = [("2026-11-03", LAMP), ("2026-11-03", TEA), ("2026-09-14", LAMP), ("2026-08-02", SOCKS)]
EMPTY = '{"kind":"empty","orders":[],"unread":0}'
UNREAD = '{"kind":"unread","orders":[],"unread":2}'


def fixture(name: str) -> str:
    return (FIXTURES / name).read_bytes().decode("utf-8")


TABLE, CARDS = fixture("purchase_history_table.txt"), fixture("purchase_history_cards_marked.txt")
# The same cards with links that do not say they are a product's: nothing of them is read.
UNMARKED = fixture("purchase_history_cards.txt")


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_for_history", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def an_order(day: str, *items: tuple, number: str = "") -> dict:
    """One order as READ_HISTORY_JS gives it. Each item is (name, price) or (name, price, quantity)."""
    return {
        "date": day,
        "number": number,
        "items": [{"names": [i[0]], "prices": [i[1]], "quantity": i[2] if len(i) > 2 else ""} for i in items],
    }


def page_text(*orders: dict, unread: int = 0) -> str:
    return json.dumps({"kind": "orders", "orders": list(orders), "unread": unread})


def careful(sent: str) -> dict:
    """The reply of a careful model to the lines it was sent: the first text of each item is
    its name and the last its price."""
    items, order = [], 0
    for line in sent.split("\n"):
        head, *texts = line.split("\t")
        if head.startswith("ORDER "):
            order = int(head.removeprefix("ORDER "))
        elif head.startswith("ITEM "):
            items.append({"order": order, "item": int(head.removeprefix("ITEM ")), "name": texts[0], "price": texts[-1]})
    return {"items": items}


def purchases(text: str, reply: object = None, address: str = HISTORY):
    listing = read_listing(text, TODAY)
    reply = careful(items_text(listing)) if reply is None else reply
    return purchases_from_reply(reply if isinstance(reply, str) else json.dumps(reply), listing, address)


def shown(events: list[dict]) -> list[tuple]:
    return [(event["occurred_at"][:10], event["payload"]["name"]) for event in events]


class HistoryPageTest(unittest.TestCase):
    """That an address is approved and that it is a purchase history are two checks."""

    def test_an_exact_approved_history_is_read_as_a_history(self):
        self.assertTrue(history_page(HISTORY, [HISTORY]))
        self.assertTrue(read_page(HISTORY, [HISTORY]))
        self.assertFalse(order_page(HISTORY, [HISTORY]))
        for path in ("/account/purchase-history", "/purchase_history", "/Purchases"):
            self.assertTrue(history_page(HOST + path, [HOST + path]), path)

    def test_the_name_approves_nothing(self):
        for address in (
            f"{HISTORY}/", f"{HISTORY}?page=2", f"{HISTORY}#top", f"{HOST}/other/purchases",
            "https://www.example.com/purchasehistory/purchases", "http://www.bestbuy.com/purchasehistory/purchases",
            None, 7,
        ):  # fmt: skip
            self.assertFalse(history_page(address, [HISTORY]), address)
            self.assertFalse(read_page(address, [HISTORY]), address)
        self.assertFalse(history_page(HISTORY, []))
        self.assertFalse(history_page(HISTORY, None))

    def test_an_approved_address_that_is_no_history_is_not_read(self):
        for path in (
            "/account", "/purchasehistory/purchases/settings", "/purchases/payment-methods", "/account/invoices",
            "/order-history", "/history", "/my-purchases-help",
        ):  # fmt: skip
            address = HOST + path
            self.assertTrue(approved_address(address, [HISTORY, address]), path)
            self.assertFalse(read_page(address, [HISTORY, address]), path)
            self.assertFalse(PageCollector([HISTORY, address]).take(address, TABLE), path)

    def test_with_approved_order_pages_the_history_only_gives_the_links(self):
        addresses = [HISTORY, f"{HISTORY}/*"]
        self.assertFalse(history_page(HISTORY, addresses))
        self.assertFalse(read_page(HISTORY, addresses))
        self.assertTrue(order_page(f"{HISTORY}/A-1001", addresses))

    def test_a_saved_or_viewed_list_keeps_its_own_kind(self):
        for path in ("/saved/purchases", "/recently-viewed/purchases"):
            self.assertFalse(history_page(HOST + path, [HISTORY, HOST + path]), path)

    def test_two_histories_are_held_at_most(self):
        addresses = [f"{HOST}/{name}/purchases" for name in "abc"]
        collector = PageCollector(addresses)
        self.assertEqual([collector.take(address, TABLE) for address in addresses], [True, True, False])


class ListingTest(unittest.TestCase):
    """What the page's script gave is untrusted: code checks every part of it again."""

    def test_a_text_that_is_not_the_scripts_is_unread(self):
        for text in (
            None, 7, "", "You have no purchases yet.", "[]", "{}", "[" * 100_000,
            '{"kind":"orders","orders":{},"unread":0}', '{"kind":"orders","orders":[],"unread":0}',
            '{"kind":"orders","orders":[7,null,{"date":7,"items":7}],"unread":0}',
            '{"kind":"empty","orders":[]}', '{"kind":"empty","orders":[],"unread":true}',
            '{"kind":"empty","orders":[],"unread":1}', '{"kind":"empty","orders":[{}],"unread":0}',
            '{"kind":"EMPTY","orders":[],"unread":0}',
        ):  # fmt: skip
            listing = read_listing(text, TODAY)
            self.assertEqual((listing.kind, listing.orders), ("unread", ()), str(text)[:60])

    def test_only_the_pages_own_words_make_a_history_empty(self):
        self.assertEqual(read_listing(EMPTY, TODAY).kind, "empty")
        self.assertEqual((read_listing(UNREAD, TODAY).kind, read_listing(UNREAD, TODAY).unread), ("unread", 2))

    def test_dates_are_read_by_code(self):
        for text, day in (
            ("Nov 3, 2026", "2026-11-03"), ("Nov. 3, 2026", "2026-11-03"), ("Sept 3 2026", "2026-09-03"),
            ("3rd November 2026", "2026-11-03"), ("3 Nov, 2026", "2026-11-03"), ("2026-11-03", "2026-11-03"),
        ):  # fmt: skip
            self.assertEqual(shown(purchases(page_text(an_order(text, (LAMP, "$1.00")))).events), [(day, LAMP)], text)
        for text in ("11/03/2026", "Nov 31, 2026", "Dec 24, 2026", "Nov 3, 1990", "yesterday", "", 7, None):
            listing = read_listing(page_text(an_order(text, (LAMP, "$1.00")), an_order("Nov 3, 2026", (TEA, "$2.00"))), TODAY)
            self.assertEqual((len(listing.orders), listing.unread), (1, 1), str(text))

    def test_a_part_that_is_no_item_is_counted_and_left_out(self):
        for item in (
            None, {}, {"names": [], "prices": ["$1.00"]}, {"names": [LAMP], "prices": []},
            {"names": [LAMP], "prices": ["call us"]}, {"names": ["12345"], "prices": ["$1.00"]},
            {"names": [7], "prices": ["$1.00"]}, {"names": ["x" * 201], "prices": ["$1.00"]},
            {"names": [LAMP, SOCKS], "prices": ["$1.00"]}, {"names": [LAMP], "prices": ["$1.00", "$2.00"]},
        ):  # fmt: skip
            order = an_order("Nov 3, 2026", (TEA, "$2.00"))
            order["items"].append(item)
            listing = read_listing(page_text(order), TODAY)
            self.assertEqual((listing.items, listing.unread), (1, 1), str(item)[:60])

    def test_a_listing_is_read_up_to_its_most_items_in_whole_orders(self):
        orders = [an_order("Nov 3, 2026", *[(f"Made-up Thing {n}", "$1.00")] * 3, number=f"A-{n}") for n in range(40)]
        listing = read_listing(page_text(*orders), TODAY)
        self.assertEqual((listing.items, listing.unread), (99, 7))
        self.assertLessEqual(listing.items, MAX_LISTED_ITEMS)

    def test_the_model_is_sent_names_and_prices_only(self):
        text = page_text(an_order("Nov 3, 2026", (LAMP, "$24.50", "2"), number="A-1001"))
        self.assertEqual(items_text(read_listing(text, TODAY)), f"ORDER 1\nITEM 1\t{LAMP}\t$24.50")


class PurchasesFromReplyTest(unittest.TestCase):
    TEXT = page_text(
        an_order("Nov 3, 2026", (LAMP, "$24.50"), (TEA, "$6.25", "2"), number="A-1001"),
        an_order("Sep 14, 2026", (LAMP, "$22.00"), number="A-0907"),
    )

    def item(self, order: object, item: object, name: object, price: object) -> dict:
        return {"items": [{"order": order, "item": item, "name": name, "price": price}]}

    def test_each_purchase_has_its_own_orders_date_price_and_key(self):
        for text in (TABLE, CARDS):
            events = purchases(text).events
            self.assertEqual(shown(events), BOUGHT)
            self.assertEqual([e["payload"]["price"] for e in events], ["$24.50", "$6.25", "$22.00", "$12.00"])
            self.assertEqual((len({e["item_ref"] for e in events}), len({e["raw_ref"] for e in events})), (4, 3))
            for event in events:
                self.assertEqual(set(event), {"collector", "type", "occurred_at", "item_ref", "payload", "raw_ref"})
                self.assertEqual((event["collector"], event["type"]), ("session", "purchased"))
                self.assertRegex(event["item_ref"], r"^order-[0-9a-f]{16}:[0-9a-f]{16}$")
                self.assertTrue(event["raw_ref"].startswith(f"{HISTORY}#order-"))
                for number in ("MADE-1001", "555-0001001"):
                    self.assertNotIn(number, json.dumps(event))

    def test_an_invented_or_mismatched_item_is_dropped(self):
        for name, reply in (
            ("an invented name", self.item(1, 1, "Made-up Gold Watch", "$24.50")),
            ("a shortened name", self.item(1, 1, "Desk Lamp", "$24.50")),
            ("an invented price", self.item(1, 1, LAMP, "$1.00")),
            ("a part of the price", self.item(1, 1, LAMP, "4.50")),
            ("another item's price", self.item(1, 1, LAMP, "$6.25")),
            ("the same product's price in another order", self.item(1, 1, LAMP, "$22.00")),
            ("another item's name", self.item(1, 1, TEA, "$24.50")),
            ("no such order", self.item(3, 1, LAMP, "$24.50")),
            ("no such item", self.item(2, 2, LAMP, "$22.00")),
            ("order zero", self.item(0, 1, LAMP, "$22.00")),
            ("a true for a number", self.item(True, True, LAMP, "$24.50")),
            ("a number as text", self.item("1", "1", LAMP, "$24.50")),
            ("no price", self.item(1, 1, LAMP, None)),
        ):
            extraction = purchases(self.TEXT, reply)
            self.assertEqual((extraction.usable, extraction.events, extraction.items_dropped), (False, [], 1), name)

    def test_a_good_item_stays_when_the_reply_also_invents(self):
        reply = careful(items_text(read_listing(self.TEXT, TODAY)))
        reply["items"] += self.item(1, 1, "Made-up Gold Watch", "$999.00")["items"] + [reply["items"][0], "x", None]
        extraction = purchases(self.TEXT, reply)
        self.assertEqual((extraction.items_kept, extraction.items_dropped), (3, 4))

    def test_an_item_the_reply_leaves_out_is_omitted_and_not_dropped(self):
        reply = careful(items_text(read_listing(self.TEXT, TODAY)))["items"]
        wrong = {**reply[1], "price": "$1.00"}
        for name, items, kept, dropped, omitted in (
            ("all three", reply, 3, 0, 0),
            ("one of three", reply[:1], 1, 0, 2),
            ("one right, one wrong, one left out", [reply[0], wrong], 1, 1, 1),
            ("one wrong and then right", [wrong, reply[1]], 1, 1, 2),
            ("one of no order", [reply[0], {**reply[1], "order": 9}], 1, 1, 2),
        ):
            extraction = purchases(self.TEXT, {"items": items})
            self.assertEqual(
                (extraction.items_kept, extraction.items_dropped, extraction.items_omitted), (kept, dropped, omitted), name
            )
        # A product the same order shows in a second part is one purchase, and none is lost.
        part = an_order("Nov 3, 2026", (LAMP, "$24.50"), number="A-1001")
        extraction = purchases(page_text(part, part))
        self.assertEqual((extraction.items_kept, extraction.items_dropped, extraction.items_omitted), (1, 0, 0))

    def test_a_reply_writes_no_count_date_or_key(self):
        reply = careful(items_text(read_listing(self.TEXT, TODAY)))
        plain = purchases(self.TEXT, reply).events
        for item in reply["items"]:
            item.update(quantity=99, date="2020-01-01", item_ref="made-up", confidence=1, raw_ref="x")
        self.assertEqual(purchases(self.TEXT, reply).events, plain)
        self.assertEqual([event["payload"]["quantity"] for event in plain], [1, 2, 1])

    def test_a_reply_that_is_not_the_shape_asked_for_is_not_usable(self):
        for reply in ("", "no", "[]", "{}", '{"items":7}', "[" * 100_000, json.dumps({"items": [{}] * 101})):
            self.assertFalse(purchases(self.TEXT, reply).usable, reply[:40])

    def test_the_same_page_read_twice_gives_the_same_keys(self):
        first, again = purchases(self.TEXT).events, purchases(self.TEXT).events
        self.assertEqual(first, again)
        # The order of the page's orders is no part of a key.
        data = json.loads(self.TEXT)
        data["orders"].reverse()
        turned = purchases(json.dumps(data)).events
        self.assertEqual({e["item_ref"] for e in turned}, {e["item_ref"] for e in first})

    def test_repeat_purchases_stay_apart(self):
        events = purchases(self.TEXT).events
        lamps = [event for event in events if event["payload"]["name"] == LAMP]
        self.assertEqual(len({event["item_ref"] for event in lamps}), 2)
        self.assertEqual(len({event["raw_ref"] for event in lamps}), 2)
        # With no number: another day is another order, and the same day twice two purchases.
        text = page_text(*(an_order(day, (LAMP, "$24.50")) for day in ("Nov 3, 2026", "Nov 3, 2026", "Sep 14, 2026")))
        events = purchases(text).events
        self.assertEqual((len(events), len({event["item_ref"] for event in events})), (3, 3))

    def test_two_orders_of_one_day_are_two_when_they_show_numbers(self):
        numbered = [an_order("Nov 3, 2026", (LAMP, "$24.50"), number=number) for number in ("A-1001", "A-1002")]
        events = purchases(page_text(*numbered)).events
        self.assertEqual((len({e["item_ref"] for e in events}), len({e["raw_ref"] for e in events})), (2, 2))
        # With no number only the day tells orders apart: both purchases are kept, and they
        # count as one order. That is an undercount and never an invented order.
        events = purchases(page_text(*(an_order("Nov 3, 2026", (name, "$1.00")) for name in (LAMP, TEA)))).events
        self.assertEqual((len({e["item_ref"] for e in events}), len({e["raw_ref"] for e in events})), (2, 1))

    def test_a_listing_and_an_order_page_do_not_share_a_key(self):
        # NOT SUPPORTED: moving a site that was read from its history to a list with order
        # pages. A listing shows an order's number and an order page is known by the last
        # part of its address. Nothing on the listing proves that the two are the same, so
        # the keys are not made to meet, and the backend's unique index (user, site,
        # item_ref) would store the purchase a second time.
        listed = purchases(page_text(an_order("Nov 3, 2026", (LAMP, "$24.50"), number="A-1001"))).events
        text = f"Nov 3, 2026\n{LAMP}\t$24.50"
        reply = json.dumps({"order_date": "Nov 3, 2026", "items": [{"name": LAMP, "quantity": 1, "price": "$24.50"}]})
        paged = [events_from_reply(reply, text, f"{HISTORY}/{last}", TODAY).events for last in ("A-1001", "7f3c")]
        refs = [events[0]["item_ref"] for events in (listed, *paged)]
        self.assertEqual(len(set(refs)), 3)
        self.assertEqual(refs[1], item_key(f"{HISTORY}/A-1001", LAMP))  # an order page's key is as before

    def test_one_order_shown_in_two_parts_is_counted_once(self):
        part = an_order("Nov 3, 2026", (LAMP, "$24.50"), number="A-1001")
        other = an_order("Nov 3, 2026", (TEA, "$6.25"), number="#a-1001")
        events = purchases(page_text(part, part, other)).events
        self.assertEqual((shown(events), len({e["raw_ref"] for e in events})), ([BOUGHT[0], BOUGHT[1]], 1))


def page_state(address: str, hrefs=()) -> str:
    links = "".join(f"[{n}]<a href={href} />\n" for n, href in enumerate(hrefs, start=10))
    return (
        f"<browser_state>\nCurrent tab: AB12\nAvailable tabs:\nTab AB12: {address} - a title\n{links}</browser_state>"
    )


class Walk:
    """Stands in for the worker process. It drives the job's own reader rule and asks the
    same guards the worker asks before it opens or reads a page."""

    def __init__(self, texts: dict, links: dict | None = None, status: str = "ok", lost: bool = False):
        self.texts, self.links = texts, links or {}  # address -> what its script gave, its links
        self.status, self.lost = status, lost
        self.opened, self.read = [], []

    def run(self, config, guard, models, role, site, start_url, **keywords):
        addresses, current = keywords["read_addresses"], start_url
        self.opened.append(current)
        for _ in range(60):
            message = [{"role": "user", "content": page_state(current, self.links.get(current, ()))}]
            reply = keywords["role_caller"]("rule", message, None, "output").choices[0].message.content
            (name, params), = json.loads(reply)["action"][0].items()
            if name == "done":
                break
            if name == "navigate" and approved_address(params["url"], addresses):
                current = params["url"]
                self.opened.append(current)
            if name == "extract" and read_page(current, addresses):
                if keywords["pages"].take(current, self.texts.get(current, "")):
                    self.read.append(current)
        orders = {a for a in self.opened if order_page(a, addresses) or history_page(a, addresses)}
        danger = [{"kind": "http_403", "detail": {}}] if self.status == "blocked" else []
        result = {
            "status": self.status, "trace_steps": [], "danger": danger, "counts": {"page_loads": len(self.opened)},
            "pages_opened": len(self.opened), "order_pages_opened": len(orders),
        }  # fmt: skip
        return WorkerRun(result, "", 0, 0, 0, 0, 0.0, guard_lost=self.lost)


class JobCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(cap_usd=1.0, path=Path(folder.name) / "spend.json")
        self.asked: list[list] = []  # the messages of each extractor call
        self.answer = careful  # the made-up extractor: from the lines it is sent to its reply
        self.checked = SignInResult(SIGNED_IN, [])
        self.healthy = True

    def make_caller(self, provider, config):
        def caller(model_id, messages, schema, schema_name):
            self.asked.append(messages)
            sent = messages[-1]["content"].removeprefix("<page_text>\n").removesuffix("\n</page_text>")
            reply = self.answer(sent)
            if isinstance(reply, Exception):
                raise reply
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(reply)))],
                usage=SimpleNamespace(prompt_tokens=100, completion_tokens=50),
            )

        return caller

    def job(self, walk: Walk, addresses=(HISTORY,), site: str = SITE, models=None):
        return run_reading(
            CONFIG, self.guard, models or load_models(environ={}), site, list(addresses),
            ["www.bestbuy.com"], "persona-" + "0a1b" * 8, run=walk.run,
            browser=lambda *a: contextlib.nullcontext("ws://cdp.invalid"),
            page=lambda url: contextlib.nullcontext(SimpleNamespace(context=SimpleNamespace(pages=[]))),
            check=lambda *a: self.checked,
            block=lambda url: contextlib.nullcontext(
                SimpleNamespace(healthy=lambda: self.healthy, refused=[], refused_count=0)
            ),
            make_caller=self.make_caller, today=TODAY,
        )  # fmt: skip

    def assert_ended(self, job, state, code, read, kept):
        self.assertEqual((job.state, job.reason_code), (state, code))
        self.assertEqual((job.counts["pages_read"], job.counts["items_kept"], len(job.events)), (read, kept, kept))
        if state == "failed":
            self.assertIn(code, REASON_CODES)


class HistoryJobTest(JobCase):
    def test_an_exact_history_with_no_pattern_gives_its_purchases(self):
        for text in (TABLE, CARDS):  # two layouts, one reader
            self.asked.clear()
            walk = Walk({HISTORY: text})
            job = self.job(walk)
            self.assertEqual((walk.opened, walk.read), ([HISTORY], [HISTORY]))
            self.assert_ended(job, "done", None, read=1, kept=4)
            self.assertEqual(shown(job.events), BOUGHT)
            self.assertEqual(len(self.asked), 1)
            row = job.trace_steps[-1]
            self.assertEqual((row["tool"], row["allowed"], row["url"]), ("extract_items", True, HISTORY))
            self.assertEqual((row["args_redacted"]["history"], row["args_redacted"]["items_found"]), ("orders", 4))
            self.assertNotIn("Made-up", json.dumps(job.trace_steps))

    def test_an_empty_history_an_unread_one_and_a_failed_one_end_apart(self):
        nothing = {"items": []}
        for name, text, answer, state, code, read, history, calls in (
            ("says it is empty", EMPTY, careful, "done", None, 1, "empty", 0),
            ("layout not made out", UNREAD, careful, "failed", "order_page_not_read", 0, "unread", 0),
            ("cards that mark no product", UNMARKED, careful, "failed", "order_page_not_read", 0, "unread", 0),
            ("the text of some other page", "Welcome back", careful, "failed", "order_page_not_read", 0, "unread", 0),
            ("the model finds nothing", TABLE, lambda _: nothing, "failed", "extract_failed", 1, "orders", 1),
            ("the model invents", TABLE, lambda _: {"items": [{"order": 1, "item": 1, "name": "Gold", "price": "$1"}]},
             "failed", "extract_failed", 1, "orders", 1),
            ("the call fails", TABLE, lambda _: RuntimeError("made-up"), "failed", "extract_failed", 1, "orders", 1),
        ):  # fmt: skip
            with self.subTest(name):
                self.asked.clear()
                self.answer = answer
                job = self.job(Walk({HISTORY: text}))
                self.assert_ended(job, state, code, read=read, kept=0)
                row = job.trace_steps[-1]
                self.assertEqual((row["args_redacted"]["history"], len(self.asked)), (history, calls))
                self.assertEqual(row["model"] is None, calls == 0)

    def test_a_page_that_was_only_opened_is_never_a_read(self):
        # The history's text never came.
        self.assert_ended(self.job(Walk({})), "failed", "order_page_not_read", read=0, kept=0)
        # Approved, opened, and no page that is read.
        account = f"{HOST}/account"
        walk = Walk({account: TABLE})
        self.assert_ended(self.job(walk, [account]), "failed", "order_page_not_read", read=0, kept=0)
        self.assertEqual((walk.opened, walk.read, self.asked), ([account], [], []))

    def test_a_pattern_list_that_found_no_order_page_is_not_an_empty_history(self):
        # The walk opened the history, which only gives links, and found none to follow.
        walk = Walk({HISTORY: EMPTY})
        job = self.job(walk, [HISTORY, f"{HISTORY}/*"])
        self.assertEqual((walk.opened, walk.read, self.asked), ([HISTORY], [], []))
        self.assert_ended(job, "failed", "order_page_not_read", read=0, kept=0)
        self.assertEqual([row for row in job.trace_steps if row["tool"] == "extract_items"], [])
        # A history that is read itself and says it is empty is a read that is done.
        job = self.job(Walk({HISTORY: EMPTY}))
        self.assert_ended(job, "done", None, read=1, kept=0)
        self.assertEqual(job.trace_steps[-1]["args_redacted"]["history"], "empty")

    def test_saved_items_do_not_stand_in_for_purchases(self):
        favorites = f"{HOST}/account/favorites"
        self.answer = lambda sent: (
            careful(sent) if sent.startswith("ORDER") else {"items": [{"name": "Made-up Mug", "quantity": 1, "price": None}]}
        )
        for name, addresses, texts, state, code, read, types in (
            ("order pages wanted, none found", [HISTORY, f"{HISTORY}/*"], {}, "failed", "order_page_not_read", 1, ["saved"]),
            ("a history that gave no text", [HISTORY], {}, "failed", "order_page_not_read", 1, ["saved"]),
            ("a history not made out", [HISTORY], {HISTORY: UNREAD}, "failed", "order_page_not_read", 1, ["saved"]),
            ("a history that says it is empty", [HISTORY], {HISTORY: EMPTY}, "done", None, 2, ["saved"]),
            ("a history with orders", [HISTORY], {HISTORY: TABLE}, "done", None, 2, ["purchased"] * 4 + ["saved"]),
            ("no purchases asked for", [f"{HOST}/account"], {}, "done", None, 1, ["saved"]),
        ):  # fmt: skip
            with self.subTest(name):
                job = self.job(Walk({favorites: "My favorites\nMade-up Mug\n", **texts}), [*addresses, favorites])
                self.assert_ended(job, state, code, read=read, kept=len(types))
                self.assertEqual([event["type"] for event in job.events], types)

    def test_a_partial_read_says_what_is_missing(self):
        text = json.loads(TABLE)
        self.assertEqual(text["unread"], 1)  # the page itself has an order the script left out
        for name, change, kept, dropped, omitted in (
            ("one of four", lambda items: items[:1], 1, 0, 3),
            ("one wrong and two left out", lambda items: [items[0], {**items[1], "price": "$9.99"}], 1, 1, 2),
        ):
            with self.subTest(name):
                self.answer = lambda sent: {"items": change(careful(sent)["items"])}  # noqa: B023
                job = self.job(Walk({HISTORY: TABLE}))
                # The evidence that passed is kept, and the job says that it is not all.
                self.assert_ended(job, "done", None, read=1, kept=kept)
                self.assertEqual(job.counts["items_dropped"], dropped + omitted)
                shown_row = job.trace_steps[-1]["args_redacted"]
                self.assertEqual(
                    {key: shown_row[key] for key in ("items_found", "items_kept", "items_dropped", "items_omitted", "not_read")},
                    {"items_found": 4, "items_kept": kept, "items_dropped": dropped, "items_omitted": omitted, "not_read": 1},
                )
                line = job_line({"state": job.state, "counts": job.counts})
                self.assertIn(f"items kept {kept}, items dropped {dropped + omitted}", line)

    def test_an_unrelated_page_and_an_unapproved_link_are_not_read(self):
        account, other = f"{HOST}/account", f"{HOST}/other/purchases"
        walk = Walk({HISTORY: TABLE, account: CARDS, other: CARDS}, links={HISTORY: [other, f"{HISTORY}/A-1001"]})
        job = self.job(walk, [HISTORY, account])
        self.assertEqual((walk.opened, walk.read), ([HISTORY, account], [HISTORY]))
        self.assert_ended(job, "done", None, read=1, kept=4)

    def test_with_approved_order_pages_each_order_is_read_once(self):
        detail = f"{HISTORY}/A-1001"
        self.answer = lambda sent: {
            "order_date": "Nov 3, 2026", "items": [{"name": LAMP, "quantity": 1, "price": "$24.50"}],
        }  # fmt: skip
        walk = Walk({HISTORY: TABLE, detail: f"Nov 3, 2026\n{LAMP}\t$24.50"}, links={HISTORY: [detail]})
        job = self.job(walk, [HISTORY, f"{HISTORY}/*"])
        self.assertEqual((walk.opened, walk.read), ([HISTORY, detail], [detail]))
        self.assert_ended(job, "done", None, read=1, kept=1)
        self.assertEqual(job.events[0]["raw_ref"], detail)

    def test_two_histories_that_show_one_order_give_it_once(self):
        second = f"{HOST}/account/purchase-history"
        job = self.job(Walk({HISTORY: TABLE, second: TABLE}), [HISTORY, second])
        self.assert_ended(job, "done", None, read=2, kept=4)
        # One that was read does not cover for one that was not.
        job = self.job(Walk({HISTORY: TABLE}), [HISTORY, second])
        self.assert_ended(job, "failed", "order_page_not_read", read=1, kept=4)

    def test_an_expired_session_opens_nothing_and_signs_in_nowhere(self):
        self.checked = SignInResult(NOT_SIGNED_IN, [])
        walk = Walk({HISTORY: TABLE})
        self.assert_ended(self.job(walk), "failed", NOT_SIGNED_IN, read=0, kept=0)
        self.assertEqual((walk.opened, self.asked), ([], []))

    def test_a_blocked_walk_stays_blocked(self):
        job = self.job(Walk({}, status="blocked"))
        self.assert_ended(job, "blocked", "http_403", read=0, kept=0)

    def test_a_lost_page_block_drops_what_was_read(self):
        walk = Walk({HISTORY: TABLE}, lost=True)
        self.assert_ended(self.job(walk), "failed", "page_block_lost", read=0, kept=0)
        self.assertEqual((walk.read, self.asked), ([HISTORY], []))


class MadeUpDatabase:
    """MOCKED: stands in for the SQL between a stored event and a trait's input, in place of
    persona_purchases and trait_inputs_page (supabase/migrations). It keeps their rules that
    matter here: a purchase is stored once for its site and item_ref, a practice site's
    events are left out, and an order is one raw_ref. The SQL itself is not run here."""

    PRACTICE = ("practicesoftwaretesting", "automationexercise", "lambdatest-playground")

    def __init__(self, backend: FakeBackend):
        self.backend = backend
        self.extra: list[tuple[str, dict]] = []  # (site, event) stored some other way
        self.labels_kept: dict[str, dict] = {}
        self.published: list[list] = []

    def rows(self) -> dict[str, dict]:
        """event id -> the stored event, each once."""
        sites = {job["job_id"]: job["site"] for dream in self.backend.dreams.values() for job in dream["jobs"]}
        stored = [(sites[j], e) for j, parts in self.backend.stored.items() for e in parts.get("events", ())]
        found: dict[str, dict] = {}
        for site, event in stored + self.extra:
            if site not in self.PRACTICE:
                found.setdefault(str(uuid.uuid5(uuid.NAMESPACE_URL, f"{site} {event['item_ref']}")), event)
        return found

    def notes(self, user_id):
        return {"notes": 0, "made": 0}

    def inputs(self, user_id, tz, maker, version, page):
        items = [
            {
                "id": key, "kind": "purchased", "words": event["payload"]["name"], "month": event["occurred_at"][:7],
                "slot": None, "sitting": None, "label": self.labels_kept.get(key),
            }
            for key, event in self.rows().items()
        ]  # fmt: skip
        return {"items": items, "page": page, "pages": 1, "total": len(items)}

    def labels(self, user_id, maker, version, labels):
        self.labels_kept.update((label["id"], {k: label[k] for k in ("state", "subject", "brand")}) for label in labels)
        return {"stored": len(labels)}

    def publish(self, user_id, tz, maker, version, traits):
        self.published.append(traits)
        rows = self.rows().values()
        return {
            "counted": 0, "stored": len(traits), "searches": 0, "purchases": len(rows),
            "orders": len({event["raw_ref"] for event in rows}), "left_out": 0,
        }  # fmt: skip


class PickupToTraitTest(JobCase):
    """The real pickup, dream, reading job and traits script, in the order they run. Mocked:
    the browser and worker (Walk), both models' replies, the endpoints and the database."""

    def setUp(self):
        super().setUp()
        self.backend = FakeBackend()
        self.backend.reader_sites, self.backend.waiting_sites = [SITE], []
        self.backend.read_addresses, self.backend.allowed_hosts = [HISTORY], ["www.bestbuy.com"]
        self.database = MadeUpDatabase(self.backend)
        self.dream, self.traits = load_script("dream"), load_script("traits")
        self.scripts: list[str] = []
        self.text = CARDS

    def label_caller(self, provider, config):
        def caller(model_id, messages, schema, schema_name):
            # Every item gets one subject. The numbers and ids it adds are nobody's evidence.
            count = len(messages[-1]["content"].split("\n"))
            labels = [
                {"i": i, "subject": "home goods", "brand": None, "sensitive": False, "confidence": 0.99,
                 "evidence": ["made-up-id"]}
                for i in range(count)
            ]  # fmt: skip
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"labels": labels})))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=10),
            )

        return caller

    def run_script(self, command, environ, seconds, **_):
        name = Path(command[1]).name
        self.scripts.append(name)
        script = {"dream.py": self.dream, "traits.py": self.traits}.get(name)
        if script is None:
            return 0  # the calendar, mail and bank reads are not a part of this test
        swaps = {
            "load_config": lambda: CONFIG,
            "load_models": lambda: load_models(environ={}),
            "SpendGuard": lambda cap_usd: self.guard,
        }
        if script is self.dream:
            swaps["DreamStore"] = lambda url, token: DreamStore(url, token, post=self.backend.post)
            swaps["run_reading"] = lambda config, guard, models, site, addresses, hosts, profile: self.job(
                Walk({HISTORY: self.text}), addresses, site, models
            )
        else:
            swaps["PersonaStore"] = lambda url, token: self.database
            swaps["caller_for"] = self.label_caller
        self.out = io.StringIO()
        self.out.reconfigure = lambda **_: None
        with contextlib.ExitStack() as stack:
            for attribute, value in swaps.items():
                stack.enter_context(mock.patch.object(script, attribute, value))
            stack.enter_context(contextlib.redirect_stdout(self.out))
            stack.enter_context(contextlib.redirect_stderr(self.out))
            code = script.main(command[2:])
        self.printed = getattr(self, "printed", "") + self.out.getvalue()
        return code

    def a_dream(self) -> dict:
        """One dream from the pickup to the traits. Returns its reading job."""
        dream_id = str(uuid.uuid4())
        self.backend.post("", CONFIG.ingest_token, {
            "op": "open", "dream_id": dream_id, "user_id": USER, "sites": [SITE], "max_jobs": 2,
        })  # fmt: skip
        work = {"kind": "dream", "dream_id": dream_id, "user_id": USER}
        self.lines: list[str] = []
        run_pickup(Endpoint(work), [], run=self.run_script, environ={}, out=self.lines.append)
        jobs = [job for job in self.backend.dreams[dream_id]["jobs"] if job["role"] == "account_reader"]
        return jobs[-1]

    def test_purchases_of_one_history_become_a_trait_with_their_own_ids(self):
        self.assertIn(SITE, SITES)
        practice = {**purchases(page_text(an_order("Nov 3, 2026", ("Made-up Pliers", "$1.00")))).events[0]}
        self.database.extra.append(("practicesoftwaretesting", practice))

        job = self.a_dream()
        self.assertEqual((job["state"], job["counts"]["pages_read"], job["counts"]["items_kept"]), ("done", 1, 4))
        # The traits run once, by the pickup, after the dream and the other reads.
        self.assertEqual(
            self.scripts, ["dream.py", "read_google_calendar.py", "read_mail.py", "sync_plaid.py", "traits.py"]
        )
        rows = self.database.rows()
        self.assertEqual(len(rows), 4)
        self.assertNotIn("Made-up Pliers", json.dumps(rows))
        (trait,) = self.database.published[-1]
        self.assertEqual((trait["kind"], trait["name"]), ("interest", "interest:home goods"))
        self.assertEqual(set(trait["evidence"]), set(rows))  # each id is a stored purchase's own
        self.assertEqual(sorted(shown([rows[key] for key in trait["evidence"]])), sorted(BOUGHT))
        # Code counts: four purchases over three months, and not the model's 0.99.
        self.assertEqual((trait["value"]["purchases"], trait["value"]["months"], trait["confidence"]), (4, 3, 0.4))
        self.assertIn("from 0 searches and 4 purchases in 3 orders", self.printed)
        self.assertNotIn("Made-up", self.printed)

        # The same history read by a second dream adds no evidence.
        again = self.a_dream()
        self.assertEqual((again["state"], again["counts"]["items_kept"]), ("done", 4))
        self.assertEqual((len(self.database.rows()), self.database.published[-1]), (4, [trait]))

    def test_an_empty_or_unread_history_gives_no_trait(self):
        not_read = ("failed", "order_page_not_read", 0)
        for text, state, code, read in ((EMPTY, "done", None, 1), (UNREAD, *not_read), (UNMARKED, *not_read)):
            self.text = text
            job = self.a_dream()
            self.assertEqual((job["state"], job["reason_code"], job["counts"]["pages_read"]), (state, code, read))
            self.assertEqual((self.database.rows(), self.database.published[-1]), ({}, []))


if __name__ == "__main__":
    unittest.main()
