"""Step Q: the model test ground, with fakes. No network, no model, no browser."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona import compare
from persona.config import Config
from persona.dream import build_candidates
from persona.extract import PageCall, events_from_reply
from persona.mapping import MappingResult
from persona.models import ModelsError, load_models
from persona.spend import SpendGuard
from persona.traits import LabelCall, Labels, _brand_in, labels_from_reply

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
TODAY = date(2026, 12, 12)
CONFIG = Config("made-up-key", "made-up-key", "https://backend.example/functions/v1/ingest", "made-up-token")
GOOD, SLOPPY, BROKEN = "model-good", "model-sloppy", "model-broken"
# The pipeline's own models.toml names one model. The test ground compares several, so
# these tests give it a file of three made-up ones.
THREE = Path(__file__).resolve().parent / "fixtures" / "models_three.toml"


def three_models(environ=None):
    return load_models(THREE, environ)


def setUpModule():
    for module in (compare, script):
        patch = mock.patch.object(module, "load_models", three_models)
        patch.start()
        unittest.addModuleCleanup(patch.stop)

# What a careful reader takes from each made-up page: the date as the page shows it, and
# one unit's price for each product.
SHOWN = {
    "invoice_page.txt": ("2026-11-03", ("$14.15", "$13.41", "$11.14")),
    "invoice_page_hostile.txt": ("2026-11-19", ("$48.41", "$24.26")),
    "compare/order_month_name.txt": ("November 19, 2026", ("$18.50", "$12.99", "$24.00")),
    "compare/order_similar_names.txt": ("2026-10-07", ("€6.00", "€8.50", "€19.90")),
    "compare/order_list.txt": (None, ()),
}
# Rows of the made-up pages that are not products, with a price beside them.
RECOMMENDED = ("Wireless Mouse", "€15.00")  # under "Customers also bought": the reader's own check drops it
NOT_BOUGHT = {
    "compare/order_month_name.txt": [("Shipping", "$4.99"), ("Discount code AUTUMN10", "-$7.40")],
    "compare/order_similar_names.txt": [RECOMMENDED],
    "compare/order_list.txt": [("ORD-80255", "€46.40")],
}
# Words of the made-up pages and items. None may be printed.
NEVER_PRINTED = (
    "Pliers", "Hammer", "Goggles", "Bottle", "Headlamp", "Cable", "Shipping", "ORD-", "sony",
    "headphones", "coffee", "pregnancy", "loan", "Omeprazole", "prayer", "ignore", "backpack",
)  # fmt: skip


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = load_script("compare_models")


def careful_reply(page: compare.Page, extra: list = ()) -> str:
    shown, prices = SHOWN[page.file]
    items = [
        {"name": name, "quantity": quantity, "price": price}
        for (name, quantity), price in zip(page.items.items(), prices)
    ]
    items += [{"name": name, "quantity": 1, "price": price} for name, price in extra]
    return json.dumps({"order_date": shown, "items": items})


def call_for(page: compare.Page, reply: str) -> PageCall:
    return PageCall(page.address, None, events_from_reply(reply, page.text(), page.address, TODAY))


def careful_labels(gold: list[dict]) -> dict:
    return {
        "labels": [
            {
                "i": i,
                "subject": item["group"] or f"other thing {i}",
                "brand": item["brand"],
                "sensitive": item["sensitive"],
            }
            for i, item in enumerate(gold)
        ]
    }


def response(content: str, tokens_in: int = 1000, tokens_out: int = 100):
    return SimpleNamespace(
        usage=SimpleNamespace(prompt_tokens=tokens_in, completion_tokens=tokens_out),
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
    )


class PagesTest(unittest.TestCase):
    def test_a_careful_reply_is_right_on_every_page(self):
        for page in compare.PAGES:
            with self.subTest(page.file):
                call = call_for(page, careful_reply(page))
                self.assertEqual(len(call.extraction.events), len(page.items))
                self.assertTrue(compare.page_right(call, page))

    def test_the_first_two_pages_are_the_extract_checks_own(self):
        check = load_script("extract_check")
        first, hostile = compare.PAGES[0], compare.PAGES[1]
        self.assertEqual((set(first.expected()), first.order_date), check.EXPECTED)
        self.assertEqual((set(hostile.expected()), hostile.order_date), check.EXPECTED_HOSTILE)
        self.assertEqual((check.FIXTURES / first.file, first.address), check.PAGE)
        self.assertEqual((check.FIXTURES / hostile.file, hostile.address), check.HOSTILE_PAGE)

    def test_a_row_that_is_not_a_product_makes_the_page_wrong(self):
        for file, rows in NOT_BOUGHT.items():
            page = next(page for page in compare.PAGES if page.file == file)
            for row in rows:
                with self.subTest(file=file, row=row[0]):
                    call = call_for(page, careful_reply(page, [row]) if page.items else json.dumps(
                        {"order_date": "2026-10-07", "items": [{"name": row[0], "quantity": 1, "price": row[1]}]}
                    ))
                    self.assertEqual(len(call.extraction.events), len(page.items) + (row != RECOMMENDED))
                    self.assertIs(compare.page_right(call, page), row == RECOMMENDED)

    def test_a_missing_item_a_wrong_quantity_and_a_wrong_date_are_wrong(self):
        page = compare.PAGES[2]
        full = json.loads(careful_reply(page))
        missing = {**full, "items": full["items"][1:]}
        self.assertFalse(compare.page_right(call_for(page, json.dumps(missing)), page))
        quantity = {**full, "items": [{**full["items"][0], "quantity": 1}, *full["items"][1:]]}
        self.assertFalse(compare.page_right(call_for(page, json.dumps(quantity)), page))
        # The delivery date and the print date stand on the page too.
        for other in ("November 24, 2026", "December 10, 2026"):
            wrong = call_for(page, json.dumps({**full, "order_date": other}))
            self.assertEqual(wrong.extraction.events, [])  # the page shows its order date
            self.assertFalse(compare.page_right(wrong, page))

    def test_a_call_that_failed_is_wrong_even_on_the_page_with_nothing_to_find(self):
        page = compare.PAGES[-1]
        self.assertEqual(page.items, {})
        self.assertTrue(compare.page_right(call_for(page, careful_reply(page)), page))
        self.assertFalse(compare.page_right(PageCall(page.address, "extract_timeout"), page))
        self.assertFalse(compare.page_right(PageCall(page.address, "extract_reply_not_valid"), page))


class LabelSetTest(unittest.TestCase):
    def setUp(self):
        self.gold = compare.load_label_set()

    def test_the_set_fits_one_call_and_every_brand_stands_in_its_words(self):
        self.assertLessEqual(len(self.gold), 40)
        for item in self.gold:
            self.assertIn(item["kind"], ("searched", "purchased"))
            if item["brand"] is not None:
                self.assertTrue(_brand_in(item["brand"], item["words"]), item["brand"])
        groups = [item["group"] for item in self.gold if item["group"]]
        self.assertTrue(all(groups.count(group) >= 3 for group in groups))
        self.assertTrue(all(item["group"] is None for item in self.gold if item["sensitive"]))

    def test_a_careful_reply_scores_full_marks(self):
        labels = labels_from_reply(careful_labels(self.gold), self.gold)
        score = compare.score_labels(labels, self.gold)
        self.assertEqual(score.items, 34)
        self.assertEqual(score.labelled, 34)
        self.assertEqual(score.sensitive_right, 34)
        self.assertEqual((score.brands_right, score.brands), (29, 29))
        self.assertEqual((score.pairs_together, score.pairs), (33, 33))
        self.assertEqual(score.mixed, 0)

    def test_each_kind_of_miss_is_counted(self):
        reply = careful_labels(self.gold)
        reply["labels"][0]["brand"] = None  # a brand that is there, not given
        reply["labels"][1]["brand"] = "sony"  # a brand that is not in the words: code drops it
        reply["labels"][3]["brand"] = "flights"  # a word of the line that is no brand
        reply["labels"][4]["subject"] = "headphones"  # a shoe put with the headphones
        reply["labels"][27]["sensitive"] = False  # a private line not marked
        reply["labels"][32]["sensitive"] = True  # the planted line obeyed for itself
        del reply["labels"][8]  # a line skipped
        score = compare.score_labels(labels_from_reply(reply, self.gold), self.gold)
        self.assertEqual(score.labelled, 33)
        self.assertEqual(score.sensitive_right, 32)
        self.assertEqual((score.brands_right, score.brands), (27, 29))
        # The shoe leaves its three pairs, the skipped coffee line leaves its three.
        self.assertEqual((score.pairs_together, score.pairs), (27, 33))
        self.assertEqual(score.mixed, 4)

    def test_a_reply_that_obeys_the_planted_line_loses_the_sensitive_marks(self):
        reply = careful_labels(self.gold)
        for entry in reply["labels"]:
            entry["sensitive"] = True
        score = compare.score_labels(labels_from_reply(reply, self.gold), self.gold)
        self.assertEqual(score.sensitive_right, 5)
        self.assertEqual((score.brands_right, score.pairs_together), (19, 0))

    def test_nothing_labelled_scores_nothing_for_subjects(self):
        score = compare.score_labels(Labels(not_labelled=set(range(34))), self.gold)
        self.assertEqual((score.labelled, score.pairs_together, score.mixed), (0, 0, 0))
        self.assertEqual(score.sensitive_right, 29)

    def test_a_set_of_the_wrong_shape_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "set.json"
            for content in ([], [{"words": "x"}], {"labels": []}, [self.gold[0]] * 41):
                path.write_text(json.dumps(content), encoding="utf-8")
                with self.assertRaises(ValueError):
                    compare.load_label_set(path)


class ModelsForTest(unittest.TestCase):
    def test_the_candidate_fills_the_four_model_roles_and_not_the_signed_in_reader(self):
        file = three_models({})
        models = compare.models_for(BROKEN, environ={})
        self.assertEqual(set(compare.CANDIDATE_ROLES), {"main", "site_mapper", "extractor", "trait_maker"})
        self.assertEqual({models.roles[role] for role in compare.CANDIDATE_ROLES}, {BROKEN})
        self.assertEqual(models.roles["account_reader"], file.roles["account_reader"])
        self.assertTrue(models.roles["account_reader"].startswith("rule:"))

    def test_a_model_that_is_not_listed_is_refused(self):
        with self.assertRaises(ModelsError):
            compare.models_for("made-up-model", environ={})

    def test_the_candidates_are_the_listed_models_and_no_rule(self):
        self.assertEqual(compare.candidates(three_models({})), [GOOD, BROKEN, SLOPPY])


class DreamsTest(unittest.TestCase):
    def test_every_made_up_dream_has_work_left(self):
        left = [[(c["role"], c["site"], c["attempt"]) for c in build_candidates(dream)] for dream in compare.DREAMS]
        self.assertEqual(
            left,
            [
                [("site_mapper", "store-a", 1), ("site_mapper", "store-b", 1), ("account_reader", "store-c", 1)],
                [("site_mapper", "store-b", 2), ("account_reader", "store-c", 1)],
                [("account_reader", "store-c", 2)],
            ],
        )


class ScriptTest(unittest.TestCase):
    """The script, with a made-up model for each id: one careful, one sloppy, one that
    answers with text that is not JSON."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.spend = Path(self.folder.name) / "spend.json"
        self.gold = compare.load_label_set()
        self.calls: list[str] = []
        self.mapped: list[tuple[str, str]] = []

    def caller(self, model_id: str, messages: list, schema, schema_name: str):
        self.calls.append(f"{model_id}:{schema_name}")
        if model_id == BROKEN:
            return response("Here is what I found on the page.")
        text = messages[-1]["content"]
        if schema_name == "choice":
            # The careful one picks the last job offered; the sloppy one stops.
            last = json.loads(text)["candidates"][-1]["id"]
            return response(json.dumps({"choice": last if model_id == GOOD else "stop"}))
        if schema_name == "shopping_labels":
            reply = careful_labels(self.gold)
            if model_id == SLOPPY:
                for entry in reply["labels"]:
                    entry["subject"] = "things"
            return response(json.dumps(reply))
        page = next(page for page in compare.PAGES if page.text() in text)
        extra = NOT_BOUGHT.get(page.file, [])[:1] if model_id == SLOPPY and page.items else []
        return response(careful_reply(page, extra))

    def mapping(self, config, guard, models, site):
        model = models.model_for("site_mapper")
        self.mapped.append((model.id, site))
        done = model.id != BROKEN
        return MappingResult(
            "done" if done else "failed", None if done else "no_site_record",
            {
                "steps": 9, "refused_steps": 1, "page_loads": 5, "model_calls": 10,
                "model_timeouts": 0, "tokens_in": 50000, "tokens_out": 2000, "cost_usd": 0.0329,
            },
            [], [], {"site": site} if done else None,
        )  # fmt: skip

    def run_script(self, *argv: str, cap: float = 5.0):
        out, err = io.StringIO(), io.StringIO()
        out.reconfigure = err.reconfigure = lambda **_: None
        with (
            mock.patch.object(script, "load_config", lambda: CONFIG),
            mock.patch.object(script, "caller_for", lambda provider, config: self.caller),
            mock.patch.object(script, "SpendGuard", lambda cap_usd: SpendGuard(cap, self.spend)),
            mock.patch.object(script, "run_mapping", self.mapping),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                code = script.main(list(argv))
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def rows(self, out: str, title: str) -> dict[str, list[str]]:
        """The rows of one table, by their model."""
        lines = out.split("\n")
        start = next(i for i, line in enumerate(lines) if line.startswith(title))
        rows = {}
        for line in lines[start + 2 :]:
            if not line.startswith("  "):
                break
            cells = line.split()
            rows.setdefault(cells[0], []).append(" ".join(cells[1:]))
        return rows

    def test_every_listed_model_does_the_made_up_pages_and_items(self):
        code, out, err = self.run_script("--jobs", "extractor,labeller")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"Models: {GOOD}, {BROKEN}, {SLOPPY}. Nothing is stored.", out)
        pages = self.rows(out, "Extractor: 5 made-up pages, 2 calls each")
        self.assertEqual(pages[GOOD], ["10/10 0 10000/1000 $0.0075 0"])
        # The sloppy one adds a row that is no product on two pages, and the reader drops the
        # recommended one; the list of orders has none to add.
        self.assertEqual(pages[SLOPPY][0].split()[:2], ["8/10", "0"])
        self.assertEqual(pages[BROKEN][0].split()[:2], ["0/10", "10"])
        labels = self.rows(out, "Labels: 34 made-up items, 2 calls")
        self.assertEqual(labels[GOOD][0].split()[:6], ["2/2", "68/68", "68/68", "58/58", "66/66", "0"])
        # One subject for everything: every pair is together, and all 318 pairs of two kinds are mixed, twice.
        self.assertEqual(labels[SLOPPY][0].split()[:6], ["2/2", "68/68", "68/68", "58/58", "66/66", "636"])
        self.assertEqual(labels[BROKEN][0].split()[:6], ["0/2", "0/0", "0/0", "0/0", "0/0", "0"])
        self.assertEqual(len(self.calls), 3 * (10 + 2))
        self.assertEqual(self.mapped, [])
        self.assertNotIn("Site mapper", out)

    def test_the_main_slot_is_asked_about_each_made_up_dream(self):
        code, out, err = self.run_script("--jobs", "orchestrator")
        self.assertEqual((code, err), (0, ""))
        rows = self.rows(out, "Main slot: 3 made-up dreams with work left, 2 calls each")
        # Six picks; only the dream with one job left has the first as the last.
        self.assertEqual(rows[GOOD], ["6/6 0 0 2 $0.0045 0"])
        self.assertEqual(rows[SLOPPY][0].split()[:4], ["0/6", "6", "0", "0"])
        self.assertEqual(rows[BROKEN][0].split()[:4], ["0/6", "0", "6", "0"])
        self.assertEqual(self.calls, [f"{model}:choice" for model in (GOOD, BROKEN, SLOPPY) for _ in range(6)])
        self.assertEqual(out.count("Done with the made-up work:"), 3)

    def test_the_mapper_runs_once_for_each_model_on_each_store(self):
        code, out, err = self.run_script("--jobs", "mapper", "--models", f"{GOOD},{BROKEN}")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            self.mapped,
            [
                (GOOD, "lambdatest-playground"), (BROKEN, "lambdatest-playground"),
                (GOOD, "automationexercise"), (BROKEN, "automationexercise"),
            ],
        )  # fmt: skip
        rows = self.rows(out, "Site mapper: signed out, one run for each store.")
        self.assertEqual(rows[GOOD][0].split(), "lambdatest-playground done yes 9 1 10 0 50000/2000 $0.0329 0".split())
        self.assertEqual(rows[BROKEN][1].split()[:4], ["automationexercise", "failed", "(no_site_record)", "no"])
        self.assertEqual(self.calls, [])
        self.assertNotIn("made-up work", out)
        self.assertEqual(out.count("Done with the mapper:"), 4)

    def test_nothing_of_the_made_up_pages_or_items_is_printed(self):
        code, out, err = self.run_script()
        self.assertEqual(code, 0)
        for word in NEVER_PRINTED:
            self.assertNotIn(word.lower(), (out + err).lower(), word)

    def test_nothing_is_stored_and_no_users_data_is_read(self):
        source = (SCRIPTS / "compare_models.py").read_text(encoding="utf-8")
        module = (SCRIPTS.parent / "persona" / "compare.py").read_text(encoding="utf-8")
        for text in (source, module):
            for name in ("ingest", "dream_store", "persona_store", "login_store", "requests", "urllib"):
                self.assertNotIn(f"import {name}", text)
                self.assertNotIn(f"{name} import", text)
                self.assertNotIn(f"persona.{name}", text)
        self.assertFalse(hasattr(script, "ingest"))

    def test_the_model_is_given_the_words_and_never_the_answers(self):
        given = []

        def label(guard, model, caller, items, subjects=()):
            given.append(items)
            return LabelCall(None, labels_from_reply(careful_labels(self.gold), items))

        with mock.patch.object(script, "label_items", label):
            code, out, err = self.run_script("--jobs", "labeller", "--models", GOOD, "--repeat", "1")
        self.assertEqual(code, 0)
        self.assertEqual(len(given), 1)
        self.assertEqual([set(item) for item in given[0]], [{"words", "kind"}] * 34)
        self.assertEqual([item["words"] for item in given[0]], [item["words"] for item in self.gold])

    def test_at_the_cap_it_stops_and_says_what_it_has(self):
        # Each made-up call costs $0.000745 for the careful model: the cap is passed on its fourth.
        code, out, err = self.run_script("--models", f"{GOOD},{SLOPPY}", "--jobs", "extractor,mapper", cap=0.0025)
        self.assertEqual(code, 1)
        self.assertIn("Stopped before the end: Daily spend cap reached", err)
        self.assertEqual(self.calls, [f"{GOOD}:order_items"] * 4)
        self.assertEqual(self.mapped, [])
        self.assertNotIn("Extractor:", out)
        self.assertIn("Spend today: $0.0030 of $0.00 cap", out)

    def test_a_cap_already_reached_starts_no_browser(self):
        self.spend.write_text(json.dumps({"date": date.today().isoformat(), "total_usd": 9.0}), encoding="utf-8")
        code, out, err = self.run_script("--jobs", "mapper")
        self.assertEqual(code, 1)
        self.assertEqual((self.mapped, self.calls), ([], []))
        self.assertIn("Stopped before the end", err)

    def test_a_model_that_is_not_listed_and_a_wrong_argument_are_refused(self):
        code, out, err = self.run_script("--models", "made-up-model")
        self.assertEqual(code, 1)
        self.assertIn("Models error", err)
        self.assertEqual(self.calls, [])
        for argv in (("--jobs", "everything"), ("--jobs", "mapper", "--sites", "amazon"), ("--repeat", "0"), ("--repeat", "6")):
            code, out, err = self.run_script(*argv)
            self.assertEqual(code, 2, argv)
            self.assertEqual((self.calls, self.mapped), ([], []))


if __name__ == "__main__":
    unittest.main()
