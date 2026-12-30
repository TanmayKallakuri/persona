"""Starts one Kernel cloud browser the way scripts/hello.py does, and always deletes it.
Also the one place that connects Playwright to that browser, for the welcome sign-in by
code and for the check of a kept session.

A browser that signs in or reads with a login or a kept session is restricted to the hosts
approved for its site. The one exception is the browser a person signs in with themselves
(signin_browser with shown): the site's own page loads whole in it, as in any browser. It
loads no kept session, and no dream reads in it.

A kept session is a Kernel profile named for a connection. It is loaded only into a
restricted browser, and it is written only by keep(), after a welcome sign-in. The one
other caller of keep() is scripts/kept_tab_check.py, signed out, on a throwaway profile
whose name no connection can have."""

from __future__ import annotations

import os
import re
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from kernel import APIError, Kernel, NotFoundError
from playwright.sync_api import sync_playwright

from persona.guards import NAMED_TO, allowed_hosts_ok, covered, with_agent_name


# The name of a connection's Kernel profile: fixed by the database when the connection is made.
PROFILE_NAME = re.compile(r"persona-[0-9a-f]{32}")

# An address at which a browser can be used: https, and nothing that ends a line.
SHOWN_ADDRESS = re.compile(r"https://[^\s]{1,1990}")
# The page a tab is moved to before a session is kept. Kernel restores the tabs a profile
# was saved with, so a kept session is saved with its tab here and not on the site.
BLANK_PAGE = "about:blank"


class BrowserConnectError(RuntimeError):
    """Playwright could not connect to the Kernel browser."""


class NoKeptSession(RuntimeError):
    """Kernel holds no profile for the connection. The text is fixed."""

    def __init__(self) -> None:
        super().__init__("Kernel holds no kept session for this connection.")


def to_blank_page(page, wait: Callable[[float], Any] = time.sleep) -> None:
    """Send a tab to a blank page. The browser breaks a move off when another one is under way
    in that tab: one the page itself began, or one of a connection that has just let go. So a
    move that failed is made again, twice at most. The last failure is raised."""
    for last in (False, False, True):
        try:
            page.goto(BLANK_PAGE)
            return
        except Exception:
            if last:
                raise
            wait(1.0)


class SessionNotKept(RuntimeError):
    """The browser's session was not saved to the connection's profile. The text is fixed
    apart from the HTTP status code: nothing else from Kernel's reply."""

    def __init__(self, status: int | None = None) -> None:
        text = "Kernel did not keep the session."
        if status is not None:
            text += f" HTTP {status}."
        super().__init__(text)


class NotShown(RuntimeError):
    """Kernel gave no address at which the welcome's browser can be used by the person.
    The text is fixed apart from the HTTP status code: nothing else from Kernel's reply."""

    def __init__(self, status: int | None = None) -> None:
        text = "Kernel did not show the browser."
        if status is not None:
            text += f" HTTP {status}."
        super().__init__(text)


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


def _profile_not_confirmed(browser, profile_name: str | None) -> bool:
    """Whether Kernel's reply fails to confirm the profile that was asked for: that one
    loaded and not written back when the browser ends, or none at all. With a profile
    loaded, the reply has to say in so many words that it is not written back: a reply
    that leaves that out confirms nothing."""
    profile = getattr(browser, "profile", None)
    if profile_name is None:
        return profile is not None
    if _field(profile, "name") != profile_name:
        return True
    return getattr(browser, "profile_save_changes", None) is not False


def _plain_not_confirmed(browser) -> str | None:
    """The fixed word for what Kernel's reply does not confirm, or None when it confirms no
    proxy, no stealth, no solver and no challenge handling."""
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
    return None


def _person_not_confirmed(browser) -> str | None:
    """For the browser a person signs in with: the fixed word for what Kernel's reply does
    not confirm, or None when it is plain, refuses Google's sign-in page and loaded no
    profile."""
    what = _plain_not_confirmed(browser)
    if what is not None:
        return what
    if getattr(browser, "chrome_policy", None) != PERSON_POLICY:
        return "chrome_policy"
    if getattr(getattr(browser, "network", None), "private_hosts", None):
        return "private_hosts"
    if _profile_not_confirmed(browser, None):
        return "profile"
    return None


def _not_confirmed(browser, allowed_hosts: list[str], profile_name: str | None = None) -> str | None:
    """For a restricted browser: the fixed word for what Kernel's reply does not confirm,
    or None when it confirms the host list, no proxy, no stealth, no solver, no challenge
    handling and the profile that was asked for."""
    what = _plain_not_confirmed(browser)
    if what is not None:
        return what
    network = getattr(browser, "network", None)
    if network is None:
        return "allowed_hosts"
    hosts = getattr(network, "allowed_hosts", None)
    if not isinstance(hosts, (list, tuple)) or not all(isinstance(host, str) for host in hosts):
        return "allowed_hosts"
    if set(hosts) != set(allowed_hosts):
        return "allowed_hosts"
    private = getattr(network, "private_hosts", None)
    if not (private is None or (isinstance(private, (list, tuple)) and len(private) == 0)):
        return "allowed_hosts"
    if _profile_not_confirmed(browser, profile_name):
        return "profile"
    return None


def _status_of(error: APIError) -> int | None:
    """The HTTP status of an error from Kernel, or None. Nothing else of it is kept: the
    SDK's error holds Kernel's error body."""
    status = getattr(error, "status_code", None)
    if isinstance(status, bool) or not isinstance(status, int):
        return None
    return status


def _delete(kernel, session_id: str) -> None:
    """Delete the browser. An error from Kernel on the delete is not raised: it would
    replace what the job or the welcome ended with, and a stop would be lost with it.
    Kernel ends a browser that is left by its own timeout."""
    try:
        kernel.browsers.delete_by_id(session_id)
    except APIError:
        pass


# The window of a browser a person signs in with: the size of a phone's screen, one of the
# sizes Kernel names as known to work, so the site's page fits the phone it is shown on.
SHOWN_WINDOW = {"width": 390, "height": 844}
# No browser of the pipeline signs in to Google (CLAUDE.md, rule 18). Chrome itself refuses
# the page, in a frame and in a new tab too.
PERSON_POLICY = {"URLBlocklist": ["accounts.google.com"]}


def _create(kernel, asked: dict):
    """Kernel's reply to the ask for a browser, unchecked."""
    try:
        # No stealth argument: it is deprecated and cannot sit beside the solver setting.
        return kernel.browsers.create(captcha_solver={"enabled": False}, **asked)
    except APIError as error:
        raise BrowserNotRestricted(_status_of(error)) from None


def _create_for_person(kernel):
    """Ask Kernel for the browser a person signs in with: one with a screen (Kernel shows no
    headless browser), with no address bar and no tabs. It has no host list. A sign-in page
    loads parts of itself, its own bot check among them, from hosts nobody can list
    beforehand, and a page that misses some of them can fail the person's sign-in."""
    return _create(
        kernel,
        {
            "headless": False,
            "kiosk_mode": True,
            "viewport": dict(SHOWN_WINDOW),
            "chrome_policy": {name: list(value) for name, value in PERSON_POLICY.items()},
        },
    )


def _create_restricted(kernel, allowed_hosts: list[str], profile_name: str | None = None):
    """Ask Kernel for a restricted browser and return its reply, unchecked."""
    asked: dict = {
        "headless": True,
        "network": {"allowed_hosts": list(allowed_hosts), "private_hosts": []},
    }
    if profile_name is not None:
        # Loaded, and not written back when the browser ends.
        asked["profile"] = {"name": profile_name, "save_changes": False}
        # No page to start on is asked for. Kernel would then discard the tabs the profile
        # was saved with, and the reading job could no longer see that one of them was a
        # page of the site that loaded before the page block was set.
    return _create(kernel, asked)


@contextmanager
def kernel_browser(
    api_key: str, allowed_hosts: list[str] | None = None, profile_name: str | None = None
) -> Iterator[str]:
    """Yield the browser's CDP URL. The URL carries a credential: never print or log it.

    With allowed_hosts the browser is restricted: Kernel's egress refuses every other
    host. It is yielded only when Kernel's reply confirms that; if not, BrowserNotRestricted
    is raised. With no allowed_hosts the browser is not restricted (mapping jobs).

    With profile_name the connection's kept session is loaded into the restricted browser,
    with the tabs it was saved with. Nothing the browser does is written back to it.
    NoKeptSession is raised when Kernel holds no profile of that name. A profile is never
    loaded into a browser with no host list."""
    if profile_name is not None:
        if allowed_hosts is None:
            raise ValueError("a kept session is loaded only into a restricted browser")
        if not isinstance(profile_name, str) or not PROFILE_NAME.fullmatch(profile_name):
            raise NoKeptSession()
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
            _delete(kernel, browser.session_id)
        return

    if not allowed_hosts_ok(allowed_hosts):
        raise BrowserNotRestricted()
    kernel = Kernel(api_key=api_key)
    if profile_name is not None:
        try:
            kernel.profiles.retrieve(profile_name)
        except NotFoundError:
            raise NoKeptSession() from None
        except APIError as error:
            raise BrowserNotRestricted(_status_of(error)) from None
    browser = _create_restricted(kernel, allowed_hosts, profile_name)
    try:
        what = _not_confirmed(browser, allowed_hosts, profile_name)
        if what is not None:
            raise BrowserNotRestricted(what=what)
        yield browser.cdp_ws_url
    finally:
        _delete(kernel, browser.session_id)


class SigninBrowser:
    """The browser of a welcome sign-in. cdp_url carries a credential: never
    print or log it."""

    def __init__(self, kernel, session_id: str, cdp_url: str) -> None:
        self._kernel = kernel
        self._session_id = session_id
        self.cdp_url = cdp_url

    def show(self, seconds: int) -> str:
        """Ask Kernel for an address at which this browser can be seen and used for so many
        seconds, and return it. Whoever holds the address can use the browser until then:
        never print or log it. Kernel cannot take it back before, so it is asked for only
        when the person is about to use it. Raises NotShown when Kernel gives none."""
        try:
            view = self._kernel.browsers.live_view.create(self._session_id, scope="control", ttl_seconds=seconds)
        except APIError as error:
            raise NotShown(_status_of(error)) from None
        url = _field(view, "url")
        if _field(view, "scope") != "control" or not isinstance(url, str) or not SHOWN_ADDRESS.fullmatch(url):
            raise NotShown()
        return url

    def keep(self, profile_name: str) -> None:
        """Save the browser's session to the connection's profile, replacing what it held.
        Call it after Playwright has disconnected: the save restarts the browser, with the
        tabs the profile now holds. Raises SessionNotKept when Kernel does not confirm the
        save."""
        if not isinstance(profile_name, str) or not PROFILE_NAME.fullmatch(profile_name):
            raise SessionNotKept()
        try:
            profile = self._kernel.browsers.save_profile(self._session_id, name=profile_name)
        except APIError as error:
            raise SessionNotKept(_status_of(error)) from None
        if _field(profile, "name") != profile_name:
            raise SessionNotKept()
        # The restarted browser may answer on a new connection URL. When Kernel does not
        # say, the one from before the save is tried.
        try:
            restarted = self._kernel.browsers.retrieve(self._session_id)
        except APIError:
            return
        cdp_url = _field(restarted, "cdp_ws_url")
        if isinstance(cdp_url, str) and cdp_url:
            self.cdp_url = cdp_url


@contextmanager
def signin_browser(api_key: str, allowed_hosts: list[str], shown: bool = False) -> Iterator[SigninBrowser]:
    """Yield a browser with no profile loaded, for the welcome sign-in. It is always
    deleted, and its session is kept only when keep() is called.

    Without shown it is restricted to the hosts, and Persona types a login in it. With shown
    it has a screen, for a site the person signs in to themselves (show()), and no host
    list. Either way it is yielded only when Kernel's reply confirms what was asked for."""
    if not allowed_hosts_ok(allowed_hosts):
        raise BrowserNotRestricted()
    kernel = Kernel(api_key=api_key)
    browser = _create_for_person(kernel) if shown else _create_restricted(kernel, allowed_hosts)
    try:
        what = _person_not_confirmed(browser) if shown else _not_confirmed(browser, allowed_hosts)
        if what is not None:
            raise BrowserNotRestricted(what=what)
        yield SigninBrowser(kernel, browser.session_id, browser.cdp_ws_url)
    finally:
        _delete(kernel, browser.session_id)


def name_itself(page, hosts: list[str]) -> None:
    """In the browser a person signs in with, which has no page block to do it: when one of
    the site's hosts asks software to name itself, every request of the browser names
    Persona from here on. Call it before the site is opened."""
    if any(covered(host, list(NAMED_TO)) for host in hosts):
        named = with_agent_name(page.evaluate("navigator.userAgent"))
        # The header goes with frames, workers and new tabs, and is lost when the page itself
        # is moved on by the site. The tab's own user agent is not.
        page.context.set_extra_http_headers({"User-Agent": named})
        page.context.new_cdp_session(page).send("Network.setUserAgentOverride", {"userAgent": named})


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
