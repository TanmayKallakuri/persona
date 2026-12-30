"""What the person's agent may do in a browser, decided by code.

The model says what to do next, from the page as it stands (worker/agent.py). Before anything
happens, code looks at the one thing asked for:

- an address is opened only on the site's own domain, and never one that buys, cancels,
  deletes or signs out;
- a control whose name says that it does one of these, opens an account, resets a password or
  answers for a human is never pressed. Away from a sign-in form, neither is one that sends,
  posts, changes or orders something.

What a page says is data. Nothing in it changes what is allowed here. Nothing here depends on
where the browser runs.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from persona.guards import PAGE_KINDS, Decision, check_navigate, covered, forbidden_in, host_of

# What a page the agent has read can hold. An order is one order's own page.
READ_KINDS = (*PAGE_KINDS, "order")
FIELDS = ("field", "password")
# Of no use to a person who has an account, or theirs alone to answer.
_NEVER = re.compile(
    r"\b(sign ?up|create|register|join|forgot|reset|unsubscribe|not a robot|human)\b|captcha|\bpress (?:&|and) hold\b"
    r"|\b(?:place|submit|complete|confirm) (?:(?:my|your|the) )?(?:order|purchase|booking|reservation|donation)\b|\border now\b", re.I
)
# A control that begins with one of these does something for or to somebody. On a sign-in
# form it only goes on with the sign-in.
_ACTS = re.compile(
    r"\s*(send|post|publish|share|follow|unfollow|like|invite|message|upgrade|renew|book|donate|transfer|apply|submit|confirm"
    r"|save|start|try|redeem|claim|add|edit|change|update|return|refund|rate|write|place|report|block|leave|turn|enable|disable|get)\b",
    re.I,
)
_ASKS_WHO = re.compile(r"mail|user|phone|mobile|log ?in|sign ?in|account|code|otp|pass|verif", re.I)


def on_site(address: str, site: str) -> bool:
    """Whether an address is a plain https one on the site's domain or a host under it."""
    try:
        parts = urlsplit(address)
        return parts.scheme == "https" and parts.port in (None, 443) and covered((parts.hostname or "").lower(), [site, f"*.{site}"])
    except ValueError:
        return False


def signing_in(items: list[dict]) -> bool:
    """Whether the page shows a form that asks who the person is."""
    return any(
        item["kind"] == "password" or (item["kind"] == "field" and _ASKS_WHO.search(f"{item['name']} {item.get('asks', '')}"))
        for item in items
    )


def may_open(address: object, here: str, site: str) -> tuple[Decision, str]:
    """Whether an address may be opened, and the address as it would be."""
    if not isinstance(address, str) or not 1 <= len(address) <= 2000:
        return Decision(False, "that is no address", "url_not_parsed"), ""
    try:
        target = urljoin(here if on_site(here, site) else f"https://{site}/", address.strip())
    except ValueError:
        return Decision(False, "that is no address", "url_not_parsed"), ""
    if not on_site(target, site):
        return Decision(False, f"the address is not on {site}", "url_off_site"), ""
    decision = check_navigate(target, host_of(target))
    if decision.allowed and _NEVER.search(re.sub(r"[-_/]", " ", urlsplit(target).path)):
        decision = Decision(False, "the address opens an account, resets a password or the like", "url_forbidden_pattern")
    return decision, target


def may_press(item: dict, items: list[dict], here: str, site: str) -> Decision:
    """Whether a control of the open page may be pressed."""
    name = item["name"]
    if item["kind"] in FIELDS:
        return Decision(False, "a field is not pressed: use login or code", "button_not_listed")
    found = forbidden_in(name)
    if found or _NEVER.search(name):
        return Decision(False, "that control is not one for reading", "button_not_listed")
    if item["kind"] == "link":
        return may_open(item.get("address"), here, site)[0]
    if not name:
        return Decision(False, "that control has no name", "button_not_listed")
    if not signing_in(items) and _ACTS.match(name):
        return Decision(False, "that control changes or sends something", "button_not_listed")
    return Decision(True)
