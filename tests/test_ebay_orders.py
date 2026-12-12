"""Step M: the eBay orders collector and its import script. No network: made-up replies."""

import contextlib
import importlib.util
import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree

import httpx

from persona.collectors import ebay_orders
from persona.collectors.ebay_orders import (
    SKIP_BAD_PRICE,
    SKIP_BAD_QUANTITY,
    SKIP_BAD_TIME,
    SKIP_NO_LINE_ID,
    SKIP_NO_ORDER_ID,
    SKIP_NO_TITLE,
    SKIP_NOT_COMPLETED,
    SKIP_REASONS,
    SKIP_REPEATED_LINE,
    OrdersReplyError,
    build_events,
    orders_request,
    parse_orders,
)
from persona.config import Config

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = (ROOT / "tests" / "fixtures" / "ebay_orders.xml").read_text(encoding="utf-8")
spec = importlib.util.spec_from_file_location("import_ebay_orders", ROOT / "scripts" / "import_ebay_orders.py")
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

USER = "11111111-2222-4333-8444-555555555555"
TOKEN = "FAKE-EBAY-USER-TOKEN-v^1.1#i^1#made-up"
INGEST_TOKEN = "FAKE-INGEST-TOKEN-789"
NOW = datetime(2026, 12, 12, 20, 0, 0, tzinfo=timezone.utc)
CONFIG = Config(
    tinfoil_api_key="dummy", kernel_api_key="dummy",
    ingest_url="https://backend.invalid/functions/v1/ingest", ingest_token=INGEST_TOKEN,
)  # fmt: skip
# Everything in the fixture that says who the buyer or the seller is, or where they live.
PRIVATE = (
    "Jane", "Madeup", "Nowhere", "Madeupville", "99999", "555 0100", "example.com",
    "buyer-madeup-77", "seller-madeup-88",
)  # fmt: skip
EVENTS = [
    {
        "collector": "api", "type": "purchased", "occurred_at": "2026-11-03T14:22:10Z",
        "item_ref": "line:1100-2200", "merchant": "eBay", "category": None, "amount": 14.15,
        "currency": "USD", "raw_ref": None,
        "payload": {"name": "Made-up Desk Lamp, Brass", "quantity": 1, "price": "14.15"},
    },
    {
        "collector": "api", "type": "purchased", "occurred_at": "2026-11-03T14:22:10Z",
        "item_ref": "line:1101-2201", "merchant": "eBay", "category": None, "amount": 7.0,
        "currency": "USD", "raw_ref": None,
        "payload": {"name": "Made-up USB Cable", "quantity": 2, "price": "3.5"},
    },
    {
        "collector": "api", "type": "purchased", "occurred_at": "2026-11-19T09:05:44Z",
        "item_ref": "line:1304-2404", "merchant": "eBay", "category": None, "amount": 30.015,
        "currency": "GBP", "raw_ref": None,
        "payload": {"name": "Made-up Good Line In Pounds", "quantity": 3, "price": "10.005"},
    },
]  # fmt: skip


def reply(orders: str = "", ack: str = "Success", more: bool = False, errors: str = "") -> str:
    return (
        f'<GetOrdersResponse xmlns="urn:ebay:apis:eBLBaseComponents"><Ack>{ack}</Ack>{errors}'
        f"<HasMoreOrders>{'true' if more else 'false'}</HasMoreOrders>"
        f"<OrderArray>{orders}</OrderArray></GetOrdersResponse>"
    )


def order(line_id: str, title: str = "Made-up Thing", status: str = "Completed") -> str:
    return (
        f"<Order><OrderID>o-{line_id}</OrderID><OrderStatus>{status}</OrderStatus>"
        "<CreatedTime>2026-12-01T10:00:00.000Z</CreatedTime><TransactionArray><Transaction>"
        f"<Item><Title>{title}</Title></Item><QuantityPurchased>1</QuantityPurchased>"
        f'<TransactionPrice currencyID="USD">2.00</TransactionPrice>'
        f"<OrderLineItemID>{line_id}</OrderLineItemID></Transaction></TransactionArray></Order>"
    )


class RequestTest(unittest.TestCase):
    def test_the_body_asks_for_the_buyers_orders_in_the_window_and_holds_no_token(self):
        body = orders_request(NOW - timedelta(days=30), NOW, 3)
        root = ElementTree.fromstring(body)
        space = "{urn:ebay:apis:eBLBaseComponents}"
        self.assertEqual(root.tag, f"{space}GetOrdersRequest")
        values = {child.tag.removeprefix(space): child.text for child in root}
        self.assertEqual(values["OrderRole"], "Buyer")
        self.assertEqual(values["OrderStatus"], "All")
        self.assertEqual(values["CreateTimeFrom"], "2026-11-12T20:00:00.000Z")
        self.assertEqual(values["CreateTimeTo"], "2026-12-12T20:00:00.000Z")
        page = root.find(f"{space}Pagination")
        self.assertEqual([child.text for child in page], ["100", "3"])
        for word in ("RequesterCredentials", "eBayAuthToken", "Token"):
            self.assertNotIn(word, body)

    def test_a_window_or_a_page_that_makes_no_sense_is_refused(self):
        with self.assertRaises(ValueError):
            orders_request(NOW, NOW, 1)
        with self.assertRaises(ValueError):
            orders_request(NOW.replace(tzinfo=None), NOW, 1)
        for page in (0, -1, True, "1"):
            with self.assertRaises(ValueError):
                orders_request(NOW - timedelta(days=1), NOW, page)


class ParseTest(unittest.TestCase):
    def test_the_fixture_gives_three_lines_and_every_skip_is_counted(self):
        page = parse_orders(FIXTURE)
        self.assertEqual((page.ack, page.ok, page.has_more, page.error_codes), ("Success", True, False, []))
        self.assertEqual(page.orders, 6)
        self.assertEqual(
            page.orders_skipped, {SKIP_NOT_COMPLETED: 2, SKIP_NO_ORDER_ID: 1, SKIP_BAD_TIME: 1}
        )
        self.assertEqual(
            page.skipped,
            {SKIP_NO_LINE_ID: 1, SKIP_NO_TITLE: 1, SKIP_BAD_QUANTITY: 1, SKIP_BAD_PRICE: 1,
             SKIP_REPEATED_LINE: 1},
        )  # fmt: skip
        self.assertEqual(set(page.orders_skipped) | set(page.skipped), set(SKIP_REASONS))
        self.assertEqual(build_events(page.lines), EVENTS)

    def test_nothing_about_the_buyer_or_the_seller_enters_an_event_or_a_count(self):
        page = parse_orders(FIXTURE)
        text = json.dumps(build_events(page.lines)) + repr(page)
        for private in PRIVATE:
            self.assertIn(private, FIXTURE)  # it is in the reply
            self.assertNotIn(private, text, private)  # and nowhere in what is kept
        for line in page.lines:
            self.assertEqual(set(line), {"line_id", "created", "title", "quantity", "unit_price", "currency"})

    def test_a_line_seen_on_an_earlier_page_is_skipped_and_a_failed_one_hides_nothing(self):
        seen: set[str] = set()
        first = parse_orders(reply(order("1-1") + order("1-2")), seen)
        second = parse_orders(reply(order("1-2") + order("1-3")), seen)
        self.assertEqual([line["line_id"] for line in first.lines], ["1-1", "1-2"])
        self.assertEqual([line["line_id"] for line in second.lines], ["1-3"])
        self.assertEqual(second.skipped[SKIP_REPEATED_LINE], 1)
        # A line that failed a check is not marked as seen.
        seen = set()
        bad = order("1-9", title=" ")
        page = parse_orders(reply(bad + order("1-9")), seen)
        self.assertEqual((len(page.lines), page.skipped[SKIP_NO_TITLE]), (1, 1))

    def test_only_a_completed_order_becomes_events(self):
        for status in ("Active", "Cancelled", "Inactive", "CancelPending", "", "completed"):
            page = parse_orders(reply(order("1-1", status=status)))
            self.assertEqual((page.lines, page.orders_skipped[SKIP_NOT_COMPLETED]), ([], 1), status)

    def test_each_bad_value_is_refused(self):
        good = order("1-1")
        for name, old, new, reason in (
            ("a negative price", ">2.00<", ">-2.00<", SKIP_BAD_PRICE),
            ("a price in words", ">2.00<", ">two<", SKIP_BAD_PRICE),
            ("a price with a comma", ">2.00<", ">2,00<", SKIP_BAD_PRICE),
            ("a lower-case currency", 'currencyID="USD"', 'currencyID="usd"', SKIP_BAD_PRICE),
            ("a long currency", 'currencyID="USD"', 'currencyID="USDX"', SKIP_BAD_PRICE),
            ("a quantity of 1.5", "<QuantityPurchased>1<", "<QuantityPurchased>1.5<", SKIP_BAD_QUANTITY),
            ("a negative quantity", "<QuantityPurchased>1<", "<QuantityPurchased>-1<", SKIP_BAD_QUANTITY),
            ("a line id with a space", ">1-1<", ">1 1<", SKIP_NO_LINE_ID),
            ("a line id with markup", ">1-1<", ">1&lt;1<", SKIP_NO_LINE_ID),
        ):
            self.assertIn(old, good, name)
            page = parse_orders(reply(good.replace(old, new)))
            self.assertEqual((page.lines, page.skipped[reason]), ([], 1), name)
        bad_time = good.replace("2026-12-01T10:00:00.000Z", "2026-12-01 10:00:00")
        self.assertEqual(parse_orders(reply(bad_time)).orders_skipped[SKIP_BAD_TIME], 1)

    def test_a_title_is_cut_at_300_characters(self):
        page = parse_orders(reply(order("1-1", title="x" * 400)))
        self.assertEqual(len(build_events(page.lines)[0]["payload"]["name"]), 300)

    def test_a_failure_carries_the_numeric_codes_and_nothing_else(self):
        errors = (
            "<Errors><ShortMessage>Auth token is invalid.</ShortMessage>"
            f"<LongMessage>Token {TOKEN} is bad</LongMessage><ErrorCode>931</ErrorCode>"
            "<SeverityCode>Error</SeverityCode></Errors>"
            "<Errors><ErrorCode>not a number</ErrorCode></Errors>"
        )
        page = parse_orders(reply(ack="Failure", errors=errors))
        self.assertEqual((page.ack, page.ok, page.error_codes), ("Failure", False, ["931", "unknown"]))
        self.assertNotIn("Auth token", repr(page))
        self.assertNotIn(TOKEN, repr(page))
        self.assertTrue(parse_orders(reply(ack="Warning")).ok)
        self.assertFalse(parse_orders(reply(ack="PartialFailure")).ok)

    def test_a_reply_that_is_not_a_get_orders_reply_is_an_error_that_quotes_nothing(self):
        for text in ("", "not xml", "<html><body>Jane Madeup</body></html>",
                     '<Other xmlns="urn:ebay:apis:eBLBaseComponents"/>', "<GetOrdersResponse/>", None, 5):  # fmt: skip
            with self.assertRaises(OrdersReplyError) as raised:
                parse_orders(text)
            self.assertNotIn("Jane", str(raised.exception))
            self.assertIsNone(raised.exception.__cause__)

    def test_a_reply_with_no_orders_is_an_empty_page(self):
        page = parse_orders('<GetOrdersResponse xmlns="urn:ebay:apis:eBLBaseComponents"><Ack>Success</Ack></GetOrdersResponse>')
        self.assertEqual((page.ok, page.orders, page.lines, page.has_more), (True, 0, [], False))
        self.assertEqual(build_events([]), [])

    def test_the_collector_makes_no_call_and_reads_no_file(self):
        source = Path(ebay_orders.__file__).read_text(encoding="utf-8")
        for word in ("httpx", "requests", "urllib", "open(", "print("):
            self.assertNotIn(word, source, word)


class ScriptCase(unittest.TestCase):
    def setUp(self):
        self.pages: list = [FIXTURE]  # what eBay answers, call by call: text, (status, text) or an error
        self.calls: list[tuple[str, str]] = []  # (token, body) of each call to eBay
        self.sent: list[dict] = []  # every body sent to ingest
        self.ingest_status = 200
        self.token = TOKEN

    def post(self, token: str, body: str) -> tuple[int, str]:
        self.calls.append((token, body))
        answer = self.pages.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer if isinstance(answer, tuple) else (200, answer)

    def send(self, url: str, token: str, body: dict) -> tuple[int, str]:
        self.assertEqual((url, token), (CONFIG.ingest_url, INGEST_TOKEN))
        self.sent.append(body)
        if self.ingest_status != 200:
            return self.ingest_status, json.dumps({"error": "made-up refusal"})
        count = len(body["events"])
        return 200, json.dumps({"received": count, "inserted": count, "duplicates": 0})

    def main(self, *arguments: str) -> tuple[int, str]:
        printed = io.StringIO()
        with (
            mock.patch.object(script, "read_token", lambda: self.token),
            mock.patch.object(script, "load_config", lambda: CONFIG),
            contextlib.redirect_stdout(printed),
            contextlib.redirect_stderr(printed),
        ):
            try:
                code = script.main(["--user", USER, *arguments], post=self.post, send=self.send, now=lambda: NOW)
            except SystemExit as stop:
                code = stop.code
        text = printed.getvalue()
        # Nothing printed holds a token, a title, a price or anything about a person.
        for hidden in (TOKEN, INGEST_TOKEN, "Made-up", "14.15", "1100-2200", *PRIVATE):
            self.assertNotIn(hidden, text, hidden)
        return code, text


class ScriptTest(ScriptCase):
    def test_a_dry_run_reads_counts_and_stores_nothing(self):
        code, text = self.main()
        self.assertEqual(code, 0)
        self.assertEqual(self.sent, [])
        lines = text.splitlines()
        self.assertEqual(lines[:4], ["pages read: 1", "orders read: 6", "events built: 3", "orders and lines skipped: 9"])
        self.assertIn(f"  {SKIP_NOT_COMPLETED}: 2", lines)
        self.assertIn(f"  {SKIP_REPEATED_LINE}: 1", lines)
        self.assertEqual(lines[-1], "Dry run: nothing was stored. Add --send to store the events.")

    def test_the_token_goes_in_the_call_and_the_window_is_inside_90_days(self):
        self.main()
        token, body = self.calls[0]
        self.assertEqual(token, TOKEN)
        self.assertNotIn(TOKEN, body)
        self.assertIn("<CreateTimeTo>2026-12-12T19:58:00.000Z</CreateTimeTo>", body)
        self.assertIn("<CreateTimeFrom>2026-09-13T20:01:00.000Z</CreateTimeFrom>", body)
        started = datetime(2026, 9, 13, 20, 1, tzinfo=timezone.utc)
        self.assertLess(NOW - started, timedelta(days=90))
        self.setUp()
        self.main("--days", "7")
        self.assertIn("<CreateTimeFrom>2026-12-05T20:01:00.000Z</CreateTimeFrom>", self.calls[0][1])

    def test_send_stores_the_events_for_the_site_ebay(self):
        code, text = self.main("--send")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.sent), 1)
        body = self.sent[0]
        self.assertEqual((body["site"], body["user_id"], body["events"]), ("ebay", USER, EVENTS))
        self.assertRegex(body["run_id"], r"^[0-9a-f-]{36}$")
        self.assertEqual(set(body), {"site", "user_id", "run_id", "events"})
        self.assertIn("Totals: received 3, inserted 3, duplicates 0", text)

    def test_every_page_is_read_until_ebay_has_no_more(self):
        self.pages = [reply(order("1-1"), more=True), reply(order("1-2"), more=True), reply(order("1-2") + order("1-3"))]
        code, text = self.main("--send")
        self.assertEqual(code, 0)
        self.assertEqual([body.count("<PageNumber>") for _, body in self.calls], [1, 1, 1])
        for number, (_, body) in enumerate(self.calls, start=1):
            self.assertIn(f"<PageNumber>{number}</PageNumber>", body)
        self.assertEqual([event["item_ref"] for event in self.sent[0]["events"]], ["line:1-1", "line:1-2", "line:1-3"])
        self.assertIn("pages read: 3", text)

    def test_a_read_that_is_not_whole_stores_nothing(self):
        for name, pages, words in (
            ("a failure on page 2", [reply(order("1-1"), more=True), reply(ack="Failure", errors="<Errors><ErrorCode>931</ErrorCode></Errors>")],
             "eBay answered Failure on page 2. Error codes: 931. Stopped."),
            ("HTTP 500", [(500, "made-up body with Jane Madeup")], "eBay replied HTTP 500 on page 1. Stopped."),
            ("not XML", ["<html>"], "The reply is not XML. Page 1. Stopped."),
            ("a lost connection", [httpx.ConnectError(f"made-up failure with {TOKEN}")],
             "The connection to eBay failed (ConnectError). Stopped."),
            ("no Ack", ['<GetOrdersResponse xmlns="urn:ebay:apis:eBLBaseComponents"/>'],
             "eBay answered with no Ack on page 1. Error codes: none given. Stopped."),
        ):
            self.setUp()
            self.pages = pages
            code, text = self.main("--send")
            self.assertEqual((code, self.sent), (1, []), name)
            self.assertEqual(text.strip(), words, name)

    def test_more_pages_than_the_cap_stores_nothing(self):
        self.pages = [reply(order(f"1-{number}"), more=True) for number in range(60)]
        code, text = self.main("--send")
        self.assertEqual((code, self.sent, len(self.calls)), (1, [], script.MAX_PAGES))
        self.assertIn("still had more orders after 50 pages", text)

    def test_no_token_makes_no_call(self):
        self.token = ""
        code, text = self.main("--send")
        self.assertEqual((code, self.calls, self.sent), (1, [], []))
        self.assertIn("EBAY_USER_TOKEN is not set", text)

    def test_nothing_to_store_sends_nothing(self):
        self.pages = [reply(order("1-1", status="Cancelled"))]
        code, text = self.main("--send")
        self.assertEqual((code, self.sent), (0, []))
        self.assertIn("Nothing to store.", text)

    def test_a_refusal_from_ingest_ends_with_1(self):
        self.ingest_status = 400
        code, text = self.main("--send")
        self.assertEqual(code, 1)
        self.assertIn("Ingest replied 400", text)

    def test_days_outside_1_to_90_and_a_user_that_is_no_uuid_are_refused(self):
        for arguments in (("--days", "0"), ("--days", "91"), ("--days", "x")):
            self.setUp()
            code, _ = self.main(*arguments)
            self.assertEqual((code, self.calls), (2, []))
        printed = io.StringIO()
        with contextlib.redirect_stderr(printed), self.assertRaises(SystemExit):
            script.main(["--user", "someone"], post=self.post, send=self.send)
        self.assertEqual(self.calls, [])


class TokenTest(unittest.TestCase):
    def test_the_token_is_read_from_the_environment_first_then_from_the_env_file(self):
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text(f"EBAY_USER_TOKEN='{TOKEN}'\nOTHER=x\n", encoding="utf-8")
            self.assertEqual(script.read_token({}, path), TOKEN)
            self.assertEqual(script.read_token({"EBAY_USER_TOKEN": " from-env "}, path), "from-env")
            self.assertEqual(script.read_token({}, Path(folder) / "missing"), "")

    def test_the_call_sends_the_token_in_a_header_to_ebay_only(self):
        seen = {}

        class Client:
            def __init__(self, **keywords):
                seen["client"] = keywords

            def __enter__(self):
                return self

            def __exit__(self, *arguments):
                return False

            def post(self, url, content, headers):
                seen.update(url=url, content=content, headers=headers)
                return mock.Mock(status_code=200, text="<x/>")

        with mock.patch.object(script.httpx, "Client", Client):
            self.assertEqual(script.post_orders(TOKEN, "<body/>"), (200, "<x/>"))
        self.assertEqual(seen["url"], "https://api.ebay.com/ws/api.dll")
        self.assertEqual(seen["client"]["trust_env"], False)
        self.assertEqual(seen["headers"]["X-EBAY-API-IAF-TOKEN"], TOKEN)
        self.assertEqual(seen["headers"]["X-EBAY-API-CALL-NAME"], "GetOrders")
        self.assertNotIn(TOKEN.encode(), seen["content"])


if __name__ == "__main__":
    unittest.main()
