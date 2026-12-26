"""Step BX: one script reads a purchase history whatever its layout, in a real browser, offline.

Run in the main environment: python -m unittest discover -s tests_browser

A local headless Chrome and made-up pages set with page.set_content, so nothing reaches a
network. The whole file is skipped when no local Chrome is found.
"""

import json
import unittest
from datetime import date
from pathlib import Path

from playwright.sync_api import sync_playwright

from persona.history import items_text, purchases_from_reply, read_listing
from persona.page_read import MAX_PAGE_CHARS, READ_HISTORY_JS

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
ADDRESS = "https://www.example.com/account/purchases"
TODAY = date(2026, 12, 10)

_playwright = None
_browser = None


def setUpModule():
    global _playwright, _browser
    _playwright = sync_playwright().start()
    try:
        _browser = _playwright.chromium.launch(headless=True, channel="chrome")
    except Exception:
        _playwright.stop()
        _playwright = None
        raise unittest.SkipTest("no local Chrome was found") from None


def tearDownModule():
    if _browser is not None:
        _browser.close()
    if _playwright is not None:
        _playwright.stop()


def fixture(name: str) -> str:
    return (FIXTURES / name).read_bytes().decode("utf-8")


def card(day: str, name: str, price: str, number: str = "", more: str = "") -> str:
    """One order as a card with one item."""
    shown = f"<p>Order # {number}</p>" if number else ""
    return (
        f"<li><div><p>Order placed: {day}</p>{shown}</div>"
        f'<div><a href="/product/1">{name}</a> <span>{price}</span></div>{more}</li>'
    )


class HistoryCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.context = _browser.new_context()
        cls.page = cls.context.new_page()

    @classmethod
    def tearDownClass(cls):
        cls.context.close()

    def text_of(self, html: str) -> str:
        self.page.set_content(html)
        value = self.page.evaluate(READ_HISTORY_JS)
        self.assertEqual(set(value), {"text", "fields", "rows"})
        self.assertLessEqual(len(value["text"]), MAX_PAGE_CHARS)
        self.assertEqual((value["fields"], value["rows"]), (0, len(json.loads(value["text"])["orders"])))
        return value["text"]

    def listing(self, html: str):
        return read_listing(self.text_of(html), TODAY)

    def bought(self, html: str) -> list[tuple]:
        """(date, name, price) of each item, as the page gave them."""
        return [
            (order.placed.isoformat(), name, item.prices[0])
            for order in self.listing(html).orders
            for item in order.items
            for name in item.names
        ]

    def assert_unread(self, html: str, name: str = ""):
        listing = self.listing(html)
        self.assertEqual((listing.kind, listing.orders), ("unread", ()), name)


LAMP, TEA, SOCKS = "Made-up Desk Lamp", "Made-up Green Tea, 40 bags", "Made-up Running Socks"
BOUGHT = [
    ("2026-11-03", LAMP, "$24.50"), ("2026-11-03", TEA, "$6.25"),
    ("2026-09-14", LAMP, "$22.00"), ("2026-08-02", SOCKS, "$12.00"),
]  # fmt: skip


class LayoutsTest(HistoryCase):
    def test_a_table_and_repeated_cards_give_the_same_purchases(self):
        for name in ("purchase_history_table", "purchase_history_cards_marked"):
            self.assertEqual(self.bought(fixture(f"{name}.html")), BOUGHT, name)
            # The offline suites use the text the script gives, kept beside the page.
            self.assertEqual(self.text_of(fixture(f"{name}.html")), fixture(f"{name}.txt"), name)

    def test_the_quantity_is_the_items_own(self):
        quantities = [i.quantity for o in self.listing(fixture("purchase_history_cards_marked.html")).orders for i in o.items]
        self.assertEqual(quantities, [1, 1, 1, 3])

    def test_nothing_else_of_the_account_leaves_the_page(self):
        for name in ("purchase_history_table.html", "purchase_history_cards_marked.html"):
            text = self.text_of(fixture(name))
            for never in (
                "Robin", "example.invalid", "4242", "Example Street", "62701", "Hello", "Gold Watch", "999",
                "Hidden Watch", "Floor Lamp", "Black Tea", "Garden Hose", "$33.08", "$41.10", "$15.00",
                "Delivered", "Color",
            ):  # fmt: skip
                self.assertNotIn(never, text, f"{name}: {never}")
            # The model is not sent the order's number or date either.
            asked = items_text(read_listing(text, TODAY))
            for never in ("MADE-", "555-", "2026", "Nov", "Sep"):
                self.assertNotIn(never, asked, f"{name}: {never}")

    def test_a_flat_card_a_list_group_and_a_table_with_a_date_heading_are_read(self):
        flat = "".join(
            f"<div><span>Purchased on {day}</span><p>Item:</p><h3>{name}</h3><span>Qty: 1</span> <span>{price}</span></div>"
            for day, name, price in (("3 November 2026", LAMP, "\u20ac24,50"), ("14 Sept. 2026", TEA, "\u20ac6,25"))
        )
        self.assertEqual(
            self.bought(flat), [("2026-11-03", LAMP, "\u20ac24,50"), ("2026-09-14", TEA, "\u20ac6,25")]
        )
        row = "<tr><td>{}</td><td>{}</td><td>{}</td></tr>"
        table = "<table><tr><th>Date</th><th>Description</th><th>Price (USD)</th></tr>" + row.format(
            "2026-11-03", LAMP, "24.50"
        ) + row.format("2026-09-14", TEA, "6.25") + "</table>"
        self.assertEqual(self.bought(table), [("2026-11-03", LAMP, "24.50"), ("2026-09-14", TEA, "6.25")])

    def test_a_read_of_the_same_page_gives_the_same_text(self):
        page = fixture("purchase_history_cards_marked.html")
        self.assertEqual(self.text_of(page), self.text_of(page))


class RightOrderTest(HistoryCase):
    """Name, price and date stay with their own order, or the order is not read."""

    def test_an_undated_or_unpriced_neighbour_takes_nothing_from_an_order(self):
        good = card("Nov 3, 2026", LAMP, "$24.50", "A-1001")
        undated = f'<li><p>Processing</p><div><a href="/product/1">{TEA}</a> <span>$6.25</span></div></li>'
        listing = self.listing(f"<ul>{good}{undated}</ul>")
        self.assertEqual([i.names for o in listing.orders for i in o.items], [(LAMP,)])
        self.assertEqual(listing.unread, 1)
        total_only = f'<li><p>Order placed: Sep 14, 2026</p><a href="/product/1">{TEA}</a><p>Order total: $6.25</p></li>'
        listing = self.listing(f"<ul>{good}{total_only}</ul>")
        self.assertEqual(([i.names for o in listing.orders for i in o.items], listing.unread), ([(LAMP,)], 1))
        # The dated order has no price and the priced one no date: the two are not joined.
        unpriced = f'<li><p>Order placed: Nov 3, 2026</p><a href="/product/1">{LAMP}</a><p>Order total: $24.50</p></li>'
        self.assert_unread(f"<ul>{unpriced}{undated}</ul>")

    def test_a_part_with_two_orders_dates_or_numbers_is_not_read(self):
        item = f'<p><a href="/product/1">{LAMP}</a> <span>$24.50</span></p>'
        self.assert_unread(f"<article><p>Ordered Nov 3, 2026</p><p>Ordered Sep 14, 2026</p>{item}</article>")
        self.assert_unread(
            f"<article><p>Ordered Nov 3, 2026</p><p>Order # A-1001</p><p>Order # A-1002</p>{item}</article>"
        )

    def test_a_price_that_could_be_another_items_is_not_read(self):
        head = "<p>Order placed: Nov 3, 2026</p>"
        for name, items in (
            ("names and prices in one row", f'<a href="/a">{LAMP}</a> <i>$24.50</i> <a href="/b">{TEA}</a> <i>$6.25</i>'),
            ("two names and one price", f'<p><a href="/a">{LAMP}</a></p><p><a href="/b">{TEA}</a></p><p>$30.75</p>'),
            ("two plain names and one price", f"<p>{LAMP}</p><p>{TEA}</p><p>$30.75</p>"),
            ("only a total", f'<p><a href="/a">{LAMP}</a></p><p>Total: $26.00</p>'),
            ("only a total, label apart", f'<p><a href="/a">{LAMP}</a></p><p>Order total</p><p>$26.00</p>'),
            ("raised cents", f'<p><a href="/a">{LAMP}</a></p><p>$24<sup>50</sup></p>'),
            ("cents in a part of their own", f'<p><a href="/a">{LAMP}</a></p><p><b>$24</b><b>50</b></p>'),
            ("a refund", f'<p><a href="/a">{LAMP}</a></p><p>-$24.50</p>'),
        ):
            self.assert_unread(f"<article>{head}{items}</article>", name)

    def test_the_price_beside_the_orders_date_is_not_an_items_price(self):
        self.assert_unread(
            f'<article><div><p>Nov 3, 2026</p><p>$26.00</p></div><div><a href="/product/1">{LAMP}</a></div></article>'
        )

    def test_the_heading_of_an_order_is_not_a_purchase(self):
        items = f'<div><a href="/product/1">{LAMP}</a> <span>$24.50</span></div><div><a href="/product/1">{TEA}</a> <span>$6.25</span></div>'
        for words in ("Robin Example", "Collected at the counter"):
            # The words in the order's own line are no product's: the items below keep the
            # date, and the words go nowhere.
            text = self.text_of(f"<article><p><b>Nov 3, 2026</b> <b>{words}</b> <b>$30.75</b></p>{items}</article>")
            listing = read_listing(text, TODAY)
            self.assertEqual((listing.items, listing.unread, words in text, "$30.75" in text), (2, 0, False, False), words)
        self.assertEqual(
            self.bought(f"<article><p><b>Nov 3, 2026</b> <b>#A-1001</b> <b>$30.75</b></p>{items}</article>"),
            [("2026-11-03", LAMP, "$24.50"), ("2026-11-03", TEA, "$6.25")],
        )

    def test_a_delivery_date_is_not_an_order_date(self):
        item = f'<p><a href="/product/1">{LAMP}</a> <span>$24.50</span></p>'
        for shown in (
            "<p>Delivered Nov 6, 2026</p>", "<p>Estimated delivery</p><p>Nov 6, 2026</p>",
            "<p>Return by Nov 6, 2026</p>", "<p>Arriving Nov 6, 2026</p>",
        ):  # fmt: skip
            self.assert_unread(f"<article>{shown}{item}</article>", shown)
            self.assertEqual(
                self.bought(f"<article><p>Order placed: Nov 3, 2026</p>{shown}{item}</article>"),
                [("2026-11-03", LAMP, "$24.50")],
            )

    def test_a_date_with_no_label_is_not_used_where_orders_have_one(self):
        inner = f'<div><p>Nov 6, 2026</p><a href="/product/1">{LAMP}</a> <span>$24.50</span></div>'
        self.assertEqual(
            self.bought(f"<article><p>Order placed: Nov 3, 2026</p>{inner}</article>"), [("2026-11-03", LAMP, "$24.50")]
        )

    def test_the_end_of_one_order_does_not_label_the_next(self):
        part = '<li><p>{}</p><p><a href="/product/1">{}</a> <span>$6.25</span></p><p>Delivered</p></li>'
        self.assertEqual(
            self.bought(f"<ul>{part.format('Nov 3, 2026', LAMP)}{part.format('Sep 14, 2026', TEA)}</ul>"),
            [("2026-11-03", LAMP, "$6.25"), ("2026-09-14", TEA, "$6.25")],
        )

    def test_a_table_row_that_a_cell_above_reaches_into_is_not_read_under_the_wrong_heading(self):
        listing = self.listing(
            "<table><tr><th>Date</th><th>Item</th><th>Price</th></tr>"
            f'<tr><td rowspan="2">Nov 3, 2026</td><td>{LAMP}</td><td>$24.50</td></tr>'
            f"<tr><td>{TEA}</td><td>$6.25</td></tr></table>"
        )
        self.assertEqual([i.names for o in listing.orders for i in o.items], [(LAMP,)])
        self.assertEqual(listing.unread, 1)

    def test_a_cancelled_order_is_not_a_purchase(self):
        listing = self.listing(
            "<ul>" + card("Nov 3, 2026", LAMP, "$24.50", "A-1", "<p>Cancelled</p>")
            + card("Sep 14, 2026", TEA, "$6.25", "A-2") + "</ul>"
        )  # fmt: skip
        self.assertEqual([i.names for o in listing.orders for i in o.items], [(TEA,)])
        self.assertEqual(listing.unread, 1)


class SuggestionsTest(HistoryCase):
    def test_what_a_shop_suggests_is_never_bought(self):
        order = card("Nov 3, 2026", LAMP, "$24.50", "A-1001")
        extra = '<div><a href="/product/9">Made-up Gold Watch</a> <span>$999.00</span></div>'
        for name, html in (
            ("a section of its own", f"<ul>{order}</ul><section><h2>Recommended for you</h2>{extra}</section>"),
            ("flat after the orders", f"<ul>{order}</ul><h2>You might also like</h2>{extra}{extra}"),
            ("names at the heading's level", f"<ul>{order}</ul><h2>Similar items</h2><div><h2>Made-up Gold Watch</h2>$999.00</div>"),
            ("between two orders", f"<div>{order}</div><h3>Buy it again</h3>{extra}<div>{card('Sep 14, 2026', TEA, '$6.25')}</div>"),
            ("inside an order", "<ul>" + card("Nov 3, 2026", LAMP, "$24.50", "A-1001", f"<div><p>Customers also bought</p>{extra}</div>") + "</ul>"),
            ("a labelled strip", f'<ul>{order}</ul><div aria-label="Sponsored">{extra}</div>'),
            ("an aside", f"<ul>{order}</ul><aside>{extra}</aside>"),
        ):  # fmt: skip
            bought = [item[1] for item in self.bought(html)]
            self.assertIn(LAMP, bought, name)
            self.assertNotIn("Made-up Gold Watch", bought, name)

    def test_suggestions_alone_are_neither_purchases_nor_an_empty_history(self):
        self.assert_unread(
            '<h2>Recommended for you</h2><div><a href="/product/9">Made-up Gold Watch</a> <span>$999.00</span></div>'
        )


class EmptyAndUnreadTest(HistoryCase):
    SAYS = "<h1>Purchase history</h1><p>You have no purchases yet.</p>"

    def test_a_history_is_empty_only_when_the_page_says_so(self):
        extra = '<section><h2>Recommended for you</h2><a href="/product/9">Made-up Mug</a> <span>$9.00</span></section>'
        for html in (
            self.SAYS, self.SAYS + extra, "<p>You haven't placed any orders.</p>", "<p>No orders to show</p>",
            "<p>Looks like you don\u2019t have any orders yet.</p>",
        ):  # fmt: skip
            self.assertEqual(self.listing(html).kind, "empty", html)

    def test_anything_less_sure_is_unread(self):
        for name, html in (
            ("a blank page", ""),
            ("only a heading", "<h1>Purchase history</h1>"),
            ("no order in a period", "<p>You have no orders in the last 30 days.</p>"),
            ("no recent order", "<p>No recent orders</p>"),
            ("a period is chosen", self.SAYS + "<select><option>Past 3 months</option></select>"),
            ("a year is chosen", self.SAYS + "<p>Showing 2026</p>"),
            ("still loading", self.SAYS + '<div aria-busy="true">Loading</div>'),
            ("a sign-in form", self.SAYS + '<input type="password">'),
            ("an order beside it", self.SAYS + "<p>Order # A-1001</p>"),
            ("a price beside it", self.SAYS + "<p>Made-up Mug</p><p>$9.00</p>"),
            ("a date in numbers beside it", self.SAYS + "<p>11/03/2026</p>"),
            ("hidden words", '<p style="display: none">You have no purchases yet.</p><p>Oops</p>'),
            ("an error", "<p>Something went wrong. We could not load your orders.</p>"),
            ("dates in numbers only", f'<article><p>11/03/2026</p><a href="/product/1">{LAMP}</a> <span>$24.50</span></article>'),
        ):
            self.assert_unread(html, name)

    def test_a_long_history_is_cut_at_whole_orders(self):
        page = "<ul>" + "".join(
            card("Nov 3, 2026", f"Made-up Thing {n} " + "x" * 150, "$1.00", f"A-{n:04}") for n in range(300)
        ) + "</ul>"
        data = json.loads(self.text_of(page))
        self.assertEqual(len(data["orders"]) + data["unread"], 300)
        self.assertGreater(len(data["orders"]), 50)

    def test_a_page_with_no_body_is_unread(self):
        self.page.set_content("<p>x</p>")
        self.page.evaluate("document.body.remove()")
        self.assertEqual(read_listing(self.page.evaluate(READ_HISTORY_JS)["text"], TODAY).kind, "unread")


class EvidenceTest(HistoryCase):
    """From a page to the events, with a made-up reply in place of the model."""

    def events(self, html: str) -> list[dict]:
        listing = self.listing(html)
        reply = {
            "items": [
                {"order": o, "item": i, "name": item.names[0], "price": item.prices[0]}
                for o, order in enumerate(listing.orders, start=1)
                for i, item in enumerate(order.items, start=1)
            ]
        }
        return purchases_from_reply(json.dumps(reply), listing, ADDRESS).events

    def test_both_layouts_give_four_purchases_of_three_orders(self):
        for name in ("purchase_history_table.html", "purchase_history_cards_marked.html"):
            events = self.events(fixture(name))
            self.assertEqual(
                [(e["occurred_at"][:10], e["payload"]["name"], e["payload"]["price"]) for e in events], BOUGHT, name
            )
            self.assertEqual((len({e["item_ref"] for e in events}), len({e["raw_ref"] for e in events})), (4, 3))

    def test_keys_do_not_move_when_a_new_order_comes_first(self):
        old = card("Nov 3, 2026", LAMP, "$24.50", "A-1001") + card("Sep 14, 2026", LAMP, "$22.00", "A-0907")
        before = {e["item_ref"] for e in self.events(f"<ul>{old}</ul>")}
        after = [e["item_ref"] for e in self.events(f"<ul>{card('Dec 1, 2026', LAMP, '$25.00', 'A-1201')}{old}</ul>")]
        self.assertEqual((len(before), len(after)), (2, 3))
        self.assertEqual(before, set(after[1:]))


if __name__ == "__main__":
    unittest.main()
