"""Step CI from end to end in a real browser, offline: a login out of a password file, for a
site that is written down nowhere.

Run in the main environment: python -m unittest discover -s tests_browser

A local headless Chrome stands in for Kernel's. The shop, its hosts, the login and the
backend are made up, and every request is answered here. The model is a stand-in that picks
from what it is shown. The whole file is skipped when no local Chrome is found.
"""

import contextlib
import json
import tempfile
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright
from test_find_pages_browser import free_port

from persona.config import Config
from persona.dream_store import DreamStore
from persona.find_pages import CHOOSE_MESSAGE, find_pages
from persona.models import load_models
from persona.spend import SpendGuard
from persona.welcome import run_welcome

SHOP = "https://www.shop.example"
USERNAME, PASSWORD = "made-up-user@example.com", "PASSWORD-MARKER-2b8d"
CONNECTION, PROFILE = "77777777-2222-4333-8444-555555555555", "persona-" + "6a7b" * 8
CONFIG = Config("made-up", "made-up", "https://backend.invalid/functions/v1/ingest", "FAKE-INGEST-TOKEN")

FORM = """<h1>Sign in</h1><form action="/session" method="post">
<input type="email" name="user"><input type="password" name="pw"><button>Continue</button></form>"""
SIGNED_OUT = {"/": '<a href="https://id.shop.example/login">Sign in</a><h1>Made-up shop</h1>', "/login": FORM}
SIGNED_IN = {
    "/": '<nav><a href="/account">Hello, Ada</a><a href="/logout">Sign out</a></nav><h1>Made-up shop</h1>',
    "/login": '<script>location.replace("https://www.shop.example/")</script>',
    "/session": '<script>location.replace("https://www.shop.example/")</script>',
    "/account": '<h1>Your account</h1><a href="/my/orders">Purchases</a><a href="/account/close">Close account</a>',
    "/my/orders": """<h1>Purchases</h1><ul><li>Dec 5, 2026 <a href="/my/orders/A1001">Order A1001</a></li>
<li>Nov 2, 2026 <a href="/my/orders/A1002">Order A1002</a></li></ul>
<script>fetch('/seen', {method: 'POST', body: 'x'}).catch(() => {});</script>""",
}


class ImportedLoginBrowserTest(unittest.TestCase):
    def setUp(self):
        # The made-up pages are short and at once complete. tests/test_find_pages.py has a slow one.
        quick = mock.patch("persona.find_pages.MORE_BUILDS", 0)
        quick.start()
        self.addCleanup(quick.stop)
        self.playwright = sync_playwright().start()
        self.addCleanup(self.playwright.stop)
        port = free_port()
        try:
            chrome = self.playwright.chromium.launch(headless=True, channel="chrome", args=[f"--remote-debugging-port={port}"])
        except Exception:
            raise unittest.SkipTest("no local Chrome was found") from None
        self.addCleanup(chrome.close)
        self.cdp_url = f"http://127.0.0.1:{port}"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(5.0, Path(folder.name) / "spend.json")
        self.signed_in = False
        self.requests: list[tuple[str, str]] = []
        self.sent: list[dict] = []
        self.printed: list[str] = []
        self.shown: list[str] = []
        context = self.playwright.chromium.connect_over_cdp(self.cdp_url).contexts[0]
        context.route("**/*", self.answer)
        self.page = context.pages[0] if context.pages else context.new_page()

    def answer(self, route):
        request, parts = route.request, urlsplit(route.request.url)
        self.requests.append((request.method, f"{parts.hostname}{parts.path}"))
        if (request.method, parts.path) == ("POST", "/session"):
            self.signed_in = parse_qs(request.post_data) == {"user": [USERNAME], "pw": [PASSWORD]}
        body = (SIGNED_IN if self.signed_in else SIGNED_OUT).get(parts.path)
        route.fulfill(status=200 if body else 404, content_type="text/html", body=body or "<h1>Not here</h1>")

    def backend(self, _url, _token, body):
        self.sent.append(body)
        reply = {
            "connection_open": {
                "connection_id": CONNECTION, "profile_name": PROFILE, "allowed_hosts": ["shop.example", "*.shop.example"],
            },
            "connection_signin_started": {"started": True},
            "signin_login_take": {"login": {"username": USERNAME, "password": PASSWORD, "address": f"{SHOP}/an-old-page"}},
            "connection_pages_put": {"pages": 2},
            "connection_signin": {"status": "signed_in", "outcome": "signed_in"},
        }[body["op"]]  # fmt: skip
        return 200, json.dumps(reply)

    def model(self, _model_id, messages, _schema, _name):
        self.shown.append(json.dumps(messages))
        answer: dict = {}
        if messages[0]["content"] == CHOOSE_MESSAGE:
            shown = json.loads(messages[1]["content"])
            wanted = {"/": "/account", "/account": "/my/orders", "/my/orders": "orders_g1"}
            pick = "finish" if shown["found"] else wanted[shown["page"]["path"] or "/"]
            answer = {"choice": {link["path"]: link["id"] for link in shown["links"]}.get(pick, pick)}
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(answer)))],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        )

    def test_a_login_from_the_file_is_all_it_takes(self):
        kept: list[str] = []

        @contextlib.contextmanager
        def browser(_key, _hosts, shown=False):
            self.assertTrue(shown)
            yield SimpleNamespace(cdp_url=self.cdp_url, keep=kept.append, show=lambda _: self.fail("the person was asked"))

        same_page = lambda _cdp_url: contextlib.nullcontext(self.page)  # noqa: E731
        model = load_models().model_for("extractor")
        look = partial(find_pages, guard=self.guard, model=model, caller=self.model)
        with (
            mock.patch("persona.profile_read.kernel_browser", return_value=contextlib.nullcontext(self.cdp_url)) as fresh,
            mock.patch("persona.profile_read.open_page", same_page),
        ):
            code = run_welcome(
                CONFIG, DreamStore("https://backend.invalid/functions/v1/dream", "FAKE", post=self.backend), None,
                "11111111-2222-4333-8444-555555555555", "shop.example", browser=browser, page=same_page,
                out=self.printed.append, wait=lambda _: None, find=look,
            )  # fmt: skip
        self.assertEqual((code, kept), (0, [PROFILE]), self.printed)

        # The pages were found by themselves, and are what a dream will read and may reach.
        (pages,) = [body for body in self.sent if body["op"] == "connection_pages_put"]
        self.assertEqual(pages["pages"], [
            {"address": f"{SHOP}/my/orders", "kind": "orders"}, {"address": f"{SHOP}/my/orders/*", "kind": "orders"},
        ])  # fmt: skip
        self.assertEqual(pages["hosts"], ["shop.example", "*.shop.example"])
        fresh.assert_called_once_with("made-up", ["shop.example", "*.shop.example"], PROFILE)
        self.assertEqual(self.sent[-1]["outcome"], "signed_in")

        # The login was sent once, to the site, and it is the only thing that was ever sent.
        self.assertEqual([place for method, place in self.requests if method != "GET"], ["id.shop.example/session"])
        self.assertFalse({"www.shop.example/logout", "www.shop.example/account/close"} & {place for _, place in self.requests})
        # No model, no line that is printed and nothing told to the backend holds any of it.
        for told in (*self.shown, *self.printed, json.dumps(self.sent)):
            self.assertNotIn(PASSWORD, told)
            self.assertNotIn(USERNAME, told)
        self.assertGreaterEqual(len(self.shown), 4)


if __name__ == "__main__":
    unittest.main()
