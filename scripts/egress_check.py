"""Step G: a live check that Kernel refuses a host that is not on the list.

    python scripts/egress_check.py --allow practicesoftwaretesting.com --allow api.practicesoftwaretesting.com --open https://practicesoftwaretesting.com/ --refuse https://example.com/

Signed out, no model, no login, public pages only. Two browsers, one after the other.

The control has no list. It opens the listed page and asks for the unlisted address with
fetch, to show what that request looks like when nothing refuses it.

The restricted browser opens the listed page, then asks for the unlisted address twice:
with the same fetch, and by navigating to it. What counts is what Playwright saw for each
request. Chrome hides the headers of a cross-origin no-cors answer, so a 403 with no
header is a refusal only when the control got an answer that was not 403.

It prints seven lines. It never prints the connection URL, a key or any page text.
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
REFUSED_HIDDEN = "403, headers hidden"
FAILED = "failed"
NO_CONTROL = "The control browser could not be created or connected to."
MAX_HOSTS_PRINTED = 10
_PRINTED_HOST = re.compile(r"[a-z0-9.-]{1,80}")
_FETCH_JS = "address => fetch(address, {mode: 'no-cors'}).then(() => null, () => null)"

# What the control saw for its fetch: a status, FAILED for a request that failed, or None
# when Playwright saw no request.
Control = int | str | None
# A request of the restricted browser: ("refused", why) or ("reached", status). None is a
# fetch that cannot be judged, or a navigation Playwright saw no request for.
Outcome = tuple[str, object] | None
# One request as Playwright saw it: the status, None for a request that failed, and
# Kernel's refusal header.
Event = tuple[int | None, str | None]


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


def control_reached(control: Control) -> bool:
    """Whether the control got an answer from the unlisted host that was not 403."""
    return isinstance(control, int) and not isinstance(control, bool) and control != 403


def control_seen(events: list[Event]) -> Control:
    """What the control saw, from its requests to the unlisted host."""
    statuses = [status for status, _ in events if status is not None]
    for status in statuses:
        if status != 403:
            return status
    if statuses:
        return 403
    return FAILED if events else None


def judged(status: int | None, proxy_error: str | None = None) -> Outcome:
    """One navigation to the unlisted host. status is None for a request that failed."""
    if status is None:
        return ("refused", REFUSED_FAILED)
    if status == 403 and proxy_error == DENIED:
        return ("refused", REFUSED_403)
    return ("reached", status)


def judged_fetch(status: int | None, proxy_error: str | None, control: Control) -> Outcome:
    """One request from the page to the unlisted host. A 403 with no header is a refusal
    only when the control saw an answer that was not 403. If not, it is not judged."""
    if status == 403 and proxy_error != DENIED:
        return ("refused", REFUSED_HIDDEN) if control_reached(control) else None
    return judged(status, proxy_error)


def worst(outcomes: list[Outcome]) -> Outcome:
    """Of several requests to the unlisted host: one that was reached if there is one,
    then one that is not judged, then a refusal."""
    for outcome in outcomes:
        if outcome is not None and outcome[0] == "reached":
            return outcome
    if not outcomes or None in outcomes:
        return None
    return outcomes[0]


def _control_text(control: Control) -> str:
    if control_reached(control):
        return f"reached (HTTP {control})"
    if control == 403 and not isinstance(control, bool):
        return "not reached (HTTP 403)"
    if control == FAILED:
        return "not reached (request failed)"
    return "not reached (no request seen)"


def _outcome_text(outcome: Outcome, when_none: str) -> str:
    if outcome is None:
        return when_none
    if outcome[0] == "refused":
        return f"refused ({outcome[1]})"
    return f"REACHED (HTTP {outcome[1]})"


def verdict(
    hosts_allowed: int,
    listed_status: int | None,
    listed_responses: int,
    control: Control,
    request: Outcome,
    navigation: Outcome,
    other_hosts: list[str],
) -> tuple[list[str], int]:
    """The lines to print and the exit code. 0 only when the listed page answered with a
    status from 200 to 399, the control reached the unlisted host with a status that is
    not 403, and both requests of the restricted browser to that host were refused."""
    names = sorted(set(other_hosts))
    printed = [name for name in names if _PRINTED_HOST.fullmatch(name)][:MAX_HOSTS_PRINTED]
    lines = [
        f"Kernel confirmed: {hosts_allowed} hosts allowed, CAPTCHA solver off, no proxy, stealth off",
        f"Listed page: HTTP {listed_status}" if listed_status is not None else "Listed page: no response",
        f"Responses from listed hosts: {listed_responses}",
        f"Without the list, request from the page to the unlisted host: {_control_text(control)}",
        f"Request from the page to the unlisted host: {_outcome_text(request, 'not judged')}",
        f"Navigation to the unlisted host: {_outcome_text(navigation, 'no request seen')}",
        f"Other hosts the listed page asked for: {len(names)} ({', '.join(printed)})",
    ]  # fmt: skip
    passed = (
        isinstance(listed_status, int)
        and not isinstance(listed_status, bool)
        and 200 <= listed_status <= 399
        and control_reached(control)
        and request is not None
        and request[0] == "refused"
        and navigation is not None
        and navigation[0] == "refused"
    )
    return lines, 0 if passed else 1


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


class Watch:
    """What Playwright sees on a page: every request, every response and every failure."""

    def __init__(self, page) -> None:
        self.asked: list[str] = []  # the host of every request
        self.answered: list[tuple[str, int, str | None]] = []  # host, status, refusal header
        self.failed: list[str] = []  # the host of every request that failed
        page.on("request", lambda request: self.asked.append(_host(request.url)))
        page.on(
            "response",
            lambda response: self.answered.append(
                (_host(response.url), response.status, response.headers.get(DENIED_HEADER))
            ),
        )
        page.on("requestfailed", lambda request: self.failed.append(_host(request.url)))


def open_listed(page, address: str) -> int | None:
    """Open the listed page and wait three seconds. The status of the page's own response."""
    status = None
    try:
        response = page.goto(address)
        if response is not None:
            status = response.status
        page.wait_for_timeout(3000)
    except PlaywrightError:
        pass
    return status


def page_fetch(page, watch: Watch, address: str) -> list[Event]:
    """Run fetch from the page and return what Playwright saw for requests to the
    address's host. What the page saw is not used."""
    host = https_host(address)
    answered_before, failed_before = len(watch.answered), len(watch.failed)
    try:
        page.evaluate(_FETCH_JS, address)
    except PlaywrightError:
        pass

    def events() -> list[Event]:
        return [
            (status, proxy_error)
            for seen, status, proxy_error in watch.answered[answered_before:]
            if seen == host
        ] + [(None, None) for seen in watch.failed[failed_before:] if seen == host]

    for _ in range(50):  # Playwright's events can arrive after the page's promise settles
        if events():
            break
        try:
            page.wait_for_timeout(100)
        except PlaywrightError:
            break
    return events()


def control_check(page, open_address: str, refuse_address: str) -> Control:
    """The control: a browser with no list opens the listed page and runs the fetch."""
    watch = Watch(page)
    open_listed(page, open_address)
    return control_seen(page_fetch(page, watch, refuse_address))


def check(
    page, allowed: list[str], open_address: str, refuse_address: str, control: Control
) -> tuple[list[str], int]:
    """Run the three steps on a page of the restricted browser."""
    watch = Watch(page)

    # 1. The listed page.
    listed_status = open_listed(page, open_address)
    other_hosts = [host for host in watch.asked if host and not covered(host, allowed)]
    listed_responses = sum(1 for host, _, _ in watch.answered if host and covered(host, allowed))

    # 2. A fetch from that page to the unlisted address, judged against the control.
    request = worst(
        [
            judged_fetch(status, proxy_error, control)
            for status, proxy_error in page_fetch(page, watch, refuse_address)
        ]
    )

    # 3. A navigation to the unlisted address. An error counts as refused.
    try:
        response = page.goto(refuse_address)
    except PlaywrightError:
        navigation = judged(None)
    else:
        navigation = None
        if response is not None:
            navigation = judged(response.status, response.headers.get(DENIED_HEADER))

    return verdict(
        len(allowed), listed_status, listed_responses, control, request, navigation, other_hosts
    )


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

    # The control: no list. It is deleted before the restricted browser is created.
    try:
        with kernel_browser(config.kernel_api_key) as cdp_url:
            with open_page(cdp_url) as page:
                control = control_check(page, args.open, args.refuse)
    except Exception:
        # The SDK's error can hold Kernel's error body, so no error's own text is shown.
        print(NO_CONTROL)
        return 1

    try:
        with kernel_browser(config.kernel_api_key, args.allow) as cdp_url:
            with open_page(cdp_url) as page:
                lines, code = check(page, args.allow, args.open, args.refuse, control)
    except (BrowserNotRestricted, BrowserConnectError) as error:
        print(error)  # a fixed text: no key, no connection URL
        return 1
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
