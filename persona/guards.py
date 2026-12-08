"""The two action guards. Pure functions: nothing here imports Browser Use, Kernel or Tinfoil.

check_navigate decides whether a URL may be opened. check_click decides whether an
element may be clicked. The worker calls them before the action runs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

# Matched against the URL's path, query and fragment with everything but letters and
# digits removed, so "add-to-cart", "add_to_cart" and "cart/add" are all caught.
FORBIDDEN_PATTERNS = ("addtocart", "cartadd", "checkout", "logout", "remove", "delete")

# A button may be clicked only when its accessible name starts with one of these words
# and is at most three words long.
NAVIGATION_BUTTON_WORDS = (
    "menu", "more", "next", "previous", "show", "expand", "close", "dismiss", "accept",
)  # fmt: skip

# Browsers read a backslash as a slash and drop control characters; Python's URL parser
# does neither. A URL holding any of them is refused before it is parsed.
_UNSAFE_URL_CHARACTERS = re.compile(r"[\\\x00-\x20\x7f]")


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""


def host_of(url: str) -> str:
    return (urlsplit(url.strip()).hostname or "").lower()


def check_navigate(url: str, site_host: str) -> Decision:
    """A URL may be opened when it is on the site's own host and matches no forbidden pattern."""
    url = url.strip()
    if _UNSAFE_URL_CHARACTERS.search(url):
        return Decision(False, "the URL holds a backslash, a space or a control character")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return Decision(False, "the URL cannot be parsed")
    if parts.scheme not in ("http", "https"):
        return Decision(False, "only http and https URLs can be opened")
    if port not in (None, 80, 443):
        return Decision(False, "the URL uses another port")
    if (parts.hostname or "").lower() != site_host.lower():
        return Decision(False, f"the URL is not on {site_host}")
    rest = unquote(unquote(f"{parts.path}?{parts.query}#{parts.fragment}")).lower()
    squashed = re.sub(r"[^a-z0-9]", "", rest)
    for pattern in FORBIDDEN_PATTERNS:
        if pattern in squashed:
            return Decision(False, f"the URL matches the forbidden pattern '{pattern}'")
    return Decision(True)


def check_click(element: dict, site_host: str, page_url: str) -> Decision:
    """A click is allowed on a same-host link or on a navigation button, and on nothing else.

    element holds: tag, role, name (accessible name), href, target, type, in_form.
    """
    tag = (element.get("tag") or "").lower()
    role = (element.get("role") or "").lower()
    name = (element.get("name") or "").strip()
    href = (element.get("href") or "").strip()

    if tag in ("input", "select", "textarea", "option", "form"):
        return Decision(False, f"a <{tag}> element cannot be clicked")

    if tag == "a" and href:
        if _UNSAFE_URL_CHARACTERS.search(href):
            return Decision(False, "the link holds a backslash, a space or a control character")
        if (element.get("target") or "").lower() not in ("", "_self"):
            return Decision(False, "the link opens in another tab or frame")
        target = urljoin(page_url, href)
        decision = check_navigate(target, site_host)
        if not decision.allowed:
            return Decision(False, f"the link is refused: {decision.reason}")
        if urldefrag(target).url == urldefrag(page_url).url:
            return Decision(False, "the link does not open another page")
        return Decision(True)

    if tag == "button" or role == "button":
        words = re.findall(r"[a-z]+", name.lower())
        if not words or words[0] not in NAVIGATION_BUTTON_WORDS or len(words) > 3:
            return Decision(False, "the button's name is not on the navigation allowlist")
        button_type = (element.get("type") or "").lower()
        if element.get("in_form") and button_type in ("", "submit"):
            return Decision(False, "the button would submit a form")
        return Decision(True)

    return Decision(False, "only same-site links and navigation buttons can be clicked")
