"""The browsers of Browser Use's cloud, in place of Kernel's, for the sites out of a person's
password file: the one they are signed in with, and the ones a dream reads with. They are used
while SIGNIN_BROWSER is browser-use.

These browsers always hide that they are automated, with no setting for it, and reach a site
from an address in the person's country. CLAUDE.md, rule 3, names them as the one exception.
The solver is off, and Google's sign-in page is refused (rule 18), by a network policy.

A session is kept in a profile there. A profile has to be named when a browser starts and is
written while it runs, so a sign-in gets a new one, which takes the connection's name only when
the session is kept and is deleted otherwise. The project has to be one that keeps profiles."""

from __future__ import annotations

import re
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

import httpx

from persona.browser import (
    PROFILE_NAME,
    SHOWN_ADDRESS,
    BrowserNotRestricted,
    NoKeptSession,
    NotShown,
    SessionNotKept,
    kernel_browser,
    signin_browser,
)
from persona.config import Config, ConfigError
from persona.guards import allowed_hosts_ok
from persona.mapping import own_site

API = "https://api.browser-use.com/api/v4"
SWITCH = "browser-use"  # the value of SIGNIN_BROWSER
COUNTRY = "us"  # the person's country
MINUTES = 60  # longer than a welcome, which has 55. A reading job is as long at most
POLICY = {"name": "persona-sign-in", "defaultAction": "allow", "block": {"domains": ["accounts.google.com"]}}
NOT_KEPT = "persona-not-kept"  # what the profile of a sign-in is called until its session is kept
# What it cost is known a little after the stop, and a profile is free a little after it.
LOOKS, LOOK_SECONDS = 10, 3.0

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
    """The browser of one welcome sign-in, as persona/welcome.py uses it. cdp_url and the
    address to look at it carry a credential: never print or log them. rows is what the trace
    is told once it has ended."""

    def __init__(self, send: Send, profile_id: str, reply: dict, wait: Callable[[float], Any]) -> None:
        self._send, self._profile_id, self._shown, self._wait = send, profile_id, reply.get("liveUrl"), wait
        self.cdp_url: str = reply["cdpUrl"]
        self.rows: list[dict] = []
        self.kept = False

    def show(self, _seconds: int) -> str:
        """The address at which the person can use this browser. It works until the browser ends."""
        if not isinstance(self._shown, str) or not SHOWN_ADDRESS.fullmatch(self._shown):
            raise NotShown()
        return self._shown

    def keep(self, profile_name: str) -> None:
        """Give the profile of this browser the connection's name, in place of the one before."""
        if not isinstance(profile_name, str) or not PROFILE_NAME.fullmatch(profile_name):
            raise SessionNotKept()
        if not forget(self._send, profile_name, self._wait):
            raise SessionNotKept()
        status, reply = self._send("PATCH", f"/profiles/{self._profile_id}", {"name": profile_name})
        if status != 200 or not isinstance(reply, dict) or reply.get("name") != profile_name:
            raise SessionNotKept(status or None)
        self.kept = True


def _made(reply: object, name: str) -> str:
    """The id of what was made."""
    found = reply.get("id") if isinstance(reply, dict) else None
    if not isinstance(found, str) or not _ID.fullmatch(found):
        raise BrowserNotRestricted(what=name)
    return found


def _not_confirmed(browser: dict, profile_id: str) -> str | None:
    """The fixed word for what the reply does not confirm, or None."""
    if browser.get("status") != "active":
        return "status"
    if browser.get("solveCaptchas") is not False:
        return "captcha_solver"
    if browser.get("profileId") != profile_id:
        return "profile"
    cdp_url = browser.get("cdpUrl")
    return None if isinstance(cdp_url, str) and _CDP_URL.fullmatch(cdp_url) else "cdp_url"


def _listed(policy: dict) -> tuple:
    """What a network policy says: what happens to any other domain, and its two lists."""
    lists = [(policy.get(part) or {}).get("domains") or [] for part in ("allow", "block")]
    return policy.get("defaultAction"), *(set(domains) for domains in lists)


def _cost_row(send: Send, browser_id: str, wait: Callable[[float], Any]) -> dict:
    """The trace row on the browser: which one it was, and what it cost once that is known."""
    args = {"browser": SWITCH}
    for _ in range(LOOKS):
        _, held = send("GET", f"/browsers/{browser_id}", None)
        held = held if isinstance(held, dict) else {}
        said = {"browser_usd": held.get("browserCost"), "proxy_usd": held.get("proxyCost"), "proxy_mb": held.get("proxyUsedMb")}
        args |= {name: value for name, value in said.items() if isinstance(value, str) and _AMOUNT.fullmatch(value)}
        if float(args.get("browser_usd", 0)) > 0:
            break
        wait(LOOK_SECONDS)
    return {
        "step": 0, "tool": "browser", "args_redacted": args, "url": "", "allowed": True, "reason_code": None,
        "latency_ms": 0, "tokens_in": 0, "tokens_out": 0,
    }  # fmt: skip


def _named(send: Send, name: str) -> list[str]:
    """The ids of the profiles of exactly this name."""
    status, reply = send("GET", f"/profiles?pageSize=100&query={name}", None)
    items = reply.get("items") if status == 200 and isinstance(reply, dict) else None
    if not isinstance(items, list):
        raise BrowserNotRestricted(what=f"profiles (HTTP {status})")
    return [_made(item, "profile") for item in items if isinstance(item, dict) and item.get("name") == name]


def _delete_profile(send: Send, profile_id: str, wait: Callable[[float], Any]) -> bool:
    """Delete one profile, once the browser that used it has let go of it."""
    for look in range(LOOKS):
        if look:
            wait(LOOK_SECONDS)
        if send("DELETE", f"/profiles/{profile_id}", None)[0] in (200, 204, 404):
            return True
    return False


def forget(send: Send, name: str, wait: Callable[[float], Any] = time.sleep) -> bool:
    """Delete every profile of this name. Returns whether none is left."""
    try:
        return all([_delete_profile(send, profile_id, wait) for profile_id in _named(send, name)])
    except BrowserNotRestricted:
        return False


@contextmanager
def _opened(send: Send, policy: dict, profile_id: str) -> Iterator[tuple[str, dict]]:
    """Yield the id of a browser under the policy, with the profile, and the reply on it. It is
    always stopped: closing the connection does not stop it, and it costs until then. It is
    yielded only when the replies confirm the policy's lists, the solver off and the profile. That
    this browser is under that policy is in no reply: one it did not know would be refused."""
    status, reply = send("POST", "/network-policies", policy)
    policy_id = _made(reply, f"network policy (HTTP {status})")
    try:
        if _listed(reply) != _listed(policy):
            raise BrowserNotRestricted(what="network policy")
        status, reply = send("POST", "/browsers", {
            "solveCaptchas": False, "proxyCountryCode": COUNTRY, "networkPolicyId": policy_id, "profileId": profile_id,
            "timeout": MINUTES, "enableRecording": False, "allowResizing": False,
        })  # fmt: skip
        browser_id = _made(reply, f"browser (HTTP {status})")
        try:
            what = _not_confirmed(reply, profile_id)
            if what is not None:
                raise BrowserNotRestricted(what=what)
            yield browser_id, reply
        finally:
            for _ in range(3):  # one that is not stopped costs until its time is up
                if send("PATCH", f"/browsers/{browser_id}", {"action": "stop"})[0] in (200, 404):
                    break
    finally:
        send("DELETE", f"/network-policies/{policy_id}", None)


@contextmanager
def cloud_signin_browser(
    send: Send, allowed_hosts: list[str], wait: Callable[[float], Any] = time.sleep
) -> Iterator[CloudSigninBrowser]:
    """Yield a browser for a welcome sign-in, with a new profile that is deleted unless keep()
    was called."""
    if not allowed_hosts_ok(allowed_hosts):
        raise BrowserNotRestricted()
    forget(send, NOT_KEPT, lambda _: None)  # of a welcome that was cut off
    status, reply = send("POST", "/profiles", {"name": NOT_KEPT})
    profile_id = _made(reply, f"profile (HTTP {status})")
    browser = None
    try:
        with _opened(send, POLICY, profile_id) as (browser_id, reply):
            browser = CloudSigninBrowser(send, profile_id, reply, wait)
            yield browser
        browser.rows.append(_cost_row(send, browser_id, wait))
    finally:
        if browser is None or not browser.kept:
            _delete_profile(send, profile_id, wait)


@contextmanager
def cloud_kept_browser(send: Send, allowed_hosts: list[str], profile_name: str) -> Iterator[str]:
    """Yield the CDP URL of a browser with the connection's kept session, which reaches the
    allowed hosts alone. The URL carries a credential: never print or log it."""
    if not isinstance(profile_name, str) or not PROFILE_NAME.fullmatch(profile_name):
        raise NoKeptSession()
    if not allowed_hosts_ok(allowed_hosts):
        raise BrowserNotRestricted()
    found = _named(send, profile_name)
    if len(found) != 1:
        raise NoKeptSession()
    # An entry covers the domain and every host under it.
    domains = sorted({host.removeprefix("*.") for host in allowed_hosts})
    policy = {"name": "persona-read", "defaultAction": "block", "allow": {"domains": domains}}
    with _opened(send, policy, found[0]) as (_, reply):
        yield reply["cdpUrl"]


def _send(config: Config) -> Send | None:
    """How Browser Use is asked, or None while the setting does not name it."""
    if config.signin_browser != SWITCH:
        return None
    if not config.browser_use_api_key:
        raise ConfigError("SIGNIN_BROWSER names Browser Use, and BROWSER_USE_API_KEY has no value.")
    return sender(config.browser_use_api_key)


def for_welcome(config: Config) -> Callable:
    """The browser a welcome signs in with on a site out of a person's password file."""
    send = _send(config)
    return (lambda _key, hosts, shown=True: cloud_signin_browser(send, hosts)) if send else signin_browser


def for_reading(config: Config) -> Callable[[str], Callable]:
    """What says, for a site, which browser reads it with the kept session: the kind the
    person was signed in with. A site set up by hand stays at Kernel."""
    send = _send(config)
    if send is None:
        return lambda _site: kernel_browser

    def kept(_key, hosts, profile_name):
        return cloud_kept_browser(send, hosts, profile_name)

    return lambda site: kept if own_site(site) else kernel_browser


def for_forgetting(config: Config) -> Callable[[str], bool]:
    """What deletes the kept sessions of one name there. Sessions may be there whatever
    SIGNIN_BROWSER says today, so it needs the key and never asks for the setting."""
    if not config.browser_use_api_key:
        raise ConfigError("BROWSER_USE_API_KEY has no value, and sessions may be kept at Browser Use's cloud.")
    send = sender(config.browser_use_api_key)
    return lambda name: forget(send, name)
