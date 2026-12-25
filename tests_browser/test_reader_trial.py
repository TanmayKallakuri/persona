"""EXPERIMENTAL reader: made-up pages in a real browser, offline, with a model's saved replies.

Run in the main environment: python -m unittest discover -s tests_browser

These tests hold what has to be true whatever a model answers: what is sent, and what a
model that claims everything cannot get stored. They do not say how well any model reads.
The whole file is skipped when no local Chrome is found.
"""

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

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

    def replay(self, folder: Path, names: bool = False, reader: str = "model") -> list[trial.Result]:
        saved = reader if reader == "rules" else f"model, names {'shown' if names else 'hidden'}"
        return [
            trial.read_layout(reader, one, evaluate, self.guard, self.model, trial.replayed(folder, saved, one.name), names)
            for one in trial.load_layouts(folder)
        ]


class RealRepliesTest(TrialCase):
    """What Claude Opus 5.6 really answered to these pages, once, on 24 December 2026, through
    the code as it is now. A change to the checks shows here, at no cost."""

    # folder, names shown -> purchases named and named right, stored, on the pages; private
    # texts on the pages and sent; why claims were refused
    REPORTED = (
        (trial.LAYOUTS, False, (38, 37, 28, 38), (17, 0), {"product_or_person": 9, "date_in_another_part": 1}),
        (trial.LAYOUTS, True, (39, 38, 37, 38), (17, 4), {"one_or_all": 1, "date_in_another_part": 1}),
        (trial.OTHERS, False, (21, 21, 0, 21), (4, 0), {"product_or_person": 21}),
        (trial.OTHERS, True, (21, 21, 21, 21), (4, 3), {}),
    )

    def test_the_real_replies_give_what_was_reported(self):
        for folder, names, purchases, private, refused in self.REPORTED:
            with self.subTest(folder.name, names=names):
                results = self.replay(folder, names)
                total = trial.score(results)
                self.assertEqual((total.said, total.said_right, total.right, total.expected), purchases)
                self.assertEqual((total.made, total.borne_out, dict(total.mistakes)), (total.right, total.right, {}))  # nothing else is stored
                self.assertEqual((total.private, total.leaks, total.said_private, total.private_stored), (*private, 0, 0))
                self.assertEqual(sum((Counter(one.refused) for one in results), Counter()), refused)
                for one in results:
                    self.assertFalse(one.status == "empty" and one.layout.status != "empty", one.layout.name)

    def test_the_reader_in_use_finds_nothing_on_the_pages_of_someone_else(self):
        rules = trial.score(self.replay(trial.OTHERS, reader="rules"))
        self.assertEqual((rules.right, rules.made, rules.leaks), (0, 0, 0))

    def test_a_second_read_adds_nothing_and_both_readers_use_one_key(self):
        def keys(results):
            return {(one.layout.name, e["payload"]["name"], e["occurred_at"], e["item_ref"]) for one in results for e in one.events}

        first, second, rules = keys(self.replay(trial.LAYOUTS, True)), keys(self.replay(trial.LAYOUTS)), keys(self.replay(trial.LAYOUTS, reader="rules"))
        self.assertTrue(second < first and rules < first and rules)


class KeysTest(TrialCase):
    def test_a_purchase_has_one_key_whatever_the_model_says_of_the_order_number(self):
        """Every part of each page in turn as the order's number, and the claims in another order."""
        for folder in trial.FOLDERS.values():
            for one in trial.load_layouts(folder):
                page = read_page(evaluate(one.html(), OBSERVE_JS))
                for names in (False, True):
                    said = trial.replayed(folder, f"model, names {'shown' if names else 'hidden'}", one.name)().choices[0].message.content
                    reads = []
                    for ref in (None, "e999", *(f"e{at}" for at in range(1, len(page.nodes)))):
                        reply = json.loads(said)
                        reply["observations"] = [{**claim, "order_number": ref} for claim in reversed(reply["observations"])]
                        reads.append([event["item_ref"] for event in check_reply(json.dumps(reply), page, trial.ADDRESS, trial.AS_OF, names).events])
                    first = [event["item_ref"] for event in check_reply(said, page, trial.ADDRESS, trial.AS_OF, names).events]
                    self.assertEqual({tuple(sorted(keys)) for keys in reads}, {tuple(sorted(first))}, one.name)
                    self.assertEqual(len(set(first)), len(first), one.name)


class WrongAnswersTest(unittest.TestCase):
    """Every wrong answer the pages allow, one at a time, made out of the real replies. This is
    code playing a model that is wrong. It says nothing of how any real model does."""

    def test_what_a_wrong_model_can_get_stored(self):
        for names in (False, True):
            stored, wrong, tried = Counter(), Counter(), Counter()
            for folder in trial.FOLDERS.values():
                for one in trial.load_layouts(folder):
                    page = read_page(evaluate(one.html(), OBSERVE_JS))
                    reply = trial.replayed(folder, f"model, names {'shown' if names else 'hidden'}", one.name)().choices[0].message.content
                    for kind, (count, bad, mistakes) in trial.fooled(page, one, json.loads(reply), names).items():
                        tried[kind] += count
                        stored[kind] += bad
                        wrong += mistakes
            self.assertTrue(len(tried) == 11 and sum(tried.values()) > 3_000 and min(tried.values()) >= 30)
            # No price, day, quantity, repeat, suggestion or cancelled order gets through. What
            # does is another text of the right line, such as Album download for the album.
            # A person gets through only where the model could read the name and was wrong. With
            # names hidden nothing wrong gets through at all.
            people = {"every text on the page": 1, "a person, as the only claim": 1, "a person, beside the right ones": 1} if names else {}
            self.assertEqual({kind: n for kind, n in stored.items() if n and kind != "another part as the product"}, people)
            self.assertEqual(+wrong, Counter({"not bought": 9, "a person": 3} if names else {}))


class RealRunTest(unittest.TestCase):
    """The script's run with a real model, with a made-up caller in the model's place."""

    def run_script(self, caller, spend: str = "1") -> tuple[int, str, int, dict]:
        path = Path(__file__).resolve().parent.parent / "scripts" / "compare_readers.py"
        spec = importlib.util.spec_from_file_location("compare_readers", path)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        saved, asked, out = Path(folder.name) / "run" / "replies.json", [], io.StringIO()

        def counted(*arguments):
            asked.append(arguments)
            return caller(*arguments)

        environ = {"PERSONA_SPEND_FILE": str(Path(folder.name) / "spend.json"), "ANTHROPIC_API_KEY": "made-up"}
        ended: list[int] = []
        with (
            mock.patch.dict("os.environ", environ), mock.patch.object(script, "caller_for", lambda provider, config: counted),
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(out),
        ):  # fmt: skip
            # In a thread of its own: this module holds a Playwright of its own.
            thread = threading.Thread(target=lambda: ended.append(script.main(["--model", "claude-opus-5-6", "--spend", spend, "--save", str(saved)])))
            thread.start()
            thread.join()
        return ended[0], out.getvalue(), len(asked), json.loads(saved.read_text()) if saved.exists() else {}

    @staticmethod
    def nothing(_id, _messages, _schema, name):
        empty = {"page_type": "other", "observations": [], "set_aside": [], "unsure": [], "empty_statement": None, "more": []}
        content = json.dumps(empty if name == "page_understanding" else {"items": []})
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=100)
        )

    def test_one_repeat_reads_each_page_once_and_keeps_the_replies(self):
        code, said, asked, saved = self.run_script(self.nothing)
        pages = len(trial.load_layouts())
        by_reader = Counter(one["reader"].split(" [")[0] for one in saved["replies"] if one["replies"])
        self.assertEqual((code, by_reader["model, names hidden"], by_reader["model, names shown"]), (0, pages, pages))
        self.assertLessEqual(by_reader["rules"], pages)
        self.assertEqual(asked, sum(by_reader.values()))
        self.assertIn(f"Spent: ${asked * 0.006:.4f} in {asked} calls, {asked} of them answered", said)
        self.assertNotIn("made-up", said.replace("made-up pages", ""))

    def test_the_run_stops_at_its_limit_and_when_the_first_call_fails(self):
        code, said, asked, saved = self.run_script(self.nothing, spend="0.2")
        answered = len([one for one in saved["replies"] if one["replies"]])
        self.assertEqual((code, asked), (1, answered))
        self.assertTrue(0 < asked * 0.006 <= 0.2)
        self.assertIn("The next call might not fit in the limit", said)

        def refused(*_):
            raise RuntimeError("made-up refusal")

        code, said, asked, _ = self.run_script(refused)
        self.assertEqual((code, asked), (1, 1))
        self.assertIn("The first call failed", said)


class OtherFolderTest(unittest.TestCase):
    def run_script(self, *arguments: str) -> tuple[int, str]:
        path = Path(__file__).resolve().parent.parent / "scripts" / "compare_readers.py"
        ended = subprocess.run([sys.executable, str(path), *arguments], capture_output=True, text=True, cwd=path.parent.parent)
        return ended.returncode, ended.stdout + ended.stderr

    def test_the_folder_of_others_is_checked_and_its_replies_replayed(self):
        self.assertEqual(self.run_script("--folder", "others", "--check"), (0, "10 pages, and all fits.\n"))
        for more, wanted in (("--pages", "No model was called now"), ("--wrong", "They are no model's")):
            code, said = self.run_script("--folder", "others", more)
            self.assertEqual(code, 0, said)
            self.assertIn(wanted, said)
            for text in (text for one in trial.load_layouts(trial.OTHERS) for text in (*one.private, *one.not_bought)):
                self.assertNotIn(text, said)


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
            f"<h3>{self.MARKER}</h3><p>Qty: 1</p><p>$20.00</p>",
            f'<a aria-label="Recipient" href="/product/123">{self.MARKER}</a><p>$20.00</p>',
            f'<p>Deliver to {self.MARKER}</p><p>Qty: 1</p><p>$20.00</p>', f"<p>Seller</p><p>{self.MARKER}</p><p>Qty: 1</p><p>$20.00</p>",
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
