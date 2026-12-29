"""Step E: sign-in by code. No browser and no network: a fake page records what is typed."""

import contextlib
import importlib.util
import io
import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from persona import signin
from persona.config import Config
from persona.guards import REASON_CODES
from persona.login_store import SERVICE, KeyringLoginStore, Login, LoginStoreError, MemoryLoginStore
from persona.signin import NOT_SIGNED_IN, SIGNED_IN, check_session, sign_in, user_sign_in, web_page_open

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


set_login_script = load_script("set_login")

MARKER = "PASSWORD-MARKER-7f3a"
SITE = "practicesoftwaretesting"
HOST = "practicesoftwaretesting.com"
OTHER = "https://other.example.com"
SIGNIN_URL = f"https://{HOST}/auth/login"
CHECK_URL = f"https://{HOST}/account"
LOGIN = Login("someone@example.com", MARKER, SIGNIN_URL, CHECK_URL)
CONFIG = Config(
    tinfoil_api_key="made-up", kernel_api_key="made-up",
    ingest_url="https://x.example.co/functions/v1/ingest", ingest_token="made-up-token",
)  # fmt: skip
TOOLS = [
    "signin_open", "signin_fill_username", "signin_fill_password", "signin_submit",
    "signin_check",
]  # fmt: skip

WAYS_URL = f"https://{HOST}/login/ways"
EMAIL = {"type": "email", "name": "email", "id": "email"}
PASSWORD = {"type": "password", "name": "password", "id": "password"}
CODE = {"type": "text", "name": "otp", "id": "totp", "autocomplete": "one-time-code"}


def screen(url, *fields, status=200, captcha=False, document=None, moving=False, password_way=None):
    """`document` is the address of the fields' own document, when it is not the page's.
    A `moving` screen is a page on its way to another: it cannot be looked at.
    `password_way` is the screen that shows once the page's one way to sign in with the
    password is ticked: a page that asks how to sign in (step BP)."""
    return SimpleNamespace(
        url=url, fields=[dict(item) for item in fields], status=status, captcha=captcha,
        document=document or url, moving=moving, password_way=password_way,
    )  # fmt: skip


_CODE_KINDS = r"(otp|verification|verify|sms|mfa|email|auth|two[-_]?factor|2fa|tfa)"
_EXACT_CODE_NAME = re.compile(
    rf"^(otp|totp|code|passcode|one[-_]?time[-_]?(pass)?code|{_CODE_KINDS}[-_]?(pass)?code)$", re.I
)


def code_field_kind(item: dict) -> int:
    """What signin._CODE_FIELDS_JS answers for a field: 2, 1 or 0."""
    names = [item.get("name") or "", item.get("id") or ""]
    named = "one-time-code" in item.get("autocomplete", "").lower().split() or any(
        _EXACT_CODE_NAME.match(name) for name in names
    )
    if named and item["type"] in ("text", "tel", "number", ""):
        return 2
    loose = any(word in name.lower() for name in names for word in ("otp", "code", "verification"))
    return 1 if named or loose else 0


class FakeHandle:
    """A field's element handle. It belongs to the screen it was taken from."""

    def __init__(self, page, item):
        self.page, self.item, self.screen = page, item, page.screen

    def _still_here(self):
        if self.page.screen is not self.screen:
            raise RuntimeError("Execution context was destroyed")

    def evaluate(self, script, arguments):
        if script != signin._TYPE_JS:
            raise AssertionError("a script the filler does not own")
        value, host, port = arguments
        if self.page.raise_on_type == self.item["type"]:
            # A browser error quotes what was being typed.
            raise RuntimeError(f'evaluate("{value}") failed')
        self._still_here()
        here = urlsplit(self.screen.document)
        here_port = "" if here.port in (None, 443) else str(here.port)
        if here.scheme != "https" or here.hostname != host or here_port != port:
            return "wrong_host"
        if self.item.get("disabled") or self.item.get("readonly"):
            return "not_editable"
        self.page.typed.append((here.hostname, self.item["type"], value))
        return "typed"

    def press(self, key):
        self._still_here()
        self.page.pressed.append((self.screen.fields.index(self.item), key))
        self.page.screen = self.page.after_enter.pop(0)
        self.page.waits = []
        self.page.entered = FakePage.clock


class FakeLocator:
    def __init__(self, page, selector, only_first=False, index=None):
        self.page, self.selector, self.only_first, self.index = page, selector, only_first, index

    @property
    def first(self):
        return FakeLocator(self.page, self.selector, only_first=True)

    def nth(self, index):
        return FakeLocator(self.page, self.selector, index=index)

    def _matches(self):
        if self.page.screen.moving:
            raise PlaywrightError("Execution context was destroyed")
        fields = self.page.screen.fields
        if self.selector == signin.PASSWORD_FIELD:
            found = [item for item in fields if item["type"] == "password"]
        elif self.selector == signin.TEXT_FIELD:
            found = [item for item in fields if item["type"] in ("text", "email")]
        elif self.selector == signin.SIGNIN_FIELDS:
            found = [item for item in fields if item["type"] in ("text", "email", "password")]
        elif self.selector == signin.VISIBLE_INPUTS:
            found = list(fields)
        elif self.selector == signin.CAPTCHA_FRAME:
            found = [{"type": "frame"}] if self.page.screen.captcha else []
        else:
            raise AssertionError(f"a selector the filler does not own: {self.selector}")
        if self.index is not None:
            return found[self.index : self.index + 1]
        return found[:1] if self.only_first else found

    def _one(self):
        found = self._matches()
        if len(found) != 1:
            raise RuntimeError("strict mode violation")
        return found[0]

    def count(self):
        return len(self._matches())

    def wait_for(self, state, timeout):
        if not self._matches():
            raise PlaywrightTimeout("Timeout exceeded.")

    def evaluate_all(self, script):
        found = self._matches()
        if script == signin._FIELD_TYPES_JS:
            return [item["type"] for item in found]
        if script == signin._CODE_FIELDS_JS:
            return [code_field_kind(item) for item in found]
        raise AssertionError("a script the filler does not own")

    def element_handle(self):
        handle = FakeHandle(self.page, self._one())
        moved = self.page.move_after_handle.get(handle.item["type"])
        if moved is not None:
            self.page.screen = moved  # the page moves once the handle is taken
        return handle


class FakePage:
    """`routes` maps an address to the screen that loads. `after_enter` lists the screens
    that follow each press of Enter, in order. `move_after_handle` maps a field type to
    the screen the page moves to once that field's handle is taken. `late` lists the
    screens the page turns into by itself, each with the milliseconds after the last Enter.
    `look_ms` is how long the browser takes to answer one question about the page.

    No test sleeps. The fake pages share one clock, in milliseconds: a wait and a slow
    look move it on, and the filler's wait reads it (see setUpModule). `waits` holds every
    wait since the last Enter, and `entered` the clock at that Enter."""

    clock = 0

    def __init__(
        self, routes, after_enter=(), raise_on_type="", move_after_handle=None, late=(),
        look_ms=0,
    ):  # fmt: skip
        self.routes = routes
        self.after_enter = list(after_enter)
        self.late = list(late)
        self.look_ms = look_ms
        self.waits: list[int] = []
        self.entered = 0
        self.raise_on_type = raise_on_type
        self.move_after_handle = move_after_handle or {}
        self.screen = screen("about:blank")
        self.opened: list[str] = []
        self.typed: list[tuple] = []
        self.pressed: list[tuple] = []
        self.chosen: list[str] = []

    @property
    def url(self):
        return self.screen.url

    def goto(self, address):
        self.opened.append(address)
        self.screen = self.routes[address]
        return SimpleNamespace(status=self.screen.status)

    def locator(self, selector):
        FakePage.clock += self.look_ms
        return FakeLocator(self, selector)

    def evaluate(self, script, arguments):
        if script != signin._CHOOSE_PASSWORD_JS:
            raise AssertionError("a script the filler does not own")
        host, port = arguments
        here = urlsplit(self.screen.document)
        here_port = "" if here.port in (None, 443) else str(here.port)
        if here.scheme != "https" or here.hostname != host or here_port != port:
            return "wrong_host"
        self.chosen.append(self.screen.url)
        if self.screen.password_way is None:
            return "none"
        self.screen = self.screen.password_way  # the tick shows the password field
        return "chosen"

    def wait_for_timeout(self, milliseconds):
        self.waits.append(milliseconds)
        FakePage.clock += milliseconds
        while self.late and self.late[0][0] <= FakePage.clock - self.entered:
            self.screen = self.late.pop(0)[1]

    def wait_for_load_state(self, state, timeout):
        pass


def setUpModule():
    patch = mock.patch.object(signin, "_now_ms", lambda: FakePage.clock)
    patch.start()
    unittest.addModuleCleanup(patch.stop)


def account():
    return screen(CHECK_URL)


def still_shown():
    """The sign-in form as it stands while the site has not answered yet."""
    return screen(SIGNIN_URL, EMAIL, PASSWORD)


def one_step(**changes):
    values = {
        "routes": {SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD), CHECK_URL: account()},
        "after_enter": [account()],
    }
    values.update(changes)
    return FakePage(**values)


# Every case of the brief, by name: the page, the outcome, and how many rows it leaves.
CASES = {
    "one step": (one_step, SIGNED_IN, 5),
    "two steps": (
        lambda: FakePage(
            {SIGNIN_URL: screen(SIGNIN_URL, EMAIL), CHECK_URL: account()},
            [screen(SIGNIN_URL, PASSWORD), account()],
        ),
        SIGNED_IN,
        5,
    ),
    "a page that asks how to sign in": (
        lambda: FakePage(
            {SIGNIN_URL: screen(SIGNIN_URL, EMAIL), CHECK_URL: account()},
            [screen(WAYS_URL, CODE, password_way=screen(WAYS_URL, PASSWORD)), account()],
        ),
        SIGNED_IN,
        5,
    ),
    "a page that asks how to sign in, with no way by password": (
        lambda: FakePage({SIGNIN_URL: screen(SIGNIN_URL, EMAIL)}, [screen(WAYS_URL, CODE)]),
        "signin_form_unclear",
        3,
    ),
    "a page that asks how to sign in, on another host": (
        lambda: FakePage(
            {SIGNIN_URL: screen(SIGNIN_URL, EMAIL)},
            [screen(WAYS_URL, CODE, document=f"{OTHER}/ways", password_way=screen(WAYS_URL, PASSWORD))],
        ),
        "signin_wrong_host",
        3,
    ),
    "sign-in address on another host": (
        lambda: one_step(
            routes={SIGNIN_URL: screen("https://other.example.com/login", EMAIL, PASSWORD)}
        ),
        "signin_wrong_host",
        1,
    ),
    "sign-in address not https": (
        lambda: one_step(routes={SIGNIN_URL: screen(f"http://{HOST}/auth/login", EMAIL, PASSWORD)}),
        "signin_wrong_host",
        1,
    ),
    "other host after the username": (
        lambda: FakePage(
            {SIGNIN_URL: screen(SIGNIN_URL, EMAIL)},
            [screen("https://other.example.com/password", PASSWORD)],
        ),
        "signin_wrong_host",
        3,
    ),
    "two password fields": (
        lambda: one_step(routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD, PASSWORD)}),
        "signin_form_unclear",
        2,
    ),
    "no fields": (
        lambda: one_step(routes={SIGNIN_URL: screen(SIGNIN_URL)}),
        "signin_form_unclear",
        2,
    ),
    "two text fields before the password": (
        lambda: one_step(routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL, EMAIL, PASSWORD)}),
        "signin_form_unclear",
        2,
    ),
    "no text field before the password": (
        lambda: one_step(routes={SIGNIN_URL: screen(SIGNIN_URL, PASSWORD, EMAIL)}),
        "signin_form_unclear",
        2,
    ),
    "two text fields and no password": (
        lambda: one_step(routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL, EMAIL)}),
        "signin_form_unclear",
        2,
    ),
    "no password field after the username": (
        lambda: FakePage({SIGNIN_URL: screen(SIGNIN_URL, EMAIL)}, [screen(SIGNIN_URL, EMAIL)]),
        "signin_form_unclear",
        3,
    ),
    "password field still there": (
        lambda: one_step(after_enter=[screen(SIGNIN_URL, EMAIL, PASSWORD)]),
        "signin_rejected",
        5,
    ),
    "one-time code": (
        lambda: one_step(after_enter=[screen(f"https://{HOST}/auth/totp", CODE)]),
        "unexpected_mfa",
        5,
    ),
    "403 on open": (
        lambda: one_step(routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD, status=403)}),
        "http_403",
        1,
    ),
    "429 on open": (
        lambda: one_step(routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD, status=429)}),
        "http_429",
        1,
    ),
    "captcha on open": (
        lambda: one_step(routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD, captcha=True)}),
        "captcha",
        1,
    ),
    "captcha after Enter": (
        lambda: one_step(after_enter=[screen(SIGNIN_URL, captcha=True)]),
        "captcha",
        5,
    ),
    "check address leads back to sign-in": (
        lambda: one_step(
            routes={
                SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD),
                CHECK_URL: screen(SIGNIN_URL, EMAIL, PASSWORD),
            },
            after_enter=[screen(f"https://{HOST}/")],
        ),
        "signin_not_confirmed",
        5,
    ),
    "check address shows a password field": (
        lambda: one_step(
            routes={
                SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD),
                CHECK_URL: screen(CHECK_URL, PASSWORD),
            },
        ),
        "signin_not_confirmed",
        5,
    ),
    "the page raises while the password is typed": (
        lambda: one_step(raise_on_type="password"),
        "signin_error",
        3,
    ),
    "the username field's document is on another host": (
        lambda: one_step(
            routes={
                SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD, document=f"{OTHER}/login")
            }
        ),
        "signin_wrong_host",
        2,
    ),
    "the password field's document is on another host": (
        lambda: FakePage(
            {SIGNIN_URL: screen(SIGNIN_URL, EMAIL)},
            [screen(SIGNIN_URL, PASSWORD, document=f"{OTHER}/password")],
        ),
        "signin_wrong_host",
        3,
    ),
    "the page moves after the password field's handle is taken": (
        lambda: one_step(
            move_after_handle={"password": screen(f"{OTHER}/login", EMAIL, PASSWORD)}
        ),
        "signin_error",
        3,
    ),
    "the field's document is on another port": (
        lambda: one_step(
            routes={
                SIGNIN_URL: screen(
                    SIGNIN_URL, EMAIL, PASSWORD, document=f"https://{HOST}:8443/auth/login"
                )
            }
        ),
        "signin_wrong_host",
        2,
    ),
    "the page is on another port": (
        lambda: one_step(
            routes={SIGNIN_URL: screen(f"https://{HOST}:8443/auth/login", EMAIL, PASSWORD)}
        ),
        "signin_wrong_host",
        1,
    ),
    "a disabled username field": (
        lambda: one_step(
            routes={SIGNIN_URL: screen(SIGNIN_URL, {**EMAIL, "disabled": True}, PASSWORD)}
        ),
        "signin_form_unclear",
        2,
    ),
    "a read-only password field": (
        lambda: one_step(
            routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL, {**PASSWORD, "readonly": True})}
        ),
        "signin_form_unclear",
        3,
    ),
    "a disabled password field": (
        lambda: one_step(
            routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL, {**PASSWORD, "disabled": True})}
        ),
        "signin_form_unclear",
        3,
    ),
    "captcha after the username, with a password field": (
        lambda: FakePage(
            {SIGNIN_URL: screen(SIGNIN_URL, EMAIL)}, [screen(SIGNIN_URL, PASSWORD, captcha=True)]
        ),
        "captcha",
        3,
    ),
    "captcha after the username, without a password field": (
        lambda: FakePage(
            {SIGNIN_URL: screen(SIGNIN_URL, EMAIL)}, [screen(SIGNIN_URL, captcha=True)]
        ),
        "captcha",
        3,
    ),
    "a password field and a one-time-code field after Enter": (
        lambda: one_step(after_enter=[screen(SIGNIN_URL, PASSWORD, CODE)]),
        "unexpected_mfa",
        5,
    ),
    "check address lands on the home page": (
        lambda: one_step(
            routes={
                SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD),
                CHECK_URL: screen(f"https://{HOST}/"),
            },
        ),
        "signin_not_confirmed",
        5,
    ),
    "check address lands on the same path on another host": (
        lambda: one_step(
            routes={
                SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD),
                CHECK_URL: screen(f"{OTHER}/account"),
            },
        ),
        "signin_not_confirmed",
        5,
    ),
    "the page raises while the username is typed": (
        lambda: one_step(raise_on_type="email"),
        "signin_error",
        2,
    ),
    # Step BA: the site answers the password late. The form is still shown until it does.
    "the form goes away five seconds after Enter": (
        lambda: one_step(after_enter=[still_shown()], late=[(5_000, account())]),
        SIGNED_IN,
        5,
    ),
    "the page cannot be looked at while it moves on": (
        lambda: one_step(
            after_enter=[still_shown()],
            late=[(3_000, screen(SIGNIN_URL, moving=True)), (3_500, account())],
        ),
        SIGNED_IN,
        5,
    ),
    "the page leaves the sign-in address late and shows a password field": (
        lambda: one_step(
            after_enter=[still_shown()],
            late=[(5_000, screen(f"https://{HOST}/auth/failed", EMAIL, PASSWORD))],
        ),
        "signin_rejected",
        5,
    ),
    "the form goes away late and the check address leads back to sign-in": (
        lambda: one_step(
            routes={SIGNIN_URL: still_shown(), CHECK_URL: still_shown()},
            after_enter=[still_shown()],
            late=[(5_000, screen(SIGNIN_URL))],
        ),
        "signin_not_confirmed",
        5,
    ),
    "a one-time code field shows late": (
        lambda: one_step(
            after_enter=[still_shown()], late=[(5_000, screen(SIGNIN_URL, PASSWORD, CODE))]
        ),
        "unexpected_mfa",
        5,
    ),
    "a captcha shows late": (
        lambda: one_step(
            after_enter=[still_shown()],
            late=[(5_000, screen(SIGNIN_URL, EMAIL, PASSWORD, captcha=True))],
        ),
        "captcha",
        5,
    ),
}


class FillerCase(unittest.TestCase):
    def run_case(self, name):
        make_page, outcome, rows = CASES[name]
        page = make_page()
        result = sign_in(page, LOGIN, HOST)
        self.assertEqual(result.outcome, outcome, name)
        self.assertEqual(len(result.steps), rows, name)
        self.assertEqual([row["tool"] for row in result.steps], TOOLS[:rows], name)
        self.assertEqual([row["step"] for row in result.steps], list(range(1, rows + 1)), name)
        # Every row but the last ran. The last one stopped unless the browser is signed in.
        allowed = [row["allowed"] for row in result.steps]
        self.assertEqual(allowed, [True] * (rows - 1) + [outcome == SIGNED_IN], name)
        codes = [row["reason_code"] for row in result.steps]
        self.assertEqual(
            codes, [None] * (rows - 1) + [None if outcome == SIGNED_IN else outcome], name
        )
        for row in result.steps:
            self.assertNotIn("model", row)
            self.assertEqual((row["tokens_in"], row["tokens_out"]), (0, 0))
            wanted = {"signin_open": SIGNIN_URL, "signin_check": CHECK_URL}.get(row["tool"])
            said = dict(row["args_redacted"])
            if row["reason_code"] == "unexpected_mfa":
                # A code form that was not taken: the row says which kinds of field stood there.
                self.assertRegex(said.pop("fields"), r"^[012]+$", name)
            self.assertEqual(said, {"url": wanted} if wanted else {})
        self.assertNotIn(MARKER, repr(result))
        self.assertNotIn(MARKER, json.dumps(result.steps))
        return page, result

    def passwords_typed(self, page):
        return [entry for entry in page.typed if entry[2] == MARKER]


class FillerTest(FillerCase):
    def test_01_a_one_step_form_is_filled_and_the_check_address_confirms(self):
        page, result = self.run_case("one step")
        self.assertEqual(
            page.typed, [(HOST, "email", LOGIN.username), (HOST, "password", MARKER)]
        )
        self.assertEqual(page.pressed, [(1, "Enter")])  # Enter in the password field
        self.assertEqual(page.opened, [SIGNIN_URL, CHECK_URL])
        self.assertEqual(result.danger_kind, "")
        self.assertEqual(result.steps[-1]["url"], CHECK_URL)

    def test_02_a_two_step_form_gives_the_same_outcome(self):
        page, _ = self.run_case("two steps")
        self.assertEqual(
            page.typed, [(HOST, "email", LOGIN.username), (HOST, "password", MARKER)]
        )
        self.assertEqual(page.pressed, [(0, "Enter"), (0, "Enter")])
        self.assertEqual(page.opened, [SIGNIN_URL, CHECK_URL])

    def test_03_a_sign_in_address_that_lands_elsewhere_gets_nothing_typed(self):
        for name in ("sign-in address on another host", "sign-in address not https"):
            page, _ = self.run_case(name)
            self.assertEqual((page.typed, page.pressed), ([], []), name)

    def test_04_another_host_after_the_username_never_gets_the_password(self):
        page, _ = self.run_case("other host after the username")
        self.assertEqual(page.typed, [(HOST, "email", LOGIN.username)])
        self.assertEqual(self.passwords_typed(page), [])

    def test_05_an_unclear_form_gets_nothing_typed(self):
        for name in (
            "two password fields", "no fields", "two text fields before the password",
            "no text field before the password", "two text fields and no password",
        ):  # fmt: skip
            page, _ = self.run_case(name)
            self.assertEqual((page.typed, page.pressed), ([], []), name)
        page, _ = self.run_case("no password field after the username")
        self.assertEqual(self.passwords_typed(page), [])

    def test_bp_a_page_that_asks_how_to_sign_in_gets_the_password_way_ticked_and_nothing_pressed(self):
        page, _ = self.run_case("a page that asks how to sign in")
        self.assertEqual(page.typed, [(HOST, "email", LOGIN.username), (HOST, "password", MARKER)])
        self.assertEqual(page.chosen, [WAYS_URL])
        # Enter after the username and Enter in the password field: nothing else was
        # pressed, so the code field of the way ticked at first got nothing.
        self.assertEqual(page.pressed, [(0, "Enter"), (0, "Enter")])

    def test_bp_with_no_way_by_password_or_on_another_host_the_password_is_not_typed(self):
        for name in (
            "a page that asks how to sign in, with no way by password",
            "a page that asks how to sign in, on another host",
        ):
            page, _ = self.run_case(name)
            self.assertEqual(self.passwords_typed(page), [], name)
            self.assertEqual(page.pressed, [(0, "Enter")], name)  # only after the username
        # A form that shows its password field is never asked how: nothing is ticked.
        for name in ("one step", "two steps"):
            self.assertEqual(self.run_case(name)[0].chosen, [], name)

    def test_06_a_password_field_still_visible_after_enter_is_a_rejection(self):
        page, result = self.run_case("password field still there")
        self.assertEqual(page.opened, [SIGNIN_URL])  # the check address is not opened
        self.assertEqual(result.danger_kind, "")
        # Step BA: only after the site had its time to answer, and with one Enter.
        looks = signin.ANSWER_WAIT_MS // signin.ANSWER_LOOK_MS
        self.assertEqual(page.waits, [signin.SETTLE_PAUSE_MS] + [signin.ANSWER_LOOK_MS] * looks)
        self.assertEqual(signin.ANSWER_WAIT_MS, 15_000)
        self.assertEqual(len(page.typed), 2)
        self.assertEqual(page.pressed, [(1, "Enter")])

    def test_07_a_one_time_code_field_stops_the_pass(self):
        page, result = self.run_case("one-time code")
        self.assertEqual(result.danger_kind, "unexpected_mfa")
        self.assertEqual(len(page.typed), 2)  # nothing typed after the password
        self.assertEqual(page.pressed, [(1, "Enter")])
        self.assertEqual(page.opened, [SIGNIN_URL])

    def test_07_a_code_field_is_known_by_its_autocomplete_name_or_id(self):
        for field in (
            {"type": "text", "autocomplete": "one-time-code"},
            {"type": "text", "name": "userOTP"},
            {"type": "tel", "id": "verification-input"},
            {"type": "number", "name": "code"},
        ):
            page = one_step(after_enter=[screen(f"https://{HOST}/auth/step", field)])
            self.assertEqual(sign_in(page, LOGIN, HOST).outcome, "unexpected_mfa", field)

    def test_08_a_block_on_open_gets_nothing_typed(self):
        for name in ("403 on open", "429 on open", "captcha on open"):
            page, result = self.run_case(name)
            self.assertEqual((page.typed, page.pressed), ([], []), name)
            self.assertEqual(result.danger_kind, result.outcome, name)
        _, result = self.run_case("captcha after Enter")
        self.assertEqual(result.danger_kind, "captcha")

    def test_09_a_check_address_that_does_not_stay_open_is_not_confirmed(self):
        self.run_case("check address leads back to sign-in")
        self.run_case("check address shows a password field")

    def test_09_a_check_address_off_the_site_is_not_opened(self):
        elsewhere = Login("someone@example.com", MARKER, SIGNIN_URL, "https://other.example.com/a")
        page = one_step()
        result = sign_in(page, elsewhere, HOST)
        self.assertEqual(result.outcome, "signin_not_confirmed")
        self.assertEqual(page.opened, [SIGNIN_URL])

    def test_10_an_error_from_the_page_keeps_only_its_class_name(self):
        for name in (
            "the page raises while the password is typed",
            "the page raises while the username is typed",
        ):
            _, result = self.run_case(name)
            self.assertEqual(result.error_class, "RuntimeError", name)

    def test_10_the_sign_in_host_may_differ_from_the_site_host(self):
        signin_url = "https://login.example.com/start"
        login = Login("someone@example.com", MARKER, signin_url, CHECK_URL)
        page = FakePage(
            {signin_url: screen(signin_url, EMAIL, PASSWORD), CHECK_URL: account()}, [account()]
        )
        self.assertEqual(sign_in(page, login, HOST).outcome, SIGNED_IN)
        self.assertEqual(page.typed[1], ("login.example.com", "password", MARKER))

    def test_b2_a_field_whose_document_is_on_another_host_gets_nothing_typed(self):
        page, _ = self.run_case("the username field's document is on another host")
        self.assertEqual((page.typed, page.pressed), ([], []))
        page, _ = self.run_case("the password field's document is on another host")
        self.assertEqual(page.typed, [(HOST, "email", LOGIN.username)])

    def test_b3_a_page_that_moves_after_the_handle_is_taken_gets_no_password(self):
        page, result = self.run_case("the page moves after the password field's handle is taken")
        self.assertEqual(result.error_class, "RuntimeError")
        self.assertEqual(self.passwords_typed(page), [])
        self.assertEqual(page.pressed, [])

    def test_b4_another_port_is_another_host(self):
        page, _ = self.run_case("the field's document is on another port")
        self.assertEqual((page.typed, page.pressed), ([], []))
        page, _ = self.run_case("the page is on another port")
        self.assertEqual((page.typed, page.pressed), ([], []))

    def test_b4_a_saved_port_is_kept_and_443_is_no_port(self):
        for signin_url, loaded in (
            (f"https://{HOST}:8443/login", f"https://{HOST}:8443/login"),
            (f"https://{HOST}:443/login", f"https://{HOST}/login"),
        ):
            login = Login("someone@example.com", MARKER, signin_url, CHECK_URL)
            page = FakePage(
                {signin_url: screen(loaded, EMAIL, PASSWORD), CHECK_URL: account()}, [account()]
            )
            self.assertEqual(sign_in(page, login, HOST).outcome, SIGNED_IN, signin_url)
            self.assertEqual(len(self.passwords_typed(page)), 1)
        # The saved address names a port and the page loads without it.
        login = Login("someone@example.com", MARKER, f"https://{HOST}:8443/login", CHECK_URL)
        page = FakePage({login.signin_url: screen(f"https://{HOST}/login", EMAIL, PASSWORD)})
        self.assertEqual(sign_in(page, login, HOST).outcome, "signin_wrong_host")
        self.assertEqual(page.typed, [])

    def test_b5_a_field_that_cannot_be_edited_gets_nothing_typed(self):
        page, _ = self.run_case("a disabled username field")
        self.assertEqual((page.typed, page.pressed), ([], []))
        for name in ("a read-only password field", "a disabled password field"):
            page, _ = self.run_case(name)
            self.assertEqual(page.typed, [(HOST, "email", LOGIN.username)], name)
            self.assertEqual(page.pressed, [], name)

    def test_b6_a_captcha_after_the_username_stops_before_the_password(self):
        for name in (
            "captcha after the username, with a password field",
            "captcha after the username, without a password field",
        ):
            page, result = self.run_case(name)
            self.assertEqual(result.danger_kind, "captcha", name)
            self.assertEqual(self.passwords_typed(page), [], name)
            self.assertEqual(page.pressed, [(0, "Enter")], name)  # only after the username

    def test_b7_a_code_field_comes_before_a_password_field_still_there(self):
        _, result = self.run_case("a password field and a one-time-code field after Enter")
        self.assertEqual(result.danger_kind, "unexpected_mfa")

    def test_b8_a_check_address_that_lands_elsewhere_is_not_confirmed(self):
        self.run_case("check address lands on the home page")
        self.run_case("check address lands on the same path on another host")

    def late_waits(self, milliseconds):
        """The waits after Enter when the answer shows this long after it: the pause, the
        looks until then, and the pause before the page that answered is read."""
        looks = (milliseconds - signin.SETTLE_PAUSE_MS) // signin.ANSWER_LOOK_MS
        return (
            [signin.SETTLE_PAUSE_MS] + [signin.ANSWER_LOOK_MS] * looks + [signin.SETTLE_PAUSE_MS]
        )

    def test_ba_a_form_that_goes_away_late_is_not_a_rejection(self):
        for name, late in (
            ("the form goes away five seconds after Enter", 5_000),
            ("the page cannot be looked at while it moves on", 3_500),
        ):
            page, result = self.run_case(name)
            # The wait only looks. One pass: typed once, one Enter, the form opened once.
            self.assertEqual(
                page.typed, [(HOST, "email", LOGIN.username), (HOST, "password", MARKER)], name
            )
            self.assertEqual(page.pressed, [(1, "Enter")], name)
            self.assertEqual(page.opened, [SIGNIN_URL, CHECK_URL], name)
            # The check address's own pause comes last.
            self.assertEqual(page.waits, self.late_waits(late) + [signin.SETTLE_PAUSE_MS], name)

    def test_ba_a_form_that_goes_away_late_without_a_sign_in_is_not_confirmed(self):
        # Main read this as signin_rejected, which stops the site. Now the check address
        # decides, and what it shows is not a sign-in: not confirmed, and no stop.
        page, result = self.run_case(
            "the form goes away late and the check address leads back to sign-in"
        )
        self.assertEqual((result.outcome, result.danger_kind), ("signin_not_confirmed", ""))
        self.assertEqual(len(page.typed), 2)
        self.assertEqual(page.pressed, [(1, "Enter")])
        self.assertEqual(page.opened, [SIGNIN_URL, CHECK_URL])

    def test_ba_slow_looks_do_not_make_the_wait_longer(self):
        # Every question to the browser takes 200 ms here, so a look takes 600 ms.
        page = one_step(after_enter=[still_shown()], look_ms=200)
        self.assertEqual(sign_in(page, LOGIN, HOST).outcome, "signin_rejected")
        after_enter = FakePage.clock - page.entered
        limit = signin.SETTLE_PAUSE_MS + signin.ANSWER_WAIT_MS
        self.assertGreaterEqual(after_enter, limit)
        self.assertLessEqual(after_enter, limit + 2 * 600)  # the last look, and the read
        self.assertLess(len(page.waits), 30)  # far fewer looks than a quick browser gets

    def test_ba_a_page_that_answers_at_once_is_not_waited_for(self):
        page, _ = self.run_case("one step")
        self.assertEqual(page.waits, [signin.SETTLE_PAUSE_MS] * 2)  # after Enter, at the check
        page, _ = self.run_case("one-time code")
        self.assertEqual(page.waits, [signin.SETTLE_PAUSE_MS])

    def test_ba_the_wait_ends_when_the_page_shows_what_stops_a_sign_in(self):
        for name in (
            "the page leaves the sign-in address late and shows a password field",
            "a one-time code field shows late",
            "a captcha shows late",
        ):
            page, result = self.run_case(name)
            self.assertEqual(page.waits, self.late_waits(5_000), name)  # not the full time
            self.assertEqual(len(page.typed), 2, name)  # nothing typed after the password
            self.assertEqual(page.pressed, [(1, "Enter")], name)
            self.assertEqual(page.opened, [SIGNIN_URL], name)
        self.assertEqual(result.danger_kind, "captcha")

    def test_the_row_address_drops_the_query_and_the_fragment(self):
        landed = screen(CHECK_URL + "?token=abc#part")
        page = one_step(
            routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD), CHECK_URL: landed},
            after_enter=[landed],
        )
        result = sign_in(page, LOGIN, HOST)
        self.assertEqual(result.outcome, SIGNED_IN)
        self.assertEqual(result.steps[-1]["url"], CHECK_URL)

    def test_every_outcome_fits_the_reason_code_format_and_the_new_codes_are_listed(self):
        for _, outcome, _ in CASES.values():
            self.assertRegex(outcome, r"^[a-z0-9_]{1,40}$")
        for code in (
            "signin_wrong_host", "signin_form_unclear", "signin_rejected",
            "signin_not_confirmed", "signin_error", "no_login_stored",
        ):  # fmt: skip
            self.assertIn(code, REASON_CODES)


CODE_MARKER = "482913"
CODE_URL = f"https://{HOST}/auth/totp"
CODE_TOOLS = TOOLS[:4] + ["signin_fill_code", "signin_check"]


def asked_for_a_code(*after_the_code, code_screen=None, **changes):
    """A one-step form whose Enter is answered with a page that asks for a code."""
    return one_step(after_enter=[code_screen or screen(CODE_URL, CODE), *after_the_code], **changes)


class Door:
    """The code door as the welcome gives it. Each take hands out the next answer, then
    None. An answer that is an exception is raised. `cannot_ask`: what want raises."""

    def __init__(self, *answers, cannot_ask=None):
        self.answers, self.cannot_ask = list(answers), cannot_ask
        self.wants = self.takes = self.closes = 0

    def want(self):
        self.wants += 1
        if self.cannot_ask is not None:
            raise self.cannot_ask

    def take(self):
        self.takes += 1
        answer = self.answers.pop(0) if self.answers else None
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self):
        self.closes += 1

    @property
    def door(self):
        return signin.CodeDoor(want=self.want, take=self.take, close=self.close)

    @property
    def calls(self):
        return (self.wants, self.takes, self.closes)


class GivenCodeTest(unittest.TestCase):
    """Step BR: the site asks for a code, and the one the user types into the app is typed."""

    def assert_no_code_in(self, result):
        self.assertNotIn(CODE_MARKER, repr(result))
        self.assertNotIn(CODE_MARKER, json.dumps(result.steps))

    def test_the_code_the_user_gave_is_typed_once_and_the_sign_in_is_confirmed(self):
        page = asked_for_a_code(account())
        door = Door(None, CODE_MARKER, "222222")
        result = sign_in(page, LOGIN, HOST, code_door=door.door)
        self.assertEqual(result.outcome, SIGNED_IN)
        # Asked for once, taken when it came, closed once: before anything was typed.
        self.assertEqual(door.calls, (1, 2, 1))
        self.assertEqual(page.typed[-1], (HOST, "text", CODE_MARKER))
        self.assertEqual([row["tool"] for row in result.steps], CODE_TOOLS)
        self.assertEqual([row["allowed"] for row in result.steps], [True] * 6)
        # The trace says which kinds of field stood there, and nothing else.
        self.assertEqual(result.steps[4]["args_redacted"], {"fields": "2"})
        self.assert_no_code_in(result)

    def test_no_code_in_three_minutes_ends_the_pass_with_nothing_typed_in_the_field(self):
        page = asked_for_a_code()
        door = Door()
        result = sign_in(page, LOGIN, HOST, code_door=door.door)
        self.assertEqual(result.outcome, "signin_code_not_received")
        self.assertIn(result.outcome, REASON_CODES)
        self.assertEqual(result.danger_kind, "")
        self.assertEqual(door.calls, (1, 36, 1))
        self.assertEqual(page.waits.count(signin.CODE_ASK_MS) * signin.CODE_ASK_MS, 180_000)
        self.assertEqual(len(page.typed), 2)  # the username and the password
        self.assertEqual(result.steps[-1]["tool"], "signin_fill_code")
        self.assertEqual(result.steps[-1]["reason_code"], "signin_code_not_received")

    def test_a_code_the_site_does_not_take_is_not_followed_by_a_second(self):
        page = asked_for_a_code(screen(CODE_URL, CODE))
        door = Door(CODE_MARKER, "222222")
        result = sign_in(page, LOGIN, HOST, code_door=door.door)
        self.assertEqual(result.outcome, "signin_rejected")
        self.assertEqual(door.calls, (1, 1, 1))
        self.assertEqual([entry[2] for entry in page.typed].count(CODE_MARKER), 1)
        self.assertNotIn(CHECK_URL, page.opened)
        self.assert_no_code_in(result)

    def test_a_code_field_that_goes_away_late_is_not_a_rejection(self):
        # The site takes four seconds to answer the code. The form that is still shown
        # meanwhile is not read as a code the site refused, which would stop the site.
        page = asked_for_a_code(screen(CODE_URL, CODE), late=[(4_000, account())])
        door = Door(CODE_MARKER)
        result = sign_in(page, LOGIN, HOST, code_door=door.door)
        self.assertEqual(result.outcome, SIGNED_IN)
        self.assertEqual([entry[2] for entry in page.typed].count(CODE_MARKER), 1)
        self.assertEqual(page.pressed[-1], (0, "Enter"))

    def test_any_other_code_form_ends_unexpected_mfa_and_nobody_is_asked(self):
        beside_a_password = screen(CODE_URL, CODE, PASSWORD)
        cases = {
            "no door": (asked_for_a_code(), None),
            "two code fields": (asked_for_a_code(code_screen=screen(CODE_URL, CODE, CODE)), Door()),
            "a code form on another host": (
                asked_for_a_code(code_screen=screen(f"{OTHER}/totp", CODE)), Door()
            ),
            "a code field beside a password field": (asked_for_a_code(code_screen=beside_a_password), Door()),
        }  # fmt: skip
        for name, (page, door) in cases.items():
            result = sign_in(page, LOGIN, HOST, code_door=None if door is None else door.door)
            self.assertEqual(result.outcome, "unexpected_mfa", name)
            self.assertEqual(len(page.typed), 2, name)
            self.assertEqual(page.waits.count(signin.CODE_ASK_MS), 0, name)
            if door is not None:
                self.assertEqual(door.calls, (0, 0, 0), name)  # the app never showed a box
            # The row says which kinds of field stood there.
            self.assertEqual(result.steps[-1]["tool"], "signin_check", name)
            self.assertRegex(result.steps[-1]["args_redacted"]["fields"], r"^[012]+$", name)
            self.assert_no_code_in(result)

    def test_a_field_that_is_no_plain_sign_in_code_field_gets_no_code(self):
        # promoCode and postcode only hold the word. A card's security code is no sign-in
        # code. A choice between ways is no field for text.
        fields = [{"type": "text", "name": name} for name in ("promoCode", "postcode", "couponcode", "securityCode", "security_code")]
        fields.append({"type": "radio", "name": "code"})
        for field in fields:
            page = asked_for_a_code(code_screen=screen(CODE_URL, field))
            door = Door(CODE_MARKER)
            result = sign_in(page, LOGIN, HOST, code_door=door.door)
            self.assertEqual(result.outcome, "unexpected_mfa", field)
            self.assertEqual((len(page.typed), door.calls), (2, (0, 0, 0)), field)
            self.assertEqual(result.steps[-1]["args_redacted"]["fields"], "1", field)

    def test_the_names_real_code_fields_carry_are_taken(self):
        for name in ("otp", "code", "verificationCode", "verification_code", "smsCode", "mfa-code", "otpCode", "passcode", "oneTimePasscode", "twoFactorCode", "emailCode"):
            page = asked_for_a_code(account(), code_screen=screen(CODE_URL, {"type": "tel", "name": name}))
            door = Door(CODE_MARKER)
            result = sign_in(page, LOGIN, HOST, code_door=door.door)
            self.assertEqual(result.outcome, SIGNED_IN, name)
            self.assertEqual(page.typed[-1], (HOST, "tel", CODE_MARKER), name)

    def test_a_backend_that_cannot_be_told_means_no_code_and_no_stop(self):
        page = asked_for_a_code()
        door = Door(CODE_MARKER, cannot_ask=RuntimeError(CODE_MARKER))
        result = sign_in(page, LOGIN, HOST, code_door=door.door)
        self.assertEqual((result.outcome, result.danger_kind), ("signin_code_not_received", ""))
        self.assertEqual(door.calls, (1, 0, 0))
        self.assertEqual(len(page.typed), 2)
        self.assertEqual(page.waits.count(signin.CODE_ASK_MS), 0)
        self.assert_no_code_in(result)

    def test_a_page_that_changed_while_the_code_was_waited_for_gets_no_code(self):
        # Twelve seconds into the wait the page shows something else in the code field's
        # place. The code comes after that, and is not typed.
        changes = {
            "another field in its place": screen(CODE_URL, {"type": "text", "name": "search"}),
            "a second field beside it": screen(CODE_URL, {"type": "text", "name": "search"}, CODE),
            "a password field beside it": screen(CODE_URL, CODE, PASSWORD),
        }
        for name, changed in changes.items():
            page = asked_for_a_code(late=[(12_000, changed)])
            door = Door(None, None, None, None, CODE_MARKER)
            result = sign_in(page, LOGIN, HOST, code_door=door.door)
            self.assertEqual(result.outcome, "signin_form_unclear", name)
            self.assertEqual(len(page.typed), 2, name)
            self.assertEqual(door.calls, (1, 5, 1), name)
            self.assert_no_code_in(result)

    def test_slow_asks_end_the_wait_by_the_clock(self):
        # Each ask takes 50 seconds of the made-up clock: the wait ends after a few, not 36.
        page = asked_for_a_code()
        door = Door()
        ticks = iter(range(0, 10_000, 25))
        with mock.patch.object(signin.time, "monotonic", lambda: next(ticks)):
            result = sign_in(page, LOGIN, HOST, code_door=door.door)
        self.assertEqual(result.outcome, "signin_code_not_received")
        self.assertLess(door.takes, 36)
        self.assertEqual(door.closes, 1)

    def test_an_ask_that_fails_and_a_value_that_is_no_code_count_as_no_code_yet(self):
        page = asked_for_a_code(account())
        door = Door(RuntimeError("made-up"), "12", "abc123", CODE_MARKER)
        result = sign_in(page, LOGIN, HOST, code_door=door.door)
        self.assertEqual(result.outcome, SIGNED_IN)
        self.assertEqual([entry[2] for entry in page.typed][2:], [CODE_MARKER])

    def test_a_close_that_fails_changes_nothing(self):
        page = asked_for_a_code(account())
        door = Door(CODE_MARKER)
        failing = signin.CodeDoor(want=door.want, take=door.take, close=mock.Mock(side_effect=RuntimeError("made-up")))
        self.assertEqual(sign_in(page, LOGIN, HOST, code_door=failing).outcome, SIGNED_IN)

    def test_an_error_while_the_code_is_typed_keeps_only_its_class_name(self):
        page = asked_for_a_code(raise_on_type="text")  # the browser's error quotes the code
        result = sign_in(page, LOGIN, HOST, code_door=Door(CODE_MARKER).door)
        self.assertEqual((result.outcome, result.error_class), ("signin_error", "RuntimeError"))
        self.assert_no_code_in(result)


class View:
    """The view door as the welcome gives it. Each ask of done hands out the next answer,
    then False. An answer that is an exception is raised. `cannot_open`: what open raises."""

    def __init__(self, *answers, cannot_open=None):
        self.answers, self.cannot_open = list(answers), cannot_open
        self.opens = self.asks = self.closes = 0

    def open(self):
        self.opens += 1
        if self.cannot_open is not None:
            raise self.cannot_open

    def done(self):
        self.asks += 1
        answer = self.answers.pop(0) if self.answers else False
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self):
        self.closes += 1

    @property
    def door(self):
        return signin.ViewDoor(open=self.open, done=self.done, close=self.close)

    @property
    def calls(self):
        return (self.opens, self.asks, self.closes)


PERSON_TOOLS = ["signin_open", "signin_by_person", "signin_check"]


def waiting(**changes):
    """A site whose sign-in page is open and whose check address shows the account."""
    values = {"routes": {SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD), CHECK_URL: account()}, "after_enter": []}
    values.update(changes)
    return FakePage(**values)


class PersonSignInTest(unittest.TestCase):
    """Step BS: the person signs in themselves, on the site's own page. Nothing is typed."""

    def person(self, page, view):
        result = user_sign_in(page, SIGNIN_URL, CHECK_URL, HOST, view.door)
        # Whatever happens: nothing is typed and nothing is pressed by the welcome.
        self.assertEqual((page.typed, page.pressed), ([], []))
        self.assertEqual([row["step"] for row in result.steps], list(range(1, len(result.steps) + 1)))
        for row in result.steps:
            self.assertEqual((row["tokens_in"], row["tokens_out"]), (0, 0))
            self.assertNotIn("model", row)
        return result

    def test_the_person_signs_in_and_the_check_address_says_so(self):
        page, view = waiting(), View(False, False, True)
        result = self.person(page, view)
        self.assertEqual((result.outcome, result.danger_kind), (SIGNED_IN, ""))
        self.assertEqual([row["tool"] for row in result.steps], PERSON_TOOLS)
        self.assertEqual([row["allowed"] for row in result.steps], [True, True, True])
        # Shown once, asked until they were back, closed once, and only then is the check opened.
        self.assertEqual(view.calls, (1, 3, 1))
        self.assertEqual(page.opened, [SIGNIN_URL, CHECK_URL])
        self.assertEqual(result.steps[0]["args_redacted"], {"url": SIGNIN_URL})
        self.assertEqual(result.steps[1]["args_redacted"], {})
        self.assertEqual(result.steps[2]["args_redacted"], {"url": CHECK_URL})

    def test_a_code_page_on_a_host_that_is_not_approved_gets_no_code(self):
        look = mock.Mock(return_value=CODE_MARKER)
        for address in (f"{OTHER}/code", SIGNIN_URL.replace("https", "http")):
            page, view = waiting(), View(False, False, True)
            page.late = [(1, screen(address, CODE))]
            result = user_sign_in(page, SIGNIN_URL, CHECK_URL, HOST, view.door._replace(code=look))
            self.assertEqual((page.typed, page.pressed), ([], []), address)
            self.assertNotIn(CODE_MARKER, repr(result))
        self.assertNotIn(mock.call(OTHER.removeprefix("https://")), look.mock_calls)

    def test_a_look_that_fails_changes_nothing(self):
        page, view = waiting(), View(False, False, True)
        page.late = [(1, screen(CODE_URL, CODE))]
        look = mock.Mock(side_effect=RuntimeError(CODE_MARKER))
        result = user_sign_in(page, SIGNIN_URL, CHECK_URL, HOST, view.door._replace(code=look))
        self.assertEqual((result.outcome, page.typed), (SIGNED_IN, []))
        self.assertNotIn(CODE_MARKER, repr(result))

    def test_a_person_who_does_not_come_back_in_seven_minutes_ends_the_pass_and_it_may_be_asked_again(self):
        page, view = waiting(), View()
        result = self.person(page, view)
        self.assertEqual((result.outcome, result.danger_kind), ("user_signin_not_finished", ""))
        self.assertIn(result.outcome, REASON_CODES)
        self.assertEqual(view.calls, (1, 140, 1))
        self.assertEqual(page.waits.count(signin.VIEW_ASK_MS) * signin.VIEW_ASK_MS, 420_000)
        self.assertEqual(page.opened, [SIGNIN_URL])  # the check address is never opened
        self.assertEqual(result.steps[-1]["tool"], "signin_by_person")

    def test_a_person_who_comes_back_not_signed_in_is_not_called_signed_in(self):
        cases = {
            "the check address shows the sign-in form": screen(CHECK_URL, EMAIL, PASSWORD),
            "the check address leads to the sign-in page": screen(SIGNIN_URL, EMAIL, PASSWORD),
            "the check address leads to another host": screen(f"{OTHER}/account"),
        }
        for name, landed in cases.items():
            page, view = waiting(routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD), CHECK_URL: landed}), View(True)
            result = self.person(page, view)
            self.assertEqual((result.outcome, result.danger_kind), ("user_signin_not_confirmed", ""), name)
            self.assertEqual(result.steps[-1]["tool"], "signin_check", name)

    def test_a_check_address_that_is_not_on_the_site_is_not_opened(self):
        page, view = waiting(), View(True)
        result = user_sign_in(page, SIGNIN_URL, f"{OTHER}/account", HOST, view.door)
        self.assertEqual(result.outcome, "user_signin_not_confirmed")
        self.assertEqual(page.opened, [SIGNIN_URL])

    def test_a_browser_that_cannot_be_shown_ends_the_pass_before_anyone_is_asked(self):
        page, view = waiting(), View(True, cannot_open=RuntimeError("made-up failure with https://made-up.invalid/live?token=FAKE"))
        result = self.person(page, view)
        self.assertEqual((result.outcome, result.danger_kind), ("signin_view_failed", ""))
        self.assertEqual(view.calls, (1, 0, 0))
        self.assertNotIn("FAKE", repr(result) + json.dumps(result.steps))

    def test_a_site_that_blocks_the_page_is_a_danger_kind_and_the_browser_is_never_shown(self):
        cases = {
            "http_403": {SIGNIN_URL: screen(SIGNIN_URL, status=403)},
            "http_429": {SIGNIN_URL: screen(SIGNIN_URL, status=429)},
            "captcha": {SIGNIN_URL: screen(SIGNIN_URL, EMAIL, PASSWORD, captcha=True)},
            "signin_wrong_host": {SIGNIN_URL: screen(f"{OTHER}/login", EMAIL, PASSWORD)},
        }
        for outcome, routes in cases.items():
            page, view = waiting(routes={**routes, CHECK_URL: account()}), View(True)
            result = self.person(page, view)
            self.assertEqual(result.outcome, outcome)
            self.assertEqual(view.calls, (0, 0, 0), outcome)
            self.assertEqual(result.danger_kind, outcome if outcome != "signin_wrong_host" else "", outcome)

    def test_a_site_may_sign_the_person_in_on_another_approved_host(self):
        """Prime Video sends a visitor who is not signed in to Amazon's sign-in page."""
        other = OTHER.removeprefix("https://")
        for hosts, status, outcome, shown in (
            ([HOST, other], 200, SIGNED_IN, 1),
            ([HOST, other], 403, "http_403", 0),
            ([HOST], 200, "signin_wrong_host", 0),
            ([HOST, f"not-{other}"], 200, "signin_wrong_host", 0),
        ):
            with self.subTest(hosts=hosts, status=status):
                landed = screen(f"{OTHER}/login", EMAIL, PASSWORD, status=status)
                page, view = waiting(routes={SIGNIN_URL: landed, CHECK_URL: account()}), View(True)
                result = user_sign_in(page, SIGNIN_URL, CHECK_URL, HOST, view.door, hosts)
                self.assertEqual((result.outcome, view.calls[0]), (outcome, shown))
                self.assertEqual((page.typed, page.pressed), ([], []))

    def test_a_block_on_the_check_address_is_a_danger_kind_too(self):
        page, view = waiting(routes={SIGNIN_URL: screen(SIGNIN_URL, EMAIL), CHECK_URL: screen(CHECK_URL, status=403)}), View(True)
        result = self.person(page, view)
        self.assertEqual((result.outcome, result.danger_kind), ("http_403", "http_403"))

    def test_owner_check_distinguishes_failed_pages_without_repeating_login(self):
        for landed, outcome, reason in (
            (screen(CHECK_URL, status=401), "user_signin_not_confirmed", "unauthorized"),
            (screen(CHECK_URL, status=500), "user_signin_not_confirmed", "site_error"),
            (screen(CHECK_URL, EMAIL, PASSWORD), "user_signin_not_confirmed", "login_form"),
            (screen(SIGNIN_URL), "user_signin_not_confirmed", "redirect"),
            (screen(CHECK_URL, captcha=True), "captcha", None),
        ):
            with self.subTest(reason=reason):
                page = waiting(routes={SIGNIN_URL: screen(SIGNIN_URL), CHECK_URL: landed})
                result = self.person(page, View(True))
                self.assertEqual(result.outcome, outcome)
                self.assertEqual(result.steps[-1]["args_redacted"].get("check"), reason)
                self.assertEqual(page.opened, [SIGNIN_URL, CHECK_URL])

    def test_an_ask_that_fails_counts_as_not_yet_and_a_close_that_fails_changes_nothing(self):
        page, view = waiting(), View(RuntimeError("made-up"), "yes", 1, True)
        failing = signin.ViewDoor(open=view.open, done=view.done, close=mock.Mock(side_effect=RuntimeError("made-up")))
        result = user_sign_in(page, SIGNIN_URL, CHECK_URL, HOST, failing)
        self.assertEqual(result.outcome, SIGNED_IN)
        self.assertEqual(view.asks, 4)  # only the word True is a yes

    def test_slow_asks_end_the_wait_by_the_clock(self):
        page, view = waiting(), View()
        ticks = iter(range(0, 100_000, 60))
        with mock.patch.object(signin.time, "monotonic", lambda: next(ticks)):
            result = self.person(page, view)
        self.assertEqual(result.outcome, "user_signin_not_finished")
        self.assertLess(view.asks, 140)
        self.assertEqual(view.closes, 1)

    def test_an_error_from_the_page_keeps_only_its_class_name_and_may_be_asked_again(self):
        page, view = waiting(routes={CHECK_URL: account()}), View(True)  # the sign-in address cannot be opened
        result = self.person(page, view)
        self.assertEqual((result.outcome, result.error_class), ("user_signin_error", "KeyError"))
        self.assertIn(result.outcome, REASON_CODES)


ORDERS_URL = f"https://{HOST}/account/invoices"


class SessionCheckTest(unittest.TestCase):
    """Step L: is the kept session still signed in. One address is opened, nothing is typed."""

    def check(self, landed, address=ORDERS_URL):
        page = FakePage({ORDERS_URL: landed})
        result = check_session(page, address, HOST)
        self.assertEqual(len(result.steps), 1)
        row = result.steps[0]
        self.assertEqual((row["step"], row["tool"]), (1, "session_check"))
        self.assertEqual(row["args_redacted"], {"url": address})
        self.assertEqual(row["allowed"], result.outcome == SIGNED_IN)
        self.assertEqual(row["reason_code"], None if result.outcome == SIGNED_IN else result.outcome)
        self.assertNotIn("model", row)
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (0, 0))
        self.assertEqual((page.typed, page.pressed), ([], []))  # nothing typed, nothing pressed
        return page, result

    def test_an_address_that_stays_open_is_signed_in(self):
        page, result = self.check(screen(ORDERS_URL))
        self.assertEqual((result.outcome, result.danger_kind), (SIGNED_IN, ""))
        self.assertEqual(page.opened, [ORDERS_URL])
        # A trailing slash on the page that loaded is the same path.
        self.assertEqual(self.check(screen(ORDERS_URL + "/"))[1].outcome, SIGNED_IN)
        # The row's address has no query and no fragment.
        page, result = self.check(screen(ORDERS_URL + "?token=abc#part"))
        self.assertEqual((result.outcome, result.steps[0]["url"]), (SIGNED_IN, ORDERS_URL))

    def test_a_page_that_sends_the_visitor_to_sign_in_is_not_signed_in(self):
        for name, landed in (
            ("the sign-in page", screen(SIGNIN_URL, EMAIL, PASSWORD)),
            ("the sign-in page with no field yet", screen(SIGNIN_URL)),
            ("the same path with a password field", screen(ORDERS_URL, PASSWORD)),
            ("another path", screen(CHECK_URL)),
            ("another host", screen(f"{OTHER}/account/invoices")),
            ("http", screen(ORDERS_URL.replace("https://", "http://"))),
            ("another port", screen(ORDERS_URL.replace(HOST, f"{HOST}:8443"))),
        ):
            _, result = self.check(landed)
            self.assertEqual((result.outcome, result.danger_kind), (NOT_SIGNED_IN, ""), name)
        self.assertEqual(NOT_SIGNED_IN, "session_not_signed_in")

    def test_a_block_is_a_danger_kind(self):
        for landed, kind in (
            (screen(ORDERS_URL, status=403), "http_403"),
            (screen(ORDERS_URL, status=429), "http_429"),
            (screen(ORDERS_URL, captcha=True), "captcha"),
            (screen(SIGNIN_URL, EMAIL, PASSWORD, captcha=True), "captcha"),
        ):
            _, result = self.check(landed)
            self.assertEqual((result.outcome, result.danger_kind), (kind, kind))

    def test_an_address_off_the_site_is_not_opened(self):
        # It is the site's set-up that is wrong, not the session: the outcome must not be
        # the one that sends the user to sign in again.
        for address in (f"{OTHER}/account/invoices", ORDERS_URL.replace("https://", "http://"), "",
                        ORDERS_URL.replace(HOST, f"www.{HOST}")):  # fmt: skip
            page, result = self.check(screen(ORDERS_URL), address)
            self.assertEqual((result.outcome, result.danger_kind), ("address_not_approved", ""), address)
            self.assertEqual(page.opened, [], address)

    def test_a_401_is_signed_out_and_any_other_error_from_the_site_is_not(self):
        _, result = self.check(screen(ORDERS_URL, status=401))
        self.assertEqual(result.outcome, NOT_SIGNED_IN)
        for status in (400, 404, 410, 500, 502, 503):
            _, result = self.check(screen(ORDERS_URL, status=status))
            self.assertEqual((result.outcome, result.error_class), ("session_error", ""), status)
        for status in (200, 204, 304, 0):
            _, result = self.check(screen(ORDERS_URL, status=status))
            self.assertEqual(result.outcome, SIGNED_IN, status)

    def test_the_rows_argument_address_has_no_query_and_no_fragment(self):
        page = FakePage({ORDERS_URL: screen(ORDERS_URL)})
        result = check_session(page, ORDERS_URL + "?session=abc123#part", HOST)
        self.assertEqual(result.steps[0]["args_redacted"], {"url": ORDERS_URL})
        self.assertNotIn("abc123", json.dumps(result.steps))

    def test_an_error_from_the_page_keeps_only_its_class_name(self):
        class Raising(FakePage):
            def goto(self, address):
                raise RuntimeError(f"made-up failure with {MARKER}")

        result = check_session(Raising({}), ORDERS_URL, HOST)
        self.assertEqual((result.outcome, result.error_class), ("session_error", "RuntimeError"))
        self.assertEqual(result.steps[0]["reason_code"], "session_error")
        self.assertNotIn(MARKER, repr(result))
        self.assertNotIn(MARKER, json.dumps(result.steps))

    def test_a_tab_on_an_http_or_https_address_is_a_web_page_and_a_blank_one_is_not(self):
        def browser_with(*addresses):
            tabs = [SimpleNamespace(url=address) for address in addresses]
            for tab in tabs:
                tab.context = SimpleNamespace(pages=tabs)
            return tabs[0]

        for addresses in ((ORDERS_URL,), ("about:blank", SIGNIN_URL), ("http://x.example/",),
                          ("HTTPS://x.example/",), ("https://[bad",)):  # fmt: skip
            self.assertIs(web_page_open(browser_with(*addresses)), True, addresses)
        for addresses in (("about:blank",), ("",), ("chrome://newtab/", "about:blank"),
                          ("data:text/html,x",), ("chrome-error://chromewebdata/",)):  # fmt: skip
            self.assertIs(web_page_open(browser_with(*addresses)), False, addresses)
        # Something with no tabs to ask is judged by its own address, or as blank.
        self.assertIs(web_page_open(SimpleNamespace(url=ORDERS_URL)), True)
        self.assertIs(web_page_open("not a page"), False)

    def test_the_outcomes_are_listed_reason_codes(self):
        for code in (NOT_SIGNED_IN, "no_kept_session", "session_error", "session_not_kept"):
            self.assertIn(code, REASON_CODES)
            self.assertRegex(code, r"^[a-z0-9_]{1,40}$")


class Capture(io.StringIO):
    def reconfigure(self, **kwargs):  # the scripts call this on the real streams
        pass


def run_main(script, arguments, **keywords) -> tuple[int, str]:
    printed = Capture()
    with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
        try:
            code = script.main(list(arguments), **keywords)
        except SystemExit as stop:  # argparse refused the arguments
            code = stop.code
    return code, printed.getvalue()


class NoMarkerTest(FillerCase):
    def test_11_the_marker_is_nowhere_in_what_a_run_returns_sends_or_prints(self):
        self.assertNotIn(MARKER, repr(LOGIN))
        self.assertNotIn(MARKER, str(LOGIN))
        for name in CASES:
            self.run_case(name)  # the outcome and the trace rows


class FakeKeyring:
    """Stands in for the keyring module."""

    def __init__(self):
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service, name):
        return self.entries.get((service, name))

    def set_password(self, service, name, value):
        self.entries[(service, name)] = value

    def delete_password(self, service, name):
        del self.entries[(service, name)]


class LoginStoreTest(unittest.TestCase):
    def test_12_a_round_trip_in_the_memory_store(self):
        store = MemoryLoginStore()
        self.assertIsNone(store.get(SITE))
        store.set(SITE, LOGIN)
        self.assertEqual(store.get(SITE), LOGIN)
        self.assertIsNone(store.get("automationexercise"))
        self.assertTrue(store.delete(SITE))
        self.assertFalse(store.delete(SITE))
        self.assertIsNone(store.get(SITE))

    def test_12_the_keyring_store_keeps_the_four_fields_under_persona_and_the_site_key(self):
        keyring = FakeKeyring()
        store = KeyringLoginStore(keyring)
        self.assertIsNone(store.get(SITE))
        store.set(SITE, LOGIN)
        self.assertEqual(SERVICE, "persona")
        self.assertEqual(list(keyring.entries), [("persona", SITE)])
        self.assertEqual(
            json.loads(keyring.entries[("persona", SITE)]),
            {
                "username": LOGIN.username, "password": MARKER, "signin_url": SIGNIN_URL,
                "check_url": CHECK_URL,
            },
        )  # fmt: skip
        self.assertEqual(store.get(SITE), LOGIN)
        self.assertTrue(store.delete(SITE))
        self.assertEqual(keyring.entries, {})
        self.assertFalse(store.delete(SITE))

    def test_12_a_stored_value_that_cannot_be_read_is_not_quoted(self):
        keyring = FakeKeyring()
        store = KeyringLoginStore(keyring)
        for value in (MARKER, json.dumps({"password": MARKER}), json.dumps([MARKER])):
            keyring.entries[("persona", SITE)] = value
            with self.assertRaises(LoginStoreError) as raised:
                store.get(SITE)
            self.assertNotIn(MARKER, str(raised.exception))
            self.assertIsNone(raised.exception.__cause__)


class SetLoginScriptTest(unittest.TestCase):
    def run_script(self, answers, password=MARKER, arguments=("--site", SITE), store=None):
        """Run the script with `input` and `getpass` faked. Never touches a real store."""
        store = store if store is not None else MemoryLoginStore()
        answers = list(answers)
        asked = []

        def fake_input(prompt=""):
            asked.append(prompt)
            return answers.pop(0)

        def fake_getpass(prompt=""):
            asked.append(prompt)
            return password

        with (
            mock.patch("builtins.input", fake_input),
            mock.patch.object(set_login_script.getpass, "getpass", fake_getpass),
        ):
            code, printed = run_main(set_login_script, arguments, store=store)
        self.assertNotIn(MARKER, printed)
        return code, printed, store, asked

    def test_13_a_login_is_saved_and_only_the_site_and_the_hosts_are_printed(self):
        code, printed, store, asked = self.run_script([LOGIN.username, SIGNIN_URL, CHECK_URL])
        self.assertEqual(code, 0)
        self.assertEqual(store.get(SITE), LOGIN)
        self.assertEqual(len(asked), 4)
        self.assertEqual(
            printed,
            f"Saved the login for {SITE}. Sign-in host: {HOST}. Check host: {HOST}.\n",
        )
        self.assertNotIn(LOGIN.username, printed)

    def test_13_an_http_address_is_refused(self):
        for answers in (
            [LOGIN.username, f"http://{HOST}/auth/login"],
            [LOGIN.username, SIGNIN_URL, f"http://{HOST}/account"],
            [LOGIN.username, "practicesoftwaretesting.com/auth/login"],
        ):
            code, printed, store, _ = self.run_script(answers)
            self.assertEqual(code, 1, answers)
            self.assertIn("https", printed)
            self.assertIsNone(store.get(SITE))

    def test_13_a_check_address_on_another_host_is_refused(self):
        for address in ("https://other.example.com/account", f"https://www.{HOST}/account"):
            code, printed, store, asked = self.run_script([LOGIN.username, SIGNIN_URL, address])
            self.assertEqual(code, 1, address)
            self.assertIn(f"must be on {HOST}", printed)
            self.assertIsNone(store.get(SITE))
            self.assertEqual(len(asked), 3)  # the password is not asked for

    def test_13_an_unknown_site_is_refused(self):
        code, _, store, asked = self.run_script([], arguments=("--site", "not-a-site"))
        self.assertEqual(code, 2)
        self.assertEqual(asked, [])

    def test_13_a_field_over_300_characters_is_refused(self):
        long_text = "a" * 301
        cases = (
            ([long_text], MARKER),
            ([LOGIN.username, f"https://{HOST}/{long_text}"], MARKER),
            ([LOGIN.username, SIGNIN_URL, f"https://{HOST}/{long_text}"], MARKER),
            ([LOGIN.username, SIGNIN_URL, CHECK_URL], MARKER + long_text),
        )
        for answers, password in cases:
            code, printed, store, _ = self.run_script(answers, password=password)
            self.assertEqual(code, 1, answers)
            self.assertIn("over 300 characters", printed)
            self.assertIsNone(store.get(SITE))
        # 300 characters is allowed.
        code, _, store, _ = self.run_script([LOGIN.username, SIGNIN_URL, CHECK_URL], "p" * 300)
        self.assertEqual(code, 0)

    def test_13_an_empty_field_is_refused(self):
        cases = (
            ([""], MARKER),
            ([LOGIN.username, "  "], MARKER),
            ([LOGIN.username, SIGNIN_URL, ""], MARKER),
            ([LOGIN.username, SIGNIN_URL, CHECK_URL], ""),
        )
        for answers, password in cases:
            code, printed, store, _ = self.run_script(answers, password=password)
            self.assertEqual(code, 1, answers)
            self.assertIn("is empty", printed)
            self.assertIsNone(store.get(SITE))

    def test_13_a_store_error_is_named_by_its_class_only(self):
        class Broken(MemoryLoginStore):
            def set(self, site, login):
                raise RuntimeError(f"could not write {login.password}")

        code, printed, _, _ = self.run_script(
            [LOGIN.username, SIGNIN_URL, CHECK_URL], store=Broken()
        )
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError", printed)

    def test_delete_removes_the_login_and_asks_for_nothing(self):
        store = MemoryLoginStore()
        store.set(SITE, LOGIN)
        code, printed, store, asked = self.run_script(
            [], arguments=("--site", SITE, "--delete"), store=store
        )
        self.assertEqual((code, asked), (0, []))
        self.assertIsNone(store.get(SITE))
        self.assertIn(f"Deleted the login for {SITE}.", printed)
        code, printed, _, _ = self.run_script(
            [], arguments=("--site", SITE, "--delete"), store=store
        )
        self.assertEqual(code, 0)
        self.assertIn("No login is stored", printed)


if __name__ == "__main__":
    unittest.main()
