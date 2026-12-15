"""Step R: a live check that a kept session starts with no page open.

    python scripts/kept_tab_check.py

Signed out. No login, no worker, no model, no store. It works on the front page of one
practice store that nobody signs in to with Persona, and on one throwaway Kernel profile
with a fixed name that no connection can have. Each run saves over it. It is never
deleted, so it stays at Kernel holding a signed-out visit to that store's front page. It
never touches a connection's profile.

It does twice what the welcome does after a sign-in, once saving at once and once after
the welcome's wait: open the page in a restricted browser, move the tab to a blank page,
save the browser to the profile, and count the web pages the restarted browser brings
back. After each save it loads the profile the way a reading job does, sets the page
block, opens nothing, and counts the web pages the browser starts with. A reading job
refuses to read when that count is not 0.

It prints four lines of counts and fixed words. It never prints the connection URL, a
key or an error body. Exit 0 means: the save after the wait brought back no web page, and
the load after it started with the page block set and no web page. The round that saves
at once is there to compare: it is expected to bring a web page back.
"""

from __future__ import annotations

import sys
import time
from typing import Any, Callable

from persona.browser import (
    BrowserConnectError,
    BrowserNotRestricted,
    NoKeptSession,
    SessionNotKept,
    kernel_browser,
    open_page,
    signin_browser,
)
from persona.config import ConfigError, load_config
from persona.guards import host_of
from persona.mapping import SITES
from persona.page_guard import PageGuardError, page_guard
from persona.signin import web_pages
from persona.welcome import (
    RESTORE_LOOK_SECONDS,
    RESTORE_LOOKS,
    SETTLE_SECONDS,
    left_the_site,
    tab_gone,
)

SITE = "lambdatest-playground"  # a practice store nobody signs in to with Persona
# The throwaway profile. A connection's profile is named for a random id, which is never
# all zeros, so this name belongs to no connection.
CHECK_PROFILE = "persona-" + "0" * 32
NOT_CONFIRMED = "Kernel did not confirm a restricted browser."
UNEXPECTED = "The check stopped on an unexpected error: {}."


def most_web_pages(page, wait: Callable[[float], Any]) -> int:
    """The most tabs that showed a web page at any one of the looks. A tab the browser
    brings back can take a moment to show its address. A tab that is gone means the
    browser dropped the connection, and nothing was seen."""
    most = 0
    for look in range(RESTORE_LOOKS + 1):
        if look:
            wait(RESTORE_LOOK_SECONDS)
        if tab_gone(page):
            raise BrowserConnectError("The browser dropped the connection.")
        most = max(most, web_pages(page))
    return most


def save_round(
    api_key: str,
    hosts: list[str],
    address: str,
    profile_name: str,
    settle_seconds: float,
    browser: Callable,
    page: Callable,
    wait: Callable[[float], Any],
) -> dict:
    """What the welcome does after a sign-in, on a public page. Returns what was seen:
    opened, moved and saved as yes or no, and after as the count of web pages the restarted
    browser brought back, or None when it could not be looked at."""
    seen: dict = {"opened": False, "moved": False, "saved": False, "after": None}
    with browser(api_key, hosts) as restricted:
        with page(restricted.cdp_url) as tab:
            tab.goto(address)
            seen["opened"] = web_pages(tab) > 0
            seen["moved"] = seen["opened"] and left_the_site(tab, wait, settle_seconds)
        if not seen["moved"]:
            return seen
        try:
            restricted.keep(profile_name)
        except SessionNotKept:
            return seen
        seen["saved"] = True
        try:
            with page(restricted.cdp_url) as restored:
                seen["after"] = most_web_pages(restored, wait)
        except BrowserConnectError:
            pass
    return seen


def load_round(
    api_key: str,
    hosts: list[str],
    profile_name: str,
    loader: Callable,
    page: Callable,
    guard: Callable,
    wait: Callable[[float], Any],
) -> dict:
    """What a reading job does first: load the profile into a restricted browser and set
    the page block. Nothing is opened. Returns block as yes or no and start as the count of
    web pages the browser started with, or None when it could not be looked at."""
    seen: dict = {"block": False, "start": None}
    with loader(api_key, hosts, profile_name) as cdp_url:
        try:
            with guard(cdp_url):
                seen["block"] = True
                with page(cdp_url) as tab:
                    seen["start"] = most_web_pages(tab, wait)
        except (PageGuardError, BrowserConnectError):
            pass
    return seen


def _yes(value: object) -> str:
    return "yes" if value else "no"


def _count(value: object) -> str:
    return "not seen" if value is None else str(value)


def run_check(
    api_key: str,
    browser: Callable = signin_browser,
    loader: Callable = kernel_browser,
    page: Callable = open_page,
    guard: Callable = page_guard,
    wait: Callable[[float], Any] = time.sleep,
    out: Callable[[str], Any] = print,
) -> int:
    """Run both rounds on the throwaway profile. Returns the exit code."""
    address = SITES[SITE]
    hosts = [host_of(address)]
    good = True
    try:
        for label, settle in (("at once", 0.0), (f"after {SETTLE_SECONDS:g} s", SETTLE_SECONDS)):
            saved = save_round(
                api_key, hosts, address, CHECK_PROFILE, settle, browser, page, wait
            )
            out(
                f"Saved {label}: page opened {_yes(saved['opened'])}, tab moved "
                f"{_yes(saved['moved'])}, saved {_yes(saved['saved'])}, web pages after the "
                f"save: {_count(saved['after'])}"
            )
            if not saved["saved"]:
                good = False
                continue
            loaded = load_round(api_key, hosts, CHECK_PROFILE, loader, page, guard, wait)
            out(
                f"Loaded as a reading job does: page block set {_yes(loaded['block'])}, web "
                f"pages at the start: {_count(loaded['start'])}"
            )
            if not loaded["block"]:
                good = False
            if settle > 0 and (saved["after"] != 0 or loaded["start"] != 0):
                good = False  # the welcome's wait did not give a blank start
    except BrowserNotRestricted as error:
        out(NOT_CONFIRMED)
        what = getattr(error, "what", None)
        if what:
            out(f"Kernel did not confirm: {what}")  # a fixed word, nothing from the reply
        good = False
    except NoKeptSession:
        out("Kernel holds no profile to load.")
        good = False
    except Exception as error:  # the message may hold the connection URL: the class name only
        out(UNEXPECTED.format(type(error).__name__))
        good = False
    return 0 if good else 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    arguments = sys.argv[1:] if argv is None else argv
    if arguments:
        print("This check takes no arguments.", file=sys.stderr)
        return 2
    try:
        config = load_config()
    except ConfigError as error:
        print(str(error), file=sys.stderr)
        return 2
    return run_check(config.kernel_api_key)


if __name__ == "__main__":
    sys.exit(main())
