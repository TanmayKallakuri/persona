"""A login out of a password file, from the welcome to the kept session, in a real browser,
offline. The site is written down nowhere.

Run in the main environment: python -m unittest discover -s tests_browser

A local headless Chrome stands in for Kernel's. The site and the stand-in for the model are
those of test_agent_browser.py, the backend is made up too, and the agent, its worker, the
page block and the look at the kept session are the real ones.
"""

import contextlib
import json
import time
import unittest
from functools import partial
from types import SimpleNamespace
from unittest import mock

from test_agent_browser import CODE, PASSWORD, SITE, TODAY, USERNAME, WWW, MadeUpSite

from persona import welcome
from persona.agent import visit
from persona.config import Config
from persona.dream_store import DreamStore
from persona.models import load_models
from persona.welcome import run_welcome

CONNECTION, PROFILE = "77777777-2222-4333-8444-555555555555", "persona-" + "6a7b" * 8
CONFIG = Config("made-up", "made-up", "https://backend.invalid/functions/v1/ingest", "FAKE-INGEST-TOKEN")
OWN = [SITE, f"*.{SITE}"]


class ImportedLoginBrowserTest(MadeUpSite):
    def setUp(self):
        super().setUp()
        self.told: list[dict] = []
        self.printed: list[str] = []

    def backend(self, _url, _token, body):
        self.told.append(body)
        reply = {
            "connection_open": {"connection_id": CONNECTION, "profile_name": PROFILE, "allowed_hosts": OWN},
            "connection_signin_started": {"started": True},
            "signin_login_take": {"login": {"username": USERNAME, "password": PASSWORD, "address": f"{WWW}/an-old-page"}},
            "connection_pages_put": {"pages": 1},
            "connection_signin": {"status": "signed_in", "outcome": "signed_in"},
        }[body["op"]]
        return 200, json.dumps(reply)

    def test_a_login_from_the_file_is_all_it_takes(self):
        kept: list[str] = []

        seen: list = []
        heard: list[str] = []  # the pages the welcome's own connection has heard of
        before: list[str] = []  # those it knew before it was used again
        name_itself = welcome.name_itself

        def named(page, hosts):
            name_itself(page, hosts)
            page.on("framenavigated", lambda frame: heard.append(frame.url))

        def to_blank_page(page, wait):  # says what Chrome said (the site is made up)
            before.extend(heard)
            began = time.monotonic()
            for _ in range(40):
                try:
                    page.goto("about:blank")
                    seen.append((round(time.monotonic() - began, 3), "moved", page.url, self.tabs()))
                    return
                except Exception as error:
                    seen.append((round(time.monotonic() - began, 3), type(error).__name__, str(error)[:400], page.url))
                    time.sleep(0.05)
            raise RuntimeError("never moved")

        @contextlib.contextmanager
        def browser(_key, _hosts, shown=False):
            self.assertTrue(shown)
            yield SimpleNamespace(cdp_url=self.cdp_url, keep=kept.append, show=lambda _: self.fail("the person was asked"))

        with (
            mock.patch.object(welcome, "name_itself", named),
            mock.patch.object(welcome, "to_blank_page", to_blank_page),
            mock.patch("persona.profile_read.kernel_browser", return_value=contextlib.nullcontext(self.cdp_url)) as fresh,
            # As on a site that asks software to name itself: with the page block and before it.
            mock.patch("persona.browser.NAMED_TO", tuple(OWN)),
            mock.patch("persona.page_guard.NAMED_TO", tuple(OWN)),
        ):
            code = run_welcome(
                CONFIG, DreamStore("https://backend.invalid/functions/v1/dream", "FAKE", post=self.backend), None,
                "11111111-2222-4333-8444-555555555555", SITE, browser=browser, out=self.printed.append,
                wait=lambda _: None, mail_code=lambda _host: CODE,
                agent=partial(visit, CONFIG, self.guard, load_models(), caller=self.model, today=TODAY),
            )  # fmt: skip
        self.assertEqual((code, kept), (0, [PROFILE]), (self.printed, self.steps, seen))
        print("Moves to the blank page:", seen)
        self.assertIn(f"{WWW}/my/orders", before)
        self.assertEqual(before[-1], "about:blank")

        # The pages the agent found are what a dream will read, and the hosts are all it may reach.
        (pages,) = [body for body in self.told if body["op"] == "connection_pages_put"]
        self.assertEqual(pages["pages"], [{"address": f"{WWW}/my/orders", "kind": "orders"}])
        self.assertEqual(pages["hosts"], [*OWN, "cdn.example.net"])
        fresh.assert_called_once_with("made-up", pages["hosts"], PROFILE)
        self.assertEqual(self.told[-1]["outcome"], "signed_in")

        # The login and the code were sent once each, to the site, and nothing else ever was.
        sent = [place for method, place in self.requests if method != "GET"]
        self.assertEqual(sent, [f"www.{SITE}{path}" for path in ("/who", "/pass", "/code")])
        self.assertEqual([address for address in self.unnamed if SITE in address], [])
        # Nothing the model was sent, nothing printed and nothing the backend heard holds any of it.
        for text in (*self.sent, *self.printed, json.dumps(self.told)):
            for secret in (USERNAME, PASSWORD, CODE):
                self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
