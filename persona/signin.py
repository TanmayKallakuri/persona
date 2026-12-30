"""Step E: sign a browser in to a site with a saved login, by code. Step L: check whether
a kept session is still signed in.

Signing in runs in the main process with no gateway and no worker started, and no model
is asked anything while a password is typed. It types only on the host of the sign-in
address a person saved with the login. One pass: no retry, nothing solved, and no second
form but the one code field of step BR below.
It is the welcome's step. A dream never signs in: it calls check_session, which opens one
approved address and types nothing.

Step BR: when the site answers the password with one field for a one-time code, and the
welcome was given a code door, the backend is told, the app asks the user for the code
they were sent, and that code is typed once, in the same pass and on the same host.
Without a code door, or with any other code form, the pass ends `unexpected_mfa` as before.

Step BS: user_sign_in is for a site the person signs in to themselves. The site's own
sign-in page is opened, the browser is shown to the person for a few minutes, and when
they come back the check address says whether they are signed in. Nothing is pressed: what
a site asks after a password is different on every site, and only the person can answer it.
One thing is typed for them: when the page asks for a code and the site mailed it to their
connected mail, that code is put into the empty field, once (rule 10). A code sent to a
phone they type themselves.

Step CI: such a site is any domain in a person's password file. Nobody has written down
where it signs people in or what it shows someone who is. So code looks: it opens the
address the login was saved on, and else the site's front door, where it follows a control
that says "Sign in". On the form it finds there it types the login the person handed over,
once, and sends a code the site mailed for it. The person is shown the page only for what
the site still asks. Signed in means that the page that asked for a sign-in, opened again,
asks for none.

Step CK: where code stops on such a site, at a page it does not know, the model goes on and
code does what it asks (persona/steer_signin.py). It never sees the login.

The password and the code appear in nothing this module returns or raises. An error from
the page is turned into the outcome `signin_error`, carrying only the error's class name,
because a browser error can quote what was being typed.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Callable, NamedTuple
from urllib.parse import quote, quote_plus, urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from persona.browser import name_itself
from persona.guards import covered, host_of, text_for_trace
from persona.login_store import Login

SIGNED_IN = "signed_in"
NOT_SIGNED_IN = "session_not_signed_in"
DANGER_KINDS = ("http_403", "http_429", "captcha", "unexpected_mfa")

FIELD_WAIT_MS = 15_000
SETTLE_PAUSE_MS = 2_000
SETTLE_WAIT_MS = 15_000
ANSWER_WAIT_MS = 15_000  # how long the site has to answer the password
ANSWER_LOOK_MS = 250
ADDRESS_CHARS = 300
# The code the user types into the app is asked for every five seconds until three minutes
# have passed by the clock: the backend takes a code for that long after the ask. An ask
# that hangs uses up the time too, so the wait cannot outlast the welcome.
CODE_WAIT_SECONDS = 180
CODE_ASK_MS = 5_000
_CODE = re.compile(r"[0-9]{4,8}|[A-Z0-9]{5,8}")  # some sites mail one with letters
# The person has seven minutes on the site's own page. The backend is asked every three
# seconds whether they came back, and an ask that hangs uses up the time too.
VIEW_WAIT_SECONDS = 420
VIEW_ASK_MS = 3_000
# After a login that code typed, the site's mail with its code has a minute to come before
# the person is asked.
MAIL_WAIT_SECONDS = 60

PASSWORD_FIELD = 'input[type="password"]:visible'
TEXT_FIELD = 'input[type="text"]:visible, input[type="email"]:visible, input:not([type]):visible'
SIGNIN_FIELDS = f"{PASSWORD_FIELD}, {TEXT_FIELD}"
VISIBLE_INPUTS = "input:visible"
# The badge of a check that runs unseen (size=invisible) asks nothing of anybody and is no puzzle.
CAPTCHA_FRAME = (
    'iframe[src*="recaptcha"]:not([src*="size=invisible"]):visible, iframe[src*="hcaptcha"]:visible, '
    'iframe[src*="challenges.cloudflare.com"]:visible'
)

# Types into a field only when the field's own document is https on the host and port.
# The check and the typing are one call inside that document.
_TYPE_JS = """(field, [value, host, port]) => {
  const here = field.ownerDocument.location;
  if (here.protocol !== 'https:' || here.hostname !== host || here.port !== port) return 'wrong_host';
  if (field.disabled || field.readOnly) return 'not_editable';
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  field.focus();
  setter.call(field, value);
  field.dispatchEvent(new Event('input', {bubbles: true}));
  field.dispatchEvent(new Event('change', {bubbles: true}));
  return 'typed';
}"""

# After the username some sites ask how to sign in before they show a password field: a
# list of ways (a texted code, a mailed link, the password), one of them to be picked.
# This picks the password, and only when the page leaves no doubt: exactly one choice whose
# words name the password and nothing else that a click would start (a code, a link, a
# reset). It ticks that one choice. It presses no button and sends nothing: with another
# way still ticked, a button there would send a code to the person's phone.
_CHOOSE_PASSWORD_JS = r"""([host, port]) => {
  const here = document.location;
  if (here.protocol !== 'https:' || here.hostname !== host || here.port !== port) return 'wrong_host';
  const words = (radio) => {
    const label = (radio.labels && radio.labels[0]) || radio.closest('label');
    return ((label && label.innerText) || radio.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
  };
  const fits = [...document.querySelectorAll('input[type="radio"]')].filter((radio) => {
    const said = words(radio);
    return !radio.disabled && /\bpassword\b/i.test(said)
      && !/forgot|reset|create|change|new|code|link|text|email|sms/i.test(said);
  });
  if (fits.length !== 1) return 'none';
  if (!fits[0].checked) fits[0].click();
  return fits[0].checked ? 'chosen' : 'none';
}"""

# The type of each matched field, in the order the fields stand on the page.
_FIELD_TYPES_JS = "fields => fields.map((field) => field.type)"
# For each visible field, in page order: 0 when it is no field for a one-time code, 2 when
# it plainly is one (a field for text with the browser's own autocomplete name, or with a
# name or id that is nothing but a sign-in code's name), 1 when its name or id only holds
# such a word (promoCode, postcode) or it is no field for text (a choice between ways).
# Any field above 0 ends a pass that cannot type a code. A code is typed only into a 2.
# A card's security code is no sign-in code: it is a 1.
_CODE_FIELDS_JS = r"""fields => fields.map((field) => {
  const autocomplete = (field.getAttribute('autocomplete') || '').toLowerCase().split(/\s+/);
  const kinds = '(otp|verification|verify|sms|mfa|email|auth|two[-_]?factor|2fa|tfa)';
  const exact = new RegExp(`^(otp|totp|code|passcode|one[-_]?time[-_]?(pass)?code|${kinds}[-_]?(pass)?code)$`, 'i');
  const loose = /otp|code|verification/i;
  const names = [field.name || '', field.id || ''];
  const takesText = ['text', 'tel', 'number', ''].includes((field.getAttribute('type') || '').toLowerCase());
  const named = autocomplete.includes('one-time-code') || names.some((name) => exact.test(name));
  if (named && takesText) return 2;
  return named || names.some((name) => loose.test(name)) ? 1 : 0;
})"""
CODE_FIELD = 2


@dataclass
class SignInResult:
    outcome: str  # SIGNED_IN, a danger kind or a reason code
    steps: list[dict] = field(default_factory=list)  # trace rows, without a model
    error_class: str = ""  # with signin_error: the class name of the page's error

    @property
    def danger_kind(self) -> str:
        return self.outcome if self.outcome in DANGER_KINDS else ""


class _Stop(Exception):
    """Ends the pass with an outcome. Its message is the outcome and nothing else."""


class _Trace:
    """The trace rows of one pass. One step is open at a time."""

    def __init__(self, page) -> None:
        self._page = page
        self.rows: list[dict] = []
        self._tool = ""
        self._args: dict = {}
        self._started = 0.0
        self.tokens = [0, 0]  # of the open step, when a model was asked in it
        self.presses = 0  # what _Sent.presses said of the login that code typed

    def begin(self, tool: str, address: str | None = None) -> None:
        self._tool = tool
        self._args = {} if address is None else {"url": _without_query(address)}
        self._started = time.monotonic()

    def note(self, key: str, value: str) -> None:
        """Add a few words to the open step. Never anything a page showed or a person typed."""
        if self._tool:
            self._args[key] = value

    def end(self, reason_code: str | None = None) -> None:
        """Close the open step: allowed, or stopped with a reason code."""
        if not self._tool:
            return
        self.rows.append(
            {
                "step": len(self.rows) + 1,
                "tool": self._tool,
                "args_redacted": self._args,
                "url": _address_for_trace(self._page),
                "allowed": reason_code is None,
                "reason_code": reason_code,
                "latency_ms": int((time.monotonic() - self._started) * 1000),
                "tokens_in": self.tokens[0],
                "tokens_out": self.tokens[1],
            }
        )
        self._tool, self.tokens = "", [0, 0]


def _without_query(address) -> str:
    """The address without its query and fragment, which can carry a session token."""
    try:
        parts = urlsplit(address)
        start = f"{parts.scheme}://{parts.netloc}" if parts.scheme or parts.netloc else ""
        return text_for_trace(f"{start}{parts.path}", ADDRESS_CHARS)
    except Exception:
        return ""


def _address_for_trace(page) -> str:
    """The page's address without its query and fragment."""
    try:
        return _without_query(page.url)
    except Exception:
        return ""


def _port_of(url: str) -> str:
    """The address's port as text, or "" when it names none or 443."""
    port = urlsplit(url).port
    return "" if port in (None, 443) else str(port)


def _on_host(url: str, host: str, port: str | None = None) -> bool:
    """Is the address https on exactly this host, and on this port when one is given."""
    try:
        parts = urlsplit(url)
        return (
            parts.scheme == "https"
            and bool(host)
            and (parts.hostname or "").lower() == host
            and (port is None or _port_of(url) == port)
        )
    except ValueError:
        return False


def _settle(page) -> None:
    """Wait for the page to settle after Enter or after an address is opened."""
    page.wait_for_timeout(SETTLE_PAUSE_MS)
    try:
        page.wait_for_load_state("networkidle", timeout=SETTLE_WAIT_MS)
    except PlaywrightTimeout:
        pass  # a page that never goes quiet is read as it stands


def _now_ms() -> float:
    """The clock of the wait for the site's answer. The tests put a clock of their own here."""
    return time.monotonic() * 1000


def _wait_for_answer(page, pressed_at: str, code_sent: bool = False) -> bool:
    """After Enter in the password field: look at the page until the site has answered.
    With code_sent, after Enter in the code field: the answer is there once the code field
    is gone, the page has left `pressed_at` or a CAPTCHA shows.
    The last look starts ANSWER_WAIT_MS after the first at the latest, however long a look
    takes. Returns whether the answer came after the first look.

    A form that is still shown while its request is on the way looks like a form the site
    refused, and a rejection stops the site. So the outcome is read only once the password
    field is gone, the page has left `pressed_at` (its address when Enter was pressed), a
    code field or a CAPTCHA shows, or the time is up. It only looks: nothing is typed,
    pressed or opened. What the answer is, the step that follows decides."""
    deadline = _now_ms() + ANSWER_WAIT_MS
    first = True
    while True:
        try:
            if code_sent:
                answered = bool(
                    CODE_FIELD not in _code_fields(page)
                    or _address_for_trace(page) != pressed_at
                    or _captcha_visible(page)
                )
            else:
                answered = bool(
                    page.locator(PASSWORD_FIELD).count() == 0
                    or _address_for_trace(page) != pressed_at
                    or any(_code_fields(page))
                    or _captcha_visible(page)
                )
        except PlaywrightError:
            # A page on its way to another cannot be looked at yet. A frame that is gone took
            # its form with it.
            answered = getattr(page, "is_detached", lambda: False)()
        if answered:
            return not first
        left = deadline - _now_ms()
        if left <= 0:
            return False  # no answer in time: the page is read as it stands
        page.wait_for_timeout(min(ANSWER_LOOK_MS, left))
        first = False


class _Sent:
    """Whether the page sent the password after it was typed, and the status the site answered
    with. A form that stays as it is can mean three things: the site refused the login, it
    refused the browser, or nothing was sent at all. Only the kind and the status are kept,
    never an address or a text."""

    def __init__(self, page, password: str) -> None:
        self._page = page
        self._forms = {password, quote(password), quote(password, safe=""), quote_plus(password), json.dumps(password)[1:-1]}
        self._carried: list = []  # the requests that carried it
        self.what = "nothing"  # "login" once one did, "other" for a write that did not show it
        self.status = 0

    def __enter__(self) -> _Sent:
        self._page.on("request", self._request)
        self._page.on("response", self._response)
        return self

    def __exit__(self, *_) -> None:
        self._page.remove_listener("request", self._request)
        self._page.remove_listener("response", self._response)

    def _request(self, request) -> None:
        try:
            if request.method == "GET" or request.resource_type not in ("document", "xhr", "fetch"):
                return
            if any(form in (request.post_data or "") for form in self._forms):
                self._carried.append(request)
                self.what = "login"
            elif self.what == "nothing":
                self.what = "other"  # a site may scramble the password before it sends it
        except Exception:
            pass  # a body that is no text

    def _response(self, response) -> None:
        try:
            if response.request in self._carried:
                self.status = response.status
        except Exception:
            pass  # the page is gone

    def presses(self) -> int:
        """How often the form's own button may still be pressed for the login that stands in
        it. A site that got the login is not sent it again. Where a write went out that did
        not show it, the site may have it all the same."""
        return {"nothing": 2, "other": 1}.get(self.what, 0)

    def told(self, trace: _Trace) -> None:
        trace.presses = self.presses()
        trace.note("sent", self.what)
        if self.status:
            trace.note("answer", str(self.status))


def _wait_for(page, selector: str) -> None:
    try:
        page.locator(selector).first.wait_for(state="visible", timeout=FIELD_WAIT_MS)
    except PlaywrightTimeout:
        pass  # the counts that follow decide


def _field_types(page) -> list[str]:
    """`password` or `text` for each visible sign-in field, in page order."""
    types = page.locator(SIGNIN_FIELDS).evaluate_all(_FIELD_TYPES_JS)
    return ["password" if kind == "password" else "text" for kind in types]


def _captcha_visible(page) -> bool:
    return page.locator(CAPTCHA_FRAME).count() > 0


def _require_host(page, host: str, port: str) -> None:
    if not _on_host(page.url, host, port):
        raise _Stop("signin_wrong_host")


def _type(handle, value: str, host: str, port: str):
    """Type the value into the field of the handle, and return the handle.

    The field's own document checks its address and types in the same call, so the page
    cannot move between the check and the typing.
    """
    answer = handle.evaluate(_TYPE_JS, [value, host, port])
    if answer == "wrong_host":
        raise _Stop("signin_wrong_host")
    if answer != "typed":
        raise _Stop("signin_form_unclear")
    return handle


def _code_fields(page) -> list[int]:
    """For each visible field, in page order: 0, 1 or 2 as _CODE_FIELDS_JS says."""
    return [int(flag) for flag in page.locator(VISIBLE_INPUTS).evaluate_all(_CODE_FIELDS_JS)]


class CodeDoor(NamedTuple):
    """How the welcome gets the code a site sent the user (step BR). `want` tells the
    backend that the site asked, so the app shows its box. `take` gives the code the user
    typed there or the site mailed them, or None while none has come. `close` says the code
    step is over."""

    want: Callable[[], object]
    take: Callable[[], str | None]
    close: Callable[[], object]


def _kinds(code_fields: list[int]) -> str:
    """What _code_fields found, for the trace: a digit for each of the first forty visible
    fields. Nothing a page showed and nothing a person typed."""
    return "".join(str(flag) for flag in code_fields[:40])


def _given_code(page, door: CodeDoor) -> str | None:
    """Tell the backend that the site asked for a code, then ask for the one the user
    types into the app until it comes or the time is up. A backend that cannot be told
    means no code can come. An ask that fails counts as no code yet, and its error is
    dropped: nothing of it is kept. The time is up after three minutes of waits, or three
    minutes by the clock when the asks themselves were slow, whichever comes first. The
    code step is closed at the backend however this ends."""
    try:
        door.want()
    except Exception:
        return None
    try:
        ends = time.monotonic() + CODE_WAIT_SECONDS
        waited_ms = 0
        while waited_ms < CODE_WAIT_SECONDS * 1000 and time.monotonic() < ends:
            try:
                code = door.take()
            except Exception:
                code = None
            if isinstance(code, str) and _CODE.fullmatch(code):
                return code
            page.wait_for_timeout(CODE_ASK_MS)
            waited_ms += CODE_ASK_MS
        return None
    finally:
        try:
            door.close()
        except Exception:
            pass


def _stayed_open(page, address: str, site_host: str) -> bool:
    """Is the page on the site's host and the address's port, on the address's own path,
    with no password field showing. A page that sends a visitor who is not signed in to
    its sign-in form fails this."""
    wanted, loaded = urlsplit(address), urlsplit(page.url)
    return (
        _on_host(page.url, site_host, _port_of(address))
        and loaded.path.rstrip("/") == wanted.path.rstrip("/")
        and page.locator(PASSWORD_FIELD).count() == 0
    )


def on_site(address: str, site_host: str) -> bool:
    """Whether the address is an https address on the site's own host."""
    return _on_host(address, site_host)


def web_pages(page) -> int:
    """How many tabs of the page's browser show a web page: an http or https address. A new
    browser's blank tab does not count. An address that cannot be read does."""
    context = getattr(page, "context", None)
    tabs = getattr(context, "pages", None) or [page]
    count = 0
    for tab in tabs:
        try:
            scheme = urlsplit(str(getattr(tab, "url", ""))).scheme
        except ValueError:
            count += 1  # an address that cannot be read is not a blank tab
            continue
        if scheme.lower() in ("http", "https"):
            count += 1
    return count


def web_page_open(page) -> bool:
    """Whether any tab of the page's browser shows a web page."""
    return web_pages(page) > 0


def check_session(page, address: str, site_host: str) -> SignInResult:
    """Open one approved address and say whether the browser's kept session is signed in.
    Nothing is typed and nothing is pressed. The outcome is SIGNED_IN, NOT_SIGNED_IN, a
    danger kind, address_not_approved when the address is not on the site, or
    session_error: the site answered with an error, or the page raised one (then with the
    error's class name).

    Signed in means the address stayed open: same host, same path, no password field. So
    the address has to be one the site shows only to a signed-in user. A site that shows
    a signed-out visitor the same address with no sign-in form is read as signed in."""
    trace = _Trace(page)
    error_class = ""
    try:
        trace.begin("session_check", address)
        if not _on_host(address, site_host):
            # Not opened. This is the site's set-up, not the session: the connection is
            # not sent back to the user to sign in again.
            raise _Stop("address_not_approved")
        response = page.goto(address)
        status = response.status if response is not None else 0
        if status in (403, 429):
            raise _Stop(f"http_{status}")
        if status == 401:
            raise _Stop(NOT_SIGNED_IN)
        if status >= 400:
            raise _Stop("session_error")  # the site's own error says nothing about the session
        _settle(page)
        if _captcha_visible(page):
            raise _Stop("captcha")
        outcome = SIGNED_IN if _stayed_open(page, address, site_host) else NOT_SIGNED_IN
    except _Stop as stop:
        outcome = str(stop)
    except Exception as error:
        # Only the class name is kept, as in sign_in.
        outcome, error_class = "session_error", type(error).__name__
    trace.end(None if outcome == SIGNED_IN else outcome)
    return SignInResult(outcome=outcome, steps=trace.rows, error_class=error_class)


class ViewDoor(NamedTuple):
    """How the welcome lets the person sign in themselves (step BS). `open` has the browser
    shown and hands its address to the backend, so the app can open it for that person.
    `done` says whether they came back from it. `close` says the wait is over. `code`, when
    given, looks for a code the site mailed: it is called with the page's host, and gives
    the code once, or None. `present` says whether the person is there: a sign-in that runs by
    itself (step CL) shows its page to nobody and waits for nobody."""

    open: Callable[[], object]
    done: Callable[[], bool]
    close: Callable[[], object]
    code: Callable[[str], str | None] | None = None
    present: bool = True


# Whether the cursor stands in a field.
_TYPING_JS = "() => Boolean(document.activeElement?.matches('input, textarea, select'))"
PERSON_LOOKS = 6  # how often another tab is opened at most while the person has the page

# Whether a field is still empty. What stands in it is not handed over. A field that is
# gone by then is not waited for: the person is on another page.
_EMPTY_JS = "field => field.value === ''"
FIELD_LOOK_MS = 1_000


def _mailed_code_typed(page, code: Callable[[str], str | None], hosts: list[str]):
    """When the page asks for a code, look for it in the person's mail and put it into the
    field. Returns the field, or None with nothing typed. Only on an approved host, only
    into the one plain code field of a page with no password field, and only while that
    field is empty: a person who has begun to type goes on by themselves. The page is
    looked at again before the code is typed. Nothing is pressed here."""

    def empty_code_field():
        host = host_of(page.url)
        fields = _code_fields(page)
        if not covered(host, hosts) or [flag for flag in fields if flag] != [CODE_FIELD]:
            return None
        if page.locator(PASSWORD_FIELD).count() > 0:
            return None
        field = page.locator(VISIBLE_INPUTS).nth(fields.index(CODE_FIELD))
        return (host, _port_of(page.url), field) if field.evaluate(_EMPTY_JS, timeout=FIELD_LOOK_MS) is True else None

    asks = empty_code_field()
    found = code(asks[0]) if asks else None
    if not isinstance(found, str) or not _CODE.fullmatch(found):
        return None
    still = empty_code_field()
    if still is None or still[:2] != asks[:2]:
        return None
    return _type(still[2].element_handle(), found, still[0], still[1])


def _person_done(page, view: ViewDoor, hosts: list[str], trace: _Trace, asked_at: str | None, domain: str) -> bool:
    """Wait until the person says they are done on the site's page, until the site shows them
    signed in, or until the time is up. An ask that fails counts as not yet. The page is
    theirs: it is only looked at, for a field that waits for a code when their mail can be
    looked in for one, and for whether it still asks for a sign-in."""
    code = view.code
    asked = asked_at is not None  # whether the site was seen asking for a sign-in
    looked: list[str] = []  # where the page stood each time the site was asked in another tab

    def signed_in() -> bool:
        nonlocal asked
        if _asks_to_sign_in(page, domain) or _captcha_visible(page):
            asked = True
            return False
        led_to = _landing(page, domain)
        # Another tab takes the keyboard: none is opened while the person is typing.
        if not asked or led_to is None or looked.count(led_to) >= 2 or len(looked) >= PERSON_LOOKS or page.evaluate(_TYPING_JS):
            return False
        looked.append(led_to)
        return _look_in_a_tab(page, asked_at, domain, hosts) == SIGNED_IN

    ends = time.monotonic() + VIEW_WAIT_SECONDS
    waited_ms = 0
    while waited_ms < VIEW_WAIT_SECONDS * 1000 and time.monotonic() < ends:
        try:
            if view.done() is True:
                return True
        except Exception:
            pass
        if code is not None:
            try:
                if _mailed_code_typed(page, code, hosts):
                    code = None  # one code a sign-in
                    trace.note("code", "from_mail")
            except Exception:
                pass  # the page moved on, or its error quotes the code: nothing is kept
        try:
            if signed_in():
                trace.note("seen", "signed_in")
                return True
        except _Stop as stop:
            if str(stop) != "captcha":
                raise  # a site that refuses ends the pass
        except Exception:
            pass  # the page is on its way
        page.wait_for_timeout(VIEW_ASK_MS)
        waited_ms += VIEW_ASK_MS
    return False


def _on_domain(url: str, domain: str) -> bool:
    """Is the address https on the domain or on a host under it, with no port of its own."""
    host = host_of(url)
    return _on_host(url, host, "") and (host == domain or host.endswith(f".{domain}"))


# What a control that leads to a site's sign-in says, and nothing that signs in through
# another service. It is pressed in the call that finds it, and only outside a form that
# takes text. A signed-in page can say "Sign in & security": that is no such control.
_SIGNIN_CONTROLS = 'a:visible, button:visible, [role="button"]:visible'
_SIGNIN_CONTROL_JS = r"""(controls, press) => {
  const said = (one) => (one.innerText || one.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
  const found = controls.find((one) => {
    const text = said(one);
    if (text.length > 60 || / with |google|facebook|apple/i.test(text)) return false;
    if (!/^((hello|hi|welcome),? )?(sign|log)[ -]?in( (or|to|here|now|account)\b.*| ?[\/|].*)?$/i.test(text)) return false;
    const form = one.closest('form');
    return !form || !form.querySelector('input:not([type="hidden"])');
  });
  if (found && press) found.click();
  return Boolean(found);
}"""

# Which of the page's visible text and password fields are the sign-in form: the place of
# the field for the name, and that of the password field or null when the site asks for the
# name first. Null when the page leaves a doubt. One password field with exactly one text
# field before it in the same form is a form. A field alone is one only on a page whose
# address says that it signs people in, and when it is the page's one field for a name or an
# address: a front door has a field for a newsletter, and nothing may be sent through that.
_SIGNIN_FORM_JS = r"""([fields, signinPage]) => {
  const form = (field) => field.closest('form');
  const signsUp = (field) => {
    if (!form(field)) return false;
    const send = form(field).querySelector('button[type="submit"], input[type="submit"], button:not([type])');
    const said = send ? (send.innerText || send.value || send.getAttribute('aria-label') || '') : '';
    return /sign ?up|create|register|join|subscribe/i.test(said) && !/(sign|log) ?in/i.test(said);
  };
  const about = (one) => ['name', 'id', 'class', 'action', 'autocomplete', 'placeholder', 'aria-label']
    .map((name) => one.getAttribute(name) || '').join(' ');
  const passwords = fields.filter((field) => field.type === 'password');
  if (passwords.length > 1) return null;
  if (passwords.length === 1) {
    const [password] = passwords;
    const own = fields.filter((field) => form(field) === form(password));
    const before = own.slice(0, own.indexOf(password));
    if (before.length !== 1 || signsUp(password) || /new-password/i.test(about(password))) return null;
    return [fields.indexOf(before[0]), fields.indexOf(password)];
  }
  if (!signinPage) return null;
  const names = fields.filter((field) =>
    (field.type === 'email' || /user|e-?mail|login|identif|phone|account/i.test(about(field)))
    && !/search|newsletter|subscribe|coupon/i.test(about(field) + (form(field) ? about(form(field)) : ''))
    && !signsUp(field));
  return names.length === 1 ? [fields.indexOf(names[0]), null] : null;
}"""
# One password field, and nothing in its form that could take a name.
_PASSWORD_ALONE_JS = r"""(passwords) => {
  if (passwords.length !== 1) return false;
  const form = passwords[0].closest('form');
  const shown = (one) => one.getClientRects().length && getComputedStyle(one).visibility === 'visible';
  return ![...passwords[0].getRootNode().querySelectorAll('input')].some((one) => one.closest('form') === form
    && ['text', 'email', 'tel', 'number'].includes(one.type) && shown(one));
}"""
_SIGNIN_ADDRESS = re.compile(r"log[-_]?[io]n|sign[-_]?[io]n|auth|identity|account|session|sso|(^|[./])id[./]", re.I)


def _signin_control(page, press: bool = False) -> bool:
    """Whether the page shows a control that leads to its sign-in. With press it is pressed."""
    return page.locator(_SIGNIN_CONTROLS).evaluate_all(_SIGNIN_CONTROL_JS, press) is True


def _signin_form(page) -> tuple | None:
    """The handles of the one sign-in form's fields, for the name and for the password, or
    None. The second is None when the site asks for the name first."""
    fields = page.locator(SIGNIN_FIELDS).element_handles()
    parts = urlsplit(page.url)
    places = page.evaluate(_SIGNIN_FORM_JS, [fields, bool(_SIGNIN_ADDRESS.search(f"{parts.hostname}{parts.path}"))])
    return None if places is None else tuple(None if place is None else fields[place] for place in places)


def _spots(page, domain: str) -> list:
    """The page, and the frames of the site's own domain it shows: some sites put their
    sign-in form into one. A frame of anybody else is not looked at."""
    spots = [page]
    for frame in page.frames[1:]:
        try:
            if _on_domain(frame.url, domain) and frame.frame_element().is_visible():
                spots.append(frame)
        except PlaywrightError:
            pass  # gone by now
    return spots


def _asks_to_sign_in(page, domain: str) -> bool:
    return _signin_control(page) or any(
        spot.locator(PASSWORD_FIELD).count() or CODE_FIELD in _code_fields(spot) or _signin_form(spot)
        for spot in _spots(page, domain)
    )


def _send_mailed_code(page, code: Callable[[str], str | None], hosts: list[str]) -> bool:
    """The site answered a login that code typed with its page for a code. When it mailed the
    code, put it in and send it, once. Returns whether it was sent. The person is not on the
    page yet. One the site does not take is left to them: no second one is sent."""
    ends = time.monotonic() + MAIL_WAIT_SECONDS
    waited_ms = 0
    while CODE_FIELD in _code_fields(page) and waited_ms < MAIL_WAIT_SECONDS * 1000 and time.monotonic() < ends:
        sent_at = _address_for_trace(page)
        field = _mailed_code_typed(page, code, hosts)
        if field is not None:
            field.press("Enter")
            _settle(page)
            if _wait_for_answer(page, sent_at, code_sent=True):
                _settle(page)
            return True
        page.wait_for_timeout(VIEW_ASK_MS)
        waited_ms += VIEW_ASK_MS
    return False


def _open(page, address: str) -> int:
    """Open the address and return the status the site answered with, 0 for none. An error
    answer with nothing in it is an error of the browser's own, which does not say the
    status: a block among them must not look like an address that is not there."""
    answers: list[int] = []

    def note(response) -> None:
        if response.request.is_navigation_request() and response.frame == page.main_frame:
            answers.append(response.status)

    page.on("response", note)
    try:
        response = page.goto(address)
        return response.status if response is not None else 0
    except PlaywrightError:
        if not answers or answers[-1] < 400:
            raise
        page.wait_for_timeout(SETTLE_PAUSE_MS)  # the browser is still showing its own page for it
        return answers[-1]
    finally:
        page.remove_listener("response", note)


def _wants_password_alone(page) -> bool:
    """Whether this is the second page of a sign-in, opened by itself: its form asks for the
    password and for no name. The site was never told whose it is, so a password typed here
    can sign nobody in."""
    return page.locator(PASSWORD_FIELD).evaluate_all(_PASSWORD_ALONE_JS)


def _find_signin(page, start: str, domain: str, trace: _Trace) -> tuple[str | None, tuple | None]:
    """Open the page the login was saved on and the site's front door, and go to its sign-in
    form. The saved page comes first when its address is one that signs people in. A browser
    also saves a login on the page where an account was opened or changed, and there the
    front door comes first. Returns the address that asked for a sign-in and the form's
    fields, each None when it was not found. A page with a puzzle is left as it is, for the
    person. A block ends the pass."""
    front = f"https://{domain}/"
    parts = urlsplit(start)
    signs_in = _SIGNIN_ADDRESS.search(parts.path if parts.path.strip("/") else parts.hostname or "")
    opened: list[str] = []  # what showed a page of the site
    alone = None  # the saved page, when it asks for the password alone
    showing = None  # the address whose page is open
    for address in dict.fromkeys((start, front) if signs_in else (front, start)):
        trace.begin("signin_open", address)
        try:
            status = _open(page, address)
        except PlaywrightError:
            if address == front:
                raise
            showing = None
            page.wait_for_timeout(SETTLE_PAUSE_MS)
            trace.end("address_not_open")  # an address of years ago
            continue
        showing = address
        if status in (403, 429):
            raise _Stop(f"http_{status}")
        if status < 400:
            _wait_for(page, SIGNIN_FIELDS)
            _settle(page)
            if _on_domain(page.url, domain) and _captcha_visible(page):
                trace.end("captcha")
                return address, None
        usable = status < 400 and _on_domain(page.url, domain)
        if usable and address != front and _wants_password_alone(page):
            trace.end("signin_password_alone")
            alone = address
            continue
        trace.end()
        if not usable:
            continue
        opened.append(address)
        form = _signin_form(page)
        if form is None and any(
            spot.locator(PASSWORD_FIELD).count() or _signin_form(spot) for spot in _spots(page, domain)[1:]
        ):
            return address, None  # the form stands in a frame: the model goes on there
        if form is None and page.locator(PASSWORD_FIELD).count() == 0:
            trace.begin("signin_follow")
            if not _signin_control(page, press=True):
                trace.end("signin_not_found")
                continue
            _settle(page)
            _wait_for(page, SIGNIN_FIELDS)
            trace.end("captcha" if _captcha_visible(page) else None)
            if _captcha_visible(page):
                return address, None
            form = _signin_form(page) if _on_domain(page.url, domain) else None
        return address, form
    # Neither shows a sign-in code knows. Whoever goes on begins where the login was saved,
    # and at a page that asks for the password alone only when there is no other.
    begin = next((address for address in (start, front) if address in opened), alone)
    if begin not in (None, showing):
        _open(page, begin)
        _settle(page)
    return None, None


def _landing(page, domain: str) -> str | None:
    """Where the open page stands, without its query, when that is on the site's domain."""
    address = page.url.split("#")[0].split("?")[0]
    return address if _on_domain(address, domain) else None


def _shows_signed_in(page, address: str, domain: str, asked: bool = True) -> str:
    """Open the address that asked for a sign-in again. SIGNED_IN when it asks for none now,
    or else one fixed word for why not. A block ends the pass. A site can be signed in to
    without any address that asks for it by itself, in a box over its front page for one.
    Then asked is False, and the address is where the sign-in led. That says less, so a page
    with nothing on it does not count. Whether the session is any good is seen afterwards:
    without pages of the person's history, opened in a new browser, it is not kept."""
    status = _open(page, address)
    if status in (403, 429):
        raise _Stop(f"http_{status}")
    if status >= 400 or not status:
        return "unauthorized" if status == 401 else "site_error"
    _settle(page)
    if _captcha_visible(page):
        raise _Stop("captcha")
    if not _on_domain(page.url, domain):
        return "redirect"
    if _asks_to_sign_in(page, domain):
        return "login_form"
    return SIGNED_IN if asked or page.locator(_SIGNIN_CONTROLS).count() else "empty_page"


def _look_in_a_tab(page, asked_at: str | None, domain: str, hosts: list[str]) -> str:
    """What the site shows now, in a tab of its own: should it still want something of the
    person, the page that asks for it is not left. With no address that asked for a sign-in
    it is the one the open page stands on."""
    address = asked_at or _landing(page, domain)
    if address is None:
        return "redirect"
    tab = page.context.new_page()
    try:
        name_itself(tab, hosts)  # where the site asks for it: a new tab can lose the name
        return _shows_signed_in(tab, address, domain, asked=asked_at is not None)
    finally:
        tab.close()


def _signed_in_by_code(
    page, login: Login, form: tuple, asked_at: str, domain: str, trace: _Trace,
    code: Callable[[str], str | None] | None, hosts: list[str],
) -> bool:  # fmt: skip
    """Type the login the person handed over into the site's own form, once, and say whether
    the site shows them signed in. A no leaves the page as it stands, for the person. A
    block ends the pass."""
    found = "login_form"
    try:
        host = host_of(page.url)
        if not _on_domain(page.url, domain):
            raise _Stop("signin_wrong_host")
        _fill_form(page, login, host, "", trace, form)
        if code is not None and CODE_FIELD in _code_fields(page):
            trace.begin("signin_fill_code")
            sent = _send_mailed_code(page, code, hosts)
            trace.end(None if sent else "signin_code_not_received")
        trace.begin("signin_look")
        if page.locator(PASSWORD_FIELD).count() == 0 and CODE_FIELD not in _code_fields(page):
            found = _look_in_a_tab(page, asked_at, domain, hosts)
        trace.end(None if found == SIGNED_IN else found)
    except _Stop as stop:
        found = str(stop)
        trace.end(found)
    except Exception:
        trace.end("signin_error")  # nothing of the error is kept: its text can quote a login value
    if found in ("http_403", "http_429"):
        raise _Stop(found)
    return found == SIGNED_IN


def _password_used(trace: _Trace) -> bool:
    """Whether the password was typed. An error while it was counts: it may stand there."""
    return any(row["tool"] == "signin_fill_password" and row["reason_code"] in (None, "signin_error") for row in trace.rows)


def _person_pass(
    page, start: str, domain: str, trace: _Trace, view: ViewDoor, hosts: list[str], login: Login | None, steer: Callable | None
) -> str:
    asked_at, form = _find_signin(page, start, domain, trace)

    # With a login from the person's password file, code types it first. Often that is all.
    if login is not None and form is not None and _signed_in_by_code(
        page, login, form, asked_at, domain, trace, view.code, hosts
    ):  # fmt: skip
        return SIGNED_IN
    # Where that stopped the model goes on (persona/steer_signin.py).
    if login is not None and steer is not None:
        signed_in, asked_at = steer(page, login, domain, hosts, trace, view.code, asked_at, _password_used(trace))
        if signed_in:
            return SIGNED_IN

    # The person signs in, or finishes it. Nothing is pressed here, and nothing typed but a
    # mailed code. One that runs by itself ends here, and stands among those that wait for them.
    trace.begin("signin_by_person")
    if not view.present:
        raise _Stop("person_needed")
    try:
        view.open()
    except Exception:
        raise _Stop("signin_view_failed") from None
    try:
        done = _person_done(page, view, hosts, trace, asked_at, domain)
    finally:
        try:
            view.close()
        except Exception:
            pass
    if not done:
        raise _Stop("user_signin_not_finished")
    trace.end()

    # The site says whether they are signed in. The person said so: a redirect still on its
    # way is let finish first, because opening an address over it could lose the sign-in it
    # was about to complete.
    _settle(page)
    address = asked_at or _landing(page, domain)
    trace.begin("signin_check", address)
    if asked_at:
        found = _shows_signed_in(page, asked_at, domain)
    else:
        found = _shows_signed_in(page, address, domain, asked=False) if address else "redirect"
    if found != SIGNED_IN:
        trace.note("check", found)  # a fixed word, nothing from the page
        raise _Stop("user_signin_not_confirmed")
    return SIGNED_IN


def user_sign_in(
    page, start: str, domain: str, view: ViewDoor, hosts: list[str], login: Login | None = None,
    steer: Callable | None = None,
) -> SignInResult:  # fmt: skip
    """Sign the page's browser in to the site of this domain, for the person whose account it
    is. `start` is the address their login was saved on, or the site's front door. With a
    login, which the person handed over from their password file, code types it once, on the
    domain and nowhere else. `steer` lets the model go on where code stops. The person is
    shown the page when there is no login, or when the site does not show them signed in
    after that. `hosts` are the domain's. Returns the outcome and the trace rows."""
    trace = _Trace(page)
    error_class = ""
    try:
        outcome = _person_pass(page, start, domain, trace, view, hosts, login, steer)
    except _Stop as stop:
        outcome = str(stop)
    except Exception as error:
        # Only the class name is kept, as for a typed login.
        outcome, error_class = "user_signin_error", type(error).__name__
    trace.end(None if outcome == SIGNED_IN else outcome)
    return SignInResult(outcome=outcome, steps=trace.rows, error_class=error_class)


def sign_in(page, login: Login, site_host: str, code_door: CodeDoor | None = None) -> SignInResult:
    """Sign the page's browser in with the login. Returns the outcome and the trace rows.
    code_door, when given, is how the code the user types into the app is asked for. It is
    used only when the site shows one field for a code."""
    trace = _Trace(page)
    error_class = ""
    try:
        outcome = _one_pass(page, login, site_host, trace, code_door)
    except _Stop as stop:
        outcome = str(stop)
    except Exception as error:
        # Only the class name is kept: the error's text can quote a login value.
        outcome, error_class = "signin_error", type(error).__name__
    trace.end(None if outcome == SIGNED_IN else outcome)
    return SignInResult(outcome=outcome, steps=trace.rows, error_class=error_class)


def _fill_form(
    page, login: Login, signin_host: str, signin_port: str, trace: _Trace, form: tuple | None = None
) -> None:  # fmt: skip
    """Type the login into the one sign-in form the page shows, each part once, and wait for
    the site's answer. It stops where the page leaves a doubt, with nothing more typed. With
    `form` the fields were found before (_signin_form) and are not looked for."""
    # Find the form. One step: a text field then a password field. Two steps: one text
    # field, and the password field after Enter.
    trace.begin("signin_fill_username")
    if form is None:
        _wait_for(page, SIGNIN_FIELDS)
        types = _field_types(page)
        passwords = types.count("password")
        if passwords == 1:
            two_steps = False
            clear = types[: types.index("password")] == ["text"]
        else:
            two_steps = True
            clear = passwords == 0 and types == ["text"]
        if not clear:
            raise _Stop("signin_form_unclear")
        name_field = page.locator(TEXT_FIELD).first.element_handle()
    else:
        name_field, two_steps = form[0], form[1] is None

    # Type the username, then the password, and press Enter in the password field.
    _require_host(page, signin_host, signin_port)
    username_field = _type(name_field, login.username, signin_host, signin_port)
    if two_steps:
        username_field.press("Enter")
        _settle(page)
    trace.end()

    trace.begin("signin_fill_password")
    if two_steps:
        _require_host(page, signin_host, signin_port)
        if _captcha_visible(page):
            raise _Stop("captcha")
        _wait_for(page, PASSWORD_FIELD)
        if page.locator(PASSWORD_FIELD).count() == 0:
            # No password field: the site may be asking how to sign in first.
            answer = page.evaluate(_CHOOSE_PASSWORD_JS, [signin_host, signin_port])
            if answer == "wrong_host":
                raise _Stop("signin_wrong_host")
            if answer == "chosen":
                _wait_for(page, PASSWORD_FIELD)
        if page.locator(PASSWORD_FIELD).count() != 1:
            raise _Stop("signin_form_unclear")
    _require_host(page, signin_host, signin_port)
    password_field = _type(page.locator(PASSWORD_FIELD).element_handle(), login.password, signin_host, signin_port)
    trace.end()

    trace.begin("signin_submit")
    pressed_at = _address_for_trace(page)
    with _Sent(page, login.password) as sent:
        password_field.press("Enter")
        _settle(page)
        if _wait_for_answer(page, pressed_at):
            _settle(page)  # the answer came late: its page is read once it is quiet, as above
    if form is not None:
        sent.told(trace)  # a site nobody described: afterwards this says why its form stayed
    trace.end()


def _one_pass(page, login: Login, site_host: str, trace: _Trace, code_door: CodeDoor | None = None) -> str:
    # 1 to 3: open the sign-in address. Nothing is typed on another host or on a block.
    trace.begin("signin_open", login.signin_url)
    signin_host = host_of(login.signin_url)
    signin_port = _port_of(login.signin_url)
    response = page.goto(login.signin_url)
    _require_host(page, signin_host, signin_port)
    status = response.status if response is not None else 0
    if status in (403, 429):
        raise _Stop(f"http_{status}")
    if _captcha_visible(page):
        raise _Stop("captcha")
    trace.end()

    _fill_form(page, login, signin_host, signin_port, trace)

    # 4: read the outcome. A site that asks for a code gets the one the user gives, once.
    trace.begin("signin_check", login.check_url)
    code_fields = _code_fields(page)
    if any(code_fields):
        # Which kinds of field the page showed, so a code form that was not taken can be
        # understood afterwards.
        trace.note("fields", _kinds(code_fields))
        # A code is typed only when the page leaves no doubt: one plain code field, no
        # password field beside it, on the sign-in host.
        if (
            code_door is None
            or [flag for flag in code_fields if flag] != [CODE_FIELD]
            or page.locator(PASSWORD_FIELD).count() > 0
            or not _on_host(page.url, signin_host, signin_port)
        ):
            raise _Stop("unexpected_mfa")
        trace.begin("signin_fill_code")  # the open step is this one now
        trace.note("fields", _kinds(code_fields))
        code = _given_code(page, code_door)
        if code is None:
            raise _Stop("signin_code_not_received")
        # The page stood alone for up to three minutes. It is looked at again, and the
        # code is typed only if it is the page that was there when the code was asked for.
        _require_host(page, signin_host, signin_port)
        if _code_fields(page) != code_fields or page.locator(PASSWORD_FIELD).count() > 0:
            raise _Stop("signin_form_unclear")
        code_field = page.locator(VISIBLE_INPUTS).nth(code_fields.index(CODE_FIELD))
        sent_at = _address_for_trace(page)
        _type(code_field.element_handle(), code, signin_host, signin_port).press("Enter")
        _settle(page)
        if _wait_for_answer(page, sent_at, code_sent=True):
            _settle(page)  # the answer came late: its page is read once it is quiet
        trace.end()
        trace.begin("signin_check", login.check_url)
        if CODE_FIELD in _code_fields(page):
            raise _Stop("signin_rejected")  # the site did not take the code: no second one
    if _captcha_visible(page):
        raise _Stop("captcha")
    if page.locator(PASSWORD_FIELD).count() > 0:
        raise _Stop("signin_rejected")
    if not _on_host(login.check_url, site_host):
        raise _Stop("signin_not_confirmed")  # the check address is not on the site: not opened
    page.goto(login.check_url)
    _settle(page)
    if not _stayed_open(page, login.check_url, site_host):
        raise _Stop("signin_not_confirmed")
    return SIGNED_IN
