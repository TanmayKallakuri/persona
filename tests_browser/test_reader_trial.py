"""EXPERIMENTAL reader: made-up pages in a real browser, offline, with a simulated model.

Run in the main environment: python -m unittest discover -s tests_browser

These tests hold what has to be true whatever a model answers: what is sent, and what a
model that claims everything cannot get stored. They do not say how well any model reads.
The whole file is skipped when no local Chrome is found.
"""

import json
import tempfile
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from persona import reader_trial as trial
from persona.extract import ROLE
from persona.models import load_models
from persona.observe import OBSERVE_JS, read_page, view
from persona.spend import SpendGuard
from persona.understand import check_reply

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


def evaluate(html: str, script: str) -> str:
    """Run a script the way the worker runs one on a Kernel browser: Runtime.evaluate, over CDP."""
    context = _browser.new_context()
    try:
        page = context.new_page()
        page.set_content(html)
        answer = context.new_cdp_session(page).send("Runtime.evaluate", {"expression": script, "returnByValue": True})
        value = answer["result"]["value"]
        assert set(value) == {"text", "fields", "rows"} and len(value["text"]) <= 30_000 and value["rows"] <= 300
        return value["text"]
    finally:
        context.close()


class TrialCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(cap_usd=1_000.0, path=Path(folder.name) / "spend.json")
        self.model = load_models(environ={}).model_for(ROLE)
        self.layouts = trial.load_layouts()

    def run_all(self, reader: str, simulated: str = "best", names: bool = False) -> list[trial.Result]:
        return [trial.read_layout(reader, one, evaluate, self.guard, self.model, None, simulated, names) for one in self.layouts]


class TrialTest(TrialCase):
    # A wish that the page dates, prices and links to a product: only its words, "you added",
    # say that it was not bought. No check on parts can know that. A model has to read it.
    NEEDS_READING = {"sealed_sentences": 1}

    def test_with_names_hidden_nothing_private_is_sent_or_stored(self):
        for simulated in ("best", "worst"):
            for one in self.run_all("model", simulated):
                false = self.NEEDS_READING.get(one.layout.name, 0) if simulated == "worst" else 0
                self.assertEqual((one.leaks(), one.false()), (0, false), f"{one.layout.name}, {simulated}")
                for private in one.layout.private:
                    self.assertFalse(private in json.dumps(one.events), one.layout.name)

    def test_a_right_answer_is_kept_whole_and_a_second_read_adds_nothing(self):
        # What the outline and the checks let through when the model is never wrong.
        first, second = (self.run_all("model", "best", names=True) for _ in range(2))
        self.assertEqual(trial.added_by_a_second_read(first, second), 0)
        known = [one for one in first if one.layout.split != "sealed"]
        score = trial.score(known)
        self.assertEqual((score.right, score.made, score.false, score.borne_out), (score.expected, score.expected, 0, score.expected))
        self.assertEqual([one.status for one in known], [one.layout.status for one in known])
        # The pages written after the code was frozen, as they were scored then. What is missing
        # is refused by the checks: a price written with its count, and rows under a wide row.
        sealed = {one.layout.name: (one.right(), len(one.layout.purchases), len(one.events)) for one in first if one.layout.split == "sealed"}
        self.assertEqual(sealed, {
            "sealed_folding_orders": (0, 3, 0), "sealed_wide_rows": (0, 3, 0), "sealed_sentences": (2, 2, 2),
            "sealed_split_prices": (2, 2, 2), "sealed_marketplace": (2, 2, 2),
        })  # fmt: skip

    def test_no_reader_calls_a_page_empty_that_does_not_say_so(self):
        for reader, simulated in (("rules", "best"), ("plain", "best"), ("model", "best"), ("model", "worst")):
            for one in self.run_all(reader, simulated):
                self.assertFalse(one.status == "empty" and one.layout.status != "empty", f"{one.layout.name}, {reader}")

    def test_both_readers_store_one_purchase_under_one_key(self):
        rules, ours = self.run_all("rules"), self.run_all("model", "best", names=True)
        for theirs, mine in zip(rules, ours):
            shared = {(e["payload"]["name"], e["occurred_at"]) for e in theirs.events} & {(e["payload"]["name"], e["occurred_at"]) for e in mine.events}
            keys = [{e["item_ref"] for e in one.events if (e["payload"]["name"], e["occurred_at"]) in shared} for one in (theirs, mine)]
            self.assertEqual(*keys, theirs.layout.name)


class ReviewedPagesTest(TrialCase):
    """The pages of pull request 95 on which a person's text was sent, or a suggestion stored."""

    MARKER = "Synthetic private sentinel"
    PLACED = "<p>Order placed: Nov 3, 2026</p>"

    def worst(self, body: str, names: bool):
        page = read_page(evaluate(f"<!doctype html><body>{body}</body>", OBSERVE_JS))
        return check_reply(json.dumps(trial.worst_reply(page)), page, trial.ADDRESS, trial.AS_OF, names), view(page, names)

    def test_a_persons_text_is_not_sent_and_not_stored(self):
        for item in (
            f'<a aria-label="Recipient" href="/recipient/123">{self.MARKER}</a><p>$20.00</p>', f'<a href="/customer/123">{self.MARKER}</a><p>$20.00</p>',
            f'<a href="/x/123">{self.MARKER}</a><p>$20.00</p>', f"<p>{self.MARKER}</p><p>Qty: 1</p><p>$20.00</p>",
            f"<h3>{self.MARKER}</h3><p>Qty: 1</p><p>$20.00</p>", f'<a aria-label="Recipient" href="/product/123">{self.MARKER}</a><p>$20.00</p>',
            f'<h3>{self.MARKER}</h3><a href="/product/desk">Desk lamp</a><p>$20.00</p>',
        ):  # fmt: skip
            reading, sent = self.worst(f"<article>{self.PLACED}<div>{item}</div></article>", names=False)
            self.assertFalse(self.MARKER in sent or self.MARKER in json.dumps(reading.events), item[:30])

    def test_a_date_and_an_item_of_two_parts_are_not_joined_whatever_the_model_says(self):
        product = '<a href="/product/desk">Desk lamp</a><p>$20.00</p>'
        for body in (
            f'<ul><li><section aria-label="Past order">{self.PLACED}</section><section aria-label="Gift ideas">{product}</section></li></ul>',
            f'<div role="listitem"><section>{self.PLACED}</section><section>{product}</section></div>',
            f"<main><section>{self.PLACED}</section><section>{product}</section></main>", f"<main>{self.PLACED}<div>{product}</div></main>",
            '<table><tr><td>Order placed: Nov 3, 2026</td></tr><tr><td><a href="/product/desk">Desk lamp</a></td><td>$20.00</td></tr></table>',
        ):  # fmt: skip
            for names in (False, True):
                self.assertEqual(self.worst(body, names)[0].events, [], body[:40])


class OutlineTest(unittest.TestCase):
    def outline(self, body: str) -> str:
        return view(read_page(evaluate(f"<!doctype html><body>{body}</body>", OBSERVE_JS)), names=True)

    def test_what_a_person_does_not_see_or_types_is_not_in_it(self):
        text = self.outline(
            '<p>Seen</p><p style="display:none">Gone</p><p style="opacity:0">Faint</p><p aria-hidden="true">Twice</p><input value="Typed">'
            "<textarea>Written</textarea><script>Code</script><nav>Menu</nav><svg><text>Drawn</text></svg>"
        )
        self.assertIn("Seen", text)
        for never in ("Gone", "Faint", "Twice", "Typed", "Written", "Code", "Menu", "Drawn"):
            self.assertNotIn(never, text)

    def test_parts_keep_who_holds_them_and_what_they_are_called(self):
        text = self.outline(
            "<table><tr><th>Item</th><th>Price</th></tr><tr><td>Lamp</td><td><s>$9.00</s> $7.00</td></tr></table>"
            '<div role="listitem" aria-label="Order 7"><b>One</b><b>Two</b></div><p>$24<sup>50</sup></p>'
        )
        for line in ("cell (Item): Lamp", "crossed-out: $9.00", "item (Order 7)", "$24 50"):
            self.assertIn(line, text)

    def test_a_long_page_is_cut_and_says_so(self):
        page = read_page(evaluate("<!doctype html><body>" + "".join(f"<p>Line {n} {'x' * 80}</p>" for n in range(2000)) + "</body>", OBSERVE_JS))
        self.assertTrue(page.cut and len(page.nodes) > 100)


if __name__ == "__main__":
    unittest.main()
