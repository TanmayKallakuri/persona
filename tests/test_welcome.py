"""Step L: the welcome sign-in. No browser, no Kernel and no network: a fake backend, a
fake browser and a fake sign-in."""

import contextlib
import copy
import importlib.util
import io
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import httpx

from persona.agent import Visited
from persona.browser import BrowserConnectError, BrowserNotRestricted, SessionNotKept
from persona.config import Config
from persona.dream_store import DreamStore, DreamStoreError, dream_url
from persona.login_store import Login, LoginStoreError, MemoryLoginStore
from persona.mapping import SITES
from persona.signin import SIGNED_IN, SignInResult
from persona.welcome import RESTORE_LOOK_SECONDS, RESTORE_LOOKS, SETTLE_SECONDS, _of_site, run_welcome

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
spec = importlib.util.spec_from_file_location("welcome_script", SCRIPTS / "welcome.py")
welcome_script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(welcome_script)

USER = "11111111-2222-4333-8444-555555555555"
SITE = "practicesoftwaretesting"
SITE_HOST = "practicesoftwaretesting.com"
HOSTS = [SITE_HOST, f"api.{SITE_HOST}"]
TOKEN = "FAKE-INGEST-TOKEN-456"
MARKER = "PASSWORD-MARKER-2b8d"
USERNAME = "made-up-user@example.com"
KEY = "FAKE-KERNEL-KEY-9a1c"
CDP_URL = "wss://cdp.invalid/devtools/browser/made-up?token=FAKE-CDP-TOKEN"
CONNECTION = "77777777-2222-4333-8444-555555555555"
PROFILE = "persona-" + "6a7b" * 8
RUN = "99999999-2222-4333-8444-555555555555"
GIVEN = "482913"  # a sign-in code the user typed into the app
# For a site out of the person's password file: its domain, the address Kernel gives for the
# browser, and what the person's agent finds.
OWN = "shop.example"
VIEW_URL = "https://made-up.invalid/live/view?token=FAKE-VIEW-TOKEN"
OWN_PAGES = [
    {"address": "https://www.shop.example/orders", "kind": "orders"},
    {"address": "https://www.shop.example/order/*", "kind": "orders"},
]
OWN_HOSTS = [OWN, f"*.{OWN}", "static.example"]
LOGIN = Login(
    username=USERNAME,
    password=MARKER,
    signin_url=f"https://{SITE_HOST}/auth/login",
    check_url=f"https://{SITE_HOST}/account",
)
CONFIG = Config(
    tinfoil_api_key="dummy-tinfoil",
    kernel_api_key=KEY,
    ingest_url="https://backend.invalid/functions/v1/ingest",
    ingest_token=TOKEN,
)
STOP_OUTCOMES = ("signin_rejected", "captcha", "http_403", "http_429", "unexpected_mfa")


def rows(count: int = 5, failed_with: str | None = None) -> list[dict]:
    tools = ["signin_open", "signin_fill_username", "signin_fill_password", "signin_submit", "signin_check"]
    made = []
    for number, tool in enumerate(tools[:count], start=1):
        last = number == count and failed_with is not None
        made.append({
            "step": number, "tool": tool, "args_redacted": {}, "url": LOGIN.signin_url,
            "allowed": not last, "reason_code": failed_with if last else None, "latency_ms": 3,
            "tokens_in": 0, "tokens_out": 0,
        })  # fmt: skip
    return made


def agent_rows() -> list[dict]:
    row = {"allowed": True, "reason_code": None, "latency_ms": 3, "tokens_in": 9, "tokens_out": 1, "args_redacted": {}}
    return [{**row, "step": n, "tool": tool, "url": OWN_PAGES[0]["address"]} for n, tool in enumerate(("login", "read_page"), 1)]


class FakeTab:
    """The welcome's tab: it records where it is sent, and holds its browser's cookies."""

    def __init__(self, case, moves: bool = True, raises: int = 0) -> None:
        self.case, self.moves, self.raises = case, moves, raises  # raises: how many moves fail
        self.url = LOGIN.check_url  # where a confirmed sign-in leaves the tab
        self.context = SimpleNamespace(pages=[self], new_cdp_session=lambda page: self)
        self.cookies: list[dict] = []
        self.late: list[dict] = []  # set by an answer that comes after the first deletes
        self.deletes = True  # whether the browser deletes a cookie it is told to
        self.heard = 0  # how often the connection was read while the agent worked

    def wait_for_timeout(self, _ms):
        self.heard += 1

    def send(self, method, named=None):
        if method == "Network.getAllCookies":
            return {"cookies": [dict(cookie) for cookie in self.cookies]}
        self.case.assertEqual(method, "Network.deleteCookies")
        self.case.events.append("cookie deleted")
        if self.deletes:
            self.cookies.remove(named)
        self.cookies, self.late = [*self.cookies, *self.late], []

    def goto(self, address):
        self.case.events.append(f"tab sent to {address}")
        if self.raises:
            self.raises -= 1
            raise RuntimeError(f"made-up failure with {MARKER}")
        if self.moves:
            self.url = address


RESTARTED_URL = "wss://cdp.invalid/devtools/browser/made-up-restarted?token=FAKE-CDP-TOKEN-2"


class GoneTab:
    """A tab of a browser that dropped the connection: closed, with the address it had."""

    url = "about:blank"

    def __init__(self, after: int = 0) -> None:
        self.after, self.asked = after, 0
        self.context = None

    def is_closed(self) -> bool:
        self.asked += 1
        return self.asked > self.after


class LateTab:
    """A tab the restarted browser brings back: blank for the first looks, then on a page."""

    def __init__(self, address: str, after: int) -> None:
        self.address, self.after, self.looks = address, after, 0
        self.context = None

    @property
    def url(self) -> str:
        self.looks += 1
        return "about:blank" if self.looks <= self.after else self.address


class WelcomeCase(unittest.TestCase):
    def setUp(self):
        self.calls: list[dict] = []  # every body the backend got
        self.events: list[str] = []  # what happened, in order
        self.printed: list[str] = []
        self.logins = MemoryLoginStore()
        self.logins.set(SITE, LOGIN)
        self.signed = SignInResult(SIGNED_IN, rows())
        self.asks_for_code = False  # whether the made-up sign-in meets a code step
        self.taken = None
        self.given: str | None = GIVEN  # the code the user typed into the app
        self.mail_code = None  # what looks for a code the site mailed
        self.tab = FakeTab(self)
        self.open_reply: tuple[int, dict] = (200, {
            "connection_id": CONNECTION, "site": SITE, "profile_name": PROFILE,
            "status": "new", "allowed_hosts": list(HOSTS),
        })  # fmt: skip
        self.check_reply: tuple[int, dict] | None = None  # the answer to the check before the save
        self.start_reply: tuple[int, dict] = (200, {"connection_id": CONNECTION, "started": True})
        self.claim: str | None = None  # the claim a pickup's welcome was started with
        self.echo = lambda claim: claim  # what the backend says of the claim it was sent
        self.name: object = None  # what the page shows as the account's name
        self.name_reads: list[tuple] = []
        self.name_reply: tuple[int, dict] = (200, {"connection_id": CONNECTION, "stored": True})
        self.signin_status = 200
        # What the backend says of a sign-in the site confirmed, when it does not record it
        # as signed in: the fields it puts in place of its usual reply.
        self.not_taken: dict | None = None
        self.names_outcome = True  # a backend from before step Y sends the status alone
        self.restricted = True
        self.not_confirmed: str | None = None
        self.connects = True
        self.keeps = True
        self.reconnects = True  # whether the browser can be reached again after the save
        # The tabs the browser shows after the save restarted it: what the kept profile holds.
        self.restored: list = [SimpleNamespace(url="about:blank")]
        self.on_wait = lambda: None  # what happens while the welcome waits
        self.fails_on: str | None = None  # a clean-up step that raises
        self.kept: list[str] = []
        self.browser_calls: list[tuple] = []
        # The login the person handed over in the app for this sign-in, as the backend gives it.
        self.handed: tuple[int, dict] = (200, {"login": None})
        self.visits: list[tuple] = []  # where the person's agent began, and the login it was given
        # How each visit of the agent ends, the last one for good, and what the backend says to
        # the pages it found.
        self.visited = [Visited(SIGNED_IN, OWN_PAGES, OWN_HOSTS, agent_rows())]
        self.pages_status = 200
        self.store = DreamStore(dream_url(CONFIG.ingest_url), TOKEN, post=self.post)
        self.addCleanup(self.assert_nothing_leaked)

    def assert_nothing_leaked(self):
        """Nothing printed and nothing sent holds the password, the username, a key, the
        token or the connection URL."""
        text = "\n".join(self.printed) + json.dumps(self.calls)
        for hidden in (MARKER, USERNAME, KEY, TOKEN, CDP_URL, RESTARTED_URL, "FAKE-CDP-TOKEN"):
            self.assertNotIn(hidden, text)

    def post(self, url: str, token: str, body: dict) -> tuple[int, str]:
        self.assertEqual((url, token), ("https://backend.invalid/functions/v1/dream", TOKEN))
        self.calls.append(body)
        if body["op"] == "connection_open":
            if "connection opened" not in self.events:
                self.events.append("connection opened")
                return self.open_reply[0], json.dumps(self.open_reply[1])
            # Asked again before the session is saved: is the connection still there?
            self.events.append("connection checked")
            status, reply = self.check_reply or self.open_reply
            return status, json.dumps(reply)
        if body["op"] == "connection_signin_started":
            # A founder's welcome names no claim. A pickup's names the one it was handed.
            expected = {"op": "connection_signin_started", "connection_id": CONNECTION}
            if self.claim is not None:
                expected["claim"] = self.claim
            self.assertEqual(body, expected)
            self.events.append("start marked" if self.start_reply[0] == 200 else "start refused")
            reply = dict(self.start_reply[1])
            if self.echo and reply.get("started") is True:
                reply["claim"] = self.echo(body.get("claim"))  # the backend gives back the claim it checked
            return self.start_reply[0], json.dumps(reply)
        if body["op"] == "signin_login_take":
            # Asked once, for the welcome's own connection, and only after the start mark.
            self.assertEqual(body, {"op": "signin_login_take", "connection_id": CONNECTION})
            self.assertEqual(self.events[-1], "start marked")
            return self.handed[0], json.dumps(self.handed[1])
        if body["op"] == "connection_pages_put":
            # Once, before the session is saved and the sign-in is recorded.
            self.assertEqual(self.events[-1], "agent")
            self.assertEqual(
                body, {"op": "connection_pages_put", "connection_id": CONNECTION, "pages": OWN_PAGES, "hosts": OWN_HOSTS}
            )
            self.events.append("pages stored" if self.pages_status == 200 else "pages refused")
            if self.pages_status != 200:
                return self.pages_status, json.dumps({"error": f"made-up refusal with {TOKEN}"})
            return 200, json.dumps({"pages": len(OWN_PAGES)})
        if body["op"] in ("signin_view_put", "signin_view_done", "signin_view_close"):
            # Asked by the person's sign-in, for the welcome's own connection. The address
            # goes with the put and with nothing else.
            wanted = {"op": body["op"], "connection_id": CONNECTION}
            if body["op"] == "signin_view_put":
                wanted["url"] = VIEW_URL
            self.assertEqual(body, wanted)
            replies = {"signin_view_put": {"put": True}, "signin_view_done": {"done": True}, "signin_view_close": {"closed": True}}
            return 200, json.dumps(replies[body["op"]])
        if body["op"] in ("signin_code_want", "signin_code_take", "signin_code_close"):
            # Asked by the sign-in, for the welcome's own connection and nobody else's.
            self.assertEqual(body, {"op": body["op"], "connection_id": CONNECTION})
            replies = {"signin_code_want": {"wanted": True}, "signin_code_take": {"code": self.given}, "signin_code_close": {"closed": True}}
            return 200, json.dumps(replies[body["op"]])
        if body["op"] == "connection_account_name":
            # Only after the session is kept and recorded, and with the name the page showed.
            self.assertEqual(self.events[-1], "result recorded")
            self.assertEqual(body, {"op": "connection_account_name", "connection_id": CONNECTION, "name": self.name})
            self.events.append("name stored" if self.name_reply[0] == 200 else "name refused")
            return self.name_reply[0], json.dumps(self.name_reply[1])
        self.assertEqual(body["op"], "connection_signin")
        self.events.append("result recorded")
        if self.signin_status != 200:
            return self.signin_status, json.dumps({"error": f"made-up refusal with {TOKEN}"})
        signed_in = body["outcome"] == "signed_in"
        reply = {
            "connection_id": body["connection_id"], "status": "signed_in" if signed_in else "new",
            "outcome": body["outcome"], "stopped": body["outcome"] in STOP_OUTCOMES, "stored": {},
        }  # fmt: skip
        if not self.names_outcome:
            del reply["outcome"]
        elif signed_in and self.not_taken is not None:
            del reply["outcome"]
            reply.update({"status": "new", **self.not_taken})
        return 200, json.dumps(reply)

    @contextlib.contextmanager
    def browser(self, *arguments, **keywords):
        self.browser_calls.append(arguments)
        self.browser_asked = keywords  # how the newest browser was asked for
        if not self.restricted:
            raise BrowserNotRestricted(what=self.not_confirmed)
        self.events.append("browser started")
        case = self

        class Restricted:
            cdp_url = CDP_URL

            def show(self, seconds):
                case.events.append(f"browser shown for {seconds} seconds")
                return VIEW_URL

            def keep(self, profile_name):
                # The save restarts the browser: Playwright has to be gone by now. The
                # connection was checked last, so nothing sits between the check and the save.
                case.assertEqual(case.events[-2:], ["playwright disconnected", "connection checked"])
                case.events.append("session kept")
                if not case.keeps:
                    raise SessionNotKept(409)
                case.kept.append(profile_name)
                self.cdp_url = RESTARTED_URL  # the restarted browser answers somewhere new

        try:
            yield Restricted()
        finally:
            self.events.append("browser deleted")
        if self.fails_on == "the browser's exit":
            raise RuntimeError(f"made-up failure with {KEY}")

    @contextlib.contextmanager
    def page(self, cdp_url):
        after_the_save = "session kept" in self.events
        # The look after the save connects to the restarted browser's URL.
        self.assertEqual(cdp_url, RESTARTED_URL if after_the_save else CDP_URL)
        if not (self.reconnects if after_the_save else self.connects):
            raise BrowserConnectError("Could not connect to the Kernel browser.")
        self.events.append("playwright connected")
        if after_the_save:
            context = SimpleNamespace(pages=self.restored)
            for tab in self.restored:
                try:
                    tab.context = context
                except AttributeError:
                    pass  # a made-up tab that takes no context is not the first one
        try:
            yield self.restored[0] if after_the_save else self.tab
        finally:
            self.events.append("playwright disconnected")
        if self.fails_on == "the disconnect":
            raise RuntimeError(f"made-up failure with {CDP_URL}")

    def signin(self, page, login, site_host, code_door=None):
        self.assertIs(page, self.tab)
        self.assertEqual(site_host, SITE_HOST)
        self.assertIs(login, LOGIN)
        self.events.append("sign-in")
        self.taken = None
        if self.asks_for_code:
            code_door.want()
            self.taken = code_door.take()
            code_door.close()
        return self.signed

    def wait(self, seconds: float) -> None:
        self.events.append(f"waited {seconds:g}")
        self.on_wait()

    def read_name(self, page, site: str, site_host: str):
        # Read while the tab is still on the site: before it is sent to a blank page.
        self.assertIs(page, self.tab)
        self.assertEqual((site, site_host, page.url), (SITE, SITE_HOST, LOGIN.check_url))
        self.name_reads.append((site, site_host))
        if isinstance(self.name, Exception):
            raise self.name
        return self.name

    def named(self) -> list[dict]:
        return [body for body in self.calls if body["op"] == "connection_account_name"]

    def person_signin(self, page, front, view, hosts):
        """The made-up turn of the person: it uses the door the way the real one does."""
        self.assertIs(page, self.tab)
        self.assertEqual((front, hosts), (f"https://{OWN}/", [OWN, f"*.{OWN}"]))
        self.events.append("person's sign-in")
        view.open()
        self.person_done = view.done()
        view.close()
        return self.signed

    def agent(self, cdp_url, site, start, login, code, listen):
        self.assertEqual((cdp_url, site), (CDP_URL, OWN))
        self.assertIs(code, self.mail_code if login else None)  # without a login it types nothing
        self.events.append("agent")
        listen()
        self.assertIn(self.tab.heard, (1, 2))  # the welcome's own connection, once for each visit
        self.visits.append((start, login))
        return copy.deepcopy(self.visited.pop(0) if len(self.visited) > 1 else self.visited[0])

    def welcome(self, logins=None, site=SITE, kept_browser=None, alone=False) -> int:
        return run_welcome(
            CONFIG, self.store, self.logins if logins is None else logins, USER, site,
            browser=self.browser, page=self.page, signin=self.signin, new_run_id=lambda: RUN,
            out=self.printed.append, wait=self.wait, claim=self.claim, read_name=self.read_name,
            person_signin=self.person_signin, mail_code=self.mail_code, agent=self.agent, kept_browser=kept_browser, alone=alone,
        )  # fmt: skip

    def recorded(self) -> list[dict]:
        return [body for body in self.calls if body["op"] == "connection_signin"]


class WelcomeTest(WelcomeCase):
    def test_a_good_welcome_signs_in_once_keeps_the_session_and_records_it(self):
        self.assertEqual(self.welcome(), 0)
        self.assertEqual(
            self.events,
            # The start is marked with the page ready and before the sign-in types anything.
            ["connection opened", "browser started", "playwright connected", "start marked", "sign-in",
             "tab sent to about:blank", f"waited {SETTLE_SECONDS:g}", "playwright disconnected",
             "connection checked", "session kept",
             # The save restarted the browser: the welcome looks at the tabs it brought back.
             "playwright connected", *["waited 1"] * RESTORE_LOOKS, "playwright disconnected",
             "browser deleted", "result recorded"],
        )  # fmt: skip
        self.assertEqual(self.browser_calls, [(KEY, HOSTS)])  # restricted to the approved hosts
        self.assertEqual(self.kept, [PROFILE])
        self.assertEqual(self.calls[0], {"op": "connection_open", "user_id": USER, "site": SITE})
        self.assertEqual(
            self.recorded(),
            [{
                "op": "connection_signin", "connection_id": CONNECTION, "run_id": RUN,
                "outcome": "signed_in", "trace_steps": rows(),
            }],
        )  # fmt: skip
        self.assertEqual(
            self.printed,
            [f"Welcome sign-in: {SITE}, signed_in, steps 5", "Connection status: signed_in", "Account name: not read"],
        )
        self.assertEqual(self.name_reads, [(SITE, SITE_HOST)])  # asked once
        self.assertEqual(self.named(), [])  # the page showed none: nothing is sent

    def test_the_name_the_site_shows_is_stored_once_the_session_is_recorded_and_never_printed(self):
        self.name = "Ada O'Neil-Lovelace"
        self.assertEqual(self.welcome(), 0)
        self.assertEqual(self.events[-2:], ["result recorded", "name stored"])
        self.assertEqual(self.named(), [{"op": "connection_account_name", "connection_id": CONNECTION, "name": self.name}])
        self.assertEqual(self.printed[-1], "Account name: stored")
        self.assertFalse(any("Ada" in line or "Lovelace" in line for line in self.printed))
        # It goes to the backend in that one call and in no other: not with the result, not in the trace.
        for body in self.calls:
            if body["op"] != "connection_account_name":
                self.assertNotIn("Lovelace", json.dumps(body))
        self.assert_nothing_leaked()

    def test_a_backend_that_names_no_outcome_is_gone_by_its_status(self):
        """The backend that is live before step Y's migration is applied."""
        self.names_outcome = False
        self.assertEqual(self.welcome(), 0)
        self.assertEqual(
            self.printed,
            [f"Welcome sign-in: {SITE}, signed_in, steps 5", "Connection status: signed_in", "Account name: not read"],
        )

    def test_a_sign_in_the_backend_did_not_record_as_signed_in_is_not_called_one(self):
        """The backend asks last whose login this is. Its record is what happened."""
        for not_taken, said in (
            ({"outcome": "login_not_this_users"}, "login_not_this_users"),
            ({"outcome": "login_not_this_users", "status": "needs_sign_in"}, "login_not_this_users"),
            # A status that was signed_in before, and an outcome that says this one did not count.
            ({"outcome": "login_not_this_users", "status": "signed_in"}, "login_not_this_users"),
            ({}, "unknown"),  # a backend that does not say what it recorded
            ({"outcome": "signed_in"}, "unknown"),  # one that says both things
            ({"outcome": f"Not Taken {MARKER}"}, "unknown"),  # not a code: never printed
        ):
            with self.subTest(not_taken=not_taken):
                self.setUp()
                self.not_taken = not_taken
                self.name = "Ada Lovelace"
                self.assertEqual(self.welcome(), 1)
                # What the welcome saw is what it sent. What it says is what was recorded.
                self.assertEqual([body["outcome"] for body in self.recorded()], ["signed_in"])
                self.assertEqual(
                    self.printed,
                    [f"Welcome sign-in: {SITE}, {said}, steps 5", f"Connection status: {not_taken.get('status', 'new')}"],
                )
                self.assertEqual(self.named(), [])  # no name is stored for a connection that is not signed in
                self.assert_nothing_leaked()

    def test_a_value_of_the_login_is_never_kept_as_a_name(self):
        """A site that shows the username where a name is expected."""
        for shown in (LOGIN.username, LOGIN.username.upper(), LOGIN.password, LOGIN.password.swapcase()):
            with self.subTest(shown=shown):
                self.setUp()
                self.name = shown
                self.assertEqual(self.welcome(), 0)
                self.assertEqual(self.named(), [])
                self.assertEqual(self.printed[-1], "Account name: not read")
                self.assert_nothing_leaked()

    def test_a_name_that_was_not_read_is_not_sent_and_the_welcome_is_as_good(self):
        for name in (None, "", 7, RuntimeError(f"made-up failure with {MARKER}")):
            with self.subTest(name=repr(name)):
                self.setUp()
                self.name = name
                self.assertEqual(self.welcome(), 0)
                self.assertEqual(self.kept, [PROFILE])
                self.assertEqual(self.recorded()[0]["outcome"], "signed_in")
                self.assertEqual(self.named(), [])
                self.assertEqual(self.printed[-1], "Account name: not read")
                self.assert_nothing_leaked()

    def test_a_name_the_backend_does_not_take_changes_nothing_about_the_welcome(self):
        for status, reply in ((400, {"error": "not a name"}), (503, {"error": f"made-up refusal with {TOKEN}"}), (0, {}),
                              (200, {"connection_id": CONNECTION}), (200, {"connection_id": CONNECTION, "stored": False})):  # fmt: skip
            with self.subTest(status=status, reply=reply):
                self.setUp()
                self.name, self.name_reply = "Ada Lovelace", (status, reply)
                self.assertEqual(self.welcome(), 0)
                self.assertEqual(len(self.named()), 1)  # sent once, not again
                self.assertEqual(self.printed[-1], f"Account name: not stored (the dream endpoint replied {status})")
                self.assertFalse(any("Ada" in line for line in self.printed))
                self.assert_nothing_leaked()

    def test_no_name_is_read_or_stored_for_a_sign_in_that_did_not_end_signed_in_or_was_not_kept(self):
        self.name = "Ada Lovelace"
        self.signed = SignInResult("signin_rejected", rows(3, "signin_rejected"))
        self.assertEqual(self.welcome(), 1)
        self.assertEqual((self.name_reads, self.named()), ([], []))
        self.assertFalse(any(line.startswith("Account name") for line in self.printed))
        # Signed in, and the session could not be kept: the name was on the page, and it is not stored.
        self.setUp()
        self.name, self.keeps = "Ada Lovelace", False
        self.assertEqual(self.welcome(), 1)
        self.assertEqual(self.recorded()[0]["outcome"], "session_not_kept")
        self.assertEqual(self.named(), [])
        self.assertFalse(any(line.startswith("Account name") for line in self.printed))

    def test_a_sign_in_that_fails_keeps_nothing_and_is_recorded_once(self):
        for outcome in (*STOP_OUTCOMES, "signin_form_unclear", "signin_wrong_host",
                        "signin_not_confirmed", "signin_error"):  # fmt: skip
            self.setUp()
            self.signed = SignInResult(outcome, rows(3, outcome), "MadeUpError")
            self.assertEqual(self.welcome(), 1, outcome)
            self.assertNotIn("session kept", self.events, outcome)
            self.assertEqual(self.kept, [], outcome)
            self.assertEqual(self.events.count("sign-in"), 1, outcome)  # one pass, no second try
            self.assertEqual(len(self.recorded()), 1, outcome)
            self.assertEqual(self.recorded()[0]["outcome"], outcome)
            self.assertEqual(self.recorded()[0]["trace_steps"], rows(3, outcome))
            self.assertEqual(self.printed[0], f"Welcome sign-in: {SITE}, {outcome}, steps 3")
            self.assertEqual(self.printed[1], "Connection status: new")
            stopped = "The site is now stopped for this user. Only a founder clears a stop."
            self.assertEqual(stopped in self.printed, outcome in STOP_OUTCOMES, outcome)
            self.assert_nothing_leaked()

    def test_a_session_is_never_saved_with_a_page_of_the_site_open(self):
        for name, tab in (
            ("the tab did not move", FakeTab(self, moves=False)),
            ("moving the tab raised each time", FakeTab(self, raises=3)),
        ):
            self.setUp()
            tab.case, self.tab = self, tab
            self.assertEqual(self.welcome(), 1, name)
            self.assertNotIn("session kept", self.events, name)
            self.assertEqual(self.kept, [], name)
            self.assertEqual(self.recorded()[0]["outcome"], "session_not_kept", name)
            self.assert_nothing_leaked()
        # Another move was under way in the tab, and the browser broke this one off.
        self.setUp()
        self.tab = FakeTab(self, raises=2)
        self.assertEqual(self.welcome(), 0)
        self.assertEqual(self.recorded()[0]["outcome"], SIGNED_IN)
        self.assertEqual(self.events.count("tab sent to about:blank"), 3)
        # A second tab still on the site counts too.
        self.setUp()
        self.tab.context.pages.append(SimpleNamespace(url=f"https://{SITE_HOST}/"))
        self.assertEqual(self.welcome(), 1)
        self.assertEqual((self.kept, self.recorded()[0]["outcome"]), ([], "session_not_kept"))

    def test_the_tab_has_to_stay_blank_through_the_wait_before_the_save(self):
        """Step R. The browser writes a tab's new place into its profile a few seconds
        after the move. A tab that is back on the site after the wait is not saved."""
        self.on_wait = lambda: setattr(self.tab, "url", LOGIN.check_url)
        self.assertEqual(self.welcome(), 1)
        self.assertEqual(self.events.count(f"waited {SETTLE_SECONDS:g}"), 1)
        self.assertNotIn("session kept", self.events)
        self.assertEqual((self.kept, self.recorded()[0]["outcome"]), ([], "session_not_kept"))

    def test_the_waits_are_not_shortened_by_accident(self):
        """Step R. The first live run saved the session within about a second of moving
        the tab, and the dream after it was stopped. The waits are part of the fix."""
        self.assertGreaterEqual(SETTLE_SECONDS, 5)
        self.assertGreaterEqual(RESTORE_LOOKS, 3)
        self.assertGreaterEqual(RESTORE_LOOKS * RESTORE_LOOK_SECONDS, 5)

    def test_a_kept_session_that_would_reopen_the_site_is_not_called_kept(self):
        """Step R. The save restarts the browser with the tabs the profile now holds. If
        one of them shows a web page, a dream's browser would open the site before the
        page block is set: the outcome is session_not_kept."""
        site_page = f"https://{SITE_HOST}/account"
        for name, tabs, looks in (
            ("the tab came back on the site", [SimpleNamespace(url=site_page)], 0),
            ("a second tab is on the site",
             [SimpleNamespace(url="about:blank"), SimpleNamespace(url=site_page)], 0),
            ("the page turns up at the third look", [LateTab(site_page, after=2)], 2),
            ("the page turns up at the last look", [LateTab(site_page, after=RESTORE_LOOKS)],
             RESTORE_LOOKS),
        ):  # fmt: skip
            self.setUp()
            self.restored = tabs
            self.assertEqual(self.welcome(), 1, name)
            self.assertIn("session kept", self.events, name)  # Kernel did save it
            self.assertEqual(self.events.count("waited 1"), looks, name)  # no look after that
            self.assertEqual(self.recorded()[0]["outcome"], "session_not_kept", name)
            self.assertEqual(
                self.printed,
                [f"Welcome sign-in: {SITE}, session_not_kept, steps 5", "Connection status: new"],
                name,
            )
            self.assertEqual(self.events.count("sign-in"), 1, name)  # the login is typed once
            self.assert_nothing_leaked()

    def test_a_tab_that_is_gone_after_the_save_proves_nothing(self):
        """Step R, from Claude Code's review. A browser that drops the connection leaves a
        closed tab that still gives a blank address. It is not read as a blank start."""
        for name, tab, looks in (
            ("gone at the first look", GoneTab(), 0),
            ("gone at the third look", GoneTab(after=2), 2),
            ("gone at the last look", GoneTab(after=RESTORE_LOOKS), RESTORE_LOOKS),
        ):
            self.setUp()
            self.restored = [tab]
            self.assertEqual(self.welcome(), 1, name)
            self.assertEqual(self.events.count("waited 1"), looks, name)
            self.assertEqual(self.recorded()[0]["outcome"], "session_not_kept", name)
            self.assert_nothing_leaked()

    def test_a_browser_that_cannot_be_reached_after_the_save_is_not_called_kept(self):
        self.reconnects = False
        self.assertEqual(self.welcome(), 1)
        self.assertIn("session kept", self.events)
        self.assertEqual(self.recorded()[0]["outcome"], "session_not_kept")
        self.assertEqual(self.events[-2:], ["browser deleted", "result recorded"])

    def test_the_tabs_are_looked_at_only_after_a_save_kernel_confirmed(self):
        self.keeps = False
        self.assertEqual(self.welcome(), 1)
        self.assertEqual(self.events.count("playwright connected"), 1)
        self.assertNotIn("waited 1", self.events)

    def test_a_session_is_never_saved_for_a_connection_that_is_gone(self):
        """The user may delete everything while the sign-in runs. A session saved after
        that would stay at Kernel with no owner."""
        other = {**self.open_reply[1], "connection_id": "c" * 8, "profile_name": "persona-" + "9f" * 16}
        for name, reply in (
            ("the account is gone", (400, {"error": "made-up foreign key refusal"})),
            ("the backend does not answer", (503, {})),
            ("the connection is another one now", (200, other)),
            ("the reply names no profile", (200, {"connection_id": CONNECTION})),
        ):
            self.setUp()
            self.check_reply = reply
            self.assertEqual(self.welcome(), 1, name)
            self.assertEqual(self.kept, [], name)
            self.assertNotIn("session kept", self.events, name)
            self.assertLess(self.events.index("connection checked"), self.events.index("browser deleted"), name)
            self.assertEqual(self.recorded()[0]["outcome"], "session_not_kept", name)
            self.assert_nothing_leaked()

    def test_the_connection_is_checked_only_for_a_session_about_to_be_saved(self):
        self.signed = SignInResult("signin_rejected", rows(5, "signin_rejected"))
        self.assertEqual(self.welcome(), 1)
        self.assertNotIn("connection checked", self.events)
        self.setUp()
        self.tab = FakeTab(self, moves=False)
        self.assertEqual(self.welcome(), 1)
        self.assertNotIn("connection checked", self.events)

    def test_a_failed_sign_in_leaves_the_tab_where_it_is(self):
        self.signed = SignInResult("signin_rejected", rows(5, "signin_rejected"))
        self.assertEqual(self.welcome(), 1)
        self.assertNotIn("tab sent to about:blank", self.events)

    def test_a_blocked_sign_in_is_still_recorded_when_the_clean_up_fails(self):
        """A result that is lost loses its stop, and the login would be typed again."""
        for outcome in ("signin_rejected", "captcha"):
            for failing in ("the disconnect", "the browser's exit"):
                self.setUp()
                self.signed = SignInResult(outcome, rows(5, outcome))
                self.fails_on = failing
                self.assertEqual(self.welcome(), 1, (outcome, failing))
                self.assertEqual(len(self.recorded()), 1, (outcome, failing))
                self.assertEqual(self.recorded()[0]["outcome"], outcome)
                self.assertEqual(self.recorded()[0]["trace_steps"], rows(5, outcome))
                self.assertEqual(self.kept, [])
                self.assert_nothing_leaked()

    def test_a_good_sign_in_whose_clean_up_fails_is_never_called_kept_by_mistake(self):
        # The disconnect failed: the session is not saved, because the tab may still be open.
        self.fails_on = "the disconnect"
        self.assertEqual(self.welcome(), 1)
        self.assertEqual((self.kept, self.recorded()[0]["outcome"]), ([], "session_not_kept"))
        # The browser's exit failed after Kernel had confirmed the save: it is kept.
        self.setUp()
        self.fails_on = "the browser's exit"
        self.assertEqual(self.welcome(), 0)
        self.assertEqual(self.kept, [PROFILE])
        self.assertEqual(self.recorded()[0]["outcome"], "signed_in")
        # The exit failed and Kernel had not confirmed the save: not kept.
        self.setUp()
        self.fails_on, self.keeps = "the browser's exit", False
        self.assertEqual(self.welcome(), 1)
        self.assertEqual((self.kept, self.recorded()[0]["outcome"]), ([], "session_not_kept"))

    def test_an_error_before_anything_is_typed_is_raised_and_records_nothing(self):
        def raising(page, login, site_host, code_door=None):
            raise RuntimeError("made-up failure before the sign-in ended")

        with self.assertRaises(RuntimeError):
            run_welcome(
                CONFIG, self.store, self.logins, USER, SITE, browser=self.browser,
                page=self.page, signin=raising, new_run_id=lambda: RUN, out=self.printed.append,
            )  # fmt: skip
        self.assertEqual(self.recorded(), [])

    def test_a_session_kernel_did_not_keep_is_recorded_as_not_kept(self):
        self.keeps = False
        self.assertEqual(self.welcome(), 1)
        self.assertEqual(self.recorded()[0]["outcome"], "session_not_kept")
        self.assertEqual(self.recorded()[0]["trace_steps"], rows())
        self.assertEqual(self.printed[0], f"Welcome sign-in: {SITE}, session_not_kept, steps 5")
        self.assertEqual(self.events[-2:], ["browser deleted", "result recorded"])

    def test_a_browser_playwright_cannot_reach_types_nothing_marks_no_start_and_records_nothing(self):
        self.connects = False
        self.assertEqual(self.welcome(), 1)
        self.assertEqual(self.events, ["connection opened", "browser started", "browser deleted"])
        self.assertEqual((self.kept, self.recorded()), ([], []))
        self.assertEqual(self.printed, ["Stopped. Nothing was typed."])

    def test_a_pickups_welcome_names_its_claim_when_it_marks_the_start_and_a_founders_names_none(self):
        self.claim = "99999999-8888-4777-8666-555555555555"
        self.assertEqual(self.welcome(), 0)  # the made-up backend checks the body it gets
        self.assertIn({"op": "connection_signin_started", "connection_id": CONNECTION, "claim": self.claim}, self.calls)
        self.setUp()
        self.assertEqual(self.welcome(), 0)
        self.assertIn({"op": "connection_signin_started", "connection_id": CONNECTION}, self.calls)

    def test_a_pickups_welcome_whose_claim_is_no_longer_current_types_nothing(self):
        self.claim = "99999999-8888-4777-8666-555555555555"
        self.start_reply = (400, {"error": "this sign-in is no longer the one that was handed out"})
        self.assertEqual(self.welcome(), 1)
        self.assertNotIn("sign-in", self.events)
        self.assertEqual(self.recorded(), [])
        self.assertEqual(
            self.printed,
            ["The dream endpoint replied 400: this sign-in is no longer the one that was handed out", "Stopped. Nothing was typed."],
        )

    def test_a_mark_that_does_not_give_the_claim_back_is_no_mark_for_a_pickups_welcome(self):
        """An endpoint that does not pass the claim on would mark a founder's pass."""
        for name, echo in (("no claim in the reply", None), ("null", lambda claim: None), ("another", lambda claim: CONNECTION)):
            with self.subTest(name):
                self.setUp()
                self.claim = "99999999-8888-4777-8666-555555555555"
                self.echo = echo
                self.assertEqual(self.welcome(), 1)
                self.assertNotIn("sign-in", self.events)
                self.assertEqual(self.recorded(), [])
                self.assertEqual(
                    self.printed,
                    ["The dream endpoint replied 200: the reply does not say the claim was checked", "Stopped. Nothing was typed."],
                )
        # A founder's welcome names none and needs none back.
        self.setUp()
        self.echo = None
        self.assertEqual(self.welcome(), 0)

    def test_a_start_the_backend_refuses_types_nothing_and_records_nothing(self):
        """Another welcome is at work on the connection, or the mark could not be made."""
        for status, reply in (
            (400, {"error": "a sign-in is already running for this connection"}),
            (400, {"error": "connection not found"}),
            (503, {"error": f"made-up refusal with {TOKEN}"}),
            (0, {}),
            (200, {"connection_id": CONNECTION}),  # a reply that does not say it started
            (200, {"connection_id": CONNECTION, "started": False}),
            (200, {"connection_id": CONNECTION, "started": "yes"}),
        ):
            with self.subTest(status=status, reply=reply):
                self.setUp()
                self.start_reply = (status, reply)
                self.assertEqual(self.welcome(), 1)
                self.assertEqual(
                    self.events,
                    ["connection opened", "browser started", "playwright connected", "start refused" if status != 200 else "start marked",
                     "playwright disconnected", "browser deleted"],
                )  # fmt: skip
                self.assertNotIn("sign-in", self.events)
                self.assertEqual((self.kept, self.recorded()), ([], []))
                self.assertEqual(self.printed[-1], "Stopped. Nothing was typed.")
                self.assertIn("The dream endpoint replied", self.printed[0])
                # Sent once: a mark that may have landed is not sent again.
                self.assertEqual(len([body for body in self.calls if body["op"] == "connection_signin_started"]), 1)
                self.assert_nothing_leaked()

    def test_a_connection_that_drops_after_the_start_is_a_sign_in_error(self):
        def dropping(page, login, site_host, code_door=None):
            self.events.append("sign-in")
            raise BrowserConnectError("The Kernel browser dropped the connection.")

        code = run_welcome(
            CONFIG, self.store, self.logins, USER, SITE, browser=self.browser, page=self.page,
            signin=dropping, new_run_id=lambda: RUN, out=self.printed.append, wait=self.wait,
        )  # fmt: skip
        self.assertEqual(code, 1)
        self.assertIn("start marked", self.events)
        self.assertEqual(self.recorded()[0]["outcome"], "signin_error")
        self.assertNotIn("trace_steps", self.recorded()[0])
        self.assertEqual(self.kept, [])

    def test_a_welcome_stopped_after_the_sign_in_ended_records_what_it_ended_with_and_then_stops(self):
        """The pickup's interrupt at the deadline: a block that is lost loses its stop."""
        for outcome in ("signin_rejected", "captcha", "signed_in"):
            with self.subTest(outcome=outcome):
                self.setUp()
                self.signed = SignInResult(outcome, rows(5, outcome) if outcome != "signed_in" else rows())

                def interrupted():
                    raise KeyboardInterrupt

                # Interrupted where the browser is closed, after the sign-in has ended.
                self.fails_on = "the browser's exit"
                real_browser = self.browser

                @contextlib.contextmanager
                def browser(*arguments):
                    try:
                        with real_browser(*arguments) as restricted:
                            yield restricted
                    except RuntimeError:
                        interrupted()

                with self.assertRaises(KeyboardInterrupt):
                    run_welcome(
                        CONFIG, self.store, self.logins, USER, SITE, browser=browser, page=self.page,
                        signin=self.signin, new_run_id=lambda: RUN, out=self.printed.append, wait=self.wait,
                        read_name=lambda page, site, site_host: "Ada Lovelace",
                    )  # fmt: skip
                self.assertEqual(len(self.recorded()), 1)
                self.assertEqual(self.recorded()[0]["outcome"], outcome)
                self.assertEqual(self.events[-1], "result recorded")
                self.assertEqual(self.named(), [])  # a welcome that is being stopped sends nothing more
                self.assert_nothing_leaked()

    def test_a_welcome_stopped_while_it_signs_in_records_nothing_and_the_start_mark_stays(self):
        def interrupted(page, login, site_host, code_door=None):
            self.events.append("sign-in")
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            run_welcome(
                CONFIG, self.store, self.logins, USER, SITE, browser=self.browser, page=self.page,
                signin=interrupted, new_run_id=lambda: RUN, out=self.printed.append, wait=self.wait,
            )  # fmt: skip
        self.assertEqual(self.recorded(), [])
        # The backend knows a welcome started: it closes the sign-in for good, and nobody is asked again.
        self.assertEqual([event for event in self.events if event.startswith("start")], ["start marked"])
        self.assertEqual(self.events[-2:], ["playwright disconnected", "browser deleted"])

    def test_a_refused_connection_opens_nothing(self):
        for status, reply in (
            (400, {"error": "this site is stopped"}),
            (400, {"error": "the site is not approved for a signed-in read"}),
            (401, {"error": f"invalid token {TOKEN}"}),
        ):
            self.setUp()
            self.open_reply = (status, reply)
            self.assertEqual(self.welcome(), 1)
            self.assertEqual(self.events, ["connection opened"])
            self.assertEqual(self.browser_calls, [])
            self.assertIn(f"The dream endpoint replied {status}", self.printed[0])
            self.assertEqual(self.printed[1], "Stopped. Nothing was opened.")
            self.assert_nothing_leaked()

    def test_a_reply_that_cannot_be_used_opens_nothing(self):
        good = self.open_reply[1]
        for name, changes in (
            ("no profile name", {"profile_name": None}),
            ("a name that is no profile name", {"profile_name": "my-profile"}),
            ("an upper-case name", {"profile_name": PROFILE.upper()}),
            ("no hosts", {"allowed_hosts": None}),
            ("a host list that covers everything", {"allowed_hosts": ["*.com"]}),
            ("an empty connection id", {"connection_id": ""}),
            ("a connection id that is not text", {"connection_id": 5}),
        ):
            self.setUp()
            self.open_reply = (200, {**good, **changes})
            self.assertEqual(self.welcome(), 1, name)
            self.assertEqual((self.events, self.browser_calls), (["connection opened"], []), name)
            self.assertEqual(
                self.printed, ["The reply to connection_open cannot be used. Stopped. Nothing was opened."]
            )

    def test_no_browser_when_no_login_is_saved(self):
        class Unreadable:
            def get(self, site):
                raise LoginStoreError(f"The stored login for {site} cannot be read.")

        for logins in (MemoryLoginStore(), Unreadable()):
            self.setUp()
            self.assertEqual(self.welcome(logins), 1)
            self.assertEqual((self.events, self.browser_calls), (["connection opened"], []))
            self.assertEqual(self.recorded(), [])
            self.assertEqual(
                self.printed,
                [f"No login is saved for {SITE}. A founder saves one with scripts/set_login.py."],
            )

    def test_a_browser_kernel_did_not_confirm_types_nothing_and_records_nothing(self):
        self.restricted, self.not_confirmed = False, "proxy (default)"
        self.assertEqual(self.welcome(), 1)
        self.assertEqual(self.events, ["connection opened"])
        self.assertEqual(self.recorded(), [])
        self.assertEqual(
            self.printed,
            ["Kernel did not confirm a browser restricted to the approved hosts.",
             "Kernel did not confirm: proxy (default)", "Stopped. Nothing was opened."],
        )  # fmt: skip

    def test_the_sign_in_is_given_a_door_to_the_code_the_user_types_into_the_app(self):
        self.asks_for_code = True
        self.assertEqual(self.welcome(), 0)
        self.assertEqual(self.taken, GIVEN)
        # Asked for, taken and closed, each for the welcome's own connection.
        self.assertEqual(
            [body for body in self.calls if body["op"].startswith("signin_code_")],
            [{"op": op, "connection_id": CONNECTION} for op in ("signin_code_want", "signin_code_take", "signin_code_close")],
        )
        # The code is in no line the welcome prints and in nothing it sends.
        self.assertNotIn(GIVEN, "\n".join(self.printed) + json.dumps(self.calls))

    def test_a_sign_in_that_meets_no_code_step_asks_the_backend_for_nothing(self):
        self.assertEqual(self.welcome(), 0)
        self.assertEqual([body for body in self.calls if body["op"].startswith("signin_code_")], [])
        # A site whose login is typed gets a browser with no screen, and nobody is let in.
        self.assertEqual(self.browser_asked, {})
        self.assertNotIn("person's sign-in", self.events)
        self.assertEqual([body for body in self.calls if body["op"].startswith("signin_view_")], [])

    def test_a_result_the_backend_refuses_is_said_plainly(self):
        self.signin_status = 400
        self.assertEqual(self.welcome(), 1)
        self.assertIn("The dream endpoint replied 400", self.printed[0])
        self.assertEqual(self.printed[1], "The sign-in ended signed_in and was not recorded.")

    def test_an_odd_status_in_the_reply_is_printed_as_unknown(self):
        def post(url, token, body):
            self.calls.append(body)
            if body["op"] == "connection_open":
                if len(self.calls) > 1:
                    self.events.append("connection checked")
                return self.open_reply[0], json.dumps(self.open_reply[1])
            if body["op"] == "connection_signin_started":
                return 200, json.dumps({"connection_id": CONNECTION, "started": True})
            return 200, json.dumps({"status": f"Signed In {MARKER}", "stopped": "yes"})

        self.store = DreamStore(dream_url(CONFIG.ingest_url), TOKEN, post=post)
        # A status that is not "signed_in" is not taken for one: the welcome goes by the reply.
        self.assertEqual(self.welcome(), 1)
        self.assertEqual(self.printed, [f"Welcome sign-in: {SITE}, unknown, steps 5", "Connection status: unknown"])


class NoLogins:
    def get(self, site):
        raise AssertionError("a login was read for a site out of the person's password file")


class OwnSiteWelcomeTest(WelcomeCase):
    """Step CI: a site out of the person's password file. Its key is its domain, and nothing
    about it is written down anywhere before the person hands over a login for it."""

    def setUp(self):
        super().setUp()
        self.open_reply = (200, {
            "connection_id": CONNECTION, "site": OWN, "profile_name": PROFILE,
            "status": "new", "allowed_hosts": [OWN, f"*.{OWN}"],
        })  # fmt: skip
        self.handed = (200, {"login": {"username": USERNAME, "password": MARKER, "address": f"https://www.{OWN}/login"}})

    @contextlib.contextmanager
    def fresh_browser(self, found=SIGNED_IN, healthy=True, blank=True, error=None):
        """The browser that looks at the session that was just kept, and what it finds."""
        first = OWN_PAGES[0]["address"]
        tab = SimpleNamespace(url="about:blank" if blank else first)
        blocked = SimpleNamespace(healthy=lambda: healthy, refused=[], refused_count=0)

        def look(page, address, host):
            self.events.append("kept session looked at")
            if error is not None:
                raise error
            return SignInResult(found)

        with (
            mock.patch("persona.profile_read.kernel_browser", return_value=contextlib.nullcontext("fresh")) as browser,
            mock.patch("persona.profile_read.page_guard", return_value=contextlib.nullcontext(blocked)) as block,
            mock.patch("persona.profile_read.open_page", return_value=contextlib.nullcontext(tab)),
            mock.patch("persona.profile_read.check_session", side_effect=look) as check,
        ):
            yield
        # As restricted as a dream's browser, with the page block on and one look.
        browser.assert_called_once_with(CONFIG.kernel_api_key, OWN_HOSTS, PROFILE)
        block.assert_called_once_with("fresh")
        self.assertEqual(check.call_args_list, [mock.call(tab, first, f"www.{OWN}")] if blank else [])

    def own_welcome(self) -> int:
        """A welcome that never comes to the look in the fresh browser."""
        return self.welcome(NoLogins(), OWN)

    def person_welcome(self, **found) -> int:
        with self.fresh_browser(**found):
            return self.own_welcome()

    def test_the_login_from_the_file_signs_in_the_pages_are_found_and_the_session_is_kept(self):
        self.assertEqual(self.person_welcome(), 0)
        self.assertEqual(
            self.events,
            ["connection opened", "browser started", "playwright connected", "start marked", "agent",
             "pages stored", "tab sent to about:blank",
             f"waited {SETTLE_SECONDS:g}", "playwright disconnected", "connection checked", "session kept",
             "playwright connected", *["waited 1"] * RESTORE_LOOKS, "playwright disconnected", "browser deleted",
             "kept session looked at", "result recorded"],
        )  # fmt: skip
        # The browser has a screen. The login went to the sign-in, with the address it was
        # saved on, and none was read from this machine.
        self.assertEqual((self.browser_calls, self.browser_asked), ([(KEY, [OWN, f"*.{OWN}"])], {"shown": True}))
        address = f"https://www.{OWN}/login"
        self.assertEqual(self.visits, [(address, Login(USERNAME, MARKER, address, f"https://{OWN}/"))])
        self.assertEqual([body["op"] for body in self.calls].count("signin_login_take"), 1)
        self.assertEqual(self.kept, [PROFILE])
        (recorded,) = self.recorded()
        self.assertEqual(recorded["outcome"], "signed_in")
        self.assertEqual([row["tool"] for row in recorded["trace_steps"]], ["login", "read_page"])
        self.assertIn("Pages found: 2", self.printed)

    def test_the_kept_session_is_looked_at_in_the_kind_of_browser_a_dream_reads_with(self):
        asked = []

        def kept_browser(key, hosts, name):
            asked.append((hosts, name))
            return contextlib.nullcontext("another kind")

        blocked = SimpleNamespace(healthy=lambda: True, refused=[], refused_count=0)
        with (
            mock.patch("persona.profile_read.kernel_browser", side_effect=AssertionError("Kernel was asked")),
            mock.patch("persona.profile_read.page_guard", return_value=contextlib.nullcontext(blocked)) as block,
            mock.patch("persona.profile_read.open_page", return_value=contextlib.nullcontext(SimpleNamespace(url="about:blank"))),
            mock.patch("persona.profile_read.check_session", return_value=SignInResult(SIGNED_IN)),
        ):
            self.assertEqual(self.welcome(NoLogins(), OWN, kept_browser=kept_browser), 0)
        self.assertEqual(asked, [(OWN_HOSTS, PROFILE)])
        block.assert_called_once_with("another kind")

    def test_what_only_the_person_can_answer_is_shown_to_them_and_the_agent_goes_on_after_it(self):
        for needs in ("puzzle", "phone_code", "question"):
            with self.subTest(needs=needs):
                self.setUp()
                self.visited.insert(0, Visited(needs, steps=agent_rows()))
                self.assertEqual(self.person_welcome(), 0)
                self.assertEqual([event for event in self.events if "agent" in event or "person" in event], ["agent", "person's sign-in", "agent"])
                # The login was typed on the first visit. The second is given none.
                self.assertEqual([login is None for _, login in self.visits], [False, True])
                (recorded,) = self.recorded()
                self.assertEqual([row["step"] for row in recorded["trace_steps"]], list(range(1, 10)))
        # Back from the page, and the site still asks for a sign-in.
        self.setUp()
        self.visited = [Visited("puzzle"), Visited("question")]
        self.assertEqual(self.own_welcome(), 1)
        self.assertEqual([body["outcome"] for body in self.recorded()], ["user_signin_not_confirmed"])

    def test_alone_nobody_is_shown_the_page_or_waited_for(self):
        for needs in ("puzzle", "phone_code", "question"):
            with self.subTest(needs=needs):
                self.setUp()
                self.visited.insert(0, Visited(needs, steps=agent_rows()))
                self.assertEqual(self.welcome(NoLogins(), OWN, alone=True), 1)
                self.assertEqual([event for event in self.events if "agent" in event or "person" in event], ["agent"])
                (recorded,) = self.recorded()
                self.assertEqual(recorded["outcome"], "person_needed")
                self.assertEqual([row["tool"] for row in recorded["trace_steps"]], [row["tool"] for row in agent_rows()])
                self.assertFalse([body for body in self.calls if body["op"].startswith("signin_view_")])
                self.assertEqual(self.kept, [])
        # What the agent can do without them it does, and a site it cannot get into ends as ever.
        self.setUp()
        with self.fresh_browser():
            self.assertEqual(self.welcome(NoLogins(), OWN, alone=True), 0)
        self.setUp()
        self.visited.insert(0, Visited("http_403"))
        self.assertEqual(self.welcome(NoLogins(), OWN, alone=True), 1)
        self.assertEqual([body["outcome"] for body in self.recorded()], ["http_403"])

    def test_the_address_of_the_browser_goes_to_the_backend_and_nowhere_else(self):
        self.visited.insert(0, Visited("puzzle"))
        self.assertEqual(self.person_welcome(), 0)
        self.assertIs(self.person_done, True)
        self.assertEqual(
            [body["op"] for body in self.calls if body["op"].startswith("signin_view_")],
            ["signin_view_put", "signin_view_done", "signin_view_close"],
        )
        self.assertNotIn("FAKE-VIEW-TOKEN", "\n".join(self.printed))
        others = [body for body in self.calls if body["op"] != "signin_view_put"]
        self.assertNotIn("FAKE-VIEW-TOKEN", json.dumps(others))

    def test_with_no_login_handed_over_the_person_signs_in_from_the_front_door(self):
        # Also with a backend that cannot be asked, or a reply that is no login.
        for reply in (
            (200, {"login": None}),
            (400, {"error": "unknown op"}),
            (200, {"login": {"username": USERNAME}}),
            (200, {"login": MARKER}),
            (200, {}),
        ):
            with self.subTest(reply=reply):
                self.setUp()
                self.handed = reply
                self.assertEqual(self.person_welcome(), 0)
                self.assertEqual(self.visits, [(f"https://{OWN}/", None)])
                self.assertLess(self.events.index("person's sign-in"), self.events.index("agent"))

    def test_the_agent_starts_at_the_saved_address_only_when_that_signs_people_in(self):
        front = f"https://{OWN}/"
        for address, start in (
            (None, front),
            (f"https://www.{OWN}/", f"https://www.{OWN}/"),
            (f"https://www.{OWN}/my/address-book", f"https://www.{OWN}/"),  # where the browser happened to save it
            (f"https://school.{OWN}/register", f"https://school.{OWN}/"),  # a login that is good on that host only
            (f"https://id.{OWN}/", f"https://id.{OWN}/"),
            (f"https://www.{OWN}/account/sign-in", f"https://www.{OWN}/account/sign-in"),
        ):
            with self.subTest(address=address):
                self.setUp()
                self.handed = (200, {"login": {"username": USERNAME, "password": MARKER, "address": address}})
                self.assertEqual(self.person_welcome(), 0)
                self.assertEqual(self.visits, [(start, Login(USERNAME, MARKER, address or front, front))])

    def test_without_pages_nothing_of_the_sign_in_is_kept(self):
        for ended in (
            "no_history_found", "find_call_failed", "page_block_lost", "user_signin_not_confirmed", "user_signin_not_finished",
            "http_403", "captcha",  # the site refused: this stops it for the person
        ):  # fmt: skip
            with self.subTest(ended=ended):
                self.setUp()
                self.visited = [Visited(ended, steps=agent_rows())]
                self.assertEqual(self.own_welcome(), 1)
                self.assertEqual(self.kept, [])
                self.assertEqual([body["outcome"] for body in self.recorded()], [ended])
                self.assertNotIn("person's sign-in", self.events)  # nothing there is theirs to answer
                self.assertNotIn("connection_pages_put", [body["op"] for body in self.calls])

    def test_pages_the_backend_does_not_take_are_no_sign_in(self):
        self.pages_status = 400
        self.assertEqual(self.own_welcome(), 1)
        self.assertEqual(self.kept, [])
        self.assertEqual([body["outcome"] for body in self.recorded()], ["pages_not_stored"])
        self.assertIn("The pages were not taken (the dream endpoint replied 400).", self.printed)

    def test_a_welcome_with_no_agent_opens_nothing(self):
        self.agent = None
        self.assertEqual(self.own_welcome(), 1)
        self.assertEqual(self.events, ["connection opened"])

    def test_only_the_sites_cookies_are_kept(self):
        """The person's browser has no host list, so other hosts leave cookies in it."""
        site = [
            {"name": "s", "domain": f".{OWN}"},
            {"name": "s", "domain": OWN},
            {"name": "s", "domain": f"api.{OWN}"},
        ]
        others = [
            {"name": "s", "domain": ".ads.example"},
            {"name": "s", "domain": ".ads.example", "partitionKey": {"topLevelSite": "made-up"}},
            {"name": "s", "domain": f"not{OWN}"},
        ]
        self.tab.cookies, self.tab.late = [*others, *site], [{"name": "late", "domain": ".ads.example"}]
        self.assertEqual(self.person_welcome(), 0)
        self.assertEqual(self.tab.cookies, site)
        self.assertLess(self.events.index("tab sent to about:blank"), self.events.index("cookie deleted"))
        self.assertLess(self.events.index("cookie deleted"), self.events.index("session kept"))

        # A browser that keeps such a cookie all the same has its session thrown away.
        self.setUp()
        self.tab.cookies, self.tab.deletes = [*others, *site], False
        self.assertEqual(self.own_welcome(), 1)
        self.assertEqual(self.kept, [])
        self.assertEqual([body["outcome"] for body in self.recorded()], ["session_not_kept"])

    def test_a_cookie_is_the_sites_when_an_approved_host_would_be_sent_it(self):
        for domain, hosts, expected in (
            ("www.shop.example", ["www.shop.example"], True),
            (".shop.example", ["www.shop.example"], True),
            ("api.shop.example", ["www.shop.example"], False),
            ("api.shop.example", ["*.shop.example"], True),
            (".shop.example", ["*.shop.example"], True),
            ("workshop.example", ["*.shop.example"], False),
            ("hop.example", ["www.shop.example"], False),
        ):
            self.assertIs(_of_site(domain, hosts), expected, (domain, hosts))

    def test_a_kept_session_that_does_not_work_is_found_before_it_is_called_signed_in(self):
        for found, expected in (
            ({"found": "session_not_signed_in"}, "session_not_kept"),
            ({"blank": False}, "session_not_kept"),
            ({"found": "http_403"}, "http_403"),
            ({"found": "captcha", "healthy": False}, "captcha"),
        ):
            with self.subTest(**found):
                self.setUp()
                self.assertEqual(self.person_welcome(**found), 1)
                self.assertEqual([body["outcome"] for body in self.recorded()], [expected])
                self.assertEqual(self.events.count("agent"), 1)  # never a second pass

    def test_a_browser_that_could_not_look_does_not_undo_the_sign_in(self):
        for found, said in (
            ({"found": "session_error"}, "session_error"),
            ({"healthy": False}, "page_block_lost"),
            ({"error": RuntimeError(MARKER)}, "session_error"),
        ):
            with self.subTest(said=said):
                self.setUp()
                self.assertEqual(self.person_welcome(**found), 0)
                self.assertEqual([body["outcome"] for body in self.recorded()], [SIGNED_IN])
                self.assertIn(f"Kept session check: {said}", self.printed)
                self.assertNotIn(MARKER, "\n".join(self.printed))

    def test_a_welcome_stopped_while_it_looks_records_the_sign_in_first(self):
        with self.assertRaises(KeyboardInterrupt):
            self.person_welcome(error=KeyboardInterrupt())
        self.assertEqual([body["outcome"] for body in self.recorded()], [SIGNED_IN])

    def test_a_person_who_did_not_sign_in_has_nothing_looked_for_and_nothing_kept(self):
        for outcome in ("user_signin_not_finished", "signin_view_failed", "user_signin_error"):
            self.setUp()
            self.handed = (200, {"login": None})
            self.signed = SimpleNamespace(outcome=outcome, steps=[])
            self.assertEqual(self.own_welcome(), 1, outcome)
            self.assertEqual(self.kept, [], outcome)
            self.assertEqual(self.visits, [], outcome)
            self.assertEqual([body["outcome"] for body in self.recorded()], [outcome], outcome)

    def test_a_connection_that_drops_while_the_person_signs_in_is_theirs_to_ask_again(self):
        def dropping(page, front, view, hosts):
            raise BrowserConnectError("Could not connect to the Kernel browser.")

        self.handed = (200, {"login": None})
        self.person_signin = dropping
        self.assertEqual(self.own_welcome(), 1)
        self.assertEqual([body["outcome"] for body in self.recorded()], ["user_signin_error"])


class ConnectionOpsTest(unittest.TestCase):
    def store(self, status: int, reply: object) -> tuple[DreamStore, list[dict]]:
        calls: list[dict] = []

        def post(url, token, body):
            calls.append(body)
            return status, reply if isinstance(reply, str) else json.dumps(reply)

        return DreamStore("https://backend.invalid/functions/v1/dream", TOKEN, post=post), calls

    def test_connection_open_sends_the_user_and_the_site(self):
        store, calls = self.store(200, {"connection_id": CONNECTION, "profile_name": PROFILE})
        self.assertEqual(store.connection_open(USER, SITE)["profile_name"], PROFILE)
        self.assertEqual(calls, [{"op": "connection_open", "user_id": USER, "site": SITE}])

    def test_no_error_about_a_handed_over_login_holds_it(self):
        for reply in ('{"login": "' + MARKER, json.dumps([MARKER]), json.dumps({"given": MARKER})):
            store = DreamStore("https://backend.invalid", TOKEN, post=lambda *_, reply=reply: (200, reply))
            with self.assertRaises(DreamStoreError) as caught:
                store.signin_login_take(CONNECTION)
            self.assertNotIn(MARKER, str(caught.exception))

    def test_signin_code_take_gives_the_code_or_none_and_no_error_holds_one(self):
        store, calls = self.store(200, {"code": GIVEN})
        self.assertEqual(store.signin_code_take(CONNECTION), GIVEN)
        self.assertEqual(calls, [{"op": "signin_code_take", "connection_id": CONNECTION}])
        for reply in ({"code": None}, {"code": 482913}):
            self.assertIsNone(self.store(200, reply)[0].signin_code_take(CONNECTION))
        for status, reply in ((200, {}), (400, {"error": "op must be one of open"})):
            with self.assertRaises(DreamStoreError) as raised:
                self.store(status, reply)[0].signin_code_take(CONNECTION)
            self.assertNotIn(GIVEN, str(raised.exception))

    def test_the_address_of_a_shown_browser_is_put_asked_about_and_closed_for_one_connection(self):
        store, calls = self.store(200, {"put": True})
        store.signin_view_put(CONNECTION, VIEW_URL)
        self.assertEqual(calls, [{"op": "signin_view_put", "connection_id": CONNECTION, "url": VIEW_URL}])
        # A reply that does not say the address was taken is no put, and no error holds the address.
        for status, reply in ((200, {"put": False}), (200, {}), (400, {"error": "this sign-in has shown its page already"})):
            with self.assertRaises(DreamStoreError) as raised:
                self.store(status, reply)[0].signin_view_put(CONNECTION, VIEW_URL)
            self.assertNotIn("FAKE-VIEW-TOKEN", str(raised.exception))
        store, calls = self.store(200, {"done": True})
        self.assertIs(store.signin_view_done(CONNECTION), True)
        self.assertEqual(calls, [{"op": "signin_view_done", "connection_id": CONNECTION}])
        for reply in ({"done": False}, {"done": "yes"}, {"done": 1}):
            self.assertIs(self.store(200, reply)[0].signin_view_done(CONNECTION), False)
        store, calls = self.store(200, {"closed": True})
        store.signin_view_close(CONNECTION)
        self.assertEqual(calls, [{"op": "signin_view_close", "connection_id": CONNECTION}])

    def test_the_code_step_is_asked_for_and_closed_for_one_connection(self):
        store, calls = self.store(200, {"wanted": True})
        store.signin_code_want(CONNECTION)
        self.assertEqual(calls, [{"op": "signin_code_want", "connection_id": CONNECTION}])
        # A reply that does not say the ask was taken is no ask: the app would show no box.
        for status, reply in ((200, {"wanted": False}), (200, {}), (400, {"error": "this sign-in has asked for its code already"})):
            with self.assertRaises(DreamStoreError):
                self.store(status, reply)[0].signin_code_want(CONNECTION)
        store, calls = self.store(200, {"closed": True})
        store.signin_code_close(CONNECTION)
        self.assertEqual(calls, [{"op": "signin_code_close", "connection_id": CONNECTION}])

    def test_connection_signin_leaves_out_an_empty_trace(self):
        store, calls = self.store(200, {"status": "new", "stopped": False})
        store.connection_signin(CONNECTION, RUN, "signin_error", [])
        self.assertNotIn("trace_steps", calls[0])
        store.connection_signin(CONNECTION, RUN, "signed_in", rows())
        self.assertEqual(calls[1]["trace_steps"], rows())

    def test_a_reply_without_the_needed_key_is_an_error_with_no_token(self):
        for reply in ({}, [], "not json", {"jobs": []}):
            store, _ = self.store(200, reply)
            with self.assertRaises(DreamStoreError) as raised:
                store.connection_open(USER, SITE)
            self.assertNotIn(TOKEN, str(raised.exception))
            with self.assertRaises(DreamStoreError):
                store.connection_signin(CONNECTION, RUN, "signed_in")

    def test_a_refusal_carries_the_backends_words_without_the_token(self):
        store, _ = self.store(400, {"error": f"this site is stopped {TOKEN}"})
        with self.assertRaises(DreamStoreError) as raised:
            store.connection_open(USER, SITE)
        self.assertEqual(raised.exception.status, 400)
        self.assertIn("this site is stopped", raised.exception.text)
        self.assertNotIn(TOKEN, str(raised.exception))

    def test_a_result_is_tried_three_times_and_opening_a_connection_once(self):
        calls: list[dict] = []
        waits: list[float] = []

        def post(url, token, body):
            calls.append(body)
            raise httpx.ConnectError("made-up connection failure")

        store = DreamStore(
            "https://backend.invalid/functions/v1/dream", TOKEN, post=post, sleep=waits.append
        )
        with self.assertRaises(DreamStoreError):
            store.connection_signin(CONNECTION, RUN, "signin_rejected")
        self.assertEqual((len(calls), len(waits)), (3, 2))
        self.assertEqual(len({json.dumps(call, sort_keys=True) for call in calls}), 1)  # the same run_id
        calls.clear()
        with self.assertRaises(DreamStoreError):
            store.connection_open(USER, SITE)
        self.assertEqual(len(calls), 1)

    def test_a_result_that_gets_through_on_the_second_try_is_recorded(self):
        answers = [(503, "{}"), (200, json.dumps({"status": "new", "stopped": True}))]
        store = DreamStore(
            "https://backend.invalid/functions/v1/dream", TOKEN,
            post=lambda url, token, body: answers.pop(0), sleep=lambda seconds: None,
        )  # fmt: skip
        self.assertEqual(store.connection_signin(CONNECTION, RUN, "captcha")["stopped"], True)
        self.assertEqual(answers, [])


class Capture(io.StringIO):
    def reconfigure(self, **kwargs):  # the scripts call this on the real streams
        pass


class WelcomeScriptTest(WelcomeCase):
    def for_welcome(self, config, user, address):
        self.assertEqual((config, user, address, self.calls), (CONFIG, USER, SITES[SITE], []))  # before the sign-in
        self.looks: list[str] = []
        return lambda host: self.looks.append(host) or "554433"

    def main(self, *arguments: str) -> tuple[int, str]:
        printed = Capture()
        self.alone: list[bool] = []
        with (
            mock.patch.object(welcome_script, "load_config", lambda: CONFIG),
            mock.patch.object(welcome_script, "DreamStore", lambda url, token: self.store),
            mock.patch.object(welcome_script, "machine_logins", lambda environ, take=False: self.logins),
            mock.patch.object(
                welcome_script,
                "run_welcome",
                lambda config, store, logins, user, site, claim=None, mail_code=None, agent=None, browser=None, kept_browser=None, alone=False: self.alone.append(alone)
                or run_welcome(
                    config, store, logins, user, site, browser=self.browser, page=self.page,
                    signin=self.signin, new_run_id=lambda: RUN, wait=self.wait, claim=claim, mail_code=mail_code, agent=agent,
                ),
            ),
            mock.patch.object(welcome_script, "for_welcome", self.for_welcome),
            contextlib.redirect_stdout(printed),
            contextlib.redirect_stderr(printed),
        ):
            try:
                code = welcome_script.main(list(arguments))
            except SystemExit as stop:
                code = stop.code
        self.printed.append(printed.getvalue())
        return code, printed.getvalue()

    def test_the_script_runs_one_welcome_and_prints_counts_and_fixed_words_only(self):
        code, text = self.main("--user", USER, "--site", SITE)
        self.assertEqual(code, 0)
        self.assertEqual(
            text.splitlines(),
            # The made-up tab shows no name where the real reader looks for one.
            [f"Welcome sign-in: {SITE}, signed_in, steps 5", "Connection status: signed_in", "Account name: not read"],
        )
        self.assertEqual(self.alone, [False])

    def test_a_pickup_can_say_that_nobody_is_waited_for(self):
        self.main("--user", USER, "--site", SITE, "--alone")
        self.assertEqual(self.alone, [True])
        self.assertEqual(self.kept, [PROFILE])

    def test_a_mailed_code_is_looked_for_only_when_the_site_asks_and_is_never_printed(self):
        self.main("--user", USER, "--site", SITE)
        self.assertEqual(self.looks, [])
        self.setUp()
        self.asks_for_code, self.given = True, None
        _, text = self.main("--user", USER, "--site", SITE)
        self.assertEqual((self.taken, self.looks), ("554433", [SITE_HOST]))
        self.assertNotIn("554433", text + json.dumps(self.calls))

    def test_a_user_that_is_no_uuid_and_an_unknown_site_are_refused(self):
        for arguments in (("--user", "someone", "--site", SITE), ("--user", USER, "--site", "amazon")):
            code, _ = self.main(*arguments)
            self.assertEqual(code, 2)
            self.assertEqual(self.calls, [])

    def test_the_script_takes_no_login_on_the_command_line(self):
        source = (SCRIPTS / "welcome.py").read_text(encoding="utf-8")
        for word in ("getpass", "input(", "--password", "--username"):
            self.assertNotIn(word, source)


if __name__ == "__main__":
    unittest.main()
