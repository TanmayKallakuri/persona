"""Step H: a live check that the page block works on Kernel with two connections at once.

    python scripts/page_block_check.py --allow practicesoftwaretesting.com --allow api.practicesoftwaretesting.com --open https://practicesoftwaretesting.com/

Signed out. No login, no worker, no model, no store. It creates a restricted browser, sets
the page block, opens the listed page, and from that page asks its own origin for a
made-up path three times: GET, POST and DELETE. The path does not exist, so a write that
got through would be answered with an error and change nothing.

It prints eight lines. It never prints the connection URL, a key or an error body.
"""

from __future__ import annotations

import argparse
import sys
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from persona.browser import BrowserConnectError, BrowserNotRestricted, kernel_browser, open_page
from persona.config import ConfigError, load_config
from persona.guards import allowed_hosts_ok
from persona.page_guard import PageGuardError, address_for_trace, page_guard

CHECK_PATH = "/persona-page-block-check"
NOT_CONFIRMED = "Kernel did not confirm a restricted browser."
UNEXPECTED = "The check stopped on an unexpected error: {}."
# The HTTP status of a fetch to the page's own origin, or null when the call failed.
_FETCH_JS = """async ([path, method]) => {
  try {
    const options = method === 'POST' ? {method, body: ''} : {method};
    return (await fetch(path, options)).status;
  } catch (error) {
    return null;
  }
}"""


def https_host(address: str) -> str | None:
    """The host of an https address, or None when it is not one."""
    try:
        parts = urlsplit(address)
        host = parts.hostname
    except ValueError:
        return None
    return host.lower() if parts.scheme == "https" and host else None


def covered(host: str, allowed: list[str]) -> bool:
    """Whether the list covers a host. "*.a.example" covers the names under a.example and
    not a.example itself."""
    for entry in allowed:
        if entry.startswith("*."):
            if host.endswith(entry[1:]) and len(host) > len(entry) - 1:
                return True
        elif host == entry:
            return True
    return False


def _status(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def write_refused(method: str, status: int | None, refused: list, address: str) -> bool:
    """A write was refused only when the call failed in the page and the page block's list
    holds that method with the check's address."""
    return status is None and (method, address) in [tuple(entry) for entry in refused]


def _write_text(method: str, status: int | None, refused: list, address: str) -> str:
    if write_refused(method, status, refused, address):
        return "refused"
    if status is None:
        return "failed, and not refused by the page block"
    return f"REACHED (HTTP {status})"


def verdict(
    hosts_allowed: int,
    block_set: bool,
    listed_status: int | None,
    get_status: int | None,
    post_status: int | None,
    delete_status: int | None,
    refused: list,
    refused_count: int,
    in_place: bool,
    address: str,
) -> tuple[list[str], int]:
    """The lines to print and the exit code. A status of None is a call that failed.
    refused is the page block's list of (method, address) and address is the one the
    check asked for.

    0 only when the block was set, the listed page answered with a status from 200 to
    399, the GET reached, both writes were refused, and the block was in place at the end."""
    lines = [
        f"Kernel confirmed: {hosts_allowed} hosts allowed, CAPTCHA solver off, no proxy, stealth off",
        f"Page block set: {'yes' if block_set else 'no'}",
    ]
    if not block_set:
        return lines, 1
    listed_status, get_status = _status(listed_status), _status(get_status)
    post_status, delete_status = _status(post_status), _status(delete_status)
    lines += [
        f"Listed page: HTTP {listed_status}" if listed_status is not None else "Listed page: no response",
        "Read from the page (GET): "
        + (f"reached (HTTP {get_status})" if get_status is not None else "failed"),
        f"Write from the page (POST): {_write_text('POST', post_status, refused, address)}",
        f"Write from the page (DELETE): {_write_text('DELETE', delete_status, refused, address)}",
        f"Requests the page block refused: {refused_count}",
        f"Page block in place at the end: {'yes' if in_place else 'no'}",
    ]  # fmt: skip
    passed = (
        listed_status is not None
        and 200 <= listed_status <= 399
        and get_status is not None
        and write_refused("POST", post_status, refused, address)
        and write_refused("DELETE", delete_status, refused, address)
        and in_place is True
    )
    return lines, 0 if passed else 1


def check(page, guard, hosts_allowed: int, open_address: str) -> tuple[list[str], int]:
    """Open the listed page, ask its origin three times, and take the guard's facts."""
    listed_status = None
    try:
        response = page.goto(open_address)
        if response is not None:
            listed_status = response.status
    except PlaywrightError:
        pass

    try:
        origin = str(page.evaluate("() => location.origin"))
    except PlaywrightError:
        origin = ""
    statuses = []
    for method in ("GET", "POST", "DELETE"):
        try:
            statuses.append(_status(page.evaluate(_FETCH_JS, [CHECK_PATH, method])))
        except PlaywrightError:
            statuses.append(None)

    refused, refused_count, in_place = list(guard.refused), guard.refused_count, guard.healthy()
    return verdict(
        hosts_allowed, True, listed_status, *statuses, refused, refused_count, in_place,
        address_for_trace(origin + CHECK_PATH),
    )  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--allow", action="append", required=True, help="a host on the list")
    parser.add_argument("--open", required=True, help="an https address on a listed host")
    args = parser.parse_args(argv)

    # Checked before any browser is created.
    if not allowed_hosts_ok(args.allow):
        parser.error("--allow must be 1 to 20 host names, each given once")
    open_host = https_host(args.open)
    if open_host is None or not covered(open_host, args.allow):
        parser.error("--open must be an https address on a host the list covers")

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1

    hosts_allowed = len(args.allow)
    try:
        with kernel_browser(config.kernel_api_key, args.allow) as cdp_url:
            try:
                with page_guard(cdp_url) as guard:
                    with open_page(cdp_url) as page:
                        lines, code = check(page, guard, hosts_allowed, args.open)
            except PageGuardError:
                lines, code = verdict(hosts_allowed, False, None, None, None, None, [], 0, False, "")
    except BrowserNotRestricted:
        print(NOT_CONFIRMED)
        return 1
    except BrowserConnectError as error:
        print(error)  # a fixed text: no key, no connection URL
        return 1
    except Exception as error:
        print(UNEXPECTED.format(type(error).__name__))  # the error's own text is not printed
        return 1
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
