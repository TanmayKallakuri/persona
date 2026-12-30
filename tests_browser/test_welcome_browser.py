"""A login out of a password file, from the welcome to the kept session, in a real browser,
offline. The site is written down nowhere.

Run in the main environment: python -m unittest discover -s tests_browser

A local headless Chrome stands in for Kernel's. The site and the stand-in for the model are
those of test_agent_browser.py, the backend is made up too, and the agent, its worker, the
page block and the look at the kept session are the real ones.
"""

import contextlib
import json
import re
import sys
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

from test_agent_browser import CODE, PASSWORD, SITE, TODAY, USERNAME, WWW, MadeUpSite
from test_cloud_browser import Service

from persona import cloud_browser, welcome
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

        heard: list[str] = []  # the pages the welcome's own connection has heard of
        before: list[str] = []  # those it knew when the visit was over
        name_itself, to_blank_page = welcome.name_itself, welcome.to_blank_page

        def named(page, hosts):
            name_itself(page, hosts)
            page.on("framenavigated", lambda frame: heard.append(frame.url))

        def moved(page, wait):
            before.extend(heard)
            to_blank_page(page, wait)

        @contextlib.contextmanager
        def browser(_key, _hosts, shown=False):
            self.assertTrue(shown)
            yield SimpleNamespace(cdp_url=self.cdp_url, keep=kept.append, show=lambda _: self.fail("the person was asked"))

        with (
            mock.patch.object(welcome, "name_itself", named),
            mock.patch.object(welcome, "to_blank_page", moved),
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
        self.assertEqual((code, kept), (0, [PROFILE]), (self.printed, self.steps))
        # It was read while the agent worked: what the agent did is not news to it afterwards.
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


    def test_at_browser_use_it_signs_in_finds_the_pages_and_keeps_the_session_there(self):
        """The browsers of persona/cloud_browser.py: this Chrome stands in for them, and a
        made-up service for their interface."""
        service, tabs = Service(held=[PROFILE], cdpUrl=self.cdp_url), []

        def send(method, path, body=None):
            if method == "PATCH" and path.startswith("/profiles/"):
                tabs.extend(self.tabs())  # what was open when the session was kept
            return service(method, path, body)

        with mock.patch.object(cloud_browser, "_CDP_URL", re.compile("http://127.0.0.1:.*")):
            code = run_welcome(
                CONFIG, DreamStore("https://backend.invalid/functions/v1/dream", "FAKE", post=self.backend), None,
                "11111111-2222-4333-8444-555555555555", SITE, out=self.printed.append, wait=lambda _: None,
                browser=lambda _key, hosts, shown: cloud_browser.cloud_signin_browser(send, hosts, lambda _: None),
                kept_browser=lambda _key, hosts, name: cloud_browser.cloud_kept_browser(send, hosts, name),
                mail_code=lambda _host: CODE, agent=partial(visit, CONFIG, self.guard, load_models(), caller=self.model, today=TODAY),
            )  # fmt: skip
        self.assertEqual((code, self.told[-1]["outcome"]), (0, "signed_in"), (self.printed, self.steps))
        self.assertIn("Kept session check: signed_in", self.printed)
        # The new session stands in place of the old one. It was looked at under a policy that
        # lets the browser reach the hosts of the pages that were found, and no others.
        self.assertEqual(list(service.profiles.values()), [PROFILE])
        self.assertNotIn("00000001-0000-4000-8000-000000000000", service.profiles)
        policies = [body for method, path, body in service.asked if (method, path) == ("POST", "/network-policies")]
        self.assertEqual([policy["defaultAction"] for policy in policies], ["allow", "block"])
        self.assertEqual(policies[1]["allow"], {"domains": sorted({SITE, "cdn.example.net"})})
        rows = self.told[-1]["trace_steps"]
        self.assertEqual([row["step"] for row in rows], list(range(1, len(rows) + 1)))
        ended, browser = rows[-2:]
        self.assertEqual((ended["tool"], ended["allowed"], ended["args_redacted"]["pages"]), ("agent_end", True, 1))
        self.assertEqual((browser["tool"], browser["args_redacted"]["proxy_usd"]), ("browser", "0.031"))
        self.assertEqual(service.done().count("PATCH /browsers/B"), 2)
        self.assertEqual(tabs, ["about:blank"])


if __name__ == "__main__":
    unittest.main()
