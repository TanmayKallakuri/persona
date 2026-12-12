"""Step I and its follow-up: the persona check view in a real browser, offline.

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


if __name__ == "__main__":
    unittest.main()
