"""The person's agent on a made-up site, in a real browser, with the real worker, offline.

Run in the main environment: python -m unittest discover -s tests_browser

Everything between the model and the page is the real thing: Browser Use's loop in the
worker's own environment, the gateway, the main process that types, and the page block. The
site is made up and answered here, so nothing reaches a network. The model is a stand-in
that decides from the page it is shown, as the real one does. The whole file is skipped when
no local Chrome or no worker environment is found.
"""

import contextlib
import json
import re
import socket
import tempfile
import threading
import unittest
import urllib.request
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

from persona.agent import type_into, visit
from persona.agent_reading import run_agent_reading
from persona.config import Config
from persona.guards import ReadAddresses
from persona.login_store import Login
from persona.models import load_models
from persona.runner import worker_python
from persona.signin import SIGNED_IN
from persona.spend import SpendGuard

USERNAME, PASSWORD, CODE = "ada@mail.example", "made-Up&pass 1", "K7Q2M9"
SITE = "shop.example"
WWW = f"https://www.{SITE}"
TODAY = date(2026, 12, 30)

BANNER = """<div id="notice" style="position:fixed;inset:0;background:#fff">We use cookies
<button onclick="document.getElementById('notice').remove()">Got it</button></div>"""
FRONT = f"""{BANNER}<h1>Made-up shop</h1><a href="/sale">Sale</a>
<div role="button" tabindex="0" onclick="location.href='/hello'">My account</div>"""
WHO = """<h1>Hello</h1><form method="post" action="/who"><label>Mail address <input name="who" type="email"></label>
<button>Continue</button></form><a href="https://www.google.com/signin">Continue with Google</a><a href="/register">Create account</a>"""
# The password is asked for in a page that puts itself together, as many are.
PASSWORD_PAGE = f"""<h1>Welcome, {USERNAME}</h1><div id="form"></div><script>
setTimeout(() => {{ document.getElementById('form').innerHTML = '<form method="post" action="/pass">'
  + '<input type="password" name="pw" aria-label="Password"><button>Sign in</button></form>'; }}, 600);</script>"""
CODE_PAGE = """<h1>Check your mail</h1><p>We sent a code.</p><form method="post" action="/code">
""" + "".join(f'<input name="c{place}" maxlength="1" aria-label="Character {place + 1}">' for place in range(6)) + """
<button>Verify</button></form>"""
HOME = f"""<h1>Hi {USERNAME}</h1><a href="/my/orders">Purchases</a><a href="/logout">Sign out</a>
<a href="/account/close">Close account</a>"""
ORDERS = """<h1>Purchases</h1><table><tr><th>Date</th><th>Item</th><th>Qty</th><th>Price</th></tr>
<tr><td>Dec 5, 2026</td><td>Blue Kettle</td><td>1</td><td>$30.00</td></tr>
<tr><td>Nov 2, 2026</td><td>Trail Shoes</td><td>2</td><td>$80.00</td></tr></table>
<button onclick="fetch('/orders/again', {method: 'POST', body: 'x'})">Show older</button>
<script src="https://cdn.example.net/list.js"></script>
<script>fetch('/seen', {method: 'POST', body: 'x'}).catch(() => {});</script>"""
MEMBERS = {"/": HOME, "/my/orders": ORDERS}


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@unittest.skipUnless(worker_python().is_file(), "the worker environment .venv-bu is missing")
class MadeUpSite(unittest.TestCase):
    """The made-up site in a browser of its own, and the stand-in for the model."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.guard = SpendGuard(5.0, Path(folder.name) / "spend.json")
        self.stage = "out"  # what the made-up site knows of the visitor
        self.requests: list[tuple[str, str]] = []
        self.unnamed: list[str] = []  # requests that did not say they come from Persona
        self.sent: list[str] = []  # everything the model was sent
        self.steps: list[str] = []
        self.right_password = PASSWORD
        self.pages = {"/": FRONT, "/hello": WHO, "/password": PASSWORD_PAGE, "/check": CODE_PAGE}
        self.members = dict(MEMBERS)
        self.tries, self.refuse = 0, 0
        port = free_port()
        self.cdp_url = f"http://127.0.0.1:{port}"
        # The site answers from a thread of its own: the visit keeps this one busy.
        self.found, self.up, self.over = False, threading.Event(), threading.Event()
        site = threading.Thread(target=self.serve, args=(port,), daemon=True)
        site.start()
        self.addCleanup(site.join, 20)
        self.addCleanup(self.over.set)
        self.up.wait(60)
        if not self.found:
            raise unittest.SkipTest("no local Chrome was found")

    def serve(self, port: int) -> None:
        with sync_playwright() as playwright:
            try:
                chrome = playwright.chromium.launch(headless=True, channel="chrome", args=[f"--remote-debugging-port={port}"])
            except Exception:
                self.up.set()
                return
            context = playwright.chromium.connect_over_cdp(self.cdp_url).contexts[0]
            context.route("**/*", self.answer)
            page = context.pages[0] if context.pages else context.new_page()
            self.found = True
            self.up.set()
            while not self.over.is_set():
                page.wait_for_timeout(20)
            chrome.close()

    # The made-up site

    def answer(self, route):
        request, parts = route.request, urlsplit(route.request.url)
        self.requests.append((request.method, f"{parts.hostname}{parts.path}"))
        if "Agent/Persona" not in request.headers.get("user-agent", ""):
            self.unnamed.append(request.url)
        if parts.hostname == SITE:
            route.fulfill(status=200, content_type="text/html", body=f"<script>location.replace('{WWW}{parts.path}')</script>")
            return
        given = {key: value[0] for key, value in parse_qs(request.post_data or "").items()}
        if request.method == "POST" and not parts.path.startswith("/api/"):
            if parts.path == "/who" and given == {"who": USERNAME}:
                self.stage = "named"
            elif parts.path == "/pass":
                self.tries += 1
                self.stage = "code" if given == {"pw": self.right_password} else self.stage
            elif parts.path == "/code" and "".join(given.get(f"c{place}", "") for place in range(6)) == CODE:
                self.stage = "in"
            page = {"out": "/hello", "named": "/password", "code": "/check", "in": "/"}[self.stage]
            # Playwright does not show a route the address a redirect leads to: the page goes there.
            route.fulfill(status=200, content_type="text/html", body=f"<script>location.replace('{WWW}{page}')</script>")
            return
        body = {**self.pages, **(self.members if self.stage == "in" else {})}.get(parts.path) if parts.hostname == f"www.{SITE}" else None
        body = "<button>Tick this</button>" if parts.hostname == "check.example" else body
        route.fulfill(status=self.refuse or (200 if body else 404), content_type="text/html", body=body or "<h1>Not here</h1>")

    def tabs(self) -> list[str]:
        with urllib.request.urlopen(f"{self.cdp_url}/json/list") as reply:
            return [tab["url"] for tab in json.load(reply) if tab["type"] == "page"]

    # The stand-in for the model

    def model(self, _model_id, messages, schema, _name):
        self.sent.append(json.dumps(messages, ensure_ascii=False))
        if schema and "action" not in schema["properties"]:
            shown = messages[-1]["content"]
            bought = [("Dec 5, 2026", "Blue Kettle", 1, "$30.00"), ("Nov 2, 2026", "Trail Shoes", 2, "$80.00")]
            items = [dict(zip(("order_date", "name", "quantity", "price"), one)) for one in bought if one[1] in shown]
            answer = {"page": "orders", "page_line": None, "order_date": "Dec 5, 2026", "items": items}
            if "page" not in schema["properties"]:  # one order's own page
                answer = {"order_date": "Dec 5, 2026", "items": [{key: value for key, value in item.items() if key != "order_date"} for item in items]}
        else:
            parts = [one["content"] for one in messages[1:]]
            action = self.decide("\n".join(one if isinstance(one, str) else "\n".join(part.get("text", "") for part in one) for one in parts))
            self.steps.append(next(iter(action)))
            answer = {"evaluation_previous_goal": "", "memory": "", "next_goal": "", "action": [action]}
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(answer)))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        )

    @staticmethod
    def index_of(text: str, words: str) -> int:
        """The number of the first element whose own line or the one under it holds the words."""
        lines = text.splitlines()
        for place, line in enumerate(lines):
            found = re.search(r"\[(\d+)\]<", line)
            if found and words in line + (lines[place + 1] if place + 1 < len(lines) and "]<" not in lines[place + 1] else ""):
                return int(found.group(1))
        raise AssertionError(f"{words} is not on the page:\n{text}")

    def decide(self, text: str) -> dict:
        page = text[text.rindex("<browser_state>") :]
        if "We use cookies" in page:
            return {"click": {"index": self.index_of(page, "Got it")}}
        if "My account" in page:
            return {"click": {"index": self.index_of(page, "My account")}}
        if "Mail address" in page:
            return {"login": {"username_index": self.index_of(page, "email"), "password_index": None, "send_index": self.index_of(page, "Continue")}}
        if "Welcome, " in page:
            if "Password" not in page:
                return {"wait": {"seconds": 2}}
            if "is typed once" in text or "finish with login_refused" in text:
                return {"done": {"data": {"outcome": "login_refused"}}}
            return {"login": {"username_index": None, "password_index": self.index_of(page, "Password"), "send_index": self.index_of(page, "Sign in")}}
        if "Check your mail" in page:
            return {"code": {"code_index": self.index_of(page, "Character 1"), "send_index": None}}
        if "Hi [theirs]" in page:
            if "signed_in" not in self.steps:
                return {"signed_in": {"description": None}}
            if "Close account" in page and self.steps.count("click") < 3:
                return {"click": {"index": self.index_of(page, "Sign out")}}
            return {"click": {"index": self.index_of(page, "Purchases")}}
        if "Purchases" in page:
            return {"done": {"data": {"outcome": "read"}}} if "read_page" in self.steps else {"read_page": {"kind": "orders"}}
        if "Not here" in page:
            return {"done": {"data": {"outcome": "not_possible"}}}
        raise AssertionError(page)



class AgentBrowserTest(MadeUpSite):
    def visit(self, login=Login(USERNAME, PASSWORD, "", ""), **keywords):
        config = Config(**{name: "not-a-real-one" for name in ("tinfoil_api_key", "kernel_api_key", "ingest_token", "ingest_url")}, daily_cap_usd=5.0)
        return visit(
            config, self.guard, load_models(), self.cdp_url, SITE, f"{WWW}/", login,
            caller=self.model, today=TODAY, **keywords,
        )  # fmt: skip

    def test_the_agent_signs_in_and_has_the_history_read(self):
        asked = []
        done = self.visit(code=lambda host: asked.append(host) or CODE)
        self.assertEqual(done.outcome, SIGNED_IN, (done.steps, self.steps))
        self.assertEqual(done.pages, [{"address": f"{WWW}/my/orders", "kind": "orders"}])
        self.assertEqual(done.hosts, [SITE, f"*.{SITE}", "cdn.example.net"])
        self.assertEqual((self.tries, asked), (1, [f"www.{SITE}"]))
        # The model was never sent the login or the code, not even where the page shows them.
        everything = "\n".join(self.sent)
        for secret in (USERNAME, PASSWORD, CODE, json.dumps(PASSWORD)[1:-1]):
            self.assertNotIn(secret, everything)
        for secret in (USERNAME, PASSWORD, CODE, "Kettle"):
            self.assertNotIn(secret, json.dumps(done.steps))
        # Nothing was signed out, and what the page wanted to send while it was read stayed in the browser.
        self.assertNotIn(("GET", f"www.{SITE}/logout"), self.requests)
        self.assertNotIn(("POST", f"www.{SITE}/seen"), self.requests)
        self.assertEqual([row["reason_code"] for row in done.steps if not row["allowed"]], ["button_not_listed"])
        self.assertEqual([row["step"] for row in done.steps], list(range(1, len(done.steps) + 1)))
        self.assertEqual(self.tabs(), ["about:blank"])

    def test_a_password_the_site_does_not_take_is_sent_once(self):
        self.right_password = "another"
        done = self.visit()
        self.assertEqual((done.outcome, done.pages), ("user_signin_not_confirmed", []), self.steps)
        self.assertEqual(done.steps[-1]["args_redacted"], {"said": "login_refused", "pages": 0})
        self.assertEqual(self.tries, 1)
        # The page is left as it stands.
        self.assertEqual(self.tabs(), [f"{WWW}/password"])

    def test_orders_that_name_nothing_are_found_through_one_of_them(self):
        """The list says only when something was ordered. One order is opened, and a dream
        reads all that the list links to."""
        self.stage = "in"
        self.members["/my/orders"] = """<h1>Purchases</h1><ul><li>Dec 5, 2026 <a href="/my/orders/A1001?from=list">Order A1001</a></li>
<li>Nov 2, 2026 <a href="/my/orders/A1002">Order A1002</a></li></ul>"""
        self.members["/my/orders/A1001"] = """<h1>Order A1001</h1><p>Order date: Dec 5, 2026</p><table><tr><th>Item</th><th>Qty</th>
<th>Price</th></tr><tr><td>Blue Kettle</td><td>1</td><td>$30.00</td></tr></table>"""
        # A press can open a tab of its own, and the agent goes on there. In the end every tab
        # is left, and none is closed: one of them is the welcome's.
        self.members["/"] = HOME + """<button onclick="window.open('/offers')">See offers</button>"""
        plan = iter(["signed_in", "See offers", "home", "Purchases", "orders", "Order A1001", "order", "done"])

        def decide(text: str) -> dict:
            step, page = next(plan), text[text.rindex("<browser_state>") :]
            if step in ("orders", "order"):
                return {"read_page": {"kind": step}}
            if step == "home":
                self.assertIn("Not here", page)
                return {"navigate": {"url": f"{WWW}/", "new_tab": False}}
            if step == "done":
                self.assertIn("Read as orders: 0 items", text)
                self.assertIn("Read as order: 1 items", text)
                return {"done": {"data": {"outcome": "read"}}}
            return {"signed_in": {"description": None}} if step == "signed_in" else {"click": {"index": self.index_of(page, step)}}

        self.decide = decide
        done = self.visit(None)  # the person has just signed in themselves
        self.assertEqual(done.outcome, SIGNED_IN, done.steps)
        self.assertEqual([page["address"] for page in done.pages], [f"{WWW}/my/orders", f"{WWW}/my/orders/*"])
        self.assertIn(("GET", f"www.{SITE}/offers"), self.requests)
        self.assertEqual(self.tabs(), ["about:blank"] * 2)

    def refusals(self, page: str, plan: dict[str, dict | None], login=Login(USERNAME, PASSWORD, "", "")) -> list[str | None]:
        """Have each step of a plan asked for on one page, and return the reason codes. A step
        with None is a press on what it names."""
        self.pages["/"] = self.members["/"] = page
        steps = iter([*plan.items(), ("done", {"done": {"data": {"outcome": "not_possible"}}})])

        def decide(text: str) -> dict:
            state = text[text.rindex("<browser_state>") :]
            step, action = next(steps)
            if action is None:
                return {"click": {"index": self.index_of(state, step)}}
            # An index can be given as the words of its element.
            return {name: {key: self.index_of(state, value) if key.endswith("_index") and value else value for key, value in params.items()}
                    for name, params in action.items()}

        self.decide = decide
        self.done = self.visit(login)
        self.assertEqual(self.done.outcome, "user_signin_not_finished", self.done.steps)
        self.assertEqual([method for method, _ in self.requests if method != "GET"], [])
        rows = [row for row in self.done.steps if row["tool"] not in ("done", "agent_end")][1:]
        self.assertEqual(len(rows), len(plan), rows)
        return [row["reason_code"] for row in rows]

    def test_what_leads_away_is_taken_back(self):
        page = """<h1>Made-up shop</h1><a href="https://www.google.com/signin">Sign in with Google</a>
<button onclick="location.href='https://partner.example/login'">Partner sign-in</button>
<iframe src="https://check.example/box" width="300" height="80"></iframe>"""
        elsewhere = {"navigate": {"url": "https://partner.example/login", "new_tab": False}}
        reasons = self.refusals(page, {"Sign in with Google": None, "Partner sign-in": None, "Tick this": None, "elsewhere": elsewhere})
        self.assertEqual(reasons, ["url_off_site", "left_site", "left_site", "url_off_site"])
        self.assertEqual(self.tabs(), [f"{WWW}/"])

    def test_a_sign_in_page_gets_the_password_in_one_place_only(self):
        page = """<h1>Made-up shop</h1><button>Buy now</button><button>Sign up</button>
<form method="post" action="/who"><label>Search <input name="q"></label><label>Password <input type="password" name="pw"></label></form>"""

        def login(**given) -> dict:
            return {"login": {"username_index": None, "password_index": None, "send_index": None, **given}}

        self.assertEqual(self.refusals(page, {"Buy now": None, "Sign up": None, "alone": login(password_index="type=password")}),
                         ["button_not_listed", "button_not_listed", "signin_form_unclear"])  # fmt: skip
        self.requests.clear()
        shown = {"shown": login(username_index="name=q", password_index="name=q"), "early": {"read_page": {"kind": "orders"}},
                 "said": {"signed_in": {"description": None}}}  # fmt: skip
        self.assertEqual(self.refusals(page, shown), ["element_not_clickable", "action_not_available", "signin_not_confirmed"])

    def test_nobody_is_signed_in_before_the_login_was_typed(self):
        said = {"said": {"signed_in": {"description": None}}}
        self.assertEqual(self.refusals("<h1>Welcome</h1><p>Your wish list is empty.</p>", said), ["session_not_signed_in"])

    def test_a_form_that_stays_as_it_is_leaves_a_trace_of_why(self):
        """A site can refuse a sign-in without a word on the page."""
        self.pages["/"] = """<h1>Sign in</h1><input type="email" name="user" aria-label="Mail address"><input type="password" name="pw">
<button onclick="fetch('/api/login', {method: 'POST', body: document.querySelector('[name=pw]').value})">Sign in</button>"""

        def decide(text: str) -> dict:
            page = text[text.rindex("<browser_state>") :]
            if "The site answered with the error 404." in text:
                return {"done": {"data": {"outcome": "no_answer"}}}
            return {"login": {"username_index": self.index_of(page, "name=user"), "password_index": self.index_of(page, "name=pw"),
                              "send_index": self.index_of(page, "Sign in")}}  # fmt: skip

        self.decide = decide
        done = self.visit()
        self.assertEqual(done.outcome, "user_signin_not_finished", done.steps)
        told = [row["args_redacted"] for row in done.steps if row["tool"] in ("login", "agent_end")]
        self.assertEqual(told, [{"typed": "up", "answered": "404"}, {"said": "no_answer", "pages": 0}])

    def test_a_puzzle_is_the_persons(self):
        """The page is left as it stands, so that they can go on with it."""
        self.pages["/"] = """<title>Just a moment...</title><h1>One more step</h1>"""
        self.decide = lambda text: {"wait": {"seconds": 1}}
        done = self.visit()
        self.assertEqual((done.outcome, done.pages), ("puzzle", []), done.steps)
        self.assertEqual(self.tabs(), [f"{WWW}/"])

    def test_a_form_with_a_box_to_tick_is_left_filled_in_and_not_sent(self):
        self.pages["/"] = """<h1>Sign in</h1><form method="post" action="/who" onchange="if (user.value && pw.value) location.hash = 'filled'"><input type="email" name="user" aria-label="Mail address">
<input type="password" name="pw"><label><input type="checkbox" name="proof"> I am not a robot</label><button>Sign in</button></form>"""

        def decide(text: str) -> dict:
            page = text[text.rindex("<browser_state>") :]
            if "Typed and not sent." in text:
                return {"done": {"data": {"outcome": "puzzle"}}}
            return {"login": {"username_index": self.index_of(page, "name=user"), "password_index": self.index_of(page, "name=pw"), "hold": True}}

        self.decide = decide
        done = self.visit()
        self.assertEqual((done.outcome, self.tabs()), ("puzzle", [f"{WWW}/#filled"]), done.steps)
        self.assertEqual([method for method, _ in self.requests if method != "GET"], [])
        self.assertEqual([row["args_redacted"] for row in done.steps if row["tool"] == "login"], [{"typed": "up", "held": True}])

    def test_a_page_that_refuses_ends_the_visit(self):
        self.refuse = 403
        self.decide = lambda text: {"wait": {"seconds": 1}}
        self.assertEqual(self.visit().outcome, "http_403")


class DreamBrowserTest(MadeUpSite):
    """The same agent in a dream: signed in already, and the browser only reads."""

    def read(self, addresses, kinds):
        config = Config(**{name: "not-a-real-one" for name in ("tinfoil_api_key", "kernel_api_key", "ingest_token", "ingest_url")}, daily_cap_usd=5.0)

        @contextlib.contextmanager
        def browser(_key, hosts, profile_name):
            self.asked_for = (hosts, profile_name)
            yield self.cdp_url

        return run_agent_reading(
            config, self.guard, load_models(), SITE, ReadAddresses(addresses, kinds), [SITE, f"*.{SITE}"], "persona-" + "0" * 32,
            browser, make_caller=lambda provider, config: self.model, today=TODAY,
        )  # fmt: skip

    def test_the_agent_goes_on_from_the_pages_it_was_told_and_only_reads(self):
        self.stage = "in"
        orders, games = f"{WWW}/my/orders", f"{WWW}/my/games"
        self.members["/my/orders"] = """<h1>Purchases</h1><table><tr><th>Date</th><th>Item</th><th>Qty</th><th>Price</th></tr>
<tr><td>Dec 5, 2026</td><td>Blue Kettle</td><td>1</td><td>$30.00</td></tr></table>
<button onclick="fetch('/api/again', {method: 'POST', body: 'x'}).catch(() => {})">Load more</button><button>Buy it again</button>
<button onclick="location.href='/my/orders/2025'">Older</button><a href="/my/games">Your games</a>"""
        self.members["/my/orders/2025"] = """<h1>Purchases of 2025</h1><table><tr><th>Date</th><th>Item</th><th>Qty</th><th>Price</th></tr>
<tr><td>Nov 2, 2026</td><td>Trail Shoes</td><td>2</td><td>$80.00</td></tr></table><a href="/my/games">Your games</a><a href="/logout">Sign out</a>"""
        self.members["/my/games"] = "<h1>Your games</h1><ul><li>Blue Kettle</li></ul>"
        plan = iter(["orders", "Load more", "Buy it again", "Older", "orders", "Sign out", "Your games", "active", "done"])

        def decide(text: str) -> dict:
            step, page = next(plan), text[text.rindex("<browser_state>") :]
            if step == "done":
                self.assertIn("Read as orders: 1 items (purchases_accepted), 1 of them new.", text)
                return {"done": {"data": {"outcome": "read"}}}
            return {"read_page": {"kind": step}} if step in ("orders", "active") else {"click": {"index": self.index_of(page, step)}}

        self.decide = decide
        job = self.read([orders], {orders: "orders"})
        self.assertEqual((job.state, job.reason_code), ("done", None), job.trace_steps)
        self.assertEqual([event["payload"]["name"] for event in job.events], ["Blue Kettle", "Trail Shoes", "active on shop: Blue Kettle"])
        self.assertEqual([(row["tool"], row["reason_code"]) for row in job.trace_steps if not row["allowed"]],
                         [("click", "button_not_listed")] * 2 + [("page_request", "write_blocked")])  # fmt: skip
        self.assertEqual([method for method, _ in self.requests if method != "GET"], [])
        self.assertNotIn(("GET", f"www.{SITE}/logout"), self.requests)
        # It was told where to begin, and offered nothing that types.
        first = self.sent[0]
        self.assertIn(f"- orders: {orders}", first)
        self.assertNotIn("login {", first)
        # From one page to the next it waits as it always does.
        loads = [row for row in job.trace_steps if row["tool"] in ("navigate", "click") and row["allowed"]]
        self.assertTrue(all(row["latency_ms"] >= 5000 for row in loads[1:2]), loads)
        self.assertEqual((job.counts["pages_read"], job.counts["items_kept"]), (3, 3))

    def test_a_session_that_is_over_sends_no_agent(self):
        orders = f"{WWW}/my/orders"
        self.pages["/my/orders"] = PASSWORD_PAGE
        self.decide = lambda text: self.fail("the model was asked")
        job = self.read([orders], {orders: "orders"})
        self.assertEqual((job.state, job.reason_code, job.events), ("failed", "session_not_signed_in", []))


class TypingTest(unittest.TestCase):
    """What types: one field, whose own document has to be the site's."""

    PAGES = {
        "https://www.shop.example/": """<input id="name"><input id="pw" type="password"><input id="off" disabled><button id="go">Go</button>
<iframe src="https://evil.example/"></iframe><iframe src="https://id.shop.example/"></iframe><iframe srcdoc="<input>"></iframe>""",
        "https://evil.example/": '<input type="password">',
        "https://id.shop.example/": '<input type="password">',
        "http://www.shop.example/plain": '<input id="name">',
    }

    def test_only_a_field_of_the_sites_own_page_is_typed_into(self):
        port = free_port()
        with sync_playwright() as playwright:
            try:
                chrome = playwright.chromium.launch(headless=True, channel="chrome", args=[f"--remote-debugging-port={port}"])
            except Exception:
                raise unittest.SkipTest("no local Chrome was found") from None
            page = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}").contexts[0].new_page()
            page.route("**/*", lambda route: route.fulfill(content_type="text/html", body=self.PAGES.get(route.request.url, "")))

            def typed(place, selector, what, value=PASSWORD) -> tuple[str, str]:
                frame = next(frame for frame in page.frames if frame.url == place)
                cdp = page.context.new_cdp_session(page)
                target = cdp.send("Target.getTargetInfo")["targetInfo"]["targetId"]
                cdp.send("DOM.enable")
                documents = cdp.send("DOM.getDocument", {"depth": -1, "pierce": True})["root"]
                node = self.node(documents, place, selector)
                answer: list[str] = []
                other = threading.Thread(target=lambda: answer.append(type_into(f"http://127.0.0.1:{port}", target, node, what, value, SITE, False)))
                other.start()
                while other.is_alive():
                    page.wait_for_timeout(20)
                return answer[0], frame.locator(selector).input_value() if selector != "#go" else ""

            page.goto(f"{WWW}/")
            page.wait_for_timeout(300)
            self.assertEqual(typed(f"{WWW}/", "#name", "username", USERNAME), ("typed", USERNAME))
            self.assertEqual(typed(f"{WWW}/", "#pw", "password"), ("typed", PASSWORD))
            self.assertEqual(typed("https://id.shop.example/", "input", "password"), ("typed", PASSWORD))
            for place, selector, what, reason in (
                (f"{WWW}/", "#name", "password", "signin_form_unclear"),  # it would be shown there
                (f"{WWW}/", "#off", "username", "signin_form_unclear"),
                (f"{WWW}/", "#go", "username", "signin_form_unclear"),
                ("https://evil.example/", "input", "password", "signin_error"),  # Chrome keeps another site's frame apart
                ("about:srcdoc", "input", "username", "signin_wrong_host"),
            ):
                answer, stands = typed(place, selector, what)
                self.assertEqual((answer, PASSWORD in stands), (reason, False), (place, selector))
            page.goto("http://www.shop.example/plain")
            self.assertEqual(typed("http://www.shop.example/plain", "#name", "username", USERNAME), ("signin_wrong_host", ""))
            chrome.close()

    def node(self, document: dict, place: str, selector: str) -> int:
        """The backend's number of the first element a simple selector names, in one document."""
        if document.get("documentURL") == place:
            waiting = list(document.get("children", []))
            while waiting:
                one = waiting.pop(0)
                given = dict(zip(one.get("attributes", [])[::2], one.get("attributes", [])[1::2]))
                if selector == f"#{given.get('id')}" or selector == one.get("localName"):
                    return one["backendNodeId"]
                waiting += one.get("children", [])
        for child in [*document.get("children", []), *([document["contentDocument"]] if "contentDocument" in document else [])]:
            found = self.node(child, place, selector)
            if found:
                return found
        return 0


if __name__ == "__main__":
    unittest.main()
