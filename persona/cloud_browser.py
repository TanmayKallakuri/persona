"""The browser of a sign-in at Browser Use's cloud, in place of Kernel's: a founder's test on
sites that did not let Kernel's browser in. It is off unless SIGNIN_BROWSER is browser-use,
and it is for the sites out of a person's password file alone.

It is a first look. The agent signs in and looks for the history pages as it does at Kernel,
and the session is not kept: no profile is made there, and a dream cannot read there. The
person is never let into this browser, because its address would work until the browser ends.

Browser Use's browsers always hide that they are automated, with no setting for it, and reach
a site from an address in the person's country. CLAUDE.md, rule 3, names this test as the one
exception.
The solver is off. Google's sign-in page is refused (rule 18), by a network policy."""

from __future__ import annotations

import re
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

import httpx

from persona.browser import BrowserNotRestricted, NotShown, SessionNotKept, signin_browser
from persona.config import Config, ConfigError
from persona.guards import allowed_hosts_ok

API = "https://api.browser-use.com/api/v4"
SWITCH = "browser-use"  # the value of SIGNIN_BROWSER
COUNTRY = "us"  # the person's country
MINUTES = 60  # longer than a welcome, which has 55
POLICY = {"name": "persona-sign-in", "defaultAction": "allow", "block": {"domains": ["accounts.google.com"]}}
# What it cost is known a little after the stop.
COST_LOOKS, COST_LOOK_SECONDS = 10, 3.0

_ID = re.compile(r"[0-9a-f-]{36}")
_CDP_URL = re.compile(r"(wss|https)://[^\s]{1,1990}")
_AMOUNT = re.compile(r"\d{1,6}(\.\d{1,12})?")

# (method, path, body) -> (HTTP status, or 0 when there was no answer; the reply)
Send = Callable[[str, str, dict | None], tuple[int, Any]]


def sender(key: str) -> Send:
    """Requests to Browser Use with the key. An error's text can hold neither: it is not kept."""

    def send(method: str, path: str, body: dict | None = None) -> tuple[int, Any]:
        try:
            # trust_env=False: connect directly and use httpx's own certificate bundle.
            with httpx.Client(trust_env=False, timeout=60) as client:
                reply = client.request(method, API + path, json=body, headers={"X-Browser-Use-API-Key": key})
            return reply.status_code, reply.json() if reply.content else None
        except (httpx.HTTPError, ValueError):
            return 0, None

    return send


class CloudSigninBrowser:
    """The browser of one welcome sign-in, as persona/welcome.py uses it. cdp_url carries a
    credential: never print or log it. rows is what the trace is told once it has ended."""

    def __init__(self, cdp_url: str) -> None:
        self.cdp_url = cdp_url
        self.rows: list[dict] = []

    def show(self, _seconds: int) -> str:
        raise NotShown()

    def keep(self, _profile_name: str) -> None:
        raise SessionNotKept()


def _made(reply: object, name: str) -> str:
    """The id of what was made."""
    found = reply.get("id") if isinstance(reply, dict) else None
    if not isinstance(found, str) or not _ID.fullmatch(found):
        raise BrowserNotRestricted(what=name)
    return found


def _not_confirmed(browser: dict) -> str | None:
    """The fixed word for what the reply does not confirm, or None."""
    if browser.get("status") != "active":
        return "status"
    if browser.get("solveCaptchas") is not False:
        return "captcha_solver"
    if browser.get("profileId") is not None:
        return "profile"
    cdp_url = browser.get("cdpUrl")
    return None if isinstance(cdp_url, str) and _CDP_URL.fullmatch(cdp_url) else "cdp_url"


def _cost_row(send: Send, browser_id: str, wait: Callable[[float], Any]) -> dict:
    """The trace row on the browser: which one it was, and what it cost once that is known."""
    args = {"browser": SWITCH}
    for _ in range(COST_LOOKS):
        _, held = send("GET", f"/browsers/{browser_id}", None)
        held = held if isinstance(held, dict) else {}
        said = {"browser_usd": held.get("browserCost"), "proxy_usd": held.get("proxyCost"), "proxy_mb": held.get("proxyUsedMb")}
        args |= {name: value for name, value in said.items() if isinstance(value, str) and _AMOUNT.fullmatch(value)}
        if float(args.get("browser_usd", 0)) > 0:
            break
        wait(COST_LOOK_SECONDS)
    return {
        "step": 0, "tool": "browser", "args_redacted": args, "url": "", "allowed": True, "reason_code": None,
        "latency_ms": 0, "tokens_in": 0, "tokens_out": 0,
    }  # fmt: skip


@contextmanager
def cloud_signin_browser(
    send: Send, allowed_hosts: list[str], wait: Callable[[float], Any] = time.sleep
) -> Iterator[CloudSigninBrowser]:
    """Yield a browser at Browser Use for a welcome sign-in, and always stop it: closing the
    connection does not, and it costs until then. It is yielded only when the reply confirms
    that the solver is off and no profile is loaded."""
    if not allowed_hosts_ok(allowed_hosts):
        raise BrowserNotRestricted()
    status, reply = send("POST", "/network-policies", POLICY)
    policy_id = _made(reply, f"network policy (HTTP {status})")
    try:
        status, reply = send("POST", "/browsers", {
            "solveCaptchas": False, "proxyCountryCode": COUNTRY, "networkPolicyId": policy_id, "timeout": MINUTES,
            "enableRecording": False, "allowResizing": False,
        })  # fmt: skip
        browser_id = _made(reply, f"browser (HTTP {status})")
        try:
            what = _not_confirmed(reply)
            if what is not None:
                raise BrowserNotRestricted(what=what)
            browser = CloudSigninBrowser(reply["cdpUrl"])
            yield browser
        finally:
            for _ in range(3):  # one that is not stopped costs until its time is up
                if send("PATCH", f"/browsers/{browser_id}", {"action": "stop"})[0] in (200, 404):
                    break
        browser.rows.append(_cost_row(send, browser_id, wait))
    finally:
        send("DELETE", f"/network-policies/{policy_id}", None)


def for_welcome(config: Config) -> Callable:
    """The browser a welcome signs in with on a site out of a person's password file: Kernel's,
    unless the setting names this one."""
    if config.signin_browser != SWITCH:
        return signin_browser
    if not config.browser_use_api_key:
        raise ConfigError("SIGNIN_BROWSER names Browser Use, and BROWSER_USE_API_KEY has no value.")
    return lambda _key, hosts, shown=True: cloud_signin_browser(sender(config.browser_use_api_key), hosts)
