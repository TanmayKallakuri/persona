"""Step X: the name a site shows for the signed-in account, as the welcome reads it."""

import unittest

from persona.account_name import MAX_NAME_CHARS, NAME_SELECTORS, READ_MS, clean_name, read_account_name
from persona.mapping import SITES

SITE = "practicesoftwaretesting"
HOST = "practicesoftwaretesting.com"


class Found:
    def __init__(self, page) -> None:
        self.page = page
        self.first = self

    def wait_for(self, state=None, timeout=None) -> None:
        self.page.waits.append((state, timeout))
        if self.page.matches == 0:
            raise TimeoutError("made-up: nothing showed")

    def count(self) -> int:
        return self.page.matches

    def inner_text(self, timeout=None):
        self.page.timeouts.append(timeout)
        if isinstance(self.page.text, Exception):
            raise self.page.text
        return self.page.text


class Page:
    def __init__(self, text="Jane Doe", url=f"https://{HOST}/account", matches=1) -> None:
        self.text, self.url, self.matches = text, url, matches
        self.selectors: list[str] = []
        self.timeouts: list = []
        self.waits: list = []

    def locator(self, selector: str) -> Found:
        self.selectors.append(selector)
        return Found(self)


class CleanNameTest(unittest.TestCase):
    def test_a_name_is_kept_with_its_blanks_made_single(self):
        for text, name in (
            ("Jane Doe", "Jane Doe"),
            ("  Jane \n\t Doe  ", "Jane Doe"),
            ("Ada O'Neil-Lovelace Jr.", "Ada O'Neil-Lovelace Jr."),
            ("Zo\u00eb \u0141ukasz", "Zo\u00eb \u0141ukasz"),
            ("D\u2019Arcy", "D\u2019Arcy"),
            ("x" * MAX_NAME_CHARS, "x" * MAX_NAME_CHARS),
        ):
            with self.subTest(text=text):
                self.assertEqual(clean_name(text), name)

    def test_what_is_not_a_name_gives_none(self):
        for text in (
            None, 7, b"Jane", "", "   ", "x" * (MAX_NAME_CHARS + 1),
            "jane@example.com", "Jane 2", "42", "-Jane", " .", "Jane <b>Doe</b>", "Jane_Doe", "Jane, Doe",
            "Jane/Doe", "Jane\x07Doe", "Jane Doe (3)", "My account \u25be",
        ):  # fmt: skip
            with self.subTest(text=text):
                self.assertIsNone(clean_name(text))

    def test_words_alone_cannot_be_told_from_a_name(self):
        """Why the selector has to be the element that holds the name and nothing else."""
        self.assertEqual(clean_name("Sign in"), "Sign in")


class ReadAccountNameTest(unittest.TestCase):
    def test_the_name_is_read_from_the_one_element_the_site_shows_it_in(self):
        page = Page("  Jane   Doe ")
        self.assertEqual(read_account_name(page, SITE, HOST), "Jane Doe")
        self.assertEqual(page.selectors, [NAME_SELECTORS[SITE]])
        self.assertEqual(page.timeouts, [READ_MS])  # it does not wait for long
        self.assertEqual(page.waits, [("visible", READ_MS)])  # a page may draw the name a moment late
        self.assertLessEqual(READ_MS, 5000)

    def test_every_site_with_a_selector_is_a_site_the_pipeline_knows(self):
        self.assertLessEqual(set(NAME_SELECTORS), set(SITES))
        self.assertIn(SITE, NAME_SELECTORS)

    def test_no_name_from_a_site_with_no_selector(self):
        page = Page(url="https://www.amazon.com/account")  # on that site's own host, signed in
        self.assertIsNone(read_account_name(page, "amazon", "www.amazon.com"))
        self.assertEqual(page.selectors, [])

    def test_no_name_from_a_page_that_is_not_on_the_sites_host(self):
        for url in ("https://elsewhere.invalid/account", f"http://{HOST}/account", "about:blank", f"https://{HOST}.elsewhere.invalid/"):
            with self.subTest(url=url):
                page = Page(url=url)
                self.assertIsNone(read_account_name(page, SITE, HOST))
                self.assertEqual(page.selectors, [])  # the page is not even looked at

    def test_no_name_when_the_element_is_missing_or_there_are_several(self):
        for matches in (0, 2):
            with self.subTest(matches=matches):
                page = Page(matches=matches)
                self.assertIsNone(read_account_name(page, SITE, HOST))
                self.assertEqual(page.timeouts, [])

    def test_no_name_when_the_text_is_not_one_or_the_page_fails(self):
        for text in ("jane@example.com", "", RuntimeError("made-up"), TimeoutError("made-up")):
            with self.subTest(text=repr(text)):
                self.assertIsNone(read_account_name(Page(text), SITE, HOST))

    def test_it_never_raises(self):
        class Broken:
            url = f"https://{HOST}/account"

            def locator(self, selector):
                raise RuntimeError("made-up")

        self.assertIsNone(read_account_name(Broken(), SITE, HOST))
        self.assertIsNone(read_account_name(object(), SITE, HOST))  # not a page at all


if __name__ == "__main__":
    unittest.main()
