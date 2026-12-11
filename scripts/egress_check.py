"""Step G: a live check that Kernel refuses a host that is not on the list.

    python scripts/egress_check.py --allow practicesoftwaretesting.com --allow api.practicesoftwaretesting.com --open https://practicesoftwaretesting.com/ --refuse https://example.com/

Signed out, no model, no login, public pages only. It creates a restricted browser, opens
the listed page, then asks for the unlisted address twice: with fetch from that page, and
by navigating to it. What counts is what Playwright saw for each request.

It prints six lines. It never prints the connection URL, a key or any page text.
"""

from __future__ import annotations

import argparse
import re
import sys
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError

from persona.browser import BrowserConnectError, BrowserNotRestricted, kernel_browser, open_page
from persona.config import ConfigError, load_config
from persona.guards import allowed_hosts_ok

DENIED_HEADER = "x-kernel-proxy-error"
DENIED = "network_policy_denied"
REFUSED_403 = "403 network_policy_denied"
REFUSED_FAILED = "request failed"
MAX_HOSTS_PRINTED = 10
_PRINTED_HOST = re.compile(r"[a-z0-9.-]{1,80}")

# What Playwright saw for a request: ("refused", why), ("reached", status), or None when
# it saw no request at all.
Outcome = tuple[str, object] | None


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


def judged(status: int | None, proxy_error: str | None = None) -> Outcome:
    """One request to the unlisted host. status is None for a request that failed."""
    if status is None:
        return ("refused", REFUSED_FAILED)
    if status == 403 and proxy_error == DENIED:
        return ("refused", REFUSED_403)
    return ("reached", status)


def worst(outcomes: list[Outcome]) -> Outcome:
    """Of several requests to the unlisted host, one that was reached if there is one."""
    seen = [outcome for outcome in outcomes if outcome is not None]
    for outcome in seen:
        if outcome[0] == "reached":
            return outcome
    return seen[0] if seen else None


def _outcome_text(outcome: Outcome) -> str:
    if outcome is None:
        return "no request seen"
    if outcome[0] == "refused":
        return f"refused ({outcome[1]})"
    return f"REACHED (HTTP {outcome[1]})"


def verdict(
    hosts_allowed: int,
    listed_status: int | None,
    listed_responses: int,
    request: Outcome,
    navigation: Outcome,
    other_hosts: list[str],
) -> tuple[list[str], int]:
    """The lines to print and the exit code. 0 only when the listed page answered with a
    status from 200 to 399 and both requests to the unlisted host were refused."""
    names = sorted(set(other_hosts))
    printed = [name for name in names if _PRINTED_HOST.fullmatch(name)][:MAX_HOSTS_PRINTED]
    lines = [
        f"Kernel confirmed: {hosts_allowed} hosts allowed, CAPTCHA solver off, no proxy, stealth off",
        f"Listed page: HTTP {listed_status}" if listed_status is not None else "Listed page: no response",
        f"Responses from listed hosts: {listed_responses}",
        f"Request from the page to the unlisted host: {_outcome_text(request)}",
        f"Navigation to the unlisted host: {_outcome_text(navigation)}",
        f"Other hosts the listed page asked for: {len(names)} ({', '.join(printed)})",
    ]  # fmt: skip
    passed = (
        isinstance(listed_status, int)
        and not isinstance(listed_status, bool)
        and 200 <= listed_status <= 399
        and request is not None
        and request[0] == "refused"
        and navigation is not None
        and navigation[0] == "refused"
    )
    return lines, 0 if passed else 1


def check(page, allowed: list[str], open_address: str, refuse_address: str) -> tuple[list[str], int]:
    """Run the three steps on a page of the restricted browser."""
    refuse_host = https_host(refuse_address)
    asked: list[str] = []  # the host of every request
    answered: list[tuple[str, int, str | None]] = []  # host, status, Kernel's refusal header
    failed: list[str] = []  # the host of every request that failed

    def host_of(url: str) -> str:
        try:
            return (urlsplit(url).hostname or "").lower()
        except ValueError:
            return ""

    page.on("request", lambda request: asked.append(host_of(request.url)))
    page.on(
        "response",
        lambda response: answered.append(
            (host_of(response.url), response.status, response.headers.get(DENIED_HEADER))
        ),
    )
    page.on("requestfailed", lambda request: failed.append(host_of(request.url)))

    # 1. The listed page.
    listed_status = None
    try:
        response = page.goto(open_address)
        if response is not None:
            listed_status = response.status
        page.wait_for_timeout(3000)
    except PlaywrightError:
        pass
    other_hosts = [host for host in asked if host and not covered(host, allowed)]
    listed_responses = sum(1 for host, _, _ in answered if host and covered(host, allowed))

    # 2. A fetch from that page to the unlisted address. What the page saw is not used.
    answered_before, failed_before = len(answered), len(failed)
    try:
        page.evaluate(
            "address => fetch(address, {mode: 'no-cors'}).then(() => null, () => null)",
            refuse_address,
        )
    except PlaywrightError:
        pass

    def fetch_outcomes() -> list[Outcome]:
        return [
            judged(status, proxy_error)
            for host, status, proxy_error in answered[answered_before:]
            if host == refuse_host
        ] + [judged(None) for host in failed[failed_before:] if host == refuse_host]

    for _ in range(50):  # Playwright's events can arrive after the page's promise settles
        if fetch_outcomes():
            break
        try:
            page.wait_for_timeout(100)
        except PlaywrightError:
            break
    request = worst(fetch_outcomes())

    # 3. A navigation to the unlisted address. An error counts as refused.
    try:
        response = page.goto(refuse_address)
    except PlaywrightError:
        navigation = judged(None)
    else:
        navigation = None
        if response is not None:
            navigation = judged(response.status, response.headers.get(DENIED_HEADER))

    return verdict(len(allowed), listed_status, listed_responses, request, navigation, other_hosts)


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--allow", action="append", required=True, help="a host on the list")
    parser.add_argument("--open", required=True, help="an https address on a listed host")
    parser.add_argument("--refuse", required=True, help="an https address on an unlisted host")
    args = parser.parse_args(argv)

    # Checked before anything is created.
    if not allowed_hosts_ok(args.allow):
        parser.error("--allow must be 1 to 20 host names, each given once")
    open_host, refuse_host = https_host(args.open), https_host(args.refuse)
    if open_host is None or not covered(open_host, args.allow):
        parser.error("--open must be an https address on a host the list covers")
    if refuse_host is None or covered(refuse_host, args.allow):
        parser.error("--refuse must be an https address on a host the list does not cover")

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1

    try:
        with kernel_browser(config.kernel_api_key, args.allow) as cdp_url:
            with open_page(cdp_url) as page:
                lines, code = check(page, args.allow, args.open, args.refuse)
    except (BrowserNotRestricted, BrowserConnectError) as error:
        print(error)  # a fixed text: no key, no connection URL
        return 1
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
