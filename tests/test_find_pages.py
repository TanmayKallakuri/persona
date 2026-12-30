"""Finding the pages with a person's history after a sign-in, on a site nobody listed.

A made-up site behind a made-up page object, and a made-up model that answers from what it
is shown. No browser, no network, no key."""

import json
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

from persona import find_pages as module
from persona.find_pages import CHOOSE_MESSAGE, SUGGEST_MESSAGE, _openable, find_pages
from persona.guards import REASON_CODES, allowed_hosts_ok, approved_address, kinds_ok
from persona.models import load_models
from persona.page_guard import PageGuardError
from persona.page_read import PROBE_JS, READ_PAGE_JS
from persona.spend import SpendGuard

SHOP = "https://www.shop.example"
ORDER_ROWS = "Order 1001\nDec 5, 2026\nBlue Kettle\n$24.00\nOrder 1002\nNov 2, 2026\nRed Lamp\n$30.00"
SECRET = "Hello Made-Up Person, 12 Example Street"


def page_of(text="", links=(), headings=(), **more):
    return SimpleNamespace(
        text=text, links=[list(link) for link in links], headings=list(headings), status=more.get("status", 200),
        moves_to=more.get("moves_to"), asks=more.get("asks", ()), password=more.get("password", False),
        captcha=more.get("captcha", False),
    )  # fmt: skip


def shop(orders_text=ORDER_ROWS) -> dict:
    return {
        f"{SHOP}/": page_of(
            SECRET,
            [
                ("https://www.shop.example/account?ref=top", "Your account"), ("https://www.shop.example/kettles", "Kettles"),
                ("https://www.shop.example/logout", "Sign out"), ("https://www.shop.example/go?action=signout", "Leave"),
                ("https://ads.example/orders", "Orders"), ("javascript:void(0)", "Menu"),
            ],
            ["Deals of the day"],
        ),
        f"{SHOP}/account": page_of(
            SECRET, [("https://www.shop.example/account/orders?tab=all", "Orders"), ("https://www.shop.example/lists/mine", "My lists")]
        ),
        f"{SHOP}/account/orders": page_of(
            orders_text,
            [
                ("https://www.shop.example/account/orders/1001", "View order"), ("https://www.shop.example/account/orders/1002", ""),
                ("https://www.shop.example/kettles/k9", "Kettle 9"),
            ],
            ["Your orders"],
            asks=[("script", "cdn.example.net"), ("fetch", "api.shop.example"), ("image", "img.example.net"),
                  ("script", "accounts.google.com"), ("script", "cdn.example.net"), ("xhr", "data.example.net")],
        ),
        f"{SHOP}/lists/mine": page_of("Green Teapot", [], ["My lists"]),
    }  # fmt: skip


class FakePage:
    """A tab that opens the pages of a made-up site and keeps what was opened."""

    def __init__(self, site: dict, url=f"{SHOP}/welcome-back?token=made-up") -> None:
        self.site, self.url, self.open_page = site, url, page_of()
        self.visits: list[str] = []
        self.waits: list[float] = []
        self.main_frame = object()
        self.listener = None

    def on(self, name, listener):
        self.listener = listener

    def remove_listener(self, name, listener):
        self.listener = None

    def _request(self, kind, url, method="GET"):
        self.listener(
            SimpleNamespace(
                url=url, method=method, resource_type=kind, frame=self.main_frame,
                is_navigation_request=lambda: kind == "document",
            )
        )  # fmt: skip

    def goto(self, address):
        if address == "about:blank":
            self.url = address
            return None
        self.visits.append(address)
        self.open_page = self.site.get(address) or page_of(status=404)
        if self.open_page == "error":
            raise RuntimeError(f"made-up error with {SECRET}")
        self.url = self.open_page.moves_to or address
        self._request("document", self.url)
        for kind, host in self.open_page.asks:
            self._request(kind, f"https://{host}/x")
        self._request("fetch", "https://writes.example.net/x", "POST")
        return SimpleNamespace(status=self.open_page.status)

    def evaluate(self, script):
        if script == PROBE_JS:
            return {"status": 0, "captcha_visible": self.open_page.captcha, "text_chars": len(self.open_page.text)}
        if script == READ_PAGE_JS:
            return {"text": self.open_page.text}
        return {"links": self.open_page.links, "headings": self.open_page.headings}

    def locator(self, _selector):
        return SimpleNamespace(count=lambda: int(self.open_page.password))

    def wait_for_timeout(self, ms):
        self.waits.append(ms)

    def wait_for_load_state(self, *_a, **_k):
        pass


class FakeModel:
    """Answers the first question with `knows`, the choices with `plan`, and the extractor's
    question with `reads`. A step of the plan is a path to open or a word it may say."""

    def __init__(self, plan, knows=(), reads=None) -> None:
        self.plan, self.knows, self.reads = list(plan), list(knows), reads
        self.asked: list[tuple[str, dict]] = []
        self.sent = ""

    def __call__(self, _model_id, messages, schema, _name):
        system, content = messages[0]["content"], messages[1]["content"]
        if system == SUGGEST_MESSAGE:
            self.asked.append(("suggest", json.loads(content)))
            answer = {"addresses": self.knows}
        elif system == CHOOSE_MESSAGE:
            self.sent += content
            shown = json.loads(content)
            self.asked.append(("choose", shown))
            wanted = self.plan.pop(0) if self.plan else "finish"
            if isinstance(wanted, Exception):
                raise wanted
            by_path = {link["path"]: link["id"] for link in shown["links"]}
            answer = {"choice": by_path.get(wanted, wanted)}
            if wanted.startswith("/"):
                assert answer["choice"] in schema["properties"]["choice"]["enum"], (wanted, by_path)
        else:
            self.asked.append(("extract", {}))
            answer = self.reads
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=10),
        )

    def shown(self) -> list[dict]:
        return [content for kind, content in self.asked if kind == "choose"]


READS = {
    "items": [
        {"order_date": "Dec 5, 2026", "name": "Blue Kettle", "quantity": None, "price": "$24.00"},
        {"order_date": "Nov 2, 2026", "name": "Red Lamp", "quantity": None, "price": "$30.00"},
    ],
    "page": "orders", "page_line": None,
}  # fmt: skip
NOTHING_READ = {"items": [], "page": "orders", "page_line": None}


class FindPagesTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(5.0, Path(folder.name) / "spend.json")
        self.model = load_models().model_for("extractor")
        self.block = SimpleNamespace(healthy=lambda: True)
        self.order: list[str] = []

    def find(self, page, model, domain="shop.example", block=None):
        @contextmanager
        def held(cdp_url):
            self.assertEqual(cdp_url, "ws://made-up")
            self.assertEqual(page.visits, [])  # the block comes before the first page
            yield self.block
            self.assertEqual(page.url, "about:blank")  # and goes after the last one is left

        found = find_pages(page, "ws://made-up", domain, self.guard, self.model, model, block=block or held)
        for row in found.steps:
            self.assertEqual(row["allowed"], row["reason_code"] is None)
            self.assertIn(row["reason_code"], (None, *REASON_CODES, "captcha", "http_403", "http_429", "challenge"))
            self.assertNotIn("?", row["url"])
        self.assertEqual([row["step"] for row in found.steps], list(range(1, len(found.steps) + 1)))
        self.assertNotIn(SECRET, json.dumps(found.steps))
        return found

    def test_the_way_from_the_start_page_to_a_history_and_a_list(self):
        page = FakePage(shop())
        model = FakeModel(["/account", "/account/orders", "orders", "/lists/mine", "saved", "finish"])
        found = self.find(page, model)
        self.assertIsNone(found.outcome)
        self.assertEqual(
            found.pages,
            [{"address": f"{SHOP}/account/orders", "kind": "orders"}, {"address": f"{SHOP}/lists/mine", "kind": "saved"}],
        )
        kinds = {entry["address"]: entry["kind"] for entry in found.pages}
        self.assertTrue(kinds_ok(kinds, list(kinds)))  # as the dream asks of what it is given
        # Opened without the query, the start page of the host the sign-in ended on first.
        self.assertEqual(page.visits, [f"{SHOP}/", f"{SHOP}/account", f"{SHOP}/account/orders", f"{SHOP}/lists/mine"])
        self.assertTrue(allowed_hosts_ok(found.hosts))
        # The site's own names, then what the history needed: no picture, no Google sign-in
        # page and no host a write was meant for.
        self.assertEqual(found.hosts, ["shop.example", "*.shop.example", "cdn.example.net", "data.example.net"])
        self.assertGreater(self.guard.total_today(), 0)

    def test_a_site_with_no_shop_has_a_history_too(self):
        """Courses, groups or games of the person's own are a page of their own kind."""
        page = FakePage({f"{SHOP}/": page_of(SECRET, [(f"{SHOP}/groups", "Groups")]), f"{SHOP}/groups": page_of("Made-Up Climbers")})
        found = self.find(page, FakeModel(["/groups", "active", "finish"]))
        self.assertEqual((found.outcome, found.pages), (None, [{"address": f"{SHOP}/groups", "kind": "active"}]))

    def test_a_page_that_still_puts_itself_together_gets_more_time(self):
        class Slow(FakePage):
            def evaluate(self, script):
                if script == PROBE_JS and len([ms for ms in self.waits if ms == module.BUILD_MS]) == 3:
                    self.open_page = page_of("x" * module.SHORT_PAGE, [(f"{SHOP}/orders", "Orders")])
                return super().evaluate(script)

        page, model = Slow({f"{SHOP}/": page_of("Loading")}), FakeModel(["finish"])
        found = self.find(page, model)
        self.assertEqual([link["path"] for link in model.shown()[0]["links"]], ["/orders"])
        self.assertEqual(found.steps[1]["args_redacted"], {"links": 1, "chars": module.SHORT_PAGE})
        self.assertEqual(page.waits.count(module.BUILD_MS), 3)
        # One that stays short is taken as it is after a while.
        page = FakePage({f"{SHOP}/": page_of("Hello")})
        self.find(page, FakeModel(["finish"]))
        self.assertEqual(page.waits.count(module.BUILD_MS), 1 + module.MORE_BUILDS)

    def test_the_first_page_is_one_a_visitor_is_least_likely_to_be_shown(self):
        model = FakeModel(["/account", "/lists/mine", "saved", "/account/orders", "orders_g1"], reads=NOTHING_READ)
        found = self.find(FakePage(shop()), model)
        self.assertEqual(
            [entry["address"] for entry in found.pages],
            [f"{SHOP}/account/orders", f"{SHOP}/account/orders/*", f"{SHOP}/lists/mine"],
        )

    def test_what_the_model_is_shown(self):
        model = FakeModel(["/account", "finish"])
        self.find(FakePage(shop()), model)
        self.assertEqual(model.asked[0], ("suggest", {"site": "shop.example"}))
        self.assertNotIn(SECRET, model.sent)  # no text of a page
        self.assertNotIn("token", model.sent)
        first = model.shown()[0]
        self.assertEqual(first["links"], [
            {"id": "l1", "name": "Your account", "path": "/account"}, {"id": "l2", "name": "Kettles", "path": "/kettles"},
        ])  # fmt: skip
        # Nothing can be said of the start page: it is no list of anything.
        self.assertEqual(first["may_say"], ["finish"])
        self.assertEqual(model.shown()[1]["may_say"], ["orders", "watched", "active", "viewed", "saved", "finish"])

    def test_a_list_that_does_not_name_what_was_bought_leads_to_its_orders(self):
        for reads, pages in (
            (READS, [f"{SHOP}/account/orders"]),
            (NOTHING_READ, [f"{SHOP}/account/orders", f"{SHOP}/account/orders/*"]),
            ("not json", [f"{SHOP}/account/orders", f"{SHOP}/account/orders/*"]),
        ):
            model = FakeModel(["/account", "/account/orders", "orders_g1"], reads=reads)
            found = self.find(FakePage(shop()), model)
            self.assertEqual([entry["address"] for entry in found.pages], pages, reads)
            self.assertEqual({entry["kind"] for entry in found.pages}, {"orders"})
            groups = model.shown()[2]["groups"]
            self.assertEqual(groups[0], {"id": "g1", "path": "/account/orders/*", "links": 2, "name": "View order"})
            self.assertEqual([kind for kind, _ in model.asked].count("extract"), 1)

    def test_an_address_the_model_knows_is_offered_when_it_is_on_the_site(self):
        knows = [
            f"{SHOP}/account/orders", "https://evil.example/orders", "http://www.shop.example/orders",
            f"{SHOP}/account/orders/cancel", "https://shop.example.evil.example/orders", 7,
        ]  # fmt: skip
        page = FakePage(shop())
        found = self.find(page, FakeModel(["/account/orders", "orders"], knows=knows))
        self.assertEqual(page.visits, [f"{SHOP}/", f"{SHOP}/account/orders"])
        self.assertEqual(len(found.pages), 1)
        self.assertEqual(found.steps[0]["args_redacted"], {"addresses": 1})

    def test_an_answer_that_is_no_id_opens_nothing(self):
        for answer in ("https://www.shop.example/kettles", "orders", "l99", "", None, ["l1"]):
            page = FakePage(shop())
            model = FakeModel([])
            model.plan = [answer if isinstance(answer, str) else "?"]
            found = self.find(page, model)
            self.assertEqual((found.outcome, found.pages, page.visits), ("no_history_found", [], [f"{SHOP}/"]), answer)

    def test_a_refusal_ends_the_look_and_gives_nothing(self):
        for refusal, code in (
            (page_of(status=403), "http_403"), (page_of(status=429), "http_429"), (page_of("x", captcha=True), "captcha"),
        ):  # fmt: skip
            site = {**shop(), f"{SHOP}/lists/mine": refusal}
            page = FakePage(site)
            model = FakeModel(["/account", "/account/orders", "orders", "/lists/mine", "/kettles"])
            found = self.find(page, model)
            self.assertEqual((found.outcome, found.pages, found.hosts), (code, [], []))
            self.assertEqual(page.visits[-1], f"{SHOP}/lists/mine")  # nothing after it
            self.assertEqual(found.steps[-1]["reason_code"], code)

    def test_a_page_that_cannot_be_used_is_passed_over(self):
        for other, code in (
            (page_of(status=500), "page_unreadable"), (page_of(status=401), "session_not_signed_in"),
            (page_of(password=True), "session_not_signed_in"), (page_of(moves_to="https://ads.example/x"), "left_site"),
            ("error", "session_error"),
        ):  # fmt: skip
            page = FakePage({**shop(), f"{SHOP}/kettles": other})
            model = FakeModel(["/kettles", "/account", "/account/orders", "orders"])
            found = self.find(page, model)
            self.assertEqual([entry["address"] for entry in found.pages], [f"{SHOP}/account/orders"], code)
            self.assertIn(code, [row["reason_code"] for row in found.steps])
            self.assertEqual(model.shown()[1]["may_say"], ["finish"])

    def test_a_page_that_moves_on_to_a_query_is_looked_at_without_it(self):
        site = shop()
        site[f"{SHOP}/account"].links = [["https://www.shop.example/old-orders", "Orders"]]
        site[f"{SHOP}/old-orders"] = page_of(moves_to=f"{SHOP}/account/orders?from=old")
        page = FakePage(site)
        found = self.find(page, FakeModel(["/account", "/old-orders", "orders"]))
        self.assertEqual(page.visits[-2:], [f"{SHOP}/old-orders", f"{SHOP}/account/orders"])
        self.assertEqual([entry["address"] for entry in found.pages], [f"{SHOP}/account/orders"])
        # One that always has a query is one a dream could not open: nothing can be said of it.
        site[f"{SHOP}/account/orders"].moves_to = f"{SHOP}/account/orders?tab=all"
        model = FakeModel(["/account", "/account/orders", "orders"])
        site[f"{SHOP}/account"].links = [["https://www.shop.example/account/orders", "Orders"]]
        self.assertEqual(self.find(FakePage(site), model).outcome, "no_history_found")

    def test_every_page_is_on_the_host_of_the_first(self):
        site = shop()
        site[f"{SHOP}/account/orders"].links.append(["https://lists.shop.example/mine", "Lists"])
        model = FakeModel(["/account", "/account/orders", "orders"])
        self.find(FakePage(site), model)
        self.assertIn("lists.shop.example/mine", [link["path"] for link in model.shown()[2]["links"]])
        self.assertNotIn("lists.shop.example/mine", [link["path"] for link in model.shown()[3]["links"]])

    def test_the_block(self):
        page = FakePage(shop())

        def not_set(_cdp_url):
            raise PageGuardError()

        model = FakeModel(["/account"])
        found = self.find(page, model, block=not_set)
        self.assertEqual((found.outcome, found.pages, page.visits, model.asked), ("page_block_not_set", [], [], []))
        # Lost on the way: no further page is opened, and what was found before is not given.
        page = FakePage(shop())
        self.block.healthy = lambda: len(page.visits) < 3
        model = FakeModel(["/account", "/account/orders", "orders", "/lists/mine"])
        found = self.find(page, model)
        self.assertEqual((found.outcome, found.pages, found.hosts), ("page_block_lost", [], []))
        self.assertEqual(len(page.visits), 3)

    def test_a_model_that_does_not_answer_keeps_what_was_found(self):
        error = RuntimeError(f"made-up error with {SECRET}")
        found = self.find(FakePage(shop()), FakeModel([error]))
        self.assertEqual(found.outcome, "find_call_failed")
        found = self.find(FakePage(shop()), FakeModel(["/account", "/account/orders", "orders", error]))
        self.assertEqual((found.outcome, len(found.pages)), (None, 1))

    def test_the_spend_cap_ends_the_look(self):
        self.guard.cap_usd = 0
        model = FakeModel(["/account"])
        self.assertEqual(self.find(FakePage(shop()), model).outcome, "find_call_failed")
        self.assertEqual(model.asked, [])

    def test_the_pages_are_few_and_apart(self):
        site = {f"{SHOP}/": page_of(links=[(f"{SHOP}/p{n}", f"P{n}") for n in range(30)])}
        site |= {f"{SHOP}/p{n}": page_of("x") for n in range(30)}
        page = FakePage(site)
        with mock.patch.object(module.time, "monotonic", return_value=100.0):
            self.find(page, FakeModel([f"/p{n}" for n in range(7)] + ["finish"]))
        self.assertEqual(len(page.visits), module.MAX_LOADS)
        self.assertEqual(sum(1 for ms in page.waits if ms == 7000), module.MAX_LOADS)

    def test_a_domain_that_is_none_is_not_looked_at(self):
        for domain in ("", "localhost", "https://shop.example", "Shop.example", "10.0.0.1"):
            page = FakePage(shop())
            self.assertEqual(self.find(page, FakeModel([]), domain).outcome, "hosts_not_approved")
            self.assertEqual(page.visits, [])

    def test_openable(self):
        good = {
            f"{SHOP}/orders?ref=1#top": f"{SHOP}/orders", "https://shop.example/a/b": "https://shop.example/a/b",
            f"{SHOP}/orders/": f"{SHOP}/orders/",
        }  # fmt: skip
        for value, address in good.items():
            self.assertEqual(_openable(value, "shop.example"), address)
            self.assertTrue(approved_address(address, [address]))
        for value in (
            f"{SHOP}/", SHOP, "https://notshop.example/orders", "https://www.shop.example:8443/orders",
            f"{SHOP}/membership/cancel", f"{SHOP}/orders?do=buy-again", "https://user:pw@www.shop.example/orders",
            "https://[/orders", "mailto:a@shop.example", None, 5,
        ):  # fmt: skip
            self.assertEqual(_openable(value, "shop.example"), "", value)
        self.assertEqual(urlsplit(_openable(f"{SHOP}/orders", "shop.example")).query, "")


if __name__ == "__main__":
    unittest.main()
