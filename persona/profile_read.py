"""Open a connection's kept session once, in a fresh browser, the way a dream does.

The browser is restricted to the site's approved hosts, the page block is set before the
site is opened, and nothing is written back to the profile. Nothing is typed, and nothing
is tried a second time.
"""

from __future__ import annotations

from persona.browser import BrowserNotRestricted, NoKeptSession, kernel_browser, open_page
from persona.config import Config
from persona.guards import check_navigate
from persona.page_guard import PageGuardError, page_guard
from persona.signin import check_session, on_site, web_page_open


def check_kept_session(
    config: Config, hosts: list[str], profile_name: str, site_host: str, address: str
) -> str:
    """What one look at an approved address with the kept session came to: an outcome of
    check_session, or the code a reading job ends with when it cannot start."""
    if not on_site(address, site_host) or not check_navigate(address, site_host).allowed:
        return "address_not_approved"
    try:
        with kernel_browser(config.kernel_api_key, hosts, profile_name) as cdp_url:
            with page_guard(cdp_url) as blocked:
                with open_page(cdp_url) as page:
                    if web_page_open(page):
                        return "page_block_not_set"
                    checked = check_session(page, address, site_host)
                if not checked.danger_kind and not blocked.healthy():
                    return "page_block_lost"
                return checked.outcome
    except BrowserNotRestricted:
        return "browser_not_restricted"
    except NoKeptSession:
        return "no_kept_session"
    except PageGuardError:
        return "page_block_not_set"
    except Exception:
        return "session_error"  # the error may hold the connection URL: nothing of it is kept
