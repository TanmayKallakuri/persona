"""Step BX: what a purchase history has to show before a model is asked, in a real browser.

Run in the main environment: python -m unittest discover -s tests_browser

Each made-up snippet is the body of a fresh page. It goes through READ_HISTORY_JS,
read_listing and read_history with a caller that records the whole outbound request, so a
test says what a model would have been sent and not only what was stored. No model, no
network and no real account. The whole file is skipped when no local Chrome is found.
"""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from playwright.sync_api import sync_playwright

from persona.extract import ROLE
from persona.history import read_history, read_listing
from persona.models import load_models
from persona.page_read import READ_HISTORY_JS
from persona.spend import SpendGuard

ADDRESS = "https://www.example.com/account/purchases"
AS_OF = date(2026, 12, 1)
PLACED = "<p>Order placed: Nov 3, 2026</p>"
LAMP = ("2026-11-03", "Desk lamp", "$20.00")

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


def first_texts(sent: str) -> list[dict]:
    """A reply that takes the first text of each item it was sent as the name and the last
    as the price: a model that trusts whatever it is given."""
    items, order = [], 0
    for line in sent.split("\n"):
        head, *shown = line.split("\t")
        if head.startswith("ORDER "):
            order = int(head.removeprefix("ORDER "))
        elif head.startswith("ITEM "):
            items.append({"order": order, "item": int(head.removeprefix("ITEM ")), "name": shown[0], "price": shown[-1]})
    return items


class EvidenceCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(cap_usd=1.0, path=Path(folder.name) / "spend.json")
        self.model = load_models(environ={}).model_for(ROLE)

    def read(self, body: str, reply=first_texts):
        """The body of a fresh page, read. Returns the call, and keeps the listing and every
        outbound request."""
        context = _browser.new_context()
        try:
            page = context.new_page()
            page.set_content(f"<!doctype html><html><body>{body}</body></html>")
            self.text = page.evaluate(READ_HISTORY_JS)["text"]
        finally:
            context.close()
        self.listing = read_listing(self.text, AS_OF)
        self.requests: list[str] = []

        def caller(model_id, messages, schema, schema_name):
            self.requests.append(json.dumps([model_id, messages, schema, schema_name]))
            sent = messages[-1]["content"].removeprefix("<page_text>\n").removesuffix("\n</page_text>")
            items = reply(sent) if callable(reply) else reply
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"items": items})))],
                usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
            )

        self.call = read_history(self.guard, self.model, caller, ADDRESS, self.text, AS_OF)
        return self.call

    def bought(self) -> list[tuple]:
        events = self.call.extraction.events if self.call.code is None else []
        return [(e["occurred_at"][:10], e["payload"]["name"], e["payload"]["price"]) for e in events]

    def assert_never_asked(self, body: str, name: str = ""):
        """Unread, no model asked and nothing stored."""
        self.read(body)
        self.assertEqual((self.listing.kind, len(self.requests), self.bought()), ("unread", 0, []), name)
        self.assertEqual(self.call.code, "order_page_not_read", name)

    def assert_nowhere(self, marker: str, name: str = ""):
        """The marker is in no request, no event, no trace part and no code."""
        for kept in (*self.requests, json.dumps(self.call.extraction.events), json.dumps(self.call.found), repr(self.call)):
            self.assertFalse(marker in kept, name)  # no assertNotIn: it would print the text

    def assert_bought(self, body: str, *items: tuple, name: str = ""):
        self.read(body)
        self.assertEqual(self.bought(), list(items), name)
        self.assertEqual(len(self.requests), 1, name)


class ProductNameTest(EvidenceCase):
    """Probe 1: a name is sent only when the page's structure says it is the product's."""

    MARKER = "Synthetic private sentinel"
    # The probe as it was reported, and inside an order, where the grouping is no reason to
    # leave it unread: then only the name rule can keep the marker back.
    ITEM = f"<div><h3>{MARKER}</h3><a>Desk lamp</a><p>$20.00</p></div>"

    def test_a_heading_beside_the_product_is_never_sent(self):
        for wrap in ("<main>{}</main>", "<main><article>{}</article></main>", "<ul><li>{}</li></ul>"):
            self.read(wrap.format(PLACED + self.ITEM))
            self.assert_nowhere(self.MARKER, wrap)
            self.assertIn(self.bought(), ([], [LAMP]), wrap)

    def test_no_other_words_or_markup_is_sent_either(self):
        other = "Jordan Example, 2nd floor"
        for name, item in (
            ("a bold line", f"<div><strong>{other}</strong><a>Desk lamp</a><p>$20.00</p></div>"),
            ("a role heading", f'<div><div role="heading">{other}</div><a>Desk lamp</a><p>$20.00</p></div>'),
            ("a link before the product's", f"<div><a>{other}</a><a>Desk lamp</a><p>$20.00</p></div>"),
            ("a link beside a plain product", f"<div><a>{other}</a><p>Desk lamp</p><p>$20.00</p></div>"),
            ("a linked heading beside a plain product", f"<div><h4><a>{other}</a></h4><p>Desk lamp</p><p>$20.00</p></div>"),
            ("a heading one level out", f"<div><h3>{other}</h3><div><a>Desk lamp</a><p>$20.00</p></div></div>"),
            ("a link next to the price", f"<div><p>Desk lamp</p><div><a>{other}</a><p>$20.00</p></div></div>"),
            ("a heading on its own", f"<div><h3>{other}</h3><p>$20.00</p></div>"),
            ("two parts in one link", f"<div><a><span>{other}</span> <span>Desk lamp</span></a><p>$20.00</p></div>"),
            ("words after the link", f"<div><p><a>Desk lamp</a> for {other}</p><p>$20.00</p></div>"),
            ("a name label", f"<div><p>Name: {other}</p><p>Qty: 1</p><p>$20.00</p></div>"),
            ("a link to a person", f'<div><a href="/people/7">{other}</a><p>Qty: 1</p><p>$20.00</p></div>'),
            ("a link to an address", f'<div><a href="mailto:x@example.invalid">{other}</a><p>$20.00</p></div>'),
            ("a line on its own", f"<div><p>{other}</p><p>$20.00</p></div>"),
            ("after a product link", f'<div><a href="/product/1">Desk lamp</a><h3>{other}</h3><p>$20.00</p></div>'),
        ):
            self.read(f"<main><article>{PLACED}{item}</article></main>")
            self.assert_nowhere(other, name)
            self.assertIn(self.bought(), ([], [LAMP]), name)

    def test_a_table_row_sends_no_text_of_another_column(self):
        for name, table in (
            ("no headings", "<table><tr><td>Nov 3, 2026</td><td>{}</td><td>Desk lamp</td><td>$20.00</td></tr></table>"),
            ("a recipient's column", "<table><tr><th>Order date</th><th>Recipient name</th><th>Price</th></tr>"
             "<tr><td>Nov 3, 2026</td><td>{}</td><td>$20.00</td></tr></table>"),
            ("beside the product's", "<table><tr><th>Order date</th><th>Sent to</th><th>Product</th><th>Price</th></tr>"
             "<tr><td>Nov 3, 2026</td><td><a>{}</a></td><td>Desk lamp</td><td>$20.00</td></tr></table>"),
            ("a row that does not fit the headings", "<table><tr><th>Order date</th><th>Name</th><th>Price</th></tr>"
             "<tr><td>Nov 3, 2026</td><td><a>{}</a></td><td></td><td>$20.00</td></tr></table>"),
        ):  # fmt: skip
            self.read(table.format(self.MARKER))
            self.assert_nowhere(self.MARKER, name)
            self.assertIn(self.bought(), ([], [LAMP]), name)

    def test_a_name_the_structure_supports_is_still_read(self):
        for name, item in (
            ("a link", "<a>Desk lamp</a><p>$20.00</p>"),
            ("a linked heading", "<h3><a>Desk lamp</a></h3><p>$20.00</p>"),
            ("a heading in a link", "<a><h3>Desk lamp</h3></a><p>$20.00</p>"),
            ("a heading of a line with a quantity", "<h3>Desk lamp</h3><p>Qty: 1</p><p>$20.00</p>"),
            ("a label", "<p>Product:</p><p>Desk lamp</p><p>$20.00</p>"),
            ("a product link beside other words", '<a href="/product/1">Desk lamp</a><p>Matte, tall</p><p>$20.00</p>'),
            ("microdata", '<div itemscope itemtype="https://schema.org/Product"><b itemprop="name">Desk lamp</b>'
             "<i>Matte, tall</i><p>$20.00</p></div>"),
        ):  # fmt: skip
            self.assert_bought(f"<main><article>{PLACED}<div>{item}</div></article></main>", LAMP, name=name)


class SameOrderTest(EvidenceCase):
    """Probe 2: a date and an item are one order's only when the page groups them."""

    ITEM = "<a>Desk lamp</a><p>$20.00</p>"

    def test_two_independent_parts_are_not_one_order(self):
        for name, body in (
            ("as reported", f"<main><section>{PLACED}</section><section>{self.ITEM}</section></main>"),
            ("in one more wrapper", f"<main><div><section>{PLACED}</section><section>{self.ITEM}</section></div></main>"),
            ("in one more section", f"<main><section><section>{PLACED}</section><section>{self.ITEM}</section></section></main>"),
            ("in one article", f"<main><article><section>{PLACED}</section><section>{self.ITEM}</section></article></main>"),
            ("under the title of the list", f"<main><section><h2>Your orders</h2><div>{PLACED}</div><div>{self.ITEM}</div></section></main>"),
            ("in a part labelled as the list", f'<section aria-label="Purchase history"><div>{PLACED}</div><div>{self.ITEM}</div></section>'),
            ("in one cell of a table that only sets places", f"<table><tr><td><div>{PLACED}</div><div>{self.ITEM}</div></td></tr></table>"),
            ("articles", f"<main><article>{PLACED}</article><article>{self.ITEM}</article></main>"),
            ("plain parts", f"<main><div>{PLACED}</div><div>{self.ITEM}</div></main>"),
            ("two entries of one list", f"<main><ul><li>{PLACED}</li><li>{self.ITEM}</li></ul></main>"),
            ("only the page in common", f"<main>{PLACED}{self.ITEM}</main>"),
            ("only the body in common", f"{PLACED}{self.ITEM}"),
            ("a line above a part", f"<main>{PLACED}<div>{self.ITEM}</div></main>"),
            ("an order's number with the date only", f"<main><div>{PLACED}<p>Order # A-1001</p></div><div>{self.ITEM}</div></main>"),
        ):  # fmt: skip
            self.assert_never_asked(body, name)

    def test_an_explicit_group_is_one_order(self):
        for name, body in (
            ("an article", f"<main><article>{PLACED}<div>{self.ITEM}</div></article></main>"),
            ("a section", f"<main><section>{PLACED}<div>{self.ITEM}</div></section></main>"),
            ("an article with a head", f"<article><header>{PLACED}</header><section>{self.ITEM}</section></article>"),
            ("the date is the entry's own text", f"<ul><li>Order placed: Nov 3, 2026<div>{self.ITEM}</div></li></ul>"),
            ("a list entry", f"<ol><li><div>{PLACED}</div><div>{self.ITEM}</div></li></ol>"),
            ("a role", f'<div role="listitem"><div>{PLACED}</div><div>{self.ITEM}</div></div>'),
            ("a part named an order", f'<div class="order-card"><div>{PLACED}</div><div>{self.ITEM}</div></div>'),
            ("a part labelled an order", f'<div aria-label="Order A-1001"><div>{PLACED}</div><div>{self.ITEM}</div></div>'),
        ):
            self.assert_bought(body, LAMP, name=name)

    def test_repeated_parts_that_each_hold_one_order_are_orders(self):
        card = "<div><div><p>Order placed: {}</p></div><div><a>{}</a><p>$20.00</p></div></div>"
        self.assert_bought(
            f"<main>{card.format('Nov 3, 2026', 'Desk lamp')}{card.format('Sep 14, 2026', 'Tea')}</main>",
            LAMP, ("2026-09-14", "Tea", "$20.00"),
        )  # fmt: skip

    def test_an_order_of_two_items_and_nested_cards_keep_their_date(self):
        tea = ("2026-11-03", "Tea", "$6.00")
        items = f"<div>{self.ITEM}</div><div><a>Tea</a><p>$6.00</p></div>"
        self.assert_bought(f"<main><article>{PLACED}{items}</article></main>", LAMP, tea)
        self.assert_bought(f"<ul><li><div>{PLACED}</div><div><div>{items}</div></div></li></ul>", LAMP, tea)
        self.assert_bought(
            '<table><tr><td colspan="2">Order placed: Nov 3, 2026</td></tr>'
            "<tr><td><a>Desk lamp</a></td><td>$20.00</td></tr><tr><td><a>Tea</a></td><td>$6.00</td></tr></table>",
            LAMP, tea,
        )  # fmt: skip

    def test_a_class_that_only_sets_the_position_names_no_order(self):
        for word in ("order-1", "order-last", "md:order-2", "orders", "order-history", "reorder"):
            self.assert_never_asked(
                f'<main><div class="{word}"><div>{PLACED}</div><div>{self.ITEM}</div></div></main>', word
            )


class UnitPriceTest(EvidenceCase):
    """Probe 3: the price is the one the page supports, and no model picks among several."""

    def order(self, prices: str) -> str:
        return f"<main><article>{PLACED}<div><a>Desk lamp</a>{prices}</div></article></main>"

    def test_no_reply_can_pick_one_of_two_unexplained_prices(self):
        for wrap in ("<main>{}</main>", "<main><article>{}</article></main>"):
            for price in ("$20.00", "$40.00"):
                reply = [{"order": 1, "item": 1, "name": "Desk lamp", "price": price}]
                self.read(wrap.format(f"{PLACED}<div><a>Desk lamp</a><p>$20.00</p><p>$40.00</p></div>"), reply)
                self.assertEqual((len(self.requests), self.bought()), (0, []), wrap + price)
                self.assertEqual(self.call.code, "order_page_not_read")

    def test_prices_that_do_not_settle_it_are_not_sent(self):
        for name, prices in (
            ("two unit prices", "<p>Unit price: $20.00</p><p>Unit price: $40.00</p>"),
            ("another beside the item", "<p>$20.00</p></div><div><p>$40.00</p>"),
            ("another one level out", "<div><p>$20.00</p></div><p>$40.00</p>"),
            ("three of them and no label", "<p>Qty: 3</p><p>$60.00</p>"),
            ("three of them, an amount", "<p>Qty: 3</p><p>Amount: $60.00</p>"),
            ("only a total", "<p>Order total: $40.00</p>"),
        ):
            self.assert_never_asked(self.order(prices), name)

    def test_a_labelled_unit_price_beside_a_total_is_read(self):
        for name, prices in (
            ("labels in the line", "<p>Unit price: $20.00</p><p>Order total: $40.00</p>"),
            ("labels before", "<dl><dt>Unit price</dt><dd>$20.00</dd><dt>Order total</dt><dd>$40.00</dd></dl>"),
            ("each", "<p>Qty: 2</p><p>$20.00 each</p><p>$40.00</p>"),
            ("a label and an unexplained amount", "<p>Price: $20.00</p><p>$40.00</p>"),
        ):
            self.assert_bought(self.order(prices), LAMP, name=name)
            for kept in self.requests:
                self.assertFalse("$40.00" in kept, name)
        # The total also says the part under the order's line is an order's.
        self.assert_bought(
            f"<main>{PLACED}<div><a>Desk lamp</a><p>Unit price: $20.00</p><p>Order total: $40.00</p></div></main>", LAMP
        )

    def test_a_table_with_a_price_and_a_total_column(self):
        self.assert_bought(
            "<table><tr><th>Order date</th><th>Product</th><th>Qty</th><th>Unit price</th><th>Amount</th></tr>"
            "<tr><td>Nov 3, 2026</td><td>Desk lamp</td><td>2</td><td>$20.00</td><td>$40.00</td></tr></table>",
            LAMP,
        )


class NameColumnTest(EvidenceCase):
    """Probe 4: a column headed Name may be the product's or the person's."""

    def table(self, cell: str, *more: tuple) -> str:
        heads = "".join(f"<th>{head}</th>" for head in ("Order date", "Name", *(m[0] for m in more), "Price"))
        cells = "".join(f"<td>{c}</td>" for c in ("Nov 3, 2026", cell, *(m[1] for m in more), "$20.00"))
        return f"<main><table><tr>{heads}</tr><tr>{cells}</tr></table></main>"

    def test_a_name_column_alone_is_not_read(self):
        # Desk lamp and a recipient stand in the same cell of the same table: nothing on
        # the page tells them apart, so neither is sent.
        self.assert_never_asked(self.table("Desk lamp"))
        for name, cell in (("plain", "Jordan Example"), ("a link", '<a href="/people/7">Jordan Example</a>'),
                           ("a link with a picture", '<a href="/u/7"><img alt="Jordan Example">Jordan Example</a>')):  # fmt: skip
            self.assert_never_asked(self.table(cell), name)
            self.assert_nowhere("Jordan Example", name)

    def test_other_columns_do_not_make_a_recipient_a_product(self):
        for more in (("Qty", "1"), ("SKU", "LMP-200"), ("Order number", "A-1001")):
            self.assert_never_asked(self.table("Jordan Example", more), more[0])
            self.assert_nowhere("Jordan Example", more[0])
        self.assert_bought(self.table("Jordan Example", ("Product", "Desk lamp")), LAMP)
        self.assert_nowhere("Jordan Example")

    def test_a_name_cell_that_links_to_a_product_is_read(self):
        self.assert_bought(self.table('<a href="/products/200">Desk lamp</a>'), LAMP)
        self.assert_bought(self.table("Desk lamp").replace("Name", "Product"), LAMP)
        self.assert_bought(self.table("Desk lamp").replace("Name", "Product name"), LAMP)


if __name__ == "__main__":
    unittest.main()
