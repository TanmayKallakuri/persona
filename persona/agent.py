"""The person's agent, seen from the main process. It signs a person in to a site out of their
password file and finds the pages of their own history there (worker/agent.py is the other
half, and the model's).

No site is described anywhere. The agent sees each page and decides what to do next. It runs
in the worker, which holds no login and no key. Three things it can only ask for, over the
model gateway, and Hands does them:

- type: the username, the password or a mailed code goes into one field of the open page. The
  field's own document has to be https on the domain the login was saved for, as the page
  around it, and the password goes into a password field alone, once in a visit.
- signed_in: the page block is set (persona/page_guard.py). From then on every request of the
  browser that is not a read is failed, and nothing is typed any more.
- read: the text of a page is given to the extractor, while the page block stands. The agent
  hears how many items came of it. A page that gave some is one of those a dream will read.

Everything the model is sent goes through the gateway, which takes the username, the password
and a typed code out of it first (Hands.blanked).

It works on any browser that has a CDP address. Which one that is is the caller's affair.
"""

from __future__ import annotations

import html
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from functools import partial
from typing import Callable
from urllib.parse import quote, quote_plus, urlsplit

from playwright.sync_api import sync_playwright

from persona import extract
from persona.agent_rules import READ_KINDS, on_site
from persona.browser import to_blank_page
from persona.config import Config
from persona.gateway import ModelCaller, caller_for
from persona.guards import (
    MAX_ALLOWED_HOSTS,
    PAGE_KINDS,
    allowed_hosts_ok,
    approved_address,
    check_navigate,
    covered,
    host_of,
)
from persona.login_store import Login
from persona.models import Models, load_models
from persona.page_guard import PageGuard, PageGuardError, page_guard
from persona.runner import run_worker
from persona.signin import SIGNED_IN
from persona.spend import SpendGuard

ROLE = "account_reader"
MAX_READS = 12  # pages given to the extractor in one visit
MAX_PAGES = 10  # kept for a dream
SIGNIN_SECONDS = 25 * 60  # after this the agent opens nothing more
LOOK_SECONDS = 12 * 60  # the same for a visit after the person signed in themselves
MAIL_WAIT_SECONDS = 60
MAIL_ASK_SECONDS = 3
THEIRS = "[theirs]"  # what stands in the place of the login in what the model is sent
# How a visit ends that only the person can go on with.
NEEDS_PERSON = ("puzzle", "phone_code", "question")

_CODE = re.compile(r"[0-9]{4,8}|[A-Z0-9]{5,8}")
# What a page asks for that it cannot show its lists without. Pictures are not among it.
_NEEDED = frozenset({"script", "stylesheet", "fetch", "xhr"})
# No browser of the pipeline signs in to Google (CLAUDE.md, rule 18).
_NEVER_A_HOST = "accounts.google.com"

# Types into a field, when its own document is https on the domain or a host under it. The
# check and the typing are one call inside that document. A code whose characters have a field
# each is spread over them.
_TYPE_JS = r"""function (what, value, domain) {
  const here = this.ownerDocument.location;
  if (here.protocol !== 'https:' || here.port !== '' || !(here.hostname === domain || here.hostname.endsWith('.' + domain))) {
    return 'signin_wrong_host';
  }
  if (this.tagName !== 'INPUT' || this.disabled || this.readOnly) return 'signin_form_unclear';
  if ((this.type === 'password') !== (what === 'password') && what !== 'code') return 'signin_form_unclear';
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  const put = (field, text) => {
    field.focus();
    setter.call(field, text);
    field.dispatchEvent(new Event('input', {bubbles: true}));
    field.dispatchEvent(new Event('change', {bubbles: true}));
  };
  if (what === 'code' && this.maxLength === 1) {
    const all = [...this.getRootNode().querySelectorAll('input')].filter((one) => one.maxLength === 1);
    const from = all.indexOf(this);
    if (all.length - from < value.length) return 'signin_form_unclear';
    [...value].forEach((letter, place) => put(all[from + place], letter));
  } else {
    put(this, value);
  }
  return 'typed';
}"""

# What the extractor is asked for each kind of page, and how its answer is checked.
ASKED = {
    "saved": lambda site: {"system": extract.SAVED_SYSTEM_MESSAGE, "check": extract.saved_from_reply},
    "viewed": lambda site: {"system": extract.VIEWED_SYSTEM_MESSAGE, "check": extract.viewed_from_reply},
    "watched": lambda site: {
        "system": extract.WATCHED_SYSTEM_MESSAGE, "check": partial(extract.watched_from_reply, domain=site),
    },
    "active": lambda site: {
        "system": extract.ACTIVE_SYSTEM_MESSAGE, "check": partial(extract.active_from_reply, domain=site),
    },
    "orders": lambda site: {"history": True},
    "order": lambda site: {"history": False},
}  # fmt: skip


def type_into(cdp_url: str, target: str, node: int, what: str, value: str, site: str, enter: bool) -> str:
    """Type a value into one field of an open page. Returns "typed" or a reason code. No error
    is let out of here: it could hold what was typed, or the browser's address."""
    os.environ.pop("DEBUG", None)  # Playwright's driver logs each call, with what is typed, when it is set
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(cdp_url)
            try:
                for page in [page for context in browser.contexts for page in context.pages]:
                    cdp = page.context.new_cdp_session(page)
                    if cdp.send("Target.getTargetInfo")["targetInfo"]["targetId"] != target:
                        continue
                    if not on_site(page.url, site):
                        return "signin_wrong_host"
                    found = cdp.send("DOM.resolveNode", {"backendNodeId": node})["object"]["objectId"]
                    given = [{"value": one} for one in (what, value, site)]
                    answer = cdp.send(
                        "Runtime.callFunctionOn",
                        {"functionDeclaration": _TYPE_JS, "objectId": found, "arguments": given, "returnByValue": True},
                    )["result"].get("value")
                    if answer != "typed":
                        return answer if answer in ("signin_wrong_host", "signin_form_unclear") else "signin_error"
                    # A form can wait for a key before it takes what stands in it. This one changes nothing.
                    page.keyboard.press("End")
                    if enter:
                        page.keyboard.press("Enter")
                    return "typed"
                return "element_not_found"
            finally:
                browser.close()  # disconnects; the browser itself stays open
    except Exception:
        return "signin_error"


def _as_shown(value: str) -> str:
    """A pattern for a value as a page can show it: as it is, in an address or in a page's source."""
    return "|".join(re.escape(one) for one in {value, quote(value), quote(value, safe=""), quote_plus(value), html.escape(value)})


def leave_site(cdp_url: str) -> None:
    """Put a blank page into every tab. It is asked for before the page block goes: no page of
    the site is left to write anything. No tab is closed: which of them the welcome holds is
    not known here."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(cdp_url)
        try:
            for page in [page for context in browser.contexts for page in context.pages]:
                if not page.url.startswith("chrome:"):  # Chrome's own
                    to_blank_page(page)
        finally:
            browser.close()


def openable(value: object, site: str) -> str:
    """The address without its query and fragment, when a dream may open it, else "". The
    start page is not one: it is no list of anything."""
    if not isinstance(value, str) or not on_site(value, site) or not check_navigate(value, host_of(value)).allowed:
        return ""
    address = value.split("#")[0].split("?")[0]
    return address if urlsplit(address).path.strip("/") and approved_address(address, [address]) else ""


class Hosts:
    """Which hosts the pages that were found need: a dream's browser reaches no others."""

    def __init__(self) -> None:
        self.asked: Counter[str] = Counter()  # host -> what the open page asked for there
        self.passed: dict[str, None] = {}  # the hosts its address went through
        self.needed: Counter[str] = Counter()  # the same for the pages that were found
        self.ways: dict[str, None] = {}

    def note(self, request) -> None:
        """Count one request. A write is failed by the page block and needs no host."""
        try:
            host = host_of(request.url)
            opens = request.is_navigation_request() and request.frame.parent_frame is None
            if opens and request.redirected_from is None:
                self.asked.clear()
                self.passed.clear()
            if request.method != "GET" or not allowed_hosts_ok([host]) or covered(host, [_NEVER_A_HOST]):
                return
            if opens:
                self.passed[host] = None
            elif request.resource_type in _NEEDED:
                self.asked[host] += 1
        except Exception:
            pass  # a request that is gone already

    def keep(self) -> None:
        """The open page is one of the person's."""
        self.needed.update(self.asked)
        self.ways.update(self.passed)

    def of(self, site: str) -> list[str]:
        """The site's domain, then the hosts the way to its pages went through, then those the
        pages needed most."""
        own = [site, f"*.{site}"]
        others = dict.fromkeys([*self.ways, *(host for host, _ in self.needed.most_common())])
        return [*own, *(host for host in others if not covered(host, own))][:MAX_ALLOWED_HOSTS]


class Hands:
    """What the agent of one visit can ask the main process for. Close it when the visit ends."""

    known = None  # the pages to begin with: only a dream has them (persona/agent_reading.py)

    def __init__(
        self,
        cdp_url: str,
        site: str,
        login: Login | None,
        code: Callable[[str], str | None] | None,  # looks for a code the site mailed: (host) -> code or None
        read: Callable[[str, str, str], extract.PageCall],  # (kind, address, text)
        typing: Callable[..., str] = type_into,
        block: Callable = page_guard,
        leave: Callable[[str], None] = leave_site,
        wait: Callable[[float], object] = time.sleep,
    ) -> None:
        self.cdp_url, self.site, self.login, self._mail, self._read = cdp_url, site, login, code, read
        self._typing, self._block, self._leave, self._wait = typing, block, leave, wait
        self._open = ExitStack()
        self._lock = threading.Lock()
        self._typed: set[str] = set()  # the password and the code are typed once
        self._codes: list[str] = []
        self._seen: set[tuple[str, str]] = set()
        self._list = ""  # the last list of orders that does not name what was bought
        self._hosts = Hosts()
        self.guard: PageGuard | None = None  # the page block, once the person is signed in
        self.pages: dict[str, str] = {}  # address, or the pattern of the order pages -> kind
        self.rows: list[dict] = []  # a trace row for each call of the extractor

    def close(self) -> None:
        """Leave the site, then take the page block off."""
        try:
            if self.guard is not None:
                with ThreadPoolExecutor(1) as other:  # this thread may have a Playwright of its own
                    other.submit(self._leave, self.cdp_url).result()
        except Exception:
            pass  # the welcome looks at the tabs itself before anything is kept
        finally:
            self._open.close()

    def healthy(self) -> bool:
        """Whether the agent may go on: true until a page block that was set is lost."""
        return self.guard is None or self.guard.healthy()

    def hosts(self) -> list[str]:
        return self._hosts.of(self.site)

    def blanked(self, value):
        """What the model is sent, with the login and a typed code taken out of every text."""
        if isinstance(value, dict):
            return {key: self.blanked(one) for key, one in value.items()}
        if isinstance(value, list):
            return [self.blanked(one) for one in value]
        if not isinstance(value, str):
            return value
        for secret in filter(None, [*self._codes, self.login.password if self.login else ""]):
            value = re.sub(_as_shown(secret), lambda _: THEIRS, value, flags=re.I)
        if self.login and self.login.username:
            # A short name can stand inside another word.
            value = re.sub(rf"(?<!\w)(?:{_as_shown(self.login.username)})(?!\w)", lambda _: THEIRS, value, flags=re.I)
        return value

    def take(self, asked: object) -> dict:
        """Do one thing the agent asked for. Never raises."""
        with self._lock:
            try:
                does = {"type": self._type, "signed_in": self._signed_in, "read": self._page}[asked["do"]]  # type: ignore[index]
                said = does(asked)
            except Exception:
                said = "check_failed"
        return {"done": False, "why": said} if said and isinstance(said, str) else {"done": True, **(said or {})}

    def _type(self, asked: dict) -> str:
        what, target, node, enter = asked["what"], asked["target"], asked["node"], asked["enter"]
        if self.guard is not None:
            return "action_not_available"
        if not isinstance(target, str) or type(node) is not int or type(enter) is not bool:
            return "args_not_valid"
        if what in ("password", "code") and what in self._typed:
            return "signin_rejected"
        if what == "code":
            value = self._mailed_code(asked["host"])
            if value is None:
                return "signin_code_not_received"
            self._codes.append(value)
        elif self.login is None:
            return "no_login_stored"
        else:
            value = {"username": self.login.username, "password": self.login.password}[what]
        self._typed.add(what)
        answer = self._typing(self.cdp_url, target, node, what, value, self.site, enter)
        return "" if answer == "typed" else answer

    def _mailed_code(self, host: object) -> str | None:
        """The code the site mailed, once it is there."""
        if self._mail is None or not isinstance(host, str) or not on_site(f"https://{host}/", self.site):
            return None
        for _ in range(0, MAIL_WAIT_SECONDS, MAIL_ASK_SECONDS):
            found = self._mail(host)
            if isinstance(found, str) and _CODE.fullmatch(found):
                return found
            self._wait(MAIL_ASK_SECONDS)
        return None

    def _signed_in(self, _asked: dict) -> str:
        if self.login is not None and not self._typed & {"password", "code"}:
            return "session_not_signed_in"  # this browser came with no session: nobody can be
        if self.guard is None:
            try:
                self.guard = self._open.enter_context(self._block(self.cdp_url, self._hosts.note))
            except PageGuardError:
                return "page_block_not_set"
        return ""

    def _page(self, asked: dict) -> str | dict:
        kind, address, text = asked["kind"], asked["url"], asked["text"]
        if self.guard is None:
            return "session_not_signed_in"
        if not self.guard.healthy():
            return "page_block_lost"
        if kind not in READ_KINDS or openable(address, self.site) != address:
            return "address_not_approved"
        pattern = f"{address.rpartition('/')[0]}/*" if kind == "order" else ""
        if pattern and (
            not self._list or not any(letter.isdigit() for letter in address.rpartition("/")[2])
            or not approved_address(address, [self._list, pattern])
        ):  # fmt: skip
            return "order_page_not_read"
        # The pages a dream reads are on one host.
        if self.pages and host_of(address) != host_of(next(iter(self.pages))):
            return "url_off_site"
        if not isinstance(text, str) or not text.strip() or (kind, text) in self._seen:
            return "page_not_taken"
        if len(self._seen) >= MAX_READS or len(self.pages) >= MAX_PAGES:
            return "limit_page_loads"
        self._seen.add((kind, text))
        call = self._read(kind, address, text[: extract.MAX_PAGE_CHARS])
        found = call.extraction
        self.rows.append(trace_row(
            "extract_items", {"kind": kind, "items_kept": found.items_kept, "items_dropped": found.items_dropped} if found else {},
            address, call.code, call.latency_ms, call.tokens_in, call.tokens_out,
        ))  # fmt: skip
        if call.code is not None:
            return "limit_spend" if call.cap_reached else call.code
        if found.items_kept or found.outcome == extract.EMPTY:
            if pattern:
                self.pages |= {self._list: "orders", pattern: "orders"}
            else:
                self.pages[address] = kind
            self._hosts.keep()
        elif kind == "orders":
            self._list = address
            self._hosts.keep()  # should its orders be read one by one, it is opened first
        return {"items": found.items_kept, "page": found.outcome}


def trace_row(tool: str, args: dict, url: str, code: str | None, latency_ms: int = 0, tokens_in: int = 0, tokens_out: int = 0) -> dict:
    return {
        "step": 0, "tool": tool, "args_redacted": args, "url": url, "allowed": code is None, "reason_code": code,
        "latency_ms": latency_ms, "tokens_in": tokens_in, "tokens_out": tokens_out,
    }  # fmt: skip


@dataclass
class Visited:
    # SIGNED_IN with pages, one of NEEDS_PERSON, a danger kind or a reason code
    outcome: str
    pages: list[dict] = field(default_factory=list)  # {"address", "kind"}: on one host, the first an exact address
    hosts: list[str] = field(default_factory=list)  # for Kernel's egress allowlist
    steps: list[dict] = field(default_factory=list)  # trace rows, numbered from 1


def _outcome(said: str, hands: Hands, held: bool) -> str:
    """How a visit ended. said is the agent's own word, or why the worker ended it."""
    if said in ("http_403", "http_429"):
        return said
    if not held:
        return "page_block_lost"
    if said == "page_block_not_set":
        return said
    if hands.guard is None:
        if said in ("captcha", "challenge"):
            return "puzzle"
        # What the site made of the login, or that the agent found no way.
        return said if said in NEEDS_PERSON else "user_signin_not_confirmed" if said == "login_refused" else "user_signin_not_finished"
    if said in ("captcha", "challenge"):
        return "captcha"  # signed in, and the site asks for proof of being human: it refuses
    if hands.pages:
        return SIGNED_IN
    return "no_history_found" if said in ("read", "no_history") else "find_call_failed"


def visit(
    config: Config,
    guard: SpendGuard,
    models: Models,
    cdp_url: str,
    site: str,
    start_url: str,
    login: Login | None,
    code: Callable[[str], str | None] | None = None,
    caller: ModelCaller | None = None,
    today: date | None = None,
    listen: Callable[[], object] = lambda: None,
) -> Visited:
    """Send the agent to one site, in a browser that is open. With a login it signs the person
    in. Without one they have just signed in themselves. It never raises. After a sign-in the
    browser is left on a blank page. Nothing is found of a visit whose page block was not in
    place when it ended. listen is called twice a second while the agent works and once at
    the end, on the thread of the caller: a connection to the browser that is not read
    meanwhile takes what the agent did for new once it is used again."""
    if not allowed_hosts_ok([site, f"*.{site}"]):
        return Visited("hosts_not_approved")
    provider = models.provider_for(ROLE)
    model = models.model_for(ROLE)
    today = today or datetime.now(timezone.utc).date()
    started = time.monotonic()
    hands = said = None
    held = False

    def heard() -> None:
        try:
            listen()
        except Exception:
            pass  # the caller finds out for itself what became of its connection

    def healthy() -> bool:
        heard()
        return hands.healthy()

    try:
        if not provider.private:
            raise ValueError("Signed-in pages are read by a model on a private provider only.")
        ask = caller or caller_for(provider, config)

        def read(kind: str, address: str, text: str) -> extract.PageCall:
            return extract.extract_page(guard, model, ask, address, text, today, **ASKED[kind](site))

        hands = Hands(cdp_url, site, login, code, read)
        run = run_worker(
            config, guard, models, ROLE, site, start_url, cdp_url=cdp_url, role_caller=ask, healthy=healthy,
            hands=hands, seconds=SIGNIN_SECONDS if login else LOOK_SECONDS,
        )  # fmt: skip
        said, held = run.result or {}, hands.healthy() and not run.guard_lost
    except Exception:
        pass  # its text may hold the browser's address or quote a page
    finally:
        if hands is not None:
            hands.close()
        heard()
    if hands is None or said is None:
        return Visited("find_call_failed")
    outcome = _outcome(str(said.get("outcome", "")), hands, held)
    rows = [*said.get("trace_steps", []), *hands.rows]
    ended = {"said": str(said.get("outcome", "nothing"))[:60], "pages": len(hands.pages)}
    rows.append(trace_row("agent_end", ended, "", None if outcome == SIGNED_IN else outcome, int((time.monotonic() - started) * 1000)))
    steps = [{**row, "step": number} for number, row in enumerate(rows, 1)]
    if outcome != SIGNED_IN:
        return Visited(outcome, steps=steps)
    # A dream opens the first to see whether the person is still signed in. The pattern of the
    # order pages stays behind its list: the sort keeps what is of one kind in its order.
    found = sorted(hands.pages.items(), key=lambda entry: PAGE_KINDS.index(entry[1]))
    return Visited(outcome, [{"address": address, "kind": kind} for address, kind in found], hands.hosts(), steps)


def for_welcome(config: Config) -> Callable[..., Visited]:
    """The visit as a welcome asks for it: with the model, its provider and the day's cap."""
    models = load_models()
    return partial(visit, config, SpendGuard(cap_usd=config.daily_cap_usd), models)
