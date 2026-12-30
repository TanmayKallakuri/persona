"""Step E, with two tests added in the step F1 follow-up: the filler in a real browser,
offline.

Run in the main environment: python -m unittest discover -s tests_browser

A local headless Chrome, a made-up login and made-up hosts. Every request is answered here
from the pages below, so nothing reaches a network. No site, no Kernel browser and no
login store. The whole file is skipped when no local Chrome is found.
"""

import json
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote, unquote, urlsplit

from playwright.sync_api import sync_playwright

from persona import profile_read, signin, steer_signin
from persona.login_store import Login
from persona.models import load_models
from persona.signin import NOT_SIGNED_IN, SIGNED_IN, check_session, sign_in, web_page_open
from persona.spend import SpendGuard
from persona.welcome import only_the_sites_cookies, tab_gone

HOST = "shop.test"
OTHER = "other.test"
USERNAME = "made-up@example.com"
MARKER = "made-up-pass-91c"
SIGNIN_URL = f"https://{HOST}/login"
CHECK_URL = f"https://{HOST}/account"
LOGIN = Login(USERNAME, MARKER, SIGNIN_URL, CHECK_URL)

ACCOUNT = "<h1>Account</h1>"
# A plain form. The hidden fields are not part of the sign-in form.
ONE_STEP = (
    '<form action="/done" method="post"><input type="hidden" name="csrf" value="x">'
    '<input type="text" name="trap" style="display:none">'
    '<input type="email" name="email"><input type="password" name="pw"><button>Go</button></form>'
)
# The password field appears after Enter in the username field. `{extra}` is shown with it.
TWO_STEP = """<input name="user" id="user"><div id="next"></div><script>
document.getElementById('user').addEventListener('keydown', (event) => {
  if (event.key !== 'Enter') return;
  document.getElementById('user').remove();
  document.getElementById('next').innerHTML =
    '<form action="/done" method="post"><input type="password" name="pw"><button>Go</button></form>{extra}';
});
</script>"""
CAPTCHA_FRAME = (
    '<iframe src="https://www.google.com/recaptcha/api2/anchor" width="300" height="80"></iframe>'
)
# After the username the site asks how to sign in, the way a large shop does (step BP): a
# texted code is ticked at first, with its own text fields, and the password field shows
# only once "Use password" is ticked. The button sends whatever way is ticked, so with the
# code still ticked it would text the person. `{ways}` is the list of ways.
WAYS = """<input name="user" id="user"><div id="next"></div><script>
const ways = {ways};
const show = (picked) => {
  const rows = ways.map((way, index) =>
    '<div><input type="radio" name="way" id="w' + index + '"' + (index === picked ? ' checked' : '') + '>'
    + '<label for="w' + index + '">' + way + '</label></div>').join('');
  const field = /^Use password/.test(ways[picked])
    ? '<input type="password" name="pw"><button type="button" id="forgot">Forgot your password?</button>'
    : '<input type="text" name="last4"><input type="text" name="lastname">';
  document.getElementById('next').innerHTML =
    '<form action="/done" method="post">' + rows + field + '<button id="go">Continue</button></form>';
  ways.forEach((way, index) => document.getElementById('w' + index).addEventListener('change', () => show(index)));
  document.getElementById('go').addEventListener('click', (event) => {
    if (!/^Use password/.test(ways[picked])) { event.preventDefault(); fetch('/send-code', {method: 'POST', body: ways[picked]}); }
  });
  const forgot = document.getElementById('forgot');
  if (forgot) forgot.addEventListener('click', () => fetch('/reset', {method: 'POST'}));
};
document.getElementById('user').addEventListener('keydown', (event) => {
  if (event.key !== 'Enter') return;
  document.getElementById('user').remove();
  show(0);
});
</script>"""
SHOP_WAYS = (
    '["Text a code to my account phone number", "Send a code to my email", "Email a sign-in link",'
    ' "Use your Google account", "Use password"]'
)
# A form that keeps its own state from input events and posts that state. It never reads
# the fields.
STATEFUL = """<input type="email" id="email"><input type="password" id="pw"><script>
const state = {email: '', pw: ''};
for (const name of ['email', 'pw']) {
  document.getElementById(name).addEventListener('input', (event) => {
    state[name] = event.target.value;
  });
}
document.getElementById('pw').addEventListener('keydown', async (event) => {
  if (event.key !== 'Enter') return;
  await fetch('/api/login', {method: 'POST', body: JSON.stringify(state)});
  location.href = '/account';
});
</script>"""
# A form that follows its fields the way React does and posts that state. It never reads
# the fields.
FOLLOWS = """<input type="email" id="email"><input type="password" id="pw"><script>
const state = {email: '', pw: ''};
// The field follows its own value through a property on the element, and takes an input
// event as a change only when the value differs from the one it last saw.
function follow(field) {
  const own = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
  let last = '';
  Object.defineProperty(field, 'value', {configurable: true,
    get() { return own.get.call(this); },
    set(text) { last = String(text); own.set.call(this, text); }});
  field.addEventListener('input', () => {
    const now = own.get.call(field);
    if (now !== last) { last = now; state[field.id] = now; }
  });
}
follow(document.getElementById('email'));
follow(document.getElementById('pw'));
document.getElementById('pw').addEventListener('keydown', async (event) => {
  if (event.key !== 'Enter') return;
  await fetch('/api/login', {method: 'POST', body: JSON.stringify(state)});
  location.href = '/account';
});
</script>"""
# Step BA: a single-page form whose answer comes late. It posts at once and stays shown for
# `{wait}` milliseconds, then does `{then}`. The wait is a timer in the page: by then the
# page's network has been quiet for a while, as on a site that is slow to answer.
ANSWERS_LATE = """<input type="email" id="email"><input type="password" id="pw"><script>
document.getElementById('pw').addEventListener('keydown', async (event) => {
  if (event.key !== 'Enter') return;
  await fetch('/api/login', {method: 'POST', body: document.getElementById('pw').value});
  await new Promise((done) => setTimeout(done, {wait}));
  {then}
});
</script>"""
# The form another host shows. It reports every value its password field is given.
OTHER_FORM = """<form action="/done" method="post"><input type="email" name="email">
<input type="password" name="pw" id="pw"><button>Go</button></form><script>
for (const kind of ['input', 'change']) {
  document.getElementById('pw').addEventListener(kind, (event) => {
    navigator.sendBeacon('/got', event.target.value);
  });
}
</script>"""


def moves_after(milliseconds: int) -> str:
    """The plain form on a page that moves itself to the other host."""
    script = f"setTimeout(() => {{ location.href = 'https://{OTHER}/login'; }}, {milliseconds});"
    return f"{ONE_STEP}<script>{script}</script>"


_playwright = None
_browser = None


def setUpModule():
    global _playwright, _browser
    _playwright = sync_playwright().start()
    try:
        _browser = _playwright.chromium.launch(headless=True, channel="chrome")
    except Exception:
        _playwright.stop()
        _playwright = None
        raise unittest.SkipTest("no local Chrome was found") from None


def tearDownModule():
    if _browser is not None:
        _browser.close()
    if _playwright is not None:
        _playwright.stop()


class BrowserCase(unittest.TestCase):
    """Each test gets a new browser context whose every request is answered from `pages`."""

    def open(self, pages: dict[str, str]):
        self.pages = {f"https://{HOST}/account": ACCOUNT, f"https://{HOST}/done": ACCOUNT, **pages}
        self.requests: list[tuple[str, str, str]] = []  # host, path, posted text
        context = _browser.new_context()
        self.addCleanup(context.close)
        context.route("**/*", self.answer)
        return context.new_page()

    def answer(self, route, request):
        parts = urlsplit(request.url)
        self.requests.append((parts.hostname or "", parts.path, request.post_data or ""))
        address = f"https://{parts.netloc}{parts.path}"
        body = self.pages.get(address)
        if body is None:
            route.fulfill(status=404, content_type="text/html", body="")
        else:
            status = getattr(self, "statuses", {}).get(address, 200)
            route.fulfill(status=status, content_type="text/html", body=body)

    def posted(self, host: str) -> str:
        """Everything sent to a host: each request's path and posted text."""
        return "\n".join(f"{path} {text}" for seen, path, text in self.requests if seen == host)

    def everything_sent(self) -> str:
        return "\n".join(f"{host}{path} {text}" for host, path, text in self.requests)


class SignInTest(BrowserCase):
    def test_1_a_one_step_form_signs_in(self):
        page = self.open({SIGNIN_URL: ONE_STEP})
        result = sign_in(page, LOGIN, HOST)
        self.assertEqual((result.outcome, len(result.steps)), (SIGNED_IN, 5))
        sent = self.posted(HOST)
        self.assertIn("/done", sent)
        self.assertIn(MARKER, sent)  # the form posted the made-up password to its own host
        self.assertNotIn(MARKER, repr(result))

    def test_1_a_two_step_form_signs_in(self):
        page = self.open({SIGNIN_URL: TWO_STEP.replace("{extra}", "")})
        result = sign_in(page, LOGIN, HOST)
        self.assertEqual((result.outcome, len(result.steps)), (SIGNED_IN, 5))
        self.assertIn(MARKER, self.posted(HOST))

    def test_bp_a_site_that_asks_how_to_sign_in_gets_the_password_way_and_no_code_is_sent(self):
        page = self.open({SIGNIN_URL: WAYS.replace("{ways}", SHOP_WAYS)})
        result = sign_in(page, LOGIN, HOST)
        self.assertEqual((result.outcome, len(result.steps)), (SIGNED_IN, 5))
        sent = self.posted(HOST)
        self.assertIn(MARKER, sent)
        self.assertIn("/done", sent)
        # The way ticked at first was never sent, and nothing was reset.
        self.assertNotIn("/send-code", sent)
        self.assertNotIn("/reset", sent)

    def test_bp_with_no_way_or_two_ways_by_password_nothing_is_ticked_and_no_password_typed(self):
        for ways in (
            '["Text a code to my account phone number", "Send a code to my email"]',
            '["Text a code to my account phone number", "Use password", "Use password on this device"]',
            '["Text a code to my account phone number", "Email me a link to reset my password"]',
            '["Text a code to my account phone number", "Text me a new password code"]',
        ):
            page = self.open({SIGNIN_URL: WAYS.replace("{ways}", ways)})
            result = sign_in(page, LOGIN, HOST)
            self.assertEqual(result.outcome, "signin_form_unclear", ways)
            self.assertTrue(page.locator("#w0").is_checked(), ways)  # as the site showed it
            sent = self.everything_sent()
            for word in (MARKER, "/send-code", "/reset", "/done"):
                self.assertNotIn(word, sent, ways)

    def test_2_a_form_that_keeps_its_own_state_gets_both_values(self):
        page = self.open({SIGNIN_URL: STATEFUL})
        result = sign_in(page, LOGIN, HOST)
        self.assertEqual(result.outcome, SIGNED_IN)
        bodies = [text for host, path, text in self.requests if path == "/api/login"]
        self.assertEqual(len(bodies), 1)
        self.assertIn(f'"email":"{USERNAME}"', bodies[0])
        self.assertIn(f'"pw":"{MARKER}"', bodies[0])

    def test_9_a_form_that_follows_its_fields_the_way_react_does_gets_both_values(self):
        page = self.open({SIGNIN_URL: FOLLOWS})
        result = sign_in(page, LOGIN, HOST)
        self.assertEqual(result.outcome, SIGNED_IN)
        bodies = [text for host, path, text in self.requests if path == "/api/login"]
        self.assertEqual(len(bodies), 1)
        self.assertIn(f'"email":"{USERNAME}"', bodies[0])
        self.assertIn(f'"pw":"{MARKER}"', bodies[0])

        # A plain assignment leaves the form's state empty: that is what this test is for.
        page = self.open({SIGNIN_URL: FOLLOWS})
        page.goto(SIGNIN_URL)
        plain = "(field) => { field.value = 'made-up'; field.dispatchEvent(new Event('input', {bubbles: true})); }"
        page.locator("#email").evaluate(plain)
        self.assertEqual(page.locator("#email").input_value(), "made-up")
        self.assertEqual(page.evaluate("state.email"), "")
        # The filler's own call on the same kind of field does reach the state.
        handle = page.locator("#pw").element_handle()
        self.assertEqual(handle.evaluate(signin._TYPE_JS, ["made-up-2", HOST, ""]), "typed")
        self.assertEqual(page.evaluate("state.pw"), "made-up-2")

    def test_5_a_disabled_password_field_gets_nothing_typed(self):
        form = ONE_STEP.replace('name="pw"', 'name="pw" disabled')
        page = self.open({SIGNIN_URL: form})
        result = sign_in(page, LOGIN, HOST)
        self.assertEqual(result.outcome, "signin_form_unclear")
        self.assertEqual(page.locator('input[name="pw"]').input_value(), "")
        self.assertNotIn(MARKER, self.everything_sent())

    def test_6_a_captcha_frame_after_the_username_stops_before_the_password(self):
        page = self.open({SIGNIN_URL: TWO_STEP.replace("{extra}", CAPTCHA_FRAME)})
        result = sign_in(page, LOGIN, HOST)
        self.assertEqual((result.outcome, result.danger_kind), ("captcha", "captcha"))
        self.assertEqual(len(result.steps), 3)
        self.assertEqual(page.locator('input[name="pw"]').input_value(), "")
        self.assertNotIn(MARKER, self.everything_sent())

    def test_7_a_page_that_moves_itself_never_gives_the_other_host_the_password(self):
        outcomes = []
        for milliseconds in (40, 50, 60, 70, 80, 90, 100, 110, 120):
            with self.subTest(milliseconds=milliseconds):
                page = self.open(
                    {SIGNIN_URL: moves_after(milliseconds), f"https://{OTHER}/login": OTHER_FORM}
                )
                result = sign_in(page, LOGIN, HOST)
                # The pass may finish on its own host before the page moves. Whatever the
                # outcome, the other host is sent nothing that holds the password.
                outcomes.append(result.outcome)
                self.assertNotIn(MARKER, self.posted(OTHER))
                if urlsplit(page.url).hostname == OTHER:
                    self.assertEqual(page.locator("#pw").input_value(), "")
                self.assertNotIn(MARKER, repr(result))
        # In at least one run the page did move under the filler.
        self.assertTrue(any(outcome != SIGNED_IN for outcome in outcomes), outcomes)


    def answers_late(self, wait: int, then: str):
        form = ANSWERS_LATE.replace("{wait}", str(wait)).replace("{then}", then)
        page = self.open({SIGNIN_URL: form})
        result = sign_in(page, LOGIN, HOST)
        # One pass: the password was posted once, whatever the wait saw.
        posts = [text for _, path, text in self.requests if path == "/api/login"]
        self.assertEqual(posts, [MARKER])
        self.assertEqual([path for _, path, _ in self.requests].count("/login"), 1)
        self.assertNotIn(MARKER, repr(result))
        return result

    def test_ba_a_form_that_answers_after_the_page_went_quiet_is_not_a_rejection(self):
        # Longer than the pause after Enter: without the wait this read as a rejection.
        wait = signin.SETTLE_PAUSE_MS + 1_500
        result = self.answers_late(wait, "location.href = '/account';")
        self.assertEqual((result.outcome, len(result.steps)), (SIGNED_IN, 5))
        self.assertGreaterEqual(result.steps[3]["latency_ms"], wait)  # the submit step waited

    def test_ba_a_form_that_is_still_shown_when_the_time_is_up_is_a_rejection(self):
        with mock.patch.object(signin, "ANSWER_WAIT_MS", 1_000):
            result = self.answers_late(60_000, "")
        self.assertEqual((result.outcome, len(result.steps)), ("signin_rejected", 5))
        self.assertGreaterEqual(result.steps[3]["latency_ms"], signin.SETTLE_PAUSE_MS + 1_000)


# Step BR: a single page that answers the password with a field for a code, as a shop does.
# `{field}` is what it shows. Enter in that field posts what was typed, waits `{wait}`
# milliseconds and moves on to the account when the code is `{code}`. `{meanwhile}` runs
# once the code field is shown.
CODE_STEP = """<div id="form"><input type="email" id="email"><input type="password" id="pw"></div><script>
document.getElementById('pw').addEventListener('keydown', async (event) => {
  if (event.key !== 'Enter') return;
  await fetch('/api/login', {method: 'POST', body: 'the password was sent'});
  document.getElementById('form').innerHTML = '{field}';
  const field = document.querySelector('#form input');
  field.addEventListener('keydown', async (pressed) => {
    if (pressed.key !== 'Enter') return;
    await fetch('/api/code', {method: 'POST', body: field.value});
    await new Promise((done) => setTimeout(done, {wait}));
    if (field.value === '{code}') location.href = '/account';
  });
  {meanwhile}
});
</script>"""
CODE = "482913"
CODE_FIELD = '<input type="tel" name="verificationCode" inputmode="numeric" autocomplete="one-time-code">'


class Door:
    """The code door: each take hands out the next answer, then None."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    @property
    def door(self):
        def take():
            self.calls.append("take")
            return self.answers.pop(0) if self.answers else None

        return signin.CodeDoor(want=lambda: self.calls.append("want"), take=take, close=lambda: self.calls.append("close"))


class CodeStepTest(BrowserCase):
    """Step BR in a real Chrome: the page asks for a code and the one the user gave is typed."""

    def code_step(self, door, field=CODE_FIELD, wait=0, meanwhile=""):
        page = self.open({
            SIGNIN_URL: CODE_STEP.replace("{field}", field).replace("{wait}", str(wait))
            .replace("{code}", CODE).replace("{meanwhile}", meanwhile)
        })  # fmt: skip
        with mock.patch.object(signin, "CODE_ASK_MS", 200):
            result = sign_in(page, LOGIN, HOST, code_door=door.door)
        self.assertNotIn(CODE, repr(result))
        self.assertNotIn(MARKER, repr(result))
        return result

    def codes_posted(self) -> list[str]:
        return [text for host, path, text in self.requests if (host, path) == (HOST, "/api/code")]

    def test_br_a_site_that_asks_for_a_code_gets_the_one_the_user_gave_once(self):
        door = Door(None, None, CODE, "222222")
        result = self.code_step(door)
        self.assertEqual(result.outcome, SIGNED_IN)
        self.assertEqual(
            [row["tool"] for row in result.steps],
            ["signin_open", "signin_fill_username", "signin_fill_password", "signin_submit", "signin_fill_code", "signin_check"],
        )
        self.assertEqual(result.steps[4]["args_redacted"], {"fields": "2"})
        self.assertEqual(self.codes_posted(), [CODE])
        self.assertEqual(door.calls, ["want", "take", "take", "take", "close"])

    def test_br_a_code_that_is_answered_late_is_not_a_rejection(self):
        wait = signin.SETTLE_PAUSE_MS + 1_500
        result = self.code_step(Door(CODE), wait=wait)
        self.assertEqual(result.outcome, SIGNED_IN)
        self.assertGreaterEqual(result.steps[4]["latency_ms"], wait)

    def test_br_a_code_the_site_does_not_take_is_a_rejection_and_no_second_is_typed(self):
        door = Door("111111", CODE)
        with mock.patch.object(signin, "ANSWER_WAIT_MS", 1_000):
            result = self.code_step(door)
        self.assertEqual(result.outcome, "signin_rejected")
        self.assertEqual(self.codes_posted(), ["111111"])
        self.assertEqual(door.calls, ["want", "take", "close"])

    def test_br_a_page_that_changed_while_the_code_was_waited_for_gets_no_code(self):
        # Four seconds after the code field showed: the sign-in has looked at the page by
        # then and is waiting. The code comes about three seconds after that.
        swap = "setTimeout(() => { document.getElementById('form').innerHTML = '<input name=\\'search\\'>'; }, 4000);"
        door = Door(*[None] * 30, CODE)
        result = self.code_step(door, meanwhile=swap)
        self.assertEqual(door.calls[0], "want")  # it did reach the code step
        self.assertEqual(result.outcome, "signin_form_unclear")
        self.assertEqual(self.codes_posted(), [])
        self.assertNotIn(CODE, self.everything_sent())

    def test_br_a_field_that_is_no_plain_code_field_gets_no_code_and_nobody_is_asked(self):
        for field in (
            '<input name="promoCode">', '<input name="securityCode" autocomplete="cc-csc">',
            '<input type="radio" name="code" checked>',
            '<input name="otp"><input name="otp2">',
        ):  # fmt: skip
            door = Door(CODE)
            result = self.code_step(door, field=field)
            self.assertEqual(result.outcome, "unexpected_mfa", field)
            self.assertEqual((door.calls, self.codes_posted()), ([], []), field)
            self.assertRegex(result.steps[-1]["args_redacted"]["fields"], r"^[012]+$", field)

    def test_br_which_fields_chrome_takes_for_a_plain_code_field(self):
        fields = [
            ('<input name="otp">', 2), ('<input type="tel" id="verificationCode">', 2),
            ('<input autocomplete="one-time-code">', 2), ('<input type="number" name="mfa-code">', 2),
            ('<input name="oneTimePasscode">', 2), ('<input type="text" name="twoFactorCode">', 2),
            ('<input name="promoCode">', 1), ('<input name="securityCode">', 1), ('<input name="postcode">', 1),
            ('<input type="radio" name="code">', 1), ('<input type="checkbox" autocomplete="one-time-code">', 1),
            ('<input type="radio" name="way">', 0), ('<input type="search" name="q">', 0), ('<input name="email">', 0),
        ]  # fmt: skip
        hidden = '<input name="otp" style="display:none"><input type="hidden" name="code">'
        page = self.open({SIGNIN_URL: hidden + "".join(markup for markup, _ in fields)})
        page.goto(SIGNIN_URL)
        self.assertEqual(signin._code_fields(page), [kind for _, kind in fields])


class PersonSignInBrowserTest(BrowserCase):
    """Step BS in a real Chrome: the person has the site's page, and code only puts a mailed
    code into it."""

    def mailed(self, body, code=CODE, meanwhile=None):
        """The person's page shows `body`. Returns what stands in its first field when they
        come back, the trace row, and the hosts the mail was looked in for."""
        page = self.open({SIGNIN_URL: '<a href="/asks">Sign in</a>', f"https://{HOST}/asks": body})
        asked: list[str] = []
        stood: list[str] = []

        def look(host):
            asked.append(host)
            if meanwhile:
                page.evaluate(meanwhile)
            return code

        def done():
            if len(asked) < 2 and len(stood) < 4:
                stood.append(page.locator("input").first.input_value())
                return False
            return True

        door = signin.ViewDoor(open=lambda: None, done=done, close=lambda: None, code=look)
        with mock.patch.object(signin, "VIEW_ASK_MS", 100), mock.patch.object(signin, "SETTLE_PAUSE_MS", 100), mock.patch.object(signin, "FIELD_WAIT_MS", 300):
            result = signin.user_sign_in(page, SIGNIN_URL, HOST, door, [HOST])
        self.assertNotIn(CODE, repr(result))
        self.assertNotIn(CODE, self.everything_sent())  # nothing is pressed: nothing is sent
        noted = next(row["args_redacted"] for row in result.steps if row["tool"] == "signin_by_person")
        return stood[-1], noted, asked

    def test_a_mailed_code_is_put_into_the_empty_code_field_once_and_not_sent(self):
        heard = "<p id=heard></p><script>document.querySelector('input').addEventListener('input', (e) => { document.getElementById('heard').textContent += e.target.value; });</script>"
        stands, noted, asked = self.mailed(f"<form>{CODE_FIELD}<button>Continue</button></form>{heard}")
        self.assertEqual((stands, noted, asked), (CODE, {"code": "from_mail"}, [HOST]))

    def test_no_mail_is_looked_in_unless_the_page_waits_for_one_code(self):
        for body in (
            ONE_STEP, CODE_FIELD + '<input type="password" name="p">', CODE_FIELD.replace("<input", '<input value="48"'),
            '<input name="promoCode">', '<input name="otp"><input name="otp2">',
        ):  # fmt: skip
            stands, noted, asked = self.mailed(body)
            self.assertNotEqual(stands, CODE, body)
            self.assertEqual((noted, asked), ({}, []), body)

    def test_a_field_the_person_filled_and_a_page_that_moved_on_get_no_code(self):
        for meanwhile in ("document.querySelector('input').value = '77'", "document.body.innerHTML = '<input name=search>'"):
            stands, noted, asked = self.mailed(CODE_FIELD, meanwhile=meanwhile)
            self.assertNotEqual(stands, CODE, meanwhile)
            self.assertEqual((noted, asked), ({}, [HOST]), meanwhile)

    def test_what_is_no_code_is_not_typed(self):
        for code in (None, "12", "abc123", 482913):
            stands, noted, _ = self.mailed(CODE_FIELD, code=code)
            self.assertEqual((stands, noted), ("", {}), code)


FRONT = f"https://{HOST}/"
WWW = f"www.{HOST}"
HOSTS = [HOST, f"*.{HOST}"]
NEWSLETTER = '<form action="/subscribe" method="post">Our newsletter <input type="email" name="email"><button>Go</button></form>'
SEARCH = '<form action="/search"><input name="q" type="text"><button>Search</button></form>'
HEADER = f'<header>{SEARCH}<a href="/login">Sign in</a></header><h1>Shop</h1>{NEWSLETTER}'


class OwnLoginTest(BrowserCase):
    """Step CI: a site out of the person's password file, which nobody described. Code finds
    its sign-in form, types the login once, and the person is let in only when the page that
    asked for a sign-in still asks for one."""

    def answer(self, route, request):
        """A page given as a pair shows its second half once the site took the login, and the
        code too where the site asks for one."""
        parts = urlsplit(request.url)
        if request.method == "POST":
            self.steps.append(parts.path)
        needed = ["/done", "/code"] if self.asks_for_code else ["/done"]
        signed_in = self.takes and self.steps == needed
        self.pages.update({url: pair[signed_in] for url, pair in self.pairs.items()})
        super().answer(route, request)

    steer = None  # the model's hand on the sign-in, where a test gives one

    def own(self, pages, start=SIGNIN_URL, takes=True, code=False, person=None, mail=None, login=LOGIN, domain=HOST, present=True):
        self.takes, self.asks_for_code, self.steps = takes, code, []
        self.pairs = {url: body for url, body in pages.items() if isinstance(body, tuple)}
        page = self.open({url: body for url, body in pages.items() if isinstance(body, str)})
        self.seen: list[str] = []  # the address the person is shown

        def done():
            return person is None or person(page) is not False  # False: they said nothing yet

        door = signin.ViewDoor(lambda: self.seen.append(page.url), done, lambda: None, mail, present)
        with (
            mock.patch.object(signin, "VIEW_WAIT_SECONDS", 4),
            mock.patch.object(signin, "MAIL_WAIT_SECONDS", 0.3), mock.patch.object(signin, "VIEW_ASK_MS", 100),
            mock.patch.object(signin, "FIELD_WAIT_MS", 500), mock.patch.object(signin, "SETTLE_PAUSE_MS", 300),
            mock.patch.object(signin, "ANSWER_WAIT_MS", 1_000),
        ):  # fmt: skip
            result = signin.user_sign_in(page, start, domain, door, [domain, f"*.{domain}"], login, self.steer)
        self.tools = [row["tool"] for row in result.steps]
        self.check = result.steps[-1]["args_redacted"].get("check")
        self.assertNotIn(CODE, repr(result))
        self.assertNotIn(MARKER, repr(result))
        self.assertNotIn(USERNAME, repr(result))
        self.assertNotIn("/subscribe", self.steps)
        self.assertNotIn("/search", self.steps)
        self.assertEqual(len(page.context.pages), 1)  # the look's own tab is gone
        return result

    def assert_nothing_typed(self):
        self.assertNotIn(MARKER, self.everything_sent())
        self.assertNotIn(quote(USERNAME), self.everything_sent())
        self.assertNotIn("signin_fill_username", self.tools)
        self.assertEqual(len(self.seen), 1)  # it is the person's turn

    def test_a_login_the_site_takes_signs_in_with_nobody_asked(self):
        for name, form in (
            ("one step", ONE_STEP), ("two steps", TWO_STEP.replace("{extra}", "")),
            ("a search and a newsletter beside it", SEARCH + ONE_STEP + NEWSLETTER),
            ("two steps with a newsletter", TWO_STEP.replace("{extra}", "") + NEWSLETTER),
        ):  # fmt: skip
            with self.subTest(name):
                self.assertEqual(self.own({SIGNIN_URL: (form, ACCOUNT)}).outcome, SIGNED_IN)
                self.assertEqual(self.seen, [])
                self.assertEqual((self.tools[0], self.tools[-1]), ("signin_open", "signin_look"))
                self.assertEqual(self.everything_sent().count(MARKER), 1)

    def test_from_the_front_door_the_sites_own_sign_in_control_is_followed(self):
        signed_in_front = HEADER.replace("Sign in", "Hello, Ada")
        by_script = HEADER.replace('<a href="/login">Sign in</a>', """<button onclick="location.href='/login'">Log in</button>""")
        for name, front in (("a link", HEADER), ("a button", by_script)):
            for start in (FRONT, f"https://{HOST}/an-old-page"):  # the old page answers 404
                with self.subTest(name, start=start):
                    result = self.own({FRONT: (front, signed_in_front), SIGNIN_URL: ONE_STEP}, start=start)
                    self.assertEqual((result.outcome, self.seen), (SIGNED_IN, []))
                    self.assertIn("signin_follow", self.tools)
                    self.assertEqual(self.everything_sent().count(MARKER), 1)

    def test_a_password_page_opened_by_itself_is_left_for_the_front_door(self):
        """A browser saves a login on the page that took the password. In a sign-in of two
        pages that is the second, and the site would not know whose password it is."""
        alone = f"https://{HOST}/login/enter-password"
        page = SEARCH + '<form action="/done" method="post"><input type="email" hidden><input type="password" name="pw"><button>Go</button></form>'
        two = TWO_STEP.replace("{extra}", "")
        result = self.own({alone: page, FRONT: (HEADER, HEADER.replace("Sign in", "Hello, Ada")), SIGNIN_URL: two}, start=alone)
        self.assertEqual((result.outcome, self.seen, self.steps), (SIGNED_IN, [], ["/done"]))
        self.assertEqual(result.steps[0]["reason_code"], "signin_password_alone")
        self.assertEqual(self.everything_sent().count(MARKER), 1)
        # With no other way in, the person has that page, and nothing was typed.
        self.own({alone: page}, start=alone)
        self.assertEqual(self.seen, [alone])
        self.assert_nothing_typed()

    def test_an_address_that_signs_nobody_in_is_not_opened_when_the_front_door_leads_on(self):
        for path in ("/user/7/edit", "/join", "/"):
            self.statuses = {f"https://id.{HOST}{path}": 500, f"https://{HOST}/user/7/edit": 403}
            pages = {FRONT: (HEADER, HEADER.replace("Sign in", "Hello, Ada")), SIGNIN_URL: ONE_STEP}
            result = self.own(pages, start=f"https://{HOST}{path}")
            self.assertEqual((result.outcome, self.seen), (SIGNED_IN, []))
            self.assertEqual([seen for _, seen, _ in self.requests][:2], ["/", "/login"])
            self.assertNotIn("/user/7/edit", self.everything_sent())

    def test_a_site_that_signs_in_on_another_host_of_its_domain_gets_the_login_there(self):
        there = f"https://id.{HOST}/login"
        front = HEADER.replace("/login", there)
        result = self.own({FRONT: (front, ACCOUNT), there: ONE_STEP, f"https://id.{HOST}/done": ACCOUNT}, start=FRONT)
        self.assertEqual((result.outcome, self.seen), (SIGNED_IN, []))
        self.assertIn(MARKER, self.posted(f"id.{HOST}"))

    def test_a_login_is_never_typed_off_its_domain(self):
        for there in (f"https://{OTHER}/login", f"https://not{HOST}/login", f"http://{HOST}/login", f"https://{HOST}:8443/login"):
            with self.subTest(there=there):
                self.own({FRONT: HEADER.replace("/login", there), there: ONE_STEP}, start=FRONT)
                self.assert_nothing_typed()

    def test_a_page_that_leaves_a_doubt_gets_nothing_typed(self):
        sign_up = ONE_STEP.replace("<button>Go", "<button>Create account")
        for name, body in (
            ("a newsletter alone", NEWSLETTER),
            ("a form to sign up", sign_up),
            ("a new password", ONE_STEP.replace('type="password"', 'type="password" autocomplete="new-password"')),
            ("a name, an address and a password", ONE_STEP.replace('<input type="email"', '<input name="first"><input type="email"')),
            ("two passwords", ONE_STEP.replace('name="pw">', 'name="pw"><input type="password" name="again">')),
            ("two fields for a name", '<input name="user"><input name="email" type="email">'),
            ("another service only", '<a href="/go">Sign in with Google</a>'),
            ("a page about signing in", '<a href="/go">Sign in &amp; security</a><a href="/go">Login history</a>'),
        ):  # fmt: skip
            with self.subTest(name):
                self.own({SIGNIN_URL: body, FRONT: "<h1>Shop</h1>"})
                self.assert_nothing_typed()
                self.assertNotIn("/go", self.everything_sent())

    def test_a_front_door_with_a_field_for_an_address_gets_none(self):
        """An address alone could be a newsletter's, whatever the field is called."""
        lone = '<form action="/subscribe" method="post"><input type="email" name="user-email"><button>Go</button></form>'
        self.own({FRONT: lone}, start=FRONT)
        self.assert_nothing_typed()

    def test_a_site_that_never_asked_for_a_sign_in_is_looked_at_where_the_sign_in_led(self):
        for there, says in (('<a href="/bye">Bye, Ada</a>', None), (ACCOUNT, "empty_page"), (HEADER, "login_form"), (ONE_STEP, "login_form")):
            with self.subTest(says or SIGNED_IN):
                result = self.own(
                    {FRONT: "<h1>Bienvenue</h1>", f"https://{HOST}/mine": there}, start=FRONT, login=None,
                    person=lambda page: page.goto(f"https://{HOST}/mine?from=signin#top"),
                )  # fmt: skip
                self.assertEqual((result.outcome, self.check), (SIGNED_IN if says is None else "user_signin_not_confirmed", says))
                self.assertEqual(result.steps[-1]["args_redacted"]["url"], f"https://{HOST}/mine")

    def test_a_sign_in_that_runs_by_itself_shows_its_page_to_nobody(self):
        self.assertEqual(self.own({SIGNIN_URL: (ONE_STEP, ACCOUNT)}, present=False).outcome, SIGNED_IN)
        for name, pages, more in (
            ("a login that is not taken", {SIGNIN_URL: ONE_STEP, f"https://{HOST}/done": ONE_STEP}, {"takes": False}),
            ("a puzzle", {SIGNIN_URL: ONE_STEP + CAPTCHA_FRAME}, {}),
            ("no login", {SIGNIN_URL: ONE_STEP}, {"login": None}),
        ):  # fmt: skip
            with self.subTest(name):
                result = self.own(pages, present=False, person=lambda page: self.fail("nobody is there to ask"), **more)
                self.assertEqual((result.outcome, result.danger_kind, self.seen), ("person_needed", "", []))
                self.assertEqual((self.tools[-1], result.steps[-1]["reason_code"]), ("signin_by_person", "person_needed"))
                self.assertLessEqual(self.everything_sent().count(MARKER), 1)

    def test_a_person_who_signed_in_need_not_say_so(self):
        front = (HEADER, HEADER.replace("Sign in", "Hello, Ada"))
        pages = {FRONT: front, SIGNIN_URL: ONE_STEP}

        def signs_in(page):
            if not self.steps:
                page.fill('[type="email"]', "me@made-up.invalid")
                page.fill('[type="password"]', "mine")
                self.assertEqual(len(page.context.pages), 1)
                page.click("button")
                page.wait_for_url("**/done")
            return False

        result = self.own(pages, start=FRONT, login=None, person=signs_in)
        self.assertEqual((result.outcome, self.tools[-1]), (SIGNED_IN, "signin_check"))
        self.assertEqual(result.steps[-2]["args_redacted"], {"seen": "signed_in"})
        # While the page asks, and while they type on one that does not, no other tab is opened.
        tabs: list[int] = []

        def types(page):
            page.context.on("page", lambda tab: tabs.append(1))
            page.evaluate("document.querySelector('input').focus()")
            return False

        for body in (ONE_STEP, '<input name="number">'):
            result = self.own({**pages, SIGNIN_URL: body}, start=FRONT, login=None, person=types)
            self.assertEqual((result.outcome, tabs), ("user_signin_not_finished", []))

    def test_with_no_login_the_person_does_it_all_and_the_site_says_whether_they_did(self):
        def signs_in(page):
            self.steps.append("/done")

        front = (HEADER, HEADER.replace("Sign in", "Hello, Ada"))
        result = self.own({FRONT: front, SIGNIN_URL: ONE_STEP}, start=FRONT, login=None, person=signs_in)
        self.assertEqual((result.outcome, self.seen), (SIGNED_IN, [SIGNIN_URL]))
        self.assertEqual(self.tools, ["signin_open", "signin_follow", "signin_by_person", "signin_check"])
        self.assertEqual([text for _, _, text in self.requests if text], [])  # nothing was sent
        result = self.own({FRONT: front, SIGNIN_URL: ONE_STEP}, start=FRONT, login=None)
        self.assertEqual((result.outcome, self.check), ("user_signin_not_confirmed", "login_form"))

    def test_a_site_that_asks_for_a_code_shows_the_person_that_very_page(self):
        code = '<form action="/code" method="post"><input name="otp" autocomplete="one-time-code"><button>Go</button></form>'
        result = self.own(
            {SIGNIN_URL: (ONE_STEP, ACCOUNT), f"https://{HOST}/done": code, f"https://{HOST}/code": ACCOUNT}, code=True,
            person=lambda page: (page.fill("input", "123456"), page.click("button"), page.wait_for_url("**/code")),
        )  # fmt: skip
        self.assertEqual(result.outcome, SIGNED_IN)
        self.assertEqual(self.seen, [f"https://{HOST}/done"])
        self.assertEqual(self.steps, ["/done", "/code"])
        self.assertEqual(self.everything_sent().count(MARKER), 1)

    def test_a_mailed_code_is_typed_and_sent_once_after_the_login(self):
        code = f'<form action="/code" method="post">{CODE_FIELD}<button>Go</button></form>'
        pages = {SIGNIN_URL: (ONE_STEP, ACCOUNT), f"https://{HOST}/done": code, f"https://{HOST}/code": ACCOUNT}
        mails = iter([None, CODE])  # it takes a moment to arrive
        result = self.own(pages, code=True, mail=lambda host: next(mails, None))
        self.assertEqual((result.outcome, self.seen, self.steps), (SIGNED_IN, [], ["/done", "/code"]))
        self.assertEqual(self.everything_sent().count(CODE), 1)
        # No mail in time: nothing is typed, and the person has the page that asks.
        self.own(pages, code=True, mail=lambda host: None)
        self.assertEqual((self.seen, self.steps), ([f"https://{HOST}/done"], ["/done"]))
        # A code the site does not take is not followed by a second.
        pages[f"https://{HOST}/code"] = code
        self.own(pages, takes=False, code=True, mail=lambda host: CODE)
        self.assertEqual((self.seen, self.steps), ([f"https://{HOST}/code"], ["/done", "/code"]))

    def test_the_look_carries_personas_name_where_a_site_asks_for_it(self):
        """The look's own tab is named, so the name stays when the site moves that tab on.
        The page says it itself: what a routed request carries is not shown to a test."""
        named: list[str] = []
        real = self.answer

        def answer(route, request):
            if request.url.startswith(f"https://{HOST}/again"):
                named.append(unquote(urlsplit(request.url).query))
            real(route, request)

        moves = f"<script>location.href = 'https://{HOST}/again?' + encodeURIComponent(navigator.userAgent);</script>"
        pages = {SIGNIN_URL: (ONE_STEP, moves), f"https://{HOST}/done": "<p>ok</p>", f"https://{HOST}/again": ONE_STEP}
        with mock.patch("persona.browser.NAMED_TO", (HOST,)), mock.patch.object(self, "answer", answer):
            self.own(pages)
        self.assertEqual(len(self.seen), 1)  # not signed in there: the person's turn
        self.assertRegex(named[0], r"^Mozilla/5\.0 .* Agent/Persona$")

    def test_a_login_the_site_does_not_take_is_typed_once_and_left_to_the_person(self):
        result = self.own({SIGNIN_URL: ONE_STEP, f"https://{HOST}/done": ONE_STEP}, takes=False)
        self.assertEqual((result.outcome, self.check), ("user_signin_not_confirmed", "login_form"))
        self.assertEqual(len(self.seen), 1)
        self.assertEqual(self.everything_sent().count(MARKER), 1)

    def test_what_the_site_answers_when_it_is_asked_again_is_told_in_one_fixed_word(self):
        real = self.answer

        def answer(route, request):  # what the person did not finish shows when it is opened again
            if self.seen:
                self.statuses = {SIGNIN_URL: status}
            real(route, request)

        away = f"<script>location.replace('https://{OTHER}/start')</script>"
        for status, body, word in ((401, ONE_STEP, "unauthorized"), (500, ONE_STEP, "site_error"), (200, away, "redirect")):
            with self.subTest(word), mock.patch.object(self, "answer", answer):
                self.statuses = {}
                pages = {SIGNIN_URL: (ONE_STEP, body), f"https://{OTHER}/start": "<h1>Elsewhere</h1>"}
                result = self.own(pages, login=None, person=lambda page: self.steps.append("/done"))
                self.assertEqual((result.outcome, self.check), ("user_signin_not_confirmed", word))

    def test_a_captcha_is_never_answered_by_code(self):
        self.own({SIGNIN_URL: TWO_STEP.replace("{extra}", CAPTCHA_FRAME)})
        self.assertEqual(len(self.seen), 1)
        self.assertNotIn(MARKER, self.everything_sent())
        for pages in ({SIGNIN_URL: ONE_STEP + CAPTCHA_FRAME}, {FRONT: HEADER, SIGNIN_URL: ONE_STEP + CAPTCHA_FRAME}):
            result = self.own(pages, start=next(iter(pages)))
            self.assertIn("captcha", [row["reason_code"] for row in result.steps])
            self.assertEqual(self.seen, [SIGNIN_URL])  # a puzzle is the person's to answer
            self.assertEqual([text for _, _, text in self.requests if text], [])

    def test_the_badge_of_a_check_that_runs_unseen_is_no_puzzle(self):
        badge = CAPTCHA_FRAME.replace("api2/anchor", "api2/anchor?k=x&size=invisible&cb=y")
        self.assertEqual(self.own({SIGNIN_URL: (ONE_STEP + badge, ACCOUNT)}).outcome, SIGNED_IN)

    def test_a_site_that_blocks_ends_the_pass_and_nobody_is_let_in(self):
        for status in (403, 429):
            for address, body in ((SIGNIN_URL, "<h1>No</h1>"), (SIGNIN_URL, ""), (FRONT, "<h1>No</h1>")):
                self.statuses = {address: status}
                result = self.own({FRONT: HEADER, address: body}, start=SIGNIN_URL)
                self.assertEqual((result.outcome, result.danger_kind, self.seen), (f"http_{status}",) * 2 + ([],))
        real = self.answer  # one that blocks only after the password

        def answer(route, request):
            self.statuses = {SIGNIN_URL: 403} if self.steps else {}
            real(route, request)

        with mock.patch.object(self, "answer", answer):
            result = self.own({SIGNIN_URL: ONE_STEP})
        self.assertEqual((result.outcome, self.seen, self.everything_sent().count(MARKER)), ("http_403", [], 1))


def told(content, name):
    """The id of what the open page calls `name`, among all that the model was shown."""
    groups = ("fields", "choices", "buttons", "links")
    return next(item["id"] for group in groups for item in content[group] if item["name"] == name)


class SteeredSignInTest(OwnLoginTest):
    """Step CK: where code stops, the model says what to do and code does it. The model here
    is a list of steps, each given what the model was shown. The tests of code alone run once
    more with it in the room, and may not change."""

    def setUp(self):
        self.shown: list[dict] = []
        self.offered: list[dict] = []
        self.plan = []  # with no step left the model leaves it to the person
        self.addCleanup(self.nothing_of_the_login_was_told)

    def nothing_of_the_login_was_told(self):
        self.assertNotRegex(json.dumps(self.shown).lower(), f"{MARKER}|{USERNAME}|{CODE}")

    def ask(self, model, messages, schema, name):
        content = json.loads(messages[1]["content"])
        self.shown.append(content)
        self.offered.append({key: value["enum"] for key, value in schema["properties"].items()})
        step = self.plan.pop(0) if self.plan else {"step": "person"}
        answer = {key: "none" for key in schema["properties"]} | (step(content) if callable(step) else step)
        if isinstance(answer.get("step"), Exception):
            raise answer["step"]
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=7, completion_tokens=3),
            choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(answer)))],
        )

    def steer(self, *given):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(steer_signin, "PRESS_MS", 500):
            guard = SpendGuard(cap_usd=1.0, path=Path(folder) / "spend.json")
            return steer_signin.steer(*given, guard, load_models().model_for(steer_signin.ROLE), self.ask)

    def press(self, name):
        return lambda content: {"step": "press", "press": told(content, name)}

    def login(self, name=None, password=None, send=None):
        def step(content):
            named = {"name_field": name, "password_field": password, "send": send}
            return {"step": "login", **{key: told(content, value) for key, value in named.items() if value}}

        return step

    def test_ck_a_form_code_does_not_know_is_filled_in_the_way_the_model_says(self):
        for name, form in (
            ("a store number beside it", ONE_STEP.replace("<input type=\"email\"", "<input name=\"store\"><input type=\"email\"")),
            ("a new password beside it", ONE_STEP + '<form action="/subscribe"><input type="password" name="new"></form>'),
        ):  # fmt: skip
            with self.subTest(name):
                self.plan = [self.login("email", "pw", "Go")]
                result = self.own({SIGNIN_URL: (form, ACCOUNT)})
                self.assertEqual((result.outcome, self.seen, self.steps), (SIGNED_IN, [], ["/done"]))
                self.assertEqual(self.everything_sent().count(MARKER), 1)
                row = next(row for row in result.steps if row["tool"] == "signin_steer")
                self.assertEqual((row["tokens_in"], row["tokens_out"]), (7, 3))
                self.assertRegex(row["args_redacted"].pop("shown"), r"^f[12] p[12] c0 b1 l0$")
                self.assertEqual(row["args_redacted"], {"step": "login", "sent": "login", "answer": "200"})

    def test_ck_the_model_finds_the_way_to_the_form(self):
        """No control says "Sign in": a menu opens it, behind a notice, in a tab of its own."""
        form = ONE_STEP.replace("<input type=\"email\"", "<input name=\"store\"><input type=\"email\"")
        front = """<div id=n style="position:fixed;inset:0;background:#fff"><button onclick="n.remove()">Only what is needed</button></div>
          <div role="button" onclick="m.hidden = false">Me</div><div id=m hidden><a href="/login" target="_blank">My page</a></div>"""
        self.plan = [self.press("Only what is needed"), self.press("Me"), self.press("My page"), self.login("email", "pw")]
        result = self.own({FRONT: front, SIGNIN_URL: (form, ACCOUNT)}, start=FRONT)
        self.assertEqual((result.outcome, self.seen, self.steps), (SIGNED_IN, [], ["/done"]))
        self.assertEqual([step["step"] for step in self.shown[-1]["done"]], ["press"] * 3)

    def test_ck_a_site_that_asks_how_to_sign_in_gets_the_way_the_model_picks(self):
        ways = WAYS.replace("{ways}", '["Text me a code", "Use password for my account", "Use password or mail"]')
        self.plan = [self.press("Use password for my account"), self.login(password="pw", send="Continue")]
        result = self.own({SIGNIN_URL: (ways, ACCOUNT)})
        self.assertEqual((result.outcome, self.seen), (SIGNED_IN, []))
        self.assertNotIn("/send-code", self.everything_sent())
        self.assertNotIn("Forgot your password?", json.dumps(self.shown))

    def test_ck_a_notice_after_the_login_is_put_away_and_nothing_is_pressed_once_signed_in(self):
        """The site has the person signed in only once its question is answered."""
        asks = '<h1>Stay signed in?</h1><form action="/code" method="post"><button>Not now</button></form>'
        self.plan = [self.press("Not now"), self.press("Not now")]
        result = self.own({SIGNIN_URL: (ONE_STEP, ACCOUNT), f"https://{HOST}/done": asks, f"https://{HOST}/code": asks}, code=True)
        self.assertEqual((result.outcome, self.seen, self.steps), (SIGNED_IN, [], ["/done", "/code"]))
        self.assertEqual((len(self.plan), self.shown[0]["login"]), (1, "used"))

    def test_ck_a_mailed_code_is_asked_for_and_typed_where_the_model_says(self):
        digits = "".join('<input maxlength="1" aria-label="Digit %d">' % (n + 1) for n in range(6))
        joined = "<script>document.forms[0].onsubmit = (e) => { e.target.all.value = [...document.querySelectorAll('[maxlength]')].map((d) => d.value).join(''); }</script>"
        for name, field, label in (
            ("one field", '<input name="x7" aria-label="Your number">', "Your number"),
            ("a field for each digit", digits + '<input type="hidden" name="all">' + joined, "Digit 1"),
        ):  # fmt: skip
            with self.subTest(name):
                pages = {
                    SIGNIN_URL: (ONE_STEP, ACCOUNT), f"https://{HOST}/done": '<a href="/mail">Mail me a number</a>',
                    f"https://{HOST}/mail": f'<form action="/code" method="post">{field}<button>Go on</button></form>',
                    f"https://{HOST}/code": ACCOUNT,
                }  # fmt: skip
                mails = iter([None, CODE, CODE])
                self.shown, code = [], lambda content: {"step": "code", "code_field": told(content, label), "send": told(content, "Go on")}
                self.plan = [self.press("Mail me a number"), code]
                result = self.own(pages, code=True, mail=lambda host: next(mails, None))
                self.assertEqual((result.outcome, self.seen, self.steps), (SIGNED_IN, [], ["/done", "/code"]))
                self.assertEqual(self.posted(HOST).replace("&", "").count(CODE), 1)
                self.assertEqual([shown["mailed_code"] for shown in self.shown], [True, True])

    def test_ck_the_login_goes_to_the_sites_own_domain_whatever_the_model_says(self):
        """A press that leads to another site is taken back, and nothing of that site is offered."""
        away = f"""<button onclick="location.href='https://{OTHER}/login'">Continue</button><a href="https://{OTHER}/login">Partner</a>"""
        self.plan = [self.press("Continue"), self.login("email", "pw"), self.press("Continue")]
        result = self.own({SIGNIN_URL: away, f"https://{OTHER}/login": OTHER_FORM})
        self.assert_nothing_typed()
        self.assertEqual([shown["fields"] for shown in self.shown], [[], []])
        steered = next(row["args_redacted"] for row in result.steps if row["tool"] == "signin_steer")
        self.assertEqual(steered, {"shown": "f0 p0 c0 b1 l0", "step": "press", "led": "to another site, and back"})
        self.assertNotIn("Partner", json.dumps(self.shown))
        self.assertIn("led", self.shown[1]["done"][0])

    def test_ck_a_page_that_moves_while_the_model_thinks_gets_nothing(self):
        two = OTHER_FORM.replace('<input type="email"', '<input name="store"><input type="email"')

        def moves(content):
            self.page_open.goto(f"https://{OTHER}/login")
            return self.login("email", "pw")(content)

        real = self.steer
        self.plan = [moves]
        with mock.patch.object(self, "steer", lambda page, *more: (setattr(self, "page_open", page), real(page, *more))[1]):
            self.own({SIGNIN_URL: two, f"https://{OTHER}/login": two})
        self.assertNotIn(MARKER, self.everything_sent())

    def test_ck_the_password_goes_into_a_password_field_only_and_once(self):
        store = ONE_STEP.replace("<input type=\"email\"", "<input name=\"store\"><input type=\"email\"")
        # In a field that shows what stands in it: that id is not among those for a password.
        self.plan = [lambda content: {"step": "login", "password_field": told(content, "store")}]
        self.own({SIGNIN_URL: store})
        self.assertNotIn(MARKER, self.everything_sent())
        self.assertEqual(self.offered[0]["password_field"], ["p1", "none"])
        # The site shows its form again: the model is not asked for a second try.
        self.shown, self.plan = [], [self.login("email", "pw"), self.login("email", "pw")]
        self.own({SIGNIN_URL: store, f"https://{HOST}/done": store}, takes=False)
        self.assertEqual((len(self.shown), len(self.seen), self.everything_sent().count(MARKER)), (1, 1, 1))

    def test_ck_the_password_waits_until_the_site_was_given_the_username(self):
        alone = f"https://{HOST}/login/enter-password"
        page = '<a href="/login">edit</a><form action="/done" method="post"><input type="password" name="pw"><button>Go</button></form>'
        store = ONE_STEP.replace("<input type=\"email\"", "<input name=\"store\"><input type=\"email\"")
        self.plan = [self.press("edit"), self.login(password="pw"), self.login("email", "pw")]
        result = self.own({alone: page, SIGNIN_URL: (store, ACCOUNT)}, start=alone)
        self.assertEqual((result.outcome, self.seen, self.steps), (SIGNED_IN, [], ["/done"]))
        self.assertEqual((self.offered[0]["step"], self.offered[0]["password_field"]), (["press", "wait", "person"], ["none"]))
        self.assertEqual([shown["username"] for shown in self.shown], ["waiting"] * 3)
        self.assertIn("led", self.shown[2]["done"][1])  # one named without the username is not typed
        self.assertEqual(self.everything_sent().count(MARKER), 1)

    def test_ck_a_mailed_code_with_letters_is_typed_letter_by_letter(self):
        boxes = "".join('<input maxlength="1" aria-label="Place %d">' % (n + 1) for n in range(5))
        joined = "<script>document.forms[0].onsubmit = (e) => { e.target.all.value = [...document.querySelectorAll('[maxlength]')].map((d) => d.value).join(''); }</script>"
        scrambles = ONE_STEP.replace("<form ", """<form onsubmit="this.pw.value = 'x'" """)
        pages = {
            SIGNIN_URL: (scrambles, ACCOUNT), f"https://{HOST}/code": ACCOUNT,
            f"https://{HOST}/done": f'<form action="/code" method="post">{boxes}<input type="hidden" name="all"><button>Go on</button></form>{joined}',
        }  # fmt: skip
        self.plan = [lambda content: {"step": "code", "code_field": told(content, "Place 1"), "send": told(content, "Go on")}]
        result = self.own(pages, code=True, mail=lambda host: "K7F3Q")
        self.assertEqual((result.outcome, self.seen, self.steps), (SIGNED_IN, [], ["/done", "/code"]))
        self.assertIn("all=K7F3Q", self.posted(HOST))
        self.assertEqual(self.shown[0]["login"], "used")  # the site went on, however it was sent
        self.assertNotIn("K7F3Q", repr(result) + json.dumps(self.shown))

    def test_ck_a_form_in_a_frame_of_the_sites_own_domain_is_filled_in_and_no_other_frame_is_looked_at(self):
        there = f"https://id.{HOST}/form"
        frame = '<h1>Shop</h1><iframe src="%s" width="400" height="300"></iframe>'
        self.plan = [self.login("email", "pw", "Go")]
        result = self.own({SIGNIN_URL: (frame % there, ACCOUNT), there: ONE_STEP, f"https://id.{HOST}/done": "<p>ok</p>"})
        self.assertEqual((result.outcome, self.seen, self.steps), (SIGNED_IN, [], ["/done"]))
        self.assertIn(MARKER, self.posted(f"id.{HOST}"))
        self.assertEqual(self.everything_sent().count(MARKER), 1)
        # The person does it there themselves: the site still says whether they are signed in.
        result = self.own({SIGNIN_URL: (frame % there, ACCOUNT), there: ONE_STEP}, person=lambda page: self.steps.append("/done"))
        self.assertEqual((result.outcome, len(self.seen)), (SIGNED_IN, 1))
        self.shown = []
        self.own({SIGNIN_URL: frame % f"https://{OTHER}/form", f"https://{OTHER}/form": OTHER_FORM})
        self.assert_nothing_typed()
        self.assertEqual([shown["fields"] for shown in self.shown], [[]])

    def test_ck_a_person_who_goes_on_where_the_model_led_can_be_confirmed(self):
        """Code found no sign-in. The model came to a form and left it to the person."""
        odd = '<input name="user"><input name="store"><input type="password" name="pw"><button>Go</button>'
        self.plan = [self.press("Me")]
        pages = {FRONT: '<button onclick="location.href=\'/form\'">Me</button>', f"https://{HOST}/form": (odd, ACCOUNT)}
        result = self.own(pages, start=FRONT, person=lambda page: self.steps.append("/done"))
        self.assertEqual((result.outcome, self.seen), (SIGNED_IN, [f"https://{HOST}/form"]))
        self.assertEqual(result.steps[-1]["args_redacted"]["url"], f"https://{HOST}/form")

    def test_ck_a_box_over_the_front_page_signs_in_and_the_site_is_looked_at_where_it_led(self):
        """No address of such a site asks for a sign-in by itself."""
        box = """<a href="/help">Help</a><button onclick="b.hidden = false">Me</button><div id=b hidden><input name="email"><input type="password" id="pw" aria-label="pw">
          <button onclick="fetch('/done', {method: 'POST', body: pw.value}).then(() => { b.hidden = true; location.href = '/home?new=1'; })">Go</button></div>"""
        home = f"https://{HOST}/home"
        for shows in ("Hello, Ada", "Sign in"):
            with self.subTest(shows):
                self.plan = [self.press("Me"), self.login("email", "pw", "Go")]
                result = self.own({FRONT: box, home: HEADER.replace("Sign in", shows)}, start=FRONT, present=False)
                self.assertEqual(result.outcome, SIGNED_IN if shows != "Sign in" else "person_needed")
                self.assertEqual((self.steps, self.everything_sent().count(MARKER)), (["/done"], 1))
                looked = next(row for row in result.steps if row["tool"] == "signin_look")
                self.assertEqual(looked["reason_code"], None if shows != "Sign in" else "login_form")

    # A form of scripts alone: Enter does nothing in it, and its button sends it.
    BUTTON_ONLY = """<input type="email" id="email"><input type="password" id="pw" aria-label="pw"><button id="go">Log in</button><script>
      document.getElementById('go').addEventListener('click', async () => { {send} });</script>"""

    def test_ck_a_login_that_enter_did_not_send_is_sent_by_the_button_and_typed_once(self):
        send = "await fetch('/done', {method: 'POST', body: document.getElementById('pw').value}); location.href = '/login';"
        self.plan = [self.press("Log in")]
        result = self.own({SIGNIN_URL: (self.BUTTON_ONLY.replace("{send}", send), ACCOUNT)})
        self.assertEqual((result.outcome, self.seen, self.steps), (SIGNED_IN, [], ["/done"]))
        self.assertEqual((self.shown[0]["login"], self.offered[0]["password_field"]), ("typed", ["none"]))
        self.assertNotIn("login", self.offered[0]["step"])
        sent = [(row["tool"], row["args_redacted"].get("sent")) for row in result.steps if "sent" in row["args_redacted"]]
        self.assertEqual(sent, [("signin_submit", "nothing"), ("signin_steer", "login")])
        self.assertEqual(self.everything_sent().count(MARKER), 1)

    def test_ck_a_login_the_site_got_is_not_sent_again_and_a_button_that_sends_nothing_is_pressed_twice_at_most(self):
        refused = "<script>document.getElementById('pw').addEventListener('keydown', (e) => { if (e.key === 'Enter') fetch('/refuse', {method: 'POST', body: JSON.stringify({pw: e.target.value})}); });</script>"
        self.statuses, self.plan = {f"https://{HOST}/refuse": 401}, [self.press("Log in")] * 3
        result = self.own({SIGNIN_URL: self.BUTTON_ONLY.replace("{send}", "") + refused, f"https://{HOST}/refuse": "no"})
        row = next(row for row in result.steps if row["tool"] == "signin_submit")
        self.assertEqual((row["args_redacted"], len(self.seen), self.shown), ({"sent": "login", "answer": "401"}, 1, []))
        self.assertEqual(self.everything_sent().count(MARKER), 1)
        self.own({SIGNIN_URL: self.BUTTON_ONLY.replace("{send}", "")})
        self.assertEqual((len(self.shown), len(self.seen)), (2, 1))
        self.assertNotIn(MARKER, self.everything_sent())
        # A write that does not show the login may have carried it: one press, no more.
        self.shown, self.plan = [], [self.press("Log in")] * 3
        self.own({SIGNIN_URL: self.BUTTON_ONLY.replace("{send}", "") + refused.replace("{pw: e.target.value}", "{pw: 'scrambled'}")})
        self.assertEqual((len(self.shown), len(self.seen)), (1, 1))

    def test_ck_what_a_sign_in_needs_none_of_is_not_offered(self):
        body = "".join(f"<button>{name}</button>" for name in ("Buy now", "Cancel membership", "Create account", "Reset password", "Help"))
        self.own({SIGNIN_URL: body + '<a href="/account/delete">More</a><a href="/logout">Bye</a><a href="/help">Questions</a>'})
        self.assertEqual([item["name"] for item in self.shown[0]["buttons"] + self.shown[0]["links"]], ["Help", "Questions"])

    def test_ck_the_model_is_not_shown_the_login_when_the_page_shows_it(self):
        front = (f"<h1>Hello {USERNAME.upper()}</h1><input value='{MARKER}' aria-label='Word'><button>{USERNAME}</button>"
                 f"<button>Not {MARKER}?</button>")  # fmt: skip
        self.own({SIGNIN_URL: front})
        self.assertEqual(self.shown[0]["page"]["headings"], ["Hello [theirs]"])
        self.assertEqual([item["name"] for item in self.shown[0]["buttons"]], ["[theirs]", "Not [theirs]?"])
        self.assertEqual(self.shown[0]["fields"], [{"id": "f1", "name": "Word", "password": False, "filled": True}])

    def test_ck_a_puzzle_a_refusal_and_a_model_that_fails(self):
        wall = '<button onclick="location.href=\'/wall\'">Continue</button>'
        # A puzzle: the model is not asked, and the person has the page.
        self.own({SIGNIN_URL: "<button>Continue</button>" + CAPTCHA_FRAME})
        self.assertEqual((self.shown, self.seen), ([], [SIGNIN_URL]))
        # A refusal ends the pass, as everywhere.
        self.statuses, self.plan = {f"https://{HOST}/wall": 403}, [self.press("Continue"), self.press("Continue")]
        result = self.own({SIGNIN_URL: wall, f"https://{HOST}/wall": wall})
        self.assertEqual((result.outcome, self.seen, len(self.plan)), ("http_403", [], 1))
        # No answer: the person goes on.
        self.plan = [{"step": RuntimeError("quotes the page")}]
        result = self.own({SIGNIN_URL: wall})
        self.assertEqual(len(self.seen), 1)
        self.assertIn("signin_steer_failed", [row["reason_code"] for row in result.steps])


class KeptCookiesTest(BrowserCase):
    """What a person's sign-in leaves in the browser is kept for the approved hosts alone."""

    def test_the_cookies_of_other_hosts_are_deleted_and_the_sites_stay(self):
        page = self.open({SIGNIN_URL: ONE_STEP})
        page.goto("about:blank")
        cookie = {"name": "s", "value": "made-up", "path": "/", "secure": True, "expires": 4_000_000_000}
        page.context.add_cookies(
            [
                {**cookie, "domain": f".{HOST}", "httpOnly": True},
                {**cookie, "domain": f"www.{HOST}"},
                {**cookie, "domain": f"ads.{HOST}"},
                {**cookie, "domain": f".{OTHER}", "sameSite": "None"},
                {**cookie, "domain": OTHER, "path": "/deep"},
                {**cookie, "domain": f"in-a-frame.{OTHER}", "sameSite": "None", "partitionKey": f"https://{HOST}"},
            ]
        )
        self.assertIs(only_the_sites_cookies(page, [f"www.{HOST}"], lambda seconds: None), True)
        left = {(one["domain"], one["value"], one["httpOnly"]) for one in page.context.cookies()}
        self.assertEqual(left, {(f".{HOST}", "made-up", True), (f"www.{HOST}", "made-up", False)})


class TypingCallTest(BrowserCase):
    """The typing call on its own: signin._TYPE_JS on a field's handle."""

    def test_3_a_field_on_another_host_is_not_typed_into(self):
        page = self.open({f"https://{OTHER}/login": OTHER_FORM})
        page.goto(f"https://{OTHER}/login")
        handle = page.locator("#pw").element_handle()
        self.assertEqual(handle.evaluate(signin._TYPE_JS, [MARKER, HOST, ""]), "wrong_host")
        self.assertEqual(page.locator("#pw").input_value(), "")
        # The same call types when the document is on the host it names.
        self.assertEqual(handle.evaluate(signin._TYPE_JS, ["made-up", OTHER, ""]), "typed")
        self.assertEqual(page.locator("#pw").input_value(), "made-up")
        self.assertEqual(handle.evaluate(signin._TYPE_JS, [MARKER, OTHER, "8443"]), "wrong_host")
        self.assertNotIn(MARKER, self.everything_sent())

    def test_8_a_field_on_plain_http_on_the_saved_host_is_not_typed_into(self):
        page = self.open({SIGNIN_URL: OTHER_FORM})  # served for http and https alike
        page.goto(f"http://{HOST}/login")
        self.assertEqual(page.url, f"http://{HOST}/login")
        handle = page.locator("#pw").element_handle()
        self.assertEqual(handle.evaluate(signin._TYPE_JS, [MARKER, HOST, ""]), "wrong_host")
        self.assertEqual(page.locator("#pw").input_value(), "")
        self.assertNotIn(MARKER, self.everything_sent())

    def test_4_a_handle_taken_before_the_page_moved_types_nothing(self):
        page = self.open({SIGNIN_URL: ONE_STEP, f"https://{OTHER}/login": OTHER_FORM})
        page.goto(SIGNIN_URL)
        handle = page.locator(signin.PASSWORD_FIELD).element_handle()
        page.goto(f"https://{OTHER}/login")
        with self.assertRaises(Exception):
            handle.evaluate(signin._TYPE_JS, [MARKER, HOST, ""])
        self.assertEqual(page.locator("#pw").input_value(), "")
        self.assertNotIn(MARKER, self.everything_sent())


ORDERS_URL = f"https://{HOST}/account/orders"
ORDERS = "<h1>Your orders</h1><a href='/account/orders/1'>Order 1</a>"
# What a single-page app does for a visitor who is not signed in: the page loads, and its
# own script then moves to the sign-in form.
MOVES_TO_SIGN_IN = ORDERS + "<script>setTimeout(() => { location.href = '/login'; }, 300);</script>"
# A page that reports itself on every load, the way an analytics script does.
REPORTS = ORDERS + "<script>navigator.sendBeacon('/track', 'seen');</script>"


class SessionCheckBrowserTest(BrowserCase):
    """Step L: the check of a kept session in a real browser."""

    def test_an_order_read_with_the_kept_session_gives_text_only_from_its_own_page(self):
        order = ORDERS_URL + "/42"
        for body, healthy, outcome in (
            ("<h1>Test item</h1>", True, SIGNED_IN),
            ("<h1>Test item</h1>", False, "page_block_lost"),
            ("<title>Checking your browser</title><p>Test item</p>", True, "challenge"),
            (MOVES_TO_SIGN_IN, True, NOT_SIGNED_IN),
        ):
            with self.subTest(outcome=outcome):
                tab = self.open({order: body, SIGNIN_URL: ONE_STEP})
                blocked = SimpleNamespace(healthy=lambda: healthy, refused=[], refused_count=0)
                with (
                    mock.patch.object(profile_read, "kernel_browser", return_value=nullcontext("made-up")),
                    mock.patch.object(profile_read, "page_guard", return_value=nullcontext(blocked)),
                    mock.patch.object(profile_read, "open_page", return_value=nullcontext(tab)),
                    mock.patch.object(signin, "SETTLE_PAUSE_MS", 500),
                ):
                    read = profile_read.read_kept_session(
                        SimpleNamespace(kernel_api_key=None), [HOST], "made-up", HOST, order,
                        orders=[ORDERS_URL, ORDERS_URL + "/*"],
                    )  # fmt: skip
                self.assertEqual(read.outcome, outcome)
                self.assertEqual("Test item" in read.text, outcome == SIGNED_IN)
                self.assertNotIn("Test item", repr(read))

    def check(self, pages: dict[str, str], statuses: dict[str, int] | None = None):
        self.statuses = statuses or {}
        page = self.open({SIGNIN_URL: ONE_STEP, **pages})
        result = check_session(page, ORDERS_URL, HOST)
        self.assertEqual([row["tool"] for row in result.steps], ["session_check"])
        self.assertEqual(result.steps[0]["args_redacted"], {"url": ORDERS_URL})
        # The check types nothing: neither made-up login value went anywhere.
        self.assertNotIn(MARKER, self.everything_sent())
        self.assertNotIn(USERNAME, self.everything_sent())
        return page, result

    def test_1_an_orders_page_that_stays_open_is_signed_in(self):
        page, result = self.check({ORDERS_URL: ORDERS})
        self.assertEqual((result.outcome, result.error_class), (SIGNED_IN, ""))
        self.assertEqual(page.url, ORDERS_URL)
        self.assertEqual(result.steps[0]["url"], ORDERS_URL)

    def test_2_a_page_whose_script_moves_to_the_sign_in_form_is_not_signed_in(self):
        page, result = self.check({ORDERS_URL: MOVES_TO_SIGN_IN})
        self.assertEqual(result.outcome, NOT_SIGNED_IN)
        self.assertEqual(page.url, SIGNIN_URL)
        self.assertEqual(result.steps[0]["reason_code"], NOT_SIGNED_IN)
        # Nothing was typed into the form it landed on and nothing was submitted.
        self.assertEqual(page.locator('input[type="password"]').input_value(), "")
        self.assertNotIn("/done", [path for _, path, _ in self.requests])

    def test_3_the_same_address_showing_a_password_field_is_not_signed_in(self):
        _, result = self.check({ORDERS_URL: ONE_STEP})
        self.assertEqual(result.outcome, NOT_SIGNED_IN)

    def test_4_a_block_is_a_danger_kind(self):
        _, result = self.check({ORDERS_URL: ORDERS}, {ORDERS_URL: 403})
        self.assertEqual((result.outcome, result.danger_kind), ("http_403", "http_403"))
        _, result = self.check({ORDERS_URL: ORDERS}, {ORDERS_URL: 429})
        self.assertEqual(result.outcome, "http_429")
        _, result = self.check({ORDERS_URL: ORDERS + CAPTCHA_FRAME})
        self.assertEqual((result.outcome, result.danger_kind), ("captcha", "captcha"))

    def test_6_a_new_tab_is_blank_and_a_loaded_one_is_a_web_page(self):
        page = self.open({ORDERS_URL: ORDERS})
        self.assertIs(web_page_open(page), False)  # a new tab: about:blank
        page.goto(ORDERS_URL)
        self.assertIs(web_page_open(page), True)
        second = page.context.new_page()
        page.goto("about:blank")
        self.assertIs(web_page_open(page), False)
        second.goto(ORDERS_URL)
        self.assertIs(web_page_open(page), True)  # any tab of the browser counts

    def test_5_the_check_itself_sends_no_write(self):
        self.check({ORDERS_URL: REPORTS})
        # The page's own beacon is the only thing posted: the check pressed and typed nothing.
        posts = [(host, path) for host, path, text in self.requests if text]
        self.assertEqual(posts, [(HOST, "/track")])


class GoneTabTest(unittest.TestCase):
    def test_a_tab_whose_browser_dropped_the_connection_is_gone_and_still_reads_blank(self):
        """Step R, from Claude Code's review. The welcome looks at the tabs of the browser
        Kernel restarted. If that browser drops the connection, its tab is closed and still
        gives the blank address it had, so the address alone would read as a blank start."""
        import socket
        import time

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = _playwright.chromium.launch(
            headless=True, channel="chrome", args=[f"--remote-debugging-port={port}"]
        )
        try:
            client = _playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = client.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            self.assertIs(tab_gone(page), False)
            self.assertIs(web_page_open(page), False)
        finally:
            server.close()
        deadline = time.monotonic() + 10
        while not tab_gone(page) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertIs(tab_gone(page), True)
        self.assertIs(web_page_open(page), False)  # the address it had: it proves nothing


if __name__ == "__main__":
    unittest.main()
