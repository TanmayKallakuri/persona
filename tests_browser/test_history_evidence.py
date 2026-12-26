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
from persona.traits import Labels, traits_from_labels

ADDRESS = "https://www.example.com/account/purchases"
AS_OF = date(2026, 12, 1)
FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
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
        # Counts only: a failure must not print what was sent or stored.
        self.assertEqual((self.listing.kind, len(self.requests), len(self.bought())), ("unread", 0, 0), name)
        self.assertEqual(self.call.code, "order_page_not_read", name)

    def assert_nowhere(self, marker: str, name: str = ""):
        """The marker is in no request, no event, no trace part and no code."""
        for kept in (*self.requests, json.dumps(self.call.extraction.events), json.dumps(self.call.found), repr(self.call)):
            self.assertFalse(marker in kept, name)  # no assertNotIn: it would print the text

    def assert_bought(self, body: str, *items: tuple, name: str = ""):
        self.read(body)
        self.assertEqual((len(self.bought()), len(self.requests)), (len(items), 1), name)
        self.assertTrue(self.bought() == list(items), name)


class ProductFieldTest(EvidenceCase):
    """A text is sent only when the page says that it is the product's. A link, a heading, a
    quantity or a price beside it says nothing about whose text it is."""

    MARKER = "Synthetic private sentinel"
    PERSON = "https://schema.org/Person"
    PRODUCT = '<a href="/product/desk">Desk lamp</a>'

    def order(self, item: str) -> str:
        return f"<article>{PLACED}<div>{item}</div></article>"

    def test_a_persons_text_is_never_taken_for_the_product(self):
        m = self.MARKER
        for name, item in (
            ("as reported", f'<a aria-label="Recipient" href="/recipient/123">{m}</a><p>$20.00</p>'),
            ("a customer's link", f'<a href="/customer/123">{m}</a><p>$20.00</p>'),
            ("a link to somewhere", f'<a href="/x/123">{m}</a><p>$20.00</p>'),
            ("a link to nowhere", f"<a>{m}</a><p>$20.00</p>"),
            ("a line with a quantity", f"<p>{m}</p><p>Qty: 1</p><p>$20.00</p>"),
            ("a link with a quantity", f'<a href="/x/123">{m}</a><p>Qty: 1</p><p>$20.00</p>'),
            ("a heading with a quantity", f"<h3>{m}</h3><p>Qty: 1</p><p>$20.00</p>"),
            ("a linked heading", f'<h3><a href="/x/123">{m}</a></h3><p>Qty: 1</p><p>$20.00</p>'),
            ("under a title of the items", f"<h3>Items</h3><p>{m}</p><p>Qty: 1</p><p>$20.00</p>"),
            ("a page about a product", f'<a href="/product/1/reviews">{m}</a><p>Qty: 1</p><p>$20.00</p>'),
        ):
            self.assert_never_asked(self.order(item), name)
            self.assert_nowhere(m, name)

    def test_what_says_it_is_a_persons_comes_before_what_says_it_is_a_product(self):
        m = self.MARKER
        link = f'<a href="/product/123">{m}</a>'
        for name, item in (
            ("the link's label", f'<a aria-label="Recipient" href="/product/123">{m}</a>'),
            ("a label with the text in it", f'<a aria-label="Sent to {m}" href="/product/123">{m}</a>'),
            ("a label after the text", f'<a aria-label="{m} (recipient)" href="/product/123">{m}</a>'),
            ("a label by reference", f'<b id="who" hidden>Wrapped for</b><a aria-labelledby="who" href="/product/123">{m}</a>'),
            ("the wrapper's label", f'<div aria-label="Whose gift"><span>{link}</span></div>'),
            ("a term", f"<dl><dt>Gift for</dt><dd>{link}</dd></dl>"),
            ("a line that ends in a colon", f"<p>With love to:</p><p>{link}</p>"),
            ("microdata", f'<div itemprop="customer" itemscope itemtype="{self.PERSON}"><a itemprop="name" href="/product/1">{m}</a></div>'),
            ("words in the link", f'<a href="/product/1"><span hidden></span>Wrapped for: {m}</a>'),
            ("a label in the link", f'<a href="/product/1"><span>Recipient</span> <span>{m}</span></a>'),
            ("the path", f'<p>Product:</p><p><a href="/customer/7/product/1">{m}</a></p>'),
        ):
            self.assert_never_asked(self.order(f"{item}<p>Qty: 1</p><p>$20.00</p>"), name)
            self.assert_nowhere(m, name)
        for name, head, cell in (
            ("the column", "Wrapped for", f"<td>{link}</td>"),
            ("the cell's label", "Product", f'<td data-label="Recipient">{link}</td>'),
            ("the text's label", "Product", f'<td><span aria-label="Recipient">{m}</span></td>'),
        ):
            self.assert_never_asked(
                f"<table><tr><th>Order date</th><th>{head}</th><th>Price</th></tr>"
                f"<tr><td>Nov 3, 2026</td>{cell}<td>$20.00</td></tr></table>",
                name,
            )
            self.assert_nowhere(m, name)

    def test_a_product_beside_a_persons_text_is_read_and_the_text_is_not_sent(self):
        m, product, price = self.MARKER, self.PRODUCT, "<p>Qty: 1</p><p>$20.00</p>"
        for name, item in (
            ("a line before", f"<p>{m}</p>{product}{price}"),
            ("a labelled link before", f'<a aria-label="Recipient" href="/recipient/1">{m}</a>{product}{price}'),
            ("a link after", f'{product}<a href="/x/1">{m}</a>{price}'),
            ("words around the link", f"<p>{product} for {m}</p>{price}"),
            ("a heading after", f"{product}{price}<h3>{m}</h3>"),
            ("a line in the label's list", f"<dl><dt>Product</dt><dd>Desk lamp</dd><dd>{m}</dd></dl>{price}"),
        ):
            self.assert_bought(self.order(item), LAMP, name=name)
            self.assert_nowhere(m, name)
        table = "<table><tr><th>Order date</th><th>Recipient</th><th>Product</th><th>Price</th></tr>" + (
            "<tr><td>Nov 3, 2026</td><td>{}</td><td>{}</td><td>$20.00</td></tr></table>"
        )
        self.assert_bought(table.format(m, "Desk lamp"), LAMP)
        self.assert_nowhere(m)
        self.assert_bought(table.format("", f"{product}<p>{m}</p>"), LAMP)  # the link sets the two apart
        self.assert_nowhere(m)

    def test_what_cannot_be_told_apart_is_left_and_counted(self):
        m = self.MARKER
        table = (
            "<table><tr><th>Order date</th><th>Product</th><th>Price</th></tr>"
            f"<tr><td>Nov 3, 2026</td><td>Desk lamp<br>{m}</td><td>$20.00</td></tr>"
            "<tr><td>Sep 14, 2026</td><td>Tea</td><td>$6.00</td></tr></table>"
        )
        self.assert_bought(table, ("2026-09-14", "Tea", "$6.00"))
        self.assert_nowhere(m)
        self.assertEqual(self.call.found["not_read"], 1)
        # A title between the product and the price: whose price it is is not known.
        self.assert_never_asked(self.order(f"{self.PRODUCT}<h3>{m}</h3><p>Qty: 1</p><p>$20.00</p>"))
        self.assert_nowhere(m)
        self.assertEqual(self.call.found["not_read"], 1)
        # One item is a product and the other a person's: the first is read, the second counted.
        self.assert_bought(
            f'<article>{PLACED}<div>{self.PRODUCT}<p>$20.00</p></div><div><a href="/x/1">{m}</a><p>$5.00</p></div></article>', LAMP
        )
        self.assert_nowhere(m)
        self.assertEqual(self.call.found["not_read"], 1)

    def test_a_marked_product_is_read_in_a_card_and_in_a_table(self):
        price = "<p>Qty: 2</p><p>$20.00 each</p>"
        for name, item in (
            ("a product's address", self.PRODUCT + price),
            ("with its own words in it", f'<a href="/product/200/desk-lamp">Desk lamp</a>{price}'),
            ("a full address", f'<a href="https://www.example.com/items/200?from=orders">Desk lamp</a>{price}'),
            ("a linked heading", f"<h3>{self.PRODUCT}</h3>{price}"),
            ("a link's label", f'<a aria-label="Product" href="/x/1">Desk lamp</a>{price}'),
            ("a label that repeats the name", f'<a aria-label="View Desk lamp, black" href="/product/1">Desk lamp</a>{price}'),
            ("a term", f"<dl><dt>Item</dt><dd>Desk lamp</dd></dl>{price}"),
            ("a line that ends in a colon", f"<p>Product:</p><p>Desk lamp</p>{price}"),
            ("microdata", '<div itemscope itemtype="https://schema.org/Product"><b itemprop="name">Desk lamp</b></div>' + price),
        ):
            self.assert_bought(self.order(item), LAMP, name=name)
            self.assertEqual(self.call.extraction.events[0]["payload"]["quantity"], 2, name)
        self.assert_bought(
            "<table><tr><th>Order date</th><th>Product</th><th>Qty</th><th>Price</th></tr>"
            "<tr><td>Nov 3, 2026</td><td>Desk lamp</td><td>2</td><td>$20.00</td></tr></table>",
            LAMP,
        )
        self.assertEqual(self.call.extraction.events[0]["payload"]["quantity"], 2)


class UnrelatedPartTest(EvidenceCase):
    """What two parts stand in together does not make them one order. Every item here is a
    marked product, so nothing passes only because its name was refused."""

    ITEM = '<a href="/product/desk">Desk lamp</a><p>$20.00</p>'
    TITLES = (("Past order", "Gift ideas"), ("Zorblat", "Quibblex"), ("", ""))

    def label(self, words: str) -> str:
        return f' aria-label="{words}"' if words else ""

    def test_two_parts_of_one_entry_are_not_one_order(self):
        for past, other in self.TITLES:
            parts = f"<section{self.label(past)}>{PLACED}</section><section{self.label(other)}>{self.ITEM}</section>"
            for name, body in (
                ("as reported", f"<ul><li>{parts}</li></ul>"),
                ("a role", f'<div role="list"><div role="listitem">{parts}</div></div>'),
                ("an article", f"<article>{parts}</article>"),
                ("a named part", f'<div class="order-card">{parts}</div>'),
                ("a cell of a table", f"<table><tr><td>{parts}</td></tr></table>"),
                ("one more wrapper", f"<ul><li><div>{parts}</div></li></ul>"),
                ("a wrapper each", "<ul><li>" + parts.replace("<section", "<div><section").replace("</section>", "</section></div>") + "</li></ul>"),
                ("two such entries", f"<ul><li>{parts}</li><li>{parts.replace('Nov 3', 'Sep 14')}</li></ul>"),
            ):
                self.assert_never_asked(body, f"{name}: {other}")

    def test_a_date_under_a_title_of_its_own_is_not_the_items(self):
        for title in ("Past order", "Zorblat"):
            for name, past in (
                ("a label", f'<div aria-label="{title}">{PLACED}</div>'),
                ("a heading", f"<div><h3>{title}</h3>{PLACED}</div>"),
            ):
                self.assert_never_asked(f"<ul><li>{past}<div>{self.ITEM}</div></li></ul>", f"{name}: {title}")
            cells = f'<td aria-label="{title}">Order placed: Nov 3, 2026</td><td>{self.ITEM}</td>'
            self.assert_never_asked(f"<table><tr>{cells}</tr></table>", title)
            self.assert_never_asked(f'<table><tr><td>{PLACED}</td><td aria-label="{title}">{self.ITEM}</td></tr></table>', title)
        # A title over both, and one that is an order's, set nothing apart.
        self.assert_bought(f"<ul><li><h3>Zorblat</h3>{PLACED}<div>{self.ITEM}</div></li></ul>", LAMP)
        self.assert_bought(f'<ul><li><div aria-label="Order A-1001">{PLACED}</div><div>{self.ITEM}</div></li></ul>', LAMP)

    def test_a_part_with_a_title_of_its_own_is_not_the_orders(self):
        for title in ("Gift ideas", "Quibblex"):
            for name, part in (
                ("a label", f'<div aria-label="{title}">{self.ITEM}</div>'),
                ("a heading in the part", f"<div><h3>{title}</h3>{self.ITEM}</div>"),
                ("a heading above the part", f"<h3>{title}</h3><div>{self.ITEM}</div>"),
                ("a label with the product in it", f'<div aria-label="{title}: Desk lamp">{self.ITEM}</div>'),
                ("a heading one level out", f"<div><h3>{title}</h3><div><div>{self.ITEM}</div></div></div>"),
            ):
                self.assert_never_asked(f"<ul><li>{PLACED}{part}</li></ul>", f"{name}: {title}")
                # Beside an item of the order, only that item is read and the other is counted.
                own = '<div><a href="/product/tea">Tea</a><p>$6.00</p></div>'
                self.assert_bought(f"<ul><li>{PLACED}{own}{part}</li></ul>", ("2026-11-03", "Tea", "$6.00"), name=name)
                self.assertEqual(self.call.found["not_read"], 1, name)

    def test_rows_of_one_table_are_not_one_order(self):
        past, other = "<td>Order placed: Nov 3, 2026</td>", self.ITEM.replace("<p>", "</td><td>").replace("</p>", "</td>")
        for name, body in (
            ("two rows", f"<table><tr>{past}</tr><tr><td>{other}</tr></table>"),
            ("a wide row above", f'<table><tr>{past.replace("<td", "<td colspan=2")}</tr><tr><td>{other}</tr></table>'),
            ("labelled rows", f'<table><tr aria-label="Past order">{past}</tr><tr aria-label="Quibblex"><td>{other}</tr></table>'),
            ("a title row between", f"<table><tbody><tr><th colspan=2 scope=rowgroup>Order placed: Nov 3, 2026</th></tr>"
             f"<tr><th colspan=2>Quibblex</th></tr><tr><td>{other}</tr></tbody></table>"),
            ("rows by their role", f'<ul><li><div role="table"><div role="row">{PLACED}</div><div role="row">{self.ITEM}</div></div></li></ul>'),
            ("another group of rows", f"<table><tbody><tr><th colspan=2 scope=rowgroup>Order placed: Nov 3, 2026</th></tr></tbody>"
             f"<tbody><tr><td>{other}</tr></tbody></table>"),
            ("rows below the ones the date reaches", "<table><tr><td rowspan=1>Nov 3, 2026</td><td></td><td></td></tr>"
             f"<tr><td></td><td>{other}</tr></table>"),
        ):  # fmt: skip
            self.assert_never_asked(body, name)

    def test_rows_the_table_joins_are_one_order(self):
        tea = ("2026-11-03", "Tea", "$6.00")
        row = '<tr>{}<td><a href="/product/desk">Desk lamp</a></td><td>$20.00</td></tr><tr>{}<td><a href="/product/tea">Tea</a></td><td>$6.00</td></tr>'
        number = "<td>Order # A-1001</td>"
        for name, body in (
            ("a heading of the group of rows", '<table><tbody><tr><th colspan="2" scope="rowgroup">Order placed: Nov 3, 2026</th></tr>'
             f"{row.format('', '')}</tbody></table>"),
            ("the order's number in each row", f"<table><tr><td>Order placed: Nov 3, 2026</td>{number}</tr>{row.format(number, number)}</table>"),
            ("a table that is named the order", f'<table><caption>Order A-1001</caption><tr><td colspan="2">Order placed: Nov 3, 2026</td></tr>{row.format("", "")}</table>'),
        ):  # fmt: skip
            self.assert_bought(body, LAMP, tea, name=name)
        group = "<tbody><tr><td>Order placed: Nov 3, 2026</td></tr>" + row.format("", "") + "</tbody>"
        again = [("2026-09-14", *item[1:]) for item in (LAMP, tea)]
        self.assert_bought(f"<table>{group}{group.replace('Nov 3', 'Sep 14')}</table>", LAMP, tea, *again)

    def test_the_same_parts_are_one_order_when_the_page_joins_them(self):
        for name, body in (
            ("a list entry", f"<ul><li>{PLACED}<div>{self.ITEM}</div></li></ul>"),
            ("a role", f'<div role="listitem"><div>{PLACED}</div><div>{self.ITEM}</div></div>'),
            ("a label that starts with the product", f'<ul><li>{PLACED}<div aria-label="Desk lamp, 1 of 1">{self.ITEM}</div></li></ul>'),
            ("a status above the item", f"<ul><li>{PLACED}<div><h3>Delivered Nov 6, 2026</h3>{self.ITEM}</div></li></ul>"),
            ("a title that says so", f"<article><section>{PLACED}</section><section><h3>Items in this order</h3>{self.ITEM}</section></article>"),
            ("the same number in both", f"<ul><li><section>{PLACED}<p>Order # A-1001</p></section><section><p>Order # A-1001</p>{self.ITEM}</section></li></ul>"),
        ):  # fmt: skip
            self.assert_bought(body, LAMP, name=name)


class NoTraitTest(EvidenceCase):
    """What was refused stands behind no trait, however often the page shows it."""

    DAYS = ("Nov 3, 2026", "Oct 5, 2026", "Sep 14, 2026", "Aug 2, 2026")

    def traits(self, body: str) -> tuple[list, list]:
        """The traits code makes of four such pages when a model labels all it can alike, and
        the ids of the events."""
        events = []
        for day in self.DAYS:
            self.read(body.replace("Nov 3, 2026", day))
            events += self.call.extraction.events if self.call.code is None else []
        items = [
            {"id": e["item_ref"], "kind": "purchased", "words": e["payload"]["name"], "month": e["occurred_at"][:7]} for e in events
        ]
        labels = Labels()
        labels.subjects.update(dict.fromkeys(range(len(items)), "home goods"))
        return traits_from_labels(items, labels), [item["id"] for item in items]

    def test_the_two_reported_pages_give_no_trait_and_the_marked_one_does(self):
        product = '<a href="/product/desk">Desk lamp</a><p>$20.00</p>'
        person = '<a aria-label="Recipient" href="/recipient/123">Synthetic private sentinel</a><p>$20.00</p>'
        for body in (
            f"<article>{PLACED}<div>{person}</div></article>",
            f'<ul><li><section aria-label="Past order">{PLACED}</section><section aria-label="Gift ideas">{product}</section></li></ul>',
        ):
            traits, ids = self.traits(body)
            self.assertEqual((len(traits), len(ids)), (0, 0))
        traits, ids = self.traits(f"<article>{PLACED}<div>{product}</div></article>")
        self.assertEqual((len(traits), len(set(ids)), traits[0]["evidence"], traits[0]["value"]["purchases"]), (1, 4, ids[::-1], 4))


class ProductNameTest(EvidenceCase):
    """Probe 1: a name is sent only when the page's structure says it is the product's."""

    MARKER = "Synthetic private sentinel"
    # The probe as it was reported, and inside an order, where the grouping is no reason to
    # leave it unread: then only the name rule can keep the marker back.
    ITEM = f"<div><h3>{MARKER}</h3><a>Desk lamp</a><p>$20.00</p></div>"

    def test_a_heading_beside_the_product_is_never_sent(self):
        for wrap in ("<main>{}</main>", "<main><article>{}</article></main>", "<ul><li>{}</li></ul>"):
            for item in (self.ITEM, self.ITEM.replace("<a>", '<a href="/product/1">')):
                # Over a marked product too, a title the page does not explain is a doubt.
                self.assert_never_asked(wrap.format(PLACED + item), wrap)
                self.assert_nowhere(self.MARKER, wrap)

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
            # The same with the product marked: it is read or left, and the other text stays.
            for body in (item, item.replace("<a>Desk lamp", '<a href="/product/1">Desk lamp')):
                self.read(f"<main><article>{PLACED}{body}</article></main>")
                self.assert_nowhere(other, name)
                self.assertTrue(self.bought() in ([], [LAMP]), name)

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
            self.assertTrue(self.bought() == ([LAMP] if name == "beside the product's" else []), name)

    def test_a_name_the_structure_supports_is_still_read(self):
        for name, item in (
            ("a link", '<a href="/product/1">Desk lamp</a><p>$20.00</p>'),
            ("a linked heading", '<h3><a href="/product/1">Desk lamp</a></h3><p>$20.00</p>'),
            ("a heading in a link", '<a href="/product/1"><h3>Desk lamp</h3></a><p>$20.00</p>'),
            ("a heading under its label", "<p>Item:</p><h3>Desk lamp</h3><p>Qty: 1</p><p>$20.00</p>"),
            ("a label", "<p>Product:</p><p>Desk lamp</p><p>$20.00</p>"),
            ("a product link beside other words", '<a href="/product/1">Desk lamp</a><p>Matte, tall</p><p>$20.00</p>'),
            ("microdata", '<div itemscope itemtype="https://schema.org/Product"><b itemprop="name">Desk lamp</b>'
             "<i>Matte, tall</i><p>$20.00</p></div>"),
        ):  # fmt: skip
            self.assert_bought(f"<main><article>{PLACED}<div>{item}</div></article></main>", LAMP, name=name)


class SameOrderTest(EvidenceCase):
    """Probe 2: a date and an item are one order's only when the page groups them."""

    ITEM = '<a href="/product/1">Desk lamp</a><p>$20.00</p>'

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
        card = '<div><div><p>Order placed: {}</p></div><div><a href="/product/1">{}</a><p>$20.00</p></div></div>'
        self.assert_bought(
            f"<main>{card.format('Nov 3, 2026', 'Desk lamp')}{card.format('Sep 14, 2026', 'Tea')}</main>",
            LAMP, ("2026-09-14", "Tea", "$20.00"),
        )  # fmt: skip

    def test_an_order_of_two_items_and_nested_cards_keep_their_date(self):
        tea = ("2026-11-03", "Tea", "$6.00")
        items = f'<div>{self.ITEM}</div><div><a href="/product/2">Tea</a><p>$6.00</p></div>'
        self.assert_bought(f"<main><article>{PLACED}{items}</article></main>", LAMP, tea)
        self.assert_bought(f"<ul><li><div>{PLACED}</div><div><div>{items}</div></div></li></ul>", LAMP, tea)
        self.assert_bought(
            '<table><tr><th colspan="2" scope="rowgroup">Order placed: Nov 3, 2026</th></tr>'
            '<tr><td><a href="/product/1">Desk lamp</a></td><td>$20.00</td></tr>'
            '<tr><td><a href="/product/2">Tea</a></td><td>$6.00</td></tr></table>',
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
        return f'<main><article>{PLACED}<div><a href="/product/1">Desk lamp</a>{prices}</div></article></main>'

    def test_no_reply_can_pick_one_of_two_unexplained_prices(self):
        for wrap in ("<main>{}</main>", "<main><article>{}</article></main>"):
            for price in ("$20.00", "$40.00"):
                reply = [{"order": 1, "item": 1, "name": "Desk lamp", "price": price}]
                self.read(wrap.format(f'{PLACED}<div><a href="/product/1">Desk lamp</a><p>$20.00</p><p>$40.00</p></div>'), reply)
                self.assertEqual((len(self.requests), len(self.bought())), (0, 0), wrap + price)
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
            f'<main>{PLACED}<div><a href="/product/1">Desk lamp</a><p>Unit price: $20.00</p><p>Order total: $40.00</p></div></main>',
            LAMP,
        )

    def test_a_table_with_a_price_and_a_total_column(self):
        self.assert_bought(
            "<table><tr><th>Order date</th><th>Product</th><th>Qty</th><th>Unit price</th><th>Amount</th></tr>"
            "<tr><td>Nov 3, 2026</td><td>Desk lamp</td><td>2</td><td>$20.00</td><td>$40.00</td></tr></table>",
            LAMP,
        )


class OriginalPagesTest(EvidenceCase):
    """Pages that earlier tests of this branch read as purchases, word for word, with how many
    items were eligible at commit bcf0d6b and how many are now. Where it is 0 now, the page
    marks no product, or joins the date and the item by nothing but a shared element. Real
    products are lost with them: that is the price of not sending a person's text."""

    BARE = "<a>Desk lamp</a><p>$20.00</p>"
    PAGES = (
        ("a bare link", f"<main><article>{PLACED}<div>{BARE}</div></article></main>", 1, 0),
        ("a linked heading", f"<main><article>{PLACED}<div><h3><a>Desk lamp</a></h3><p>$20.00</p></div></article></main>", 1, 0),
        ("a heading in a link", f"<main><article>{PLACED}<div><a><h3>Desk lamp</h3></a><p>$20.00</p></div></article></main>", 1, 0),
        ("a heading and a quantity", f"<main><article>{PLACED}<div><h3>Desk lamp</h3><p>Qty: 1</p><p>$20.00</p></div></article></main>", 1, 0),
        ("a label", f"<main><article>{PLACED}<div><p>Product:</p><p>Desk lamp</p><p>$20.00</p></div></article></main>", 1, 1),
        ("a product link", f'<main><article>{PLACED}<div><a href="/product/1">Desk lamp</a><p>Matte, tall</p><p>$20.00</p></div></article></main>', 1, 1),
        ("a section", f"<main><section>{PLACED}<div>{BARE}</div></section></main>", 1, 0),
        ("a list entry", f"<ol><li><div>{PLACED}</div><div>{BARE}</div></li></ol>", 1, 0),
        ("a part named an order", f'<div class="order-card"><div>{PLACED}</div><div>{BARE}</div></div>', 1, 0),
        ("two items", f"<main><article>{PLACED}<div>{BARE}</div><div><a>Tea</a><p>$6.00</p></div></article></main>", 2, 0),
        ("two items under a wide row", '<table><tr><td colspan="2">Order placed: Nov 3, 2026</td></tr>'
         "<tr><td><a>Desk lamp</a></td><td>$20.00</td></tr><tr><td><a>Tea</a></td><td>$6.00</td></tr></table>", 2, 0),
        ("the same with marked products", '<table><tr><td colspan="2">Order placed: Nov 3, 2026</td></tr>'
         '<tr><td><a href="/product/1">Desk lamp</a></td><td>$20.00</td></tr><tr><td><a href="/product/2">Tea</a></td><td>$6.00</td></tr></table>', 2, 0),
        ("a unit price and a total", f"<main><article>{PLACED}<div><a>Desk lamp</a><p>Unit price: $20.00</p><p>Order total: $40.00</p></div></article></main>", 1, 0),
        ("cards with a /p address", "<ul>" + "".join(
            f'<li><div><p>Order placed: {day}</p></div><div><a href="/p">Desk lamp</a> <span>$24.50</span></div></li>' for day in ("Nov 3, 2026", "Sep 14, 2026")
        ) + "</ul>", 2, 0),
        ("flat cards with a heading", "".join(
            f"<div><span>Purchased on {day}</span><h3>Desk lamp</h3><span>Qty: 1</span> <span>$24.50</span></div>" for day in ("3 November 2026", "14 Sept. 2026")
        ), 2, 0),
        ("a table with a description", "<table><tr><th>Date</th><th>Description</th><th>Price (USD)</th></tr>"
         "<tr><td>2026-11-03</td><td>Desk lamp</td><td>24.50</td></tr><tr><td>2026-09-14</td><td>Tea</td><td>6.25</td></tr></table>", 2, 2),
        ("the table fixture", (FIXTURES / "purchase_history_table.html").read_text(encoding="utf-8"), 4, 4),
        ("the cards fixture", (FIXTURES / "purchase_history_cards.html").read_text(encoding="utf-8"), 4, 0),
        ("the cards fixture with marked products", (FIXTURES / "purchase_history_cards_marked.html").read_text(encoding="utf-8"), 4, 4),
    )  # fmt: skip

    def test_what_each_original_page_gives_now(self):
        for name, body, _before, now in self.PAGES:
            self.read(body)
            self.assertEqual((self.listing.items, len(self.bought()), len(self.requests)), (now, now, int(now > 0)), name)
            if not now:
                self.assertEqual((self.listing.kind, self.call.code), ("unread", "order_page_not_read"), name)
                self.assertGreater(self.call.found["not_read"], 0, name)  # what was missed is counted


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
