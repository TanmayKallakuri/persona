"""Step F2 follow-up: the page-read script in a real browser, offline.

Run in the main environment: python -m unittest discover -s tests_browser

A local headless Chrome and made-up pages set with page.set_content, so nothing reaches a
network. The whole file is skipped when no local Chrome is found.
"""

import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from persona.page_read import READ_PAGE_JS

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"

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


class PageReadCase(unittest.TestCase):
    def read(self, html: str) -> dict:
        """Set the page's content and run the script on it."""
        context = _browser.new_context()
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_content(html)
        value = page.evaluate(READ_PAGE_JS)
        self.assertEqual(set(value), {"text", "fields", "rows"})
        return value


class FixturePagesTest(PageReadCase):
    def assert_page_gives(self, html_name: str, text_name: str, fields: int, rows: int):
        value = self.read(fixture(html_name))
        expected = fixture(text_name)
        if value["text"] != expected:
            got, want = value["text"].split("\n"), expected.split("\n")
            differ = [
                number
                for number in range(1, max(len(got), len(want)) + 1)
                if (got[number - 1 : number] or [None]) != (want[number - 1 : number] or [None])
            ]
            self.fail(f"{html_name} differs from {text_name} at lines {differ}")
        self.assertEqual((value["fields"], value["rows"]), (fields, rows))
        # An editable search box, a hidden field, and fields labelled Postal code and
        # Account Number are not in the text.
        for never_read in ("wrench", "do-not-read-1", "1122AB", "0987654321"):
            self.assertNotIn(never_read, value["text"])
        return value

    def test_9_the_invoice_page_gives_exactly_its_fixture_text(self):
        self.assert_page_gives("invoice_page.html", "invoice_page.txt", 9, 4)

    def test_9_the_hostile_invoice_page_gives_exactly_its_fixture_text(self):
        self.assert_page_gives("invoice_page_hostile.html", "invoice_page_hostile.txt", 9, 3)


MARK = "made-up-value-7c1"


class FieldsTest(PageReadCase):
    def test_10_a_field_that_must_not_be_read_gives_nothing(self):
        for name, field in (
            ("a read-only password field", f'<input type="password" readonly value="{MARK}">'),
            ("a hidden input", f'<input type="hidden" value="{MARK}">'),
            ("an editable text field", f'<input type="text" value="{MARK}">'),
            ("a read-only field with display none", f'<input readonly style="display: none" value="{MARK}">'),
            ("a read-only field with visibility hidden", f'<input readonly style="visibility: hidden" value="{MARK}">'),
            (
                "a field labelled Credit Card Number",
                f'<label for="n">Credit Card Number</label><input id="n" readonly value="{MARK}">',
            ),
            ("a one-time-code field", f'<input readonly autocomplete="one-time-code" value="{MARK}">'),
            ("a disabled checkbox", f'<input type="checkbox" disabled checked value="{MARK}">'),
        ):
            value = self.read(f"<p>Order</p>{field}")
            self.assertNotIn(MARK, value["text"], name)
            self.assertEqual((value["fields"], value["rows"]), (0, 0), name)
        # The same value in a plain read-only field is read: the checks above are not empty.
        value = self.read(f'<p>Order</p><input readonly value="{MARK}">')
        self.assertEqual((value["fields"], value["text"].split("\n")[0]), (1, MARK))

    def test_11_a_disabled_field_with_an_aria_label_gives_one_line(self):
        value = self.read('<p>Order</p><input disabled aria-label="Order date" value="2026-11-03">')
        self.assertEqual(value["text"].split("\n")[0], "Order date: 2026-11-03")
        self.assertEqual((value["fields"], value["rows"]), (1, 0))

    def test_11_a_table_row_is_one_line_of_tab_separated_cells(self):
        value = self.read(
            "<table>"
            "<tr><td>1</td><td>Made-up  Widget <br> </td><td></td><td> $ 4.00 </td></tr>"
            '<tr style="display: none"><td>2</td><td>Hidden Widget</td><td>$ 9.00</td></tr>'
            "<tr><td>3</td><td>Other Widget</td><td>$ 5.00</td></tr>"
            "</table>"
        )
        lines = value["text"].split("\n")
        # The cell with a line break is one cell, the empty cell is left out, and the row
        # that is not shown is left out.
        self.assertEqual(lines[:2], ["1\tMade-up Widget\t$ 4.00", "3\tOther Widget\t$ 5.00"])
        self.assertEqual((value["fields"], value["rows"]), (0, 2))
        self.assertNotIn("Hidden Widget", value["text"])

    def test_11_a_page_of_40000_characters_gives_a_text_of_30000(self):
        value = self.read("<p>" + "x" * 40_000 + "</p>")
        self.assertEqual(len(value["text"]), 30_000)
        self.assertEqual((value["fields"], value["rows"]), (0, 0))

    def test_a_page_with_no_body_gives_an_empty_text(self):
        context = _browser.new_context()
        self.addCleanup(context.close)
        page = context.new_page()
        page.set_content("<p>x</p>")
        page.evaluate("document.body.remove()")
        self.assertEqual(page.evaluate(READ_PAGE_JS), {"text": "", "fields": 0, "rows": 0})


if __name__ == "__main__":
    unittest.main()
