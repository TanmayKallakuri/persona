"""The person's agent without a browser: what code lets it do, and what the main process does
for it. No worker, no model and no network. The whole of it runs in tests_browser."""

import contextlib
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from persona import agent
from persona.agent import Hands, Hosts, _outcome, openable
from persona.agent_rules import may_open, may_press, on_site, signing_in
from persona.extract import EMPTY
from persona.guards import REASON_CODES, allowed_hosts_ok
from persona.login_store import Login
from persona.page_guard import PageGuardError
from persona.signin import DANGER_KINDS, SIGNED_IN

SITE, WWW = "shop.example", "https://www.shop.example"
USERNAME, PASSWORD, CODE = "ada+1@mail.example", "Made&up pass/1", "K7Q2M9"
LOGIN = Login(USERNAME, PASSWORD, "", "")
ASKS = [{"kind": "field", "name": "Mail address", "typed": True}]


def press(name, items=(), kind="button", **more):
    return may_press({"kind": kind, "name": name, **more}, list(items), f"{WWW}/", SITE)


class RulesTest(unittest.TestCase):
    def test_only_https_on_the_domain_is_the_site(self):
        for address, expected in (
            (f"{WWW}/a", True), ("https://shop.example", True), ("https://id.shop.example:443/x", True),
            ("http://www.shop.example/", False), ("https://workshop.example/", False), ("https://shop.example.evil.example/", False),
            ("https://shop.example@evil.example/", False), ("https://www.shop.example:8443/", False), ("about:blank", False), ("", False),
        ):  # fmt: skip
            self.assertIs(on_site(address, SITE), expected, address)

    def test_an_address_is_opened_on_the_site_and_never_one_that_does_something(self):
        decision, target = may_open("/my/orders?page=2", f"{WWW}/account", SITE)
        self.assertEqual((decision.allowed, target), (True, f"{WWW}/my/orders?page=2"))
        # With nothing of the site open, a path is one of its front door's.
        self.assertEqual(may_open("/orders", "about:blank", SITE)[1], "https://shop.example/orders")
        for address in (
            "https://www.google.com/signin", "javascript:alert(1)", "http://www.shop.example/", "//evil.example/", "", None, 7, "/a" * 1100,
            "/logout", "/checkout", "/account/delete", "/register", "/password/reset", "/sign-up",
        ):  # fmt: skip
            decision, target = may_open(address, f"{WWW}/", SITE)
            self.assertFalse(decision.allowed, address)
            self.assertIn(decision.code, REASON_CODES)

    def test_what_is_never_pressed_wherever_it_stands(self):
        for name in (
            "Buy now", "Place order", "Complete your purchase", "Order now", "Checkout", "Cancel subscription", "Delete account", "Sign out", "Log out", "Sign up", "Create account",
            "Forgot password?", "Reset password", "I'm not a robot", "Verify you are human", "hCaptcha checkbox", "Press & hold", "",
        ):  # fmt: skip
            for items in ((), ASKS):
                self.assertFalse(press(name, items).allowed, name)

    def test_what_goes_on_with_a_sign_in_is_pressed_there_and_nowhere_else(self):
        for name in ("Send code", "Submit", "Confirm", "Start"):
            self.assertTrue(press(name, ASKS).allowed, name)
            self.assertFalse(press(name).allowed, name)
        for name in ("Sign in", "Continue", "Next", "Accept all", "Show more", "Close", "Orders"):
            self.assertTrue(press(name).allowed, name)
        self.assertTrue(press("Remember me", ASKS, kind="choice").allowed)
        self.assertFalse(press("Password", ASKS, kind="password").allowed)
        self.assertFalse(press("Search", kind="field").allowed)

    def test_a_link_is_judged_by_its_name_and_its_address(self):
        self.assertTrue(press("Orders", kind="link", address="/orders").allowed)
        self.assertFalse(press("Orders", kind="link", address="/logout").allowed)
        self.assertFalse(press("Sign out", kind="link", address="/x").allowed)
        self.assertEqual(press("Google", kind="link", address="https://www.google.com/").code, "url_off_site")

    def test_which_page_asks_who_the_person_is(self):
        self.assertTrue(signing_in([{"kind": "password", "name": ""}]))
        self.assertTrue(signing_in([{"kind": "field", "name": "", "asks": "text otp"}]))
        self.assertFalse(signing_in([{"kind": "field", "name": "Search", "asks": "text q"}, {"kind": "button", "name": "Sign in"}]))


class HandsTest(unittest.TestCase):
    def setUp(self):
        self.typed: list[tuple] = []
        self.read: list[tuple] = []
        self.answers: dict[str, object] = {}  # address -> what the extractor makes of it
        self.sound, self.can_block = True, True
        self.answer = "typed"
        self.order: list[str] = []

    def hands(self, login=LOGIN, code=lambda host: CODE) -> Hands:
        @contextlib.contextmanager
        def block(cdp_url, note):
            if not self.can_block:
                raise PageGuardError()
            self.order.append("block set")
            yield SimpleNamespace(healthy=lambda: self.sound)
            self.order.append("block off")

        def typing(_cdp_url, target, node, what, value, site, enter):
            self.typed.append((target, node, what, value, site, enter))
            return self.answer

        def read(kind, address, text):
            self.read.append((kind, address, text))
            items, outcome, code = self.answers.get(address, (0, "items", None))
            found = None if code else SimpleNamespace(items_kept=items, items_dropped=0, outcome=outcome)
            return SimpleNamespace(extraction=found, code=code, cap_reached=code == "cap", latency_ms=5, tokens_in=7, tokens_out=3)

        hands = Hands("cdp", SITE, login, code, read, typing=typing, block=block, leave=lambda _: self.order.append("left"), wait=lambda _: None)
        self.addCleanup(hands.close)
        return hands

    def type(self, hands, what, **more) -> dict:
        return hands.take({"do": "type", "what": what, "target": "T", "node": 5, "enter": True, "host": "www.shop.example", **more})

    def signed_in(self) -> Hands:
        hands = self.hands()
        self.type(hands, "password")
        self.assertEqual(hands.take({"do": "signed_in"}), {"done": True})
        return hands

    def page(self, hands, kind, path, text="a page") -> dict:
        return hands.take({"do": "read", "kind": kind, "url": f"{WWW}{path}", "text": text})

    def test_the_login_is_typed_and_the_password_only_once(self):
        hands = self.hands()
        self.assertEqual(self.type(hands, "username"), {"done": True})
        self.assertEqual(self.type(hands, "password"), {"done": True})
        self.assertEqual(self.type(hands, "password"), {"done": False, "why": "signin_rejected"})
        self.assertEqual([entry[2:4] for entry in self.typed], [("username", USERNAME), ("password", PASSWORD)])
        # A site may ask for the username a second time.
        self.assertEqual(self.type(hands, "username"), {"done": True})

    def test_a_password_that_could_not_be_typed_is_not_tried_again(self):
        hands, self.answer = self.hands(), "signin_wrong_host"
        self.assertEqual(self.type(hands, "password"), {"done": False, "why": "signin_wrong_host"})
        self.assertEqual(self.type(hands, "password")["why"], "signin_rejected")

    def test_a_code_comes_from_the_mail_once_and_only_for_the_sites_own_page(self):
        asked = []
        found = iter([None, "no code", 482913, CODE])
        hands = self.hands(code=lambda host: asked.append(host) or next(found))
        self.assertEqual(self.type(hands, "code"), {"done": True})
        self.assertEqual((self.typed[0][3], asked), (CODE, ["www.shop.example"] * 4))
        self.assertEqual(self.type(hands, "code")["why"], "signin_rejected")
        for looks, host in ((lambda host: CODE, "evil.example"), (lambda host: CODE, None), (lambda host: None, "www.shop.example"), (None, "www.shop.example")):
            self.assertEqual(self.type(self.hands(code=looks), "code", host=host)["why"], "signin_code_not_received")
        self.assertEqual(len(self.typed), 1)

    def test_nothing_it_is_sent_makes_it_type_anything_else(self):
        hands = self.hands()
        for asked in (
            None, [], "type", {}, {"do": "evaluate"}, {"do": "type"}, {"do": "type", "what": "card", "target": "T", "node": 5, "enter": True},
        ):  # fmt: skip
            self.assertFalse(hands.take(asked)["done"], asked)
        for wrong in ({"node": "5"}, {"node": True}, {"target": None}, {"enter": 1}):
            self.assertEqual(self.type(hands, "password", **wrong), {"done": False, "why": "args_not_valid"})
        self.assertEqual(self.type(self.hands(login=None), "password")["why"], "no_login_stored")
        self.assertEqual(self.typed, [])

    def test_what_the_model_is_sent_holds_neither_the_login_nor_the_code(self):
        hands = self.hands()
        self.type(hands, "code")
        text = f"Hi {USERNAME}! <input value='{PASSWORD}'> {CODE.lower()} ?u=ada%2B1%40mail.example&p=Made%26up%20pass%2F1 Made&amp;up pass/1"
        shown = hands.blanked([{"role": "user", "content": [{"type": "text", "text": text}], "n": 1}])
        for secret in (USERNAME, PASSWORD, CODE.lower(), "mail.example", "Made", "%26up"):
            self.assertNotIn(secret, json.dumps(shown))
        self.assertEqual((shown[0]["role"], shown[0]["n"]), ("user", 1))
        # A short name is not taken out of the middle of other words.
        self.assertEqual(self.hands(login=Login("ada", PASSWORD, "", "")).blanked("ada's Canada"), "[theirs]'s Canada")
        self.assertEqual(self.hands(login=None).blanked("as it is"), "as it is")

    def test_from_the_word_signed_in_on_the_browser_only_reads(self):
        hands = self.hands()
        self.assertEqual(hands.take({"do": "signed_in"})["why"], "session_not_signed_in")  # nothing was typed yet
        self.assertEqual(self.page(hands, "orders", "/orders")["why"], "session_not_signed_in")
        self.type(hands, "username")
        self.assertEqual(hands.take({"do": "signed_in"})["why"], "session_not_signed_in")
        self.type(hands, "password")
        for _ in range(2):  # said twice, set once
            self.assertEqual(hands.take({"do": "signed_in"}), {"done": True})
        self.assertEqual(self.type(hands, "code")["why"], "action_not_available")
        hands.close()
        self.assertEqual(self.order, ["block set", "left", "block off"])

        self.can_block = False
        hands = self.hands(login=None)  # the person signed in themselves
        self.assertEqual(hands.take({"do": "signed_in"}), {"done": False, "why": "page_block_not_set"})
        self.assertEqual(self.page(hands, "orders", "/orders")["why"], "session_not_signed_in")

    def test_nothing_is_read_once_the_page_block_is_lost(self):
        hands, self.sound = self.signed_in(), False
        self.assertFalse(hands.healthy())
        self.assertEqual(self.page(hands, "orders", "/orders")["why"], "page_block_lost")
        self.assertEqual(self.read, [])

    def test_a_page_with_items_is_kept_and_an_empty_list_too(self):
        hands = self.signed_in()
        self.answers = {f"{WWW}/orders": (3, "items", None), f"{WWW}/list": (0, EMPTY, None)}
        self.assertEqual(self.page(hands, "orders", "/orders"), {"done": True, "items": 3, "page": "items"})
        self.assertTrue(self.page(hands, "saved", "/list")["done"])
        self.assertEqual(self.page(hands, "watched", "/help")["items"], 0)
        self.assertEqual(hands.pages, {f"{WWW}/orders": "orders", f"{WWW}/list": "saved"})
        self.assertEqual(self.page(hands, "orders", "/orders")["why"], "page_not_taken")  # read once
        for kind, path in (("orders", "/orders?page=2"), ("orders", "/"), ("orders", "/logout"), ("card", "/orders")):
            self.assertFalse(self.page(hands, kind, path, "another page")["done"], path)
        away = hands.take({"do": "read", "kind": "saved", "url": "https://my.shop.example/list", "text": "x"})
        self.assertEqual(away["why"], "url_off_site")  # a dream reads the pages of one host

    def test_one_order_stands_for_all_that_its_list_links_to(self):
        hands = self.signed_in()
        self.answers = {f"{WWW}/orders/A1001": (2, "items", None)}
        self.assertEqual(self.page(hands, "order", "/orders/A1001")["why"], "order_page_not_read")  # no list yet
        self.page(hands, "orders", "/orders")
        self.assertEqual(hands.pages, {})
        self.assertEqual(self.page(hands, "order", "/orders/help")["why"], "order_page_not_read")  # no number: no order
        self.assertEqual(self.page(hands, "order", "/orders/A1001")["items"], 2)
        self.assertEqual(hands.pages, {f"{WWW}/orders": "orders", f"{WWW}/orders/*": "orders"})

    def test_the_spend_cap_ends_the_reading_and_the_rows_hold_counts_only(self):
        hands = self.signed_in()
        self.answers = {f"{WWW}/orders": (0, "", "cap"), f"{WWW}/list": (0, "", "extract_call_failed")}
        self.assertEqual(self.page(hands, "orders", "/orders", "secret text")["why"], "limit_spend")
        self.assertEqual(self.page(hands, "saved", "/list")["why"], "extract_call_failed")
        self.assertNotIn("secret text", json.dumps(hands.rows))
        self.assertEqual([row["tokens_in"] for row in hands.rows], [7, 7])


class EndTest(unittest.TestCase):
    def hands(self, reading=True, pages=()):
        return SimpleNamespace(guard=object() if reading else None, pages=dict(pages))

    def test_how_a_visit_ends(self):
        found = {f"{WWW}/orders": "orders"}
        for said, reading, pages, held, expected in (
            ("read", True, found, True, SIGNED_IN),
            ("not_finished", True, found, True, SIGNED_IN),  # what was found counts
            ("read", True, found, False, "page_block_lost"),
            ("read", True, (), True, "no_history_found"),
            ("no_history", True, (), True, "no_history_found"),
            ("limit_spend", True, (), True, "find_call_failed"),
            ("captcha", True, found, True, "captcha"),
            ("http_403", True, found, True, "http_403"),
            ("http_429", False, (), True, "http_429"),
            ("challenge", False, (), True, "puzzle"),
            ("puzzle", False, (), True, "puzzle"),
            ("phone_code", False, (), True, "phone_code"),
            ("login_refused", False, (), True, "user_signin_not_confirmed"),
            ("page_block_not_set", False, (), True, "page_block_not_set"),
            ("read", False, (), True, "user_signin_not_finished"),  # it never said that the person is signed in
            ("agent_error_X", False, (), True, "user_signin_not_finished"),
        ):
            outcome = _outcome(said, self.hands(reading, pages), held)
            self.assertEqual(outcome, expected, (said, reading))
            self.assertIn(outcome, (*REASON_CODES, *DANGER_KINDS, SIGNED_IN))

    def test_a_visit_never_raises_and_no_error_gets_out(self):
        models = agent.load_models()
        listen = mock.Mock(side_effect=RuntimeError("the connection is gone"))  # the caller finds out for itself
        visited = agent.visit(None, None, models, "cdp", SITE, f"{WWW}/", LOGIN, caller=lambda *_: None, listen=listen)
        listen.assert_called_once_with()
        self.assertEqual((visited.outcome, visited.pages, visited.steps), ("find_call_failed", [], []))
        self.assertEqual(agent.visit(None, None, models, "cdp", "not a site", "", None).outcome, "hosts_not_approved")

    def test_which_address_a_dream_can_open(self):
        for address, expected in (
            (f"{WWW}/my/orders?page=2#top", f"{WWW}/my/orders"), (f"{WWW}/", ""), (f"{WWW}/logout", ""),
            ("https://evil.example/orders", ""), (f"{WWW}/orders/*", ""), (None, ""),
        ):  # fmt: skip
            self.assertEqual(openable(address, SITE), expected, address)


class HostsTest(unittest.TestCase):
    def request(self, address, kind="script", opens=False, method="GET", before=None, inside=None):
        frame = SimpleNamespace(parent_frame=inside)
        return SimpleNamespace(
            url=address, method=method, resource_type=kind, redirected_from=before, frame=frame, is_navigation_request=lambda: opens
        )

    def test_a_dream_reaches_what_the_found_pages_asked_for_and_no_more(self):
        hosts = Hosts()
        hosts.note(self.request(f"{WWW}/home", opens=True))
        hosts.note(self.request("https://ads.example/a.js"))  # of a page that is not kept
        first = self.request(f"{WWW}/orders", opens=True)
        hosts.note(first)
        hosts.note(self.request("https://go.example/orders", opens=True, before=first))
        for _ in range(2):
            hosts.note(self.request("https://cdn.example/list.js"))
        hosts.note(self.request("https://api.example/v1", "fetch"))
        hosts.note(self.request("https://img.example/a.png", "image"))
        hosts.note(self.request("https://track.example/t", "fetch", method="POST"))
        hosts.note(self.request("https://accounts.google.com/gsi/client"))
        hosts.note(self.request("https://box.example/", "document", opens=True, inside=object()))
        hosts.note(None)
        hosts.keep()
        kept = hosts.of(SITE)
        self.assertEqual(kept, [SITE, f"*.{SITE}", "go.example", "cdn.example", "api.example"])
        self.assertTrue(allowed_hosts_ok(kept))


if __name__ == "__main__":
    unittest.main()
