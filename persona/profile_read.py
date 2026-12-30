"""Open a connection's kept session once, in a fresh browser, the way a dream does.

The browser is restricted to the site's approved hosts, the page block is set before the
site is opened, and nothing is written back to the profile. Nothing is typed, and nothing
is tried a second time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from time import monotonic
from typing import Callable

from persona.browser import BrowserNotRestricted, NoKeptSession, kernel_browser, open_page
from persona.config import Config
from persona.guards import block_kind, check_navigate, order_page
from persona.page_guard import PageGuardError, page_guard
from persona.page_read import MAX_PAGE_CHARS, PROBE_JS, READ_PAGE_JS
from persona.signin import SIGNED_IN, check_session, on_site, web_page_open


@dataclass
class ProfileRead:
    outcome: str = "session_error"  # SIGNED_IN, or the code a reading job would end with
    text: str = field(default="", repr=False)  # an order's text, when one was asked for
    refused: list[tuple[str, str]] = field(default_factory=list)  # what the page block failed
    refused_count: int = 0
    loaded: bool = False  # whether the site was opened
    latency_ms: int = 0


def read_kept_session(
    config: Config, hosts: list[str], profile_name: str, site_host: str, address: str,
    orders: list[str] | None = None, browser: Callable | None = None,
) -> ProfileRead:  # fmt: skip
    """Open one approved address with the kept session and say what came of it. With
    orders, the job's approved addresses, the address has to be one of its order pages,
    and its text is read as the worker reads one. No text is given with any outcome but
    SIGNED_IN. The browser is Kernel's unless another is given."""
    started = monotonic()
    read = ProfileRead()
    try:
        _look(read, config, hosts, profile_name, site_host, address, orders, browser or kernel_browser)
    except BrowserNotRestricted:
        read.outcome = "browser_not_restricted"
    except NoKeptSession:
        read.outcome = "no_kept_session"
    except PageGuardError:
        read.outcome = "page_block_not_set"
    except Exception:
        read.outcome = "session_error"  # the error may hold the connection URL: none of it is kept
    if read.outcome != SIGNED_IN:
        read.text = ""
    read.latency_ms = int((monotonic() - started) * 1000)
    return read


def _look(read: ProfileRead, config, hosts, profile_name, site_host, address, orders, browser) -> None:
    if (
        not on_site(address, site_host)
        or not check_navigate(address, site_host).allowed
        or (orders is not None and not order_page(address, orders))
    ):
        read.outcome = "address_not_approved"
        return
    with browser(config.kernel_api_key, hosts, profile_name) as cdp_url:
        with page_guard(cdp_url) as blocked:
            with open_page(cdp_url) as page:
                if web_page_open(page):
                    read.outcome = "page_block_not_set"
                    return
                read.loaded = True
                checked = check_session(page, address, site_host)
                read.outcome, danger = checked.outcome, checked.danger_kind
                if read.outcome == SIGNED_IN and orders is not None:
                    danger = _read_order(read, page, address)
            read.refused, read.refused_count = list(blocked.refused), blocked.refused_count
            if not danger and not blocked.healthy():
                read.outcome = "page_block_lost"


def _read_order(read: ProfileRead, page, address: str) -> str:
    """Take the text of the order page that is open. Returns the danger kind when the page
    is a block, or "". The page has to be the approved address before and after."""
    probe = page.evaluate(PROBE_JS) if page.url == address else None
    danger = block_kind(probe) if probe else ""
    if danger:
        read.outcome = danger
        return danger
    found = page.evaluate(READ_PAGE_JS) if probe else None
    text = found.get("text") if isinstance(found, dict) else None
    if page.url == address and isinstance(text, str) and text:
        read.text = text[:MAX_PAGE_CHARS]
    else:
        read.outcome = "order_page_not_read"
    return ""


def check_kept_session(
    config: Config, hosts: list[str], profile_name: str, site_host: str, address: str,
    browser: Callable | None = None,
) -> str:  # fmt: skip
    """What one look at an approved address with the kept session came to: an outcome of
    check_session, or the code a reading job ends with when it cannot start."""
    return read_kept_session(config, hosts, profile_name, site_host, address, browser=browser).outcome
