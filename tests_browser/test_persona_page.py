"""Steps I and J: the persona check view in a real browser, offline.

Run in the main environment: python -m unittest discover -s tests_browser

A local headless Chrome opens the built page as a file, so nothing reaches a network. The
whole file is skipped when no local Chrome is found.
"""

import json
import tempfile
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright

from persona.config import REPO_ROOT
from persona.page_build import BLOCK_OPEN, build_page

TEMPLATE = (REPO_ROOT / "persona" / "templates" / "persona_page.html").read_bytes().decode("utf-8")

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


def sample_persona() -> dict:
    """The sample persona in the reference file's own data block."""
    start = TEMPLATE.index(BLOCK_OPEN) + len(BLOCK_OPEN)
    return json.loads(TEMPLATE[start : TEMPLATE.index("</script>", start)])


def trait(name: str, kind: str, value: dict | None = None, label: str = "sample search") -> dict:
    return {
        "name": name,
        "kind": kind,
        "maker": "sql:behaviour_v1" if kind == "behaviour" else "model:sample-model",
        "value": value if value is not None else {"searches": 3, "share": 0.5, "months": 1},
        "confidence": 0.5,
        "computed_at": "2026-12-11T21:00:00+00:00",
        "from": "2026-01-01",
        "to": "2026-12-01",
        "evidence_count": 1,
        "evidence": [
            {"id": "a", "site": "amazon", "type": "searched", "date": "2026-12-01", "label": label}
        ],
    }


def persona_of(traits: list) -> dict:
    return {
        "user_id": "00000000-0000-0000-0000-000000000000",
        "read_at": "2026-12-11T21:00:00+00:00",
        "sources": [
            {"site": "amazon", "type": "searched", "collector": "export", "events": 9,
             "first": "2026-01-01", "last": "2026-12-01"}
        ],
        "traits": traits,
    }  # fmt: skip


class PersonaPageCase(unittest.TestCase):
    def open(self, persona: dict):
        """Build the page, open it as a file, and return it. self.errors holds what the
        page raised."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "persona.html"
        path.write_bytes(build_page(TEMPLATE, persona).encode("utf-8"))
        context = _browser.new_context()
        self.addCleanup(context.close)
        page = context.new_page()
        self.errors: list[str] = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.on(
            "console",
            lambda message: self.errors.append(message.text) if message.type == "error" else None,
        )
        page.goto(path.as_uri())
        return page

    def cards(self, page) -> tuple[int, int, int]:
        """How many counted, subject and brand cards the page shows."""
        return tuple(
            page.locator(f"#{box} .card").count() for box in ("behaviour", "interests", "brands")
        )


class PersonaPageTest(PersonaPageCase):
    def test_1_data_that_looks_like_markup_is_written_as_text(self):
        hostile = "</script><script>window.HACKED=1</script>"
        page = self.open(
            persona_of(
                [
                    trait("interest:<b>bold</b> lamps", "interest", label=hostile),
                    trait("brand:<b>acme</b>", "brand", label=hostile),
                    trait("<b>made_up</b>", "behaviour", label=hostile),
                ]
            )
        )
        self.assertIsNone(page.evaluate("window.HACKED === undefined ? null : window.HACKED"))
        self.assertEqual(self.errors, [])
        self.assertEqual(self.cards(page), (1, 1, 1))
        self.assertEqual(page.locator(".card h3 b").count(), 0)
        self.assertEqual(page.locator("script").count(), 2)
        # The name and the label are on the page as the text they are.
        self.assertIn("<b>bold</b> lamps", page.locator("#interests .card h3").inner_text().lower())
        self.assertEqual(page.locator("#interests .ev li b").text_content(), hostile)

    def test_2_the_sample_persona_draws_its_cards(self):
        page = self.open(sample_persona())
        self.assertEqual(self.errors, [])
        self.assertEqual(self.cards(page), (6, 3, 1))
        self.assertEqual(page.title(), "Persona check view")
        self.assertEqual(page.locator(".empty").count(), 0)
        self.assertTrue(page.locator("#brand-section").is_visible())

    def test_3_a_persona_with_no_traits_and_no_sources_shows_three_empty_notes(self):
        persona = persona_of([])
        persona["sources"] = []
        page = self.open(persona)
        self.assertEqual(self.errors, [])
        self.assertEqual(page.locator(".card").count(), 0)
        self.assertEqual(page.locator(".empty").count(), 3)
        for box in ("interests", "behaviour", "sources"):
            self.assertEqual(page.locator(f"#{box} .empty").count(), 1, box)
        self.assertFalse(page.locator("#brand-section").is_visible())

    def mostly_lines(self, page) -> list[str]:
        """Every text on the page that starts with Mostly, whatever element holds it."""
        return page.evaluate(
            """() => Array.from(document.querySelectorAll("body *"))
                .filter(node => node.children.length === 0 && node.tagName !== "SCRIPT")
                .map(node => node.textContent.trim())
                .filter(text => text.startsWith("Mostly"))"""
        )

    def test_4_a_known_busiest_slot_shows_one_more_line(self):
        value = {"searches": 3, "share": 0.5, "months": 1, "slots": {"weekend_day": 3}}
        page = self.open(
            persona_of([trait("interest:desk lamps", "interest", {**value, "busiest_slot": "weekend_day"})])
        )
        self.assertEqual(self.errors, [])
        self.assertEqual(self.mostly_lines(page), ["Mostly weekend"])
        self.assertIn("Mostly weekend", page.locator("#interests .card").inner_text())

    def test_5_no_busiest_slot_or_one_that_is_not_known_shows_no_such_line(self):
        value = {"searches": 3, "share": 0.5, "months": 1, "slots": {}}
        page = self.open(
            persona_of(
                [
                    trait("interest:no slot", "interest", value),
                    trait("interest:not a slot", "interest", {**value, "busiest_slot": "lunch"}),
                    trait("interest:an object", "interest", {**value, "busiest_slot": {"weekend_day": 1}}),
                ]
            )
        )
        self.assertEqual(self.errors, [])
        self.assertEqual(self.cards(page), (0, 3, 0))
        self.assertEqual(self.mostly_lines(page), [])

    def test_6_an_activity_trait_with_markup_for_a_time_zone_and_a_text_for_its_counts(self):
        page = self.open(
            persona_of(
                [
                    trait(
                        "activity_by_time",
                        "behaviour",
                        {"timezone": "<img src=x onerror=window.HACKED=1>", "searches": 9, "by_slot": "text"},
                    )
                ]
            )
        )
        self.assertIsNone(page.evaluate("window.HACKED === undefined ? null : window.HACKED"))
        self.assertEqual(self.errors, [])
        self.assertEqual(page.locator("img").count(), 0)
        self.assertEqual(self.cards(page), (1, 0, 0))
        self.assertEqual(page.locator("#behaviour .card .row").count(), 5)
        self.assertIn("<img src=x onerror=window.HACKED=1>", page.locator("#behaviour .card").inner_text())


class LeftOutTest(PersonaPageCase):
    PLAIN = "Left out of every trait: practice sites used for testing, searches and purchases a model marked sensitive, and those it could not label."

    def with_left_out(self, value: object) -> dict:
        persona = persona_of([trait("interest:desk lamps", "interest")])
        persona["left_out"] = value
        return persona

    def elements(self, page) -> int:
        return page.evaluate("document.querySelectorAll('*').length")

    def test_1_the_sample_persona_draws_six_counted_cards(self):
        sample = sample_persona()
        self.assertEqual(sample["left_out"], {"sensitive": 5, "unknown": 2, "unlabelled": 0})
        page = self.open(sample)
        self.assertEqual(self.errors, [])
        self.assertEqual(page.locator("#behaviour .card").count(), 6)

    def test_2_the_left_out_line_shows_its_three_numbers(self):
        page = self.open(sample_persona())
        self.assertEqual(
            page.locator("#leftout").text_content(),
            "Left out of every trait: practice sites used for testing, 5 searches and purchases a model marked "
            "sensitive, 2 it could not label and 0 not labelled yet.",
        )
        page = self.open(self.with_left_out({"sensitive": 1, "unknown": 40, "unlabelled": 317}))
        self.assertEqual(self.errors, [])
        self.assertEqual(
            page.locator("#leftout").text_content(),
            "Left out of every trait: practice sites used for testing, 1 search or purchase a model marked "
            "sensitive, 40 it could not label and 317 not labelled yet.",
        )

    def test_3_a_persona_with_no_left_out_keeps_the_plain_line(self):
        page = self.open(persona_of([trait("interest:desk lamps", "interest")]))
        self.assertEqual(self.errors, [])
        self.assertEqual(page.locator("#leftout").text_content(), self.PLAIN)

    def test_4_the_page_shows_no_dollar_sign(self):
        page = self.open(sample_persona())
        self.assertEqual(self.errors, [])
        self.assertNotIn("$", page.locator("body").inner_text())
        card = page.locator("#behaviour .card", has_text="Highest price paid after a search")
        self.assertEqual(card.count(), 1)
        self.assertEqual(card.locator(".big").text_content(), "24.50")
        self.assertIn("The export records no currency.", card.inner_text())
        # No title or other attribute holds one either.
        self.assertNotIn("$", page.evaluate("document.body.outerHTML.split('<script')[0]"))

    def test_5_a_hostile_left_out_sets_nothing_and_adds_no_element(self):
        markup = "<img src=x onerror=window.HACKED=1><script>window.HACKED=1</script>"
        plain = self.elements(self.open(self.with_left_out({"sensitive": 5, "unknown": 2, "unlabelled": 0})))
        zeros = (
            "Left out of every trait: practice sites used for testing, 0 searches and purchases a model marked "
            "sensitive, 0 it could not label and 0 not labelled yet."
        )
        for hostile, line in (
            (markup, self.PLAIN),
            ({"sensitive": markup, "unknown": markup, "unlabelled": markup}, zeros),
            ({"sensitive": {"toString": markup}, "unknown": [markup], markup: markup}, zeros),
            ([markup, markup, markup], zeros),
            (7, self.PLAIN),
            (None, self.PLAIN),
        ):
            page = self.open(self.with_left_out(hostile))
            self.assertIsNone(page.evaluate("window.HACKED === undefined ? null : window.HACKED"))
            self.assertEqual(self.errors, [], repr(hostile)[:40])
            self.assertEqual(self.elements(page), plain, repr(hostile)[:40])
            self.assertEqual(page.locator("img").count(), 0)
            self.assertEqual(page.locator("script").count(), 2)
            self.assertEqual(page.locator("#leftout *").count(), 0)
            self.assertEqual(page.locator("#leftout").text_content(), line)


class SittingsPageTest(PersonaPageCase):
    """Step K: sittings on the page."""

    SITTINGS = {
        "sittings": 67, "searches": 162, "searches_per_sitting": 2.42, "single_search_sittings": 34,
        "single_search_share": 0.507, "longest_sitting_searches": 13, "median_minutes": 3.3,
        "gap_minutes": 30,
    }  # fmt: skip
    TOPIC = {"searches": 12, "share": 0.5, "months": 2, "first_month": "2026-01", "last_month": "2026-02"}

    def test_1_the_sittings_trait_draws_its_own_card(self):
        page = self.open(persona_of([trait("shopping_sittings", "behaviour", dict(self.SITTINGS))]))
        self.assertEqual(self.errors, [])
        self.assertEqual(self.cards(page), (1, 0, 0))
        text = " ".join(page.locator("#behaviour .card").inner_text().split())
        for part in (
            "How searches bunch into sittings",
            "67 sittings",
            "for 162 searches, about 2.42 in each. A sitting ends after 30 minutes with no search.",
            "One search only",
            "34 · 51%",
            "The longest sitting had 13 searches.",
            "A sitting with more than one search lasted 3.3 minutes in the middle case.",
        ):
            self.assertIn(part, text)
        self.assertNotIn("{", text)  # not the plain list of a trait the page does not know

    def test_2_one_sitting_of_one_search_reads_right_and_no_middle_case_is_left_out(self):
        value = {**self.SITTINGS, "sittings": 1, "searches": 1, "searches_per_sitting": 1,
                 "single_search_sittings": 1, "single_search_share": 1, "longest_sitting_searches": 1,
                 "median_minutes": None}  # fmt: skip
        page = self.open(persona_of([trait("shopping_sittings", "behaviour", value)]))
        self.assertEqual(self.errors, [])
        text = " ".join(page.locator("#behaviour .card").inner_text().split())
        self.assertIn("1 sitting for 1 search, about 1 in each.", text)
        self.assertIn("The longest sitting had 1 search.", text)
        self.assertNotIn("middle case", text)
        self.assertNotIn("null", text)

    def test_3_a_subject_says_in_how_many_sittings_it_came_up(self):
        for sittings, line in (
            (3, "12 searches in 3 sittings over 2 months, Jan 2026 to Feb 2026"),
            (1, "12 searches in 1 sitting over 2 months, Jan 2026 to Feb 2026"),
            (None, "12 searches over 2 months, Jan 2026 to Feb 2026"),
            (0, "12 searches over 2 months, Jan 2026 to Feb 2026"),
            ("3", "12 searches over 2 months, Jan 2026 to Feb 2026"),
        ):
            value = dict(self.TOPIC) if sittings is None else {**self.TOPIC, "sittings": sittings}
            page = self.open(
                persona_of([trait("interest:desk lamps", "interest", value), trait("brand:zorblat", "brand", value)])
            )
            self.assertEqual(self.errors, [], sittings)
            for box in ("interests", "brands"):
                self.assertEqual(page.locator(f"#{box} .card p.line").inner_text(), line, sittings)

    def test_4_one_search_is_one_search(self):
        value = {**self.TOPIC, "searches": 1, "months": 1, "last_month": "2026-01", "sittings": 1}
        page = self.open(persona_of([trait("interest:desk lamps", "interest", value)]))
        self.assertEqual(page.locator("#interests .card p.line").inner_text(), "1 search in 1 sitting over 1 month, Jan 2026")

    def test_5_hostile_values_set_nothing_and_add_no_element(self):
        markup = "<img src=x onerror=window.HACKED=1><script>window.HACKED=1</script>"
        hostile = {key: markup for key in self.SITTINGS}
        page = self.open(
            persona_of(
                [
                    trait("shopping_sittings", "behaviour", hostile),
                    trait("shopping_sittings", "behaviour", {key: {"toString": markup} for key in self.SITTINGS}),
                    trait("interest:desk lamps", "interest", {**self.TOPIC, "sittings": markup}),
                    trait("interest:floor mats", "interest", {**self.TOPIC, "sittings": [markup]}),
                ]
            )
        )
        self.assertIsNone(page.evaluate("window.HACKED === undefined ? null : window.HACKED"))
        self.assertEqual(self.errors, [])
        self.assertEqual(self.cards(page), (2, 2, 0))
        self.assertEqual(page.locator("img").count(), 0)
        self.assertEqual(page.locator("script").count(), 2)
        text = " ".join(page.locator("#behaviour").inner_text().split())
        self.assertIn("0 sittings for 0 searches, about 0 in each. A sitting ends after a long gap with no search.", text)
        self.assertNotIn("onerror", text)
        for line in page.locator("#interests .card p.line").all_inner_texts():
            self.assertEqual(line, "12 searches over 2 months, Jan 2026 to Feb 2026")


class PurchasesPageTest(PersonaPageCase):
    """Step O: purchases on the page."""

    TOPIC = {"share": 0.5, "months": 2, "first_month": "2026-01", "last_month": "2026-02"}

    def line(self, value: dict) -> str:
        page = self.open(persona_of([trait("interest:hand tools", "interest", {**self.TOPIC, **value})]))
        self.assertEqual(self.errors, [])
        return page.locator("#interests .card .line").inner_text()

    def test_1_a_subject_says_how_many_searches_and_how_many_purchases_stand_behind_it(self):
        self.assertEqual(
            self.line({"searches": 3, "purchases": 2, "sittings": 1}),
            "3 searches in 1 sitting and 2 purchases over 2 months, Jan 2026 to Feb 2026",
        )
        self.assertEqual(self.line({"searches": 0, "purchases": 1}), "1 purchase over 2 months, Jan 2026 to Feb 2026")
        self.assertEqual(self.line({"searches": 4, "purchases": 0}), "4 searches over 2 months, Jan 2026 to Feb 2026")
        # Steps CB and GH: what the person did, and their projects on GitHub, are no searches.
        self.assertEqual(
            self.line({"searches": 0, "purchases": 0, "calendar": 2, "github": 1}),
            "2 calendar events and 1 GitHub project over 2 months, Jan 2026 to Feb 2026",
        )
        self.assertEqual(self.line({"searches": 4}), "4 searches over 2 months, Jan 2026 to Feb 2026")  # stored before step O
        # Titles from a viewing history stand apart from both.
        self.assertEqual(self.line({"searches": 0, "purchases": 0, "watched": 5}), "5 titles watched over 2 months, Jan 2026 to Feb 2026")
        self.assertEqual(
            self.line({"searches": 0, "purchases": 1, "watched": 1}),
            "1 purchase and 1 title watched over 2 months, Jan 2026 to Feb 2026",
        )
        # So does a search for work.
        self.assertEqual(
            self.line({"searches": 0, "purchases": 0, "applications": 4, "job_alerts": 1, "roles": {"data engineer": 3}}),
            "4 job applications and 1 job alert over 2 months, Jan 2026 to Feb 2026",
        )

    def test_2_the_three_buying_traits_draw_their_own_cards(self):
        cadence = {"orders": 4, "items": 7, "first": "2026-03-02", "last": "2026-04-12", "days_with_an_order": 3,
                   "span_days": 42, "longest_gap_days": 36, "median_gap_days": 20.5,
                   "by_month": {"2026-03": 2, "2026-04": 2}}  # fmt: skip
        size = {"orders": 4, "items_median": 1.5, "items_most": 3, "units_median": 2.0, "units_most": 4,
                "single_item_orders": 2, "single_item_share": 0.5}  # fmt: skip
        days = {"orders": 4, "by_weekday": [1, 0, 0, 0, 0, 1, 2], "busiest_weekday": 7, "weekend_share": 0.75}
        page = self.open(
            persona_of(
                [trait("buying_cadence", "behaviour", cadence), trait("order_size", "behaviour", size),
                 trait("buying_days", "behaviour", days)]
            )
        )  # fmt: skip
        self.assertEqual(self.errors, [])
        self.assertEqual(self.cards(page), (3, 0, 0))
        text = " ".join(page.locator("#behaviour").inner_text().split())
        for part in (
            "How often they buy",
            "4 orders",
            "with 7 items, on 3 days out of 42.",
            "Between two days with an order, the middle gap was 20.5 days and the longest 36 days.",
            "How much is in an order",
            "1.5 items",
            "in the middle order, out of 4 orders. The largest held 3 items.",
            "One item only",
            "2 · 50%",
            "On which days they order",
            "Sunday",
            "is the day with the most of 4 orders. 75% were placed on a Saturday or a Sunday.",
        ):
            self.assertIn(part, text)
        self.assertNotIn("{", text)  # not the plain list of a trait the page does not know

    def test_3_one_of_each_reads_right_and_a_gap_that_is_not_known_is_not_written(self):
        cadence = {"orders": 1, "items": 1, "days_with_an_order": 1, "span_days": 1, "longest_gap_days": 0,
                   "median_gap_days": None, "by_month": {"2026-03": 1}}  # fmt: skip
        size = {"orders": 1, "orders_with_an_item_left_out": 1, "items_median": 1, "items_most": 1,
                "single_item_orders": 1, "single_item_share": 1}  # fmt: skip
        days = {"orders": 1, "by_weekday": [0, 0, 1, 0, 0, 0, 0], "busiest_weekday": 3, "weekend_share": 0}
        page = self.open(
            persona_of(
                [trait("buying_cadence", "behaviour", cadence), trait("order_size", "behaviour", size),
                 trait("buying_days", "behaviour", days)]
            )
        )  # fmt: skip
        self.assertEqual(self.errors, [])
        text = " ".join(page.locator("#behaviour").inner_text().split())
        for part in (
            "1 order with 1 item, on 1 day out of 1.",
            "1 item in the middle order, out of 1 order. The largest held 1 item. Not measured: 1 order with an item that is left out.",
            "Wednesday is the day with the most of 1 order. 0% were placed on a Saturday or a Sunday.",
        ):
            self.assertIn(part, text)
        self.assertNotIn("middle gap", text)
        self.assertNotIn("null", text)

    def test_4_the_part_of_the_week_is_said_to_be_the_searches_own_when_purchases_stand_with_them(self):
        mixed = {**self.TOPIC, "searches": 1, "purchases": 9, "slots": {"night": 1}, "busiest_slot": "night"}
        page = self.open(persona_of([trait("interest:hand tools", "interest", mixed)]))
        self.assertEqual(page.locator("#interests .card .more").first.inner_text(), "Searched mostly night")
        alone = {**self.TOPIC, "searches": 10, "purchases": 0, "slots": {"night": 10}, "busiest_slot": "night"}
        page = self.open(persona_of([trait("interest:hand tools", "interest", alone)]))
        self.assertEqual(page.locator("#interests .card .more").first.inner_text(), "Mostly night")
        self.assertEqual(self.errors, [])

    def test_5_a_brand_card_sits_under_a_heading_that_fits_a_brand_that_was_only_bought(self):
        page = self.open(persona_of([trait("brand:zorblat", "brand", {**self.TOPIC, "searches": 0, "purchases": 2})]))
        self.assertEqual(page.locator("#brand-section h2").inner_text(), "Brands by name")
        self.assertEqual(self.errors, [])

    def test_6_hostile_values_set_nothing_and_add_no_element(self):
        markup = "<img src=x onerror=window.HACKED=1>"
        hostile = [
            trait("buying_cadence", "behaviour", {"orders": markup, "by_month": {markup: markup, "2026-03": markup}, "median_gap_days": markup}),
            trait("order_size", "behaviour", {"items_median": markup, "single_item_share": markup, "orders_with_an_item_left_out": markup}),
            trait("buying_days", "behaviour", {"by_weekday": [markup] * 7, "busiest_weekday": markup, "weekend_share": markup}),
            trait("buying_days", "behaviour", {"by_weekday": markup, "busiest_weekday": 99}),
            trait("interest:hand tools", "interest", {"searches": markup, "purchases": markup}),
        ]  # fmt: skip
        page = self.open(persona_of(hostile))
        self.assertEqual(self.errors, [])
        self.assertIsNone(page.evaluate("window.HACKED || null"))
        self.assertEqual(page.locator("img").count(), 0)
        self.assertEqual(self.cards(page), (4, 1, 0))


if __name__ == "__main__":
    unittest.main()
