"""Starts one Kernel cloud browser the way scripts/hello.py does, and always deletes it.
Also the one place that connects Playwright to that browser for the sign-in by code."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from kernel import APIError, Kernel
from playwright.sync_api import sync_playwright

from persona.guards import allowed_hosts_ok


class BrowserConnectError(RuntimeError):
    """Playwright could not connect to the Kernel browser."""


class BrowserNotRestricted(RuntimeError):
    """No browser restricted to the approved hosts was confirmed by Kernel. The text is
    fixed apart from the HTTP status code and the word for what was not confirmed: no key,
    no connection URL, no error body, nothing else from Kernel's reply."""

    def __init__(self, status: int | None = None, what: str | None = None) -> None:
        text = "Kernel did not confirm a browser restricted to the approved hosts."
        if what is not None:
            text += f" Not confirmed: {what}."
        if status is not None:
            text += f" HTTP {status}."
        super().__init__(text)
        self.what = what  # one of the fixed words _not_confirmed returns, or None


def _field(part, name: str):
    """A field of a part of Kernel's reply. The part is an object or a dict."""
    if isinstance(part, dict):
        return part.get(name)
    return getattr(part, name, None)


def _challenge_handling_on(browser) -> bool:
    """Whether Kernel's reply shows challenge_handling switched on: the value true, or an
    object whose enabled is true."""
    handling = getattr(browser, "challenge_handling", None)
    if handling is True:
        return True
    if isinstance(handling, dict):
        return handling.get("enabled") is True
    return getattr(handling, "enabled", None) is True


def _proxy_not_confirmed(browser) -> str | None:
    """None when Kernel's reply shows no proxy in use. Otherwise one fixed word for what
    its proxy field shows: selected (an id or a name), default or other.

    Kernel's kit (0.160.0) calls the field the resolved proxy configuration, so a browser
    with no proxy can still carry one. It says direct forces no proxy, and default is
    Kernel's stealth proxy for a browser with CAPTCHA solving on and direct egress
    otherwise. So default counts as no proxy only when the same reply shows the solver
    off and stealth false."""
    proxy = getattr(browser, "proxy", None)
    if proxy is None:
        return None
    if isinstance(proxy, (str, bytes, int, float, list, tuple, set)):
        return "other"  # not a configuration at all
    if _field(proxy, "id") is not None or _field(proxy, "name") is not None:
        return "selected"
    mode = _field(proxy, "mode")
    if mode is None:
        return None
    if not isinstance(mode, str) or mode not in ("direct", "default"):
        return "other"
    if mode == "direct":
        return None
    solver = getattr(browser, "captcha_solver", None)
    if _field(solver, "enabled") is False and getattr(browser, "stealth", None) is False:
        return None
    return "default"


def _open_not_confirmed(browser) -> str | None:
    """For a browser with no host list: the fixed word for what Kernel's reply does not
    confirm, or None when it shows no stealth, no proxy and no challenge handling."""
    if browser.stealth:
        return "stealth"
    if browser.proxy_id:
        return "proxy_id"
    proxy = _proxy_not_confirmed(browser)
    if proxy is not None:
        return f"proxy ({proxy})"
    if _challenge_handling_on(browser):
        return "challenge_handling"
    return None


def _not_confirmed(browser, allowed_hosts: list[str]) -> str | None:
    """For a restricted browser: the fixed word for what Kernel's reply does not confirm,
    or None when it confirms the host list, no proxy, no stealth, no solver and no
    challenge handling."""
    if getattr(browser, "stealth", None) is not False:
        return "stealth"
    if getattr(browser, "proxy_id", None) is not None:
        return "proxy_id"
    proxy = _proxy_not_confirmed(browser)
    if proxy is not None:
        return f"proxy ({proxy})"
    if _challenge_handling_on(browser):
        return "challenge_handling"
    solver = getattr(browser, "captcha_solver", None)
    if solver is None or getattr(solver, "enabled", None) is not False:
        return "captcha_solver"
    network = getattr(browser, "network", None)
    if network is None:
        return "allowed_hosts"
    hosts = getattr(network, "allowed_hosts", None)
    if not isinstance(hosts, (list, tuple)) or not all(isinstance(host, str) for host in hosts):
        return "allowed_hosts"
    if set(hosts) != set(allowed_hosts):
        return "allowed_hosts"
    private = getattr(network, "private_hosts", None)
    if private is None or (isinstance(private, (list, tuple)) and len(private) == 0):
        return None
    return "allowed_hosts"


@contextmanager
def kernel_browser(api_key: str, allowed_hosts: list[str] | None = None) -> Iterator[str]:
    """Yield the browser's CDP URL. The URL carries a credential: never print or log it.

    With allowed_hosts the browser is restricted: Kernel's egress refuses every other
    host. It is yielded only when Kernel's reply confirms that; if not, BrowserNotRestricted
    is raised. With no allowed_hosts the browser is not restricted (mapping jobs)."""
    if allowed_hosts is None:
        kernel = Kernel(api_key=api_key)
        # Headless, stealth off. With stealth off Kernel adds no proxy and no CAPTCHA solver.
        browser = kernel.browsers.create(headless=True, stealth=False)
        try:
            what = _open_not_confirmed(browser)
            if what is not None:
                raise RuntimeError(
                    "Kernel did not confirm a browser with no stealth, no proxy and no "
                    f"challenge handling. Not confirmed: {what}. Stopping."
                )
            yield browser.cdp_ws_url
        finally:
            kernel.browsers.delete_by_id(browser.session_id)
        return

    if not allowed_hosts_ok(allowed_hosts):
        raise BrowserNotRestricted()
    kernel = Kernel(api_key=api_key)
    try:
        # No stealth argument: it is deprecated and cannot sit beside the solver setting.
        browser = kernel.browsers.create(
            headless=True,
            captcha_solver={"enabled": False},
            network={"allowed_hosts": list(allowed_hosts), "private_hosts": []},
        )
    except APIError as error:
        status = getattr(error, "status_code", None)
        if isinstance(status, bool) or not isinstance(status, int):
            status = None
        # The SDK's error holds Kernel's error body, so it is not shown.
        raise BrowserNotRestricted(status) from None
    try:
        what = _not_confirmed(browser, allowed_hosts)
        if what is not None:
            raise BrowserNotRestricted(what=what)
        yield browser.cdp_ws_url
    finally:
        kernel.browsers.delete_by_id(browser.session_id)


@contextmanager
def open_page(cdp_url: str) -> Iterator:
    """Connect Playwright to the Kernel browser the way scripts/hello.py does and yield its
    page. Leaving the block disconnects Playwright; the browser and its tab stay open."""
    # Playwright's driver logs each call, with what is typed, when DEBUG is set.
    os.environ.pop("DEBUG", None)
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.connect_over_cdp(cdp_url)
        except Exception:
            # The connection URL carries a credential, so the original error is not shown.
            raise BrowserConnectError("Could not connect to the Kernel browser.") from None
        try:
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            yield context.pages[0] if context.pages else context.new_page()
        finally:
            browser.close()
