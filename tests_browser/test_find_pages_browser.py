"""Finding a site's history pages in a real browser, behind the real page block, offline.

Run in the main environment: python -m unittest discover -s tests_browser

A local headless Chrome and a made-up shop on made-up hosts. Every read is answered here,
so nothing reaches a network. The model is a stand-in that picks from what it is shown.
The whole file is skipped when no local Chrome is found.
"""

import json
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from persona.find_pages import CHOOSE_MESSAGE, find_pages
from persona.models import load_models
from persona.page_guard import page_guard
from persona.spend import SpendGuard

START = """<script src="https://cdn.example.net/app.js"></script>
<nav><a href="/account?from=nav" aria-label="Your account"><svg></svg></a>
<div style="display:none"><a href="/logout">Sign out</a></div></nav>
<h1>Welcome back</h1><p>Made-Up Person, 12 Example Street</p>
<script>fetch('/save', {method: 'POST', body: 'x'}).catch(() => {});</script>"""
# A page that puts its links together after it has loaded.
ACCOUNT = """<h1>Your account</h1><div id="menu"></div><script>
setTimeout(() => { document.getElementById('menu').innerHTML = '<a href="/my/orders">Purchases</a>'; }, 1500);
</script>"""
ORDERS = """<h1>Purchases</h1><script src="https://cdn.example.net/orders.js"></script>
<ul><li>Dec 5, 2026 <a href="/my/orders/A1001">Order A1001</a></li><li>Nov 2, 2026 <a href="/my/orders/A1002">Order A1002</a></li></ul>
<script>fetch('https://api.example.net/list').catch(() => {}); navigator.sendBeacon('/seen', 'x');</script>"""
PAGES = {"/": START, "/account": ACCOUNT, "/my/orders": ORDERS}


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class FindPagesBrowserTest(unittest.TestCase):
    def setUp(self):
        # The made-up pages are short and at once complete. tests/test_find_pages.py has a slow one.
        quick = mock.patch("persona.find_pages.MORE_BUILDS", 0)
        quick.start()
        self.addCleanup(quick.stop)
        self.playwright = sync_playwright().start()
        self.addCleanup(self.playwright.stop)
        port = free_port()
        try:
            chrome = self.playwright.chromium.launch(
                headless=True, channel="chrome", args=[f"--remote-debugging-port={port}"]
            )
        except Exception:
            raise unittest.SkipTest("no local Chrome was found") from None
        self.addCleanup(chrome.close)
        self.cdp_url = f"http://127.0.0.1:{port}"
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(5.0, Path(folder.name) / "spend.json")
        self.answered: list[tuple[str, str]] = []
        self.shown: list[dict] = []
        context = self.playwright.chromium.connect_over_cdp(self.cdp_url).contexts[0]
        context.route("**/*", self.answer)
        self.page = context.pages[0] if context.pages else context.new_page()

    def answer(self, route):
        """The made-up site: what a request is answered with when it gets this far."""
        parts = urlsplit(route.request.url)
        self.answered.append((route.request.method, parts.path))
        body = PAGES.get(parts.path, "") if parts.hostname == "www.shop.example" else ""
        kind = "text/html" if parts.hostname == "www.shop.example" else "text/javascript"
        route.fulfill(status=200, content_type=kind, body=body, headers={"Access-Control-Allow-Origin": "*"})

    def model(self, _model_id, messages, _schema, _name):
        wanted = {"/": "/account", "/account": "/my/orders", "/my/orders": "orders_g1"}
        answer: dict = {}
        if messages[0]["content"] == CHOOSE_MESSAGE:
            shown = json.loads(messages[1]["content"])
            self.shown.append(shown)
            pick = "finish" if shown["found"] else wanted[shown["page"]["path"] or "/"]
            answer = {"choice": {link["path"]: link["id"] for link in shown["links"]}.get(pick, pick)}
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(answer)))],
            usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
        )

    def test_the_history_is_found_and_no_write_leaves_the_browser(self):
        refused = []

        def block(cdp_url):
            guard = page_guard(cdp_url)
            refused.append(guard)
            return guard

        self.page.goto("https://www.shop.example/welcome")
        self.answered.clear()
        found = find_pages(
            self.page, self.cdp_url, "shop.example", self.guard, load_models().model_for("extractor"), self.model,
            block=block,
        )  # fmt: skip
        self.assertIsNone(found.outcome, found.steps)
        self.assertEqual(
            found.pages,
            [
                {"address": "https://www.shop.example/my/orders", "kind": "orders"},
                {"address": "https://www.shop.example/my/orders/*", "kind": "orders"},
            ],
        )
        self.assertEqual(found.hosts, ["shop.example", "*.shop.example", "cdn.example.net", "api.example.net"])
        self.assertEqual({method for method, _ in self.answered}, {"GET"})
        self.assertNotIn("/logout", [path for _, path in self.answered])
        self.assertEqual(self.page.url, "about:blank")
        self.assertEqual(len(refused), 1)
        # A link's name comes from its label when it shows a picture, and a menu that is
        # built late is seen.
        self.assertEqual(self.shown[0]["links"], [{"id": "l1", "name": "Your account", "path": "/account"}])
        self.assertEqual(self.shown[2]["page"], {"path": "/my/orders", "headings": ["Purchases"], "dates": 2, "prices": 0})
        self.assertNotIn("Example Street", json.dumps(self.shown))


if __name__ == "__main__":
    unittest.main()
