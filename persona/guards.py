"""The action guards and the block check. Pure functions: nothing here imports Browser Use,
Kernel or Tinfoil.

check_navigate decides whether a URL may be opened. approved_address decides whether an
address is on a signed-in job's list. check_click decides whether an
element may be clicked. check_arguments decides whether an action's arguments may be used.
The worker calls them before the action runs. check_landing decides whether the page that
loaded is still on the site, and block_kind whether it is a block.

Every refusal carries a reason code from REASON_CODES.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from urllib.parse import unquote, urldefrag, urljoin, urlsplit

# Matched against the URL's path, query and fragment with everything but letters and
# digits removed, so "add-to-cart", "add_to_cart" and "cart/add" are all caught.
FORBIDDEN_PATTERNS = (
    "addtocart", "cartadd", "checkout", "logout", "logoff", "signout", "signoff", "remove", "delete",
    "cancel", "subscribe", "deactivate", "closeaccount", "payment", "paynow", "buynow", "buyagain", "orderagain",
)  # fmt: skip
# Matched against the whole words of the same text, because they stand inside other words:
# "pay" in "repayable", "reorder" in "preorders".
FORBIDDEN_WORDS = frozenset({"pay", "buy", "reorder"})

# A button may be clicked only when its name is exactly one of these, after the name is
# lower-cased and reduced to its words of letters joined by single spaces.
NAVIGATION_BUTTON_NAMES = (
    "menu", "open menu", "toggle menu", "toggle navigation", "close", "dismiss", "accept",
    "accept all", "accept cookies", "accept all cookies", "more", "show more", "load more",
    "next", "previous",
)  # fmt: skip

# Why a step was refused. Stored on the trace row as reason_code.
REASON_CODES = (
    "url_bad_character",  # the address holds a backslash, a space or a control character
    "url_not_parsed",  # the address cannot be parsed
    "url_not_https",  # the scheme is not https
    "url_port",  # the address names another port
    "url_off_site",  # the address is on another host
    "url_forbidden_pattern",  # the address matches a forbidden pattern
    "new_tab",  # navigate asked for a new tab
    "element_not_found",  # no element has that index
    "element_in_frame",  # the element is inside a frame
    "element_not_clickable",  # a form control, or neither a link nor a button
    "link_new_tab",  # the link opens in another tab or frame
    "link_same_page",  # the link does not open another page
    "button_not_listed",  # the button's name is not on the list
    "button_in_form",  # the button would submit a form
    "args_not_valid",  # an argument is not known, or is outside its rule
    "action_not_available",  # the action is not on the keep list
    "reply_not_valid",  # the model's reply did not match the reply schema
    "check_failed",  # the guard raised while checking
    "limit_steps",  # the step limit is reached
    "limit_page_loads",  # the page load limit is reached
    "left_site",  # the page that loaded is not https on the site's host
    "signin_wrong_host",  # sign-in: the page is not https on the sign-in address's host
    "signin_form_unclear",  # sign-in: the page does not show exactly one sign-in form
    "signin_rejected",  # sign-in: a password field is still on the page after Enter
    "signin_not_confirmed",  # sign-in: the check address did not stay open
    "signin_error",  # sign-in: the page raised an error
    "signin_code_not_received",  # sign-in: the site asked for a code and the user gave none in time
    "puzzle",  # sign-in by the agent: the site asks for proof of being human
    "phone_code",  # sign-in by the agent: the site wants a code sent to a phone, or one that did not come
    "question",  # sign-in by the agent: the site asks what only the person can answer
    "person_needed",  # sign-in by the agent: only the person can go on, and nobody was to be waited for
    "signin_view_failed",  # sign-in by the person: the site's page could not be shown to them
    "user_signin_not_finished",  # sign-in by the person: they did not come back from the page in time
    "user_signin_not_confirmed",  # sign-in by the person: the site did not show them signed in
    "user_signin_error",  # sign-in by the person: the page raised an error
    "no_login_stored",  # no login is saved for the site
    "address_not_approved",  # signed in: the address is not on the approved list
    "no_page_opened",  # the reader finished without opening an approved page
    "reader_not_finished",  # the reader stopped before it finished
    "page_blocked",  # signed in: the page was a block when the next action began
    "reader_model_not_allowed",  # the reader role names something other than a job rule
    "page_not_taken",  # signed in: the page's text was empty, or the main process refused it
    "extract_timeout",  # the extractor did not reply in time
    "extract_reply_not_valid",  # the extractor's reply could not be used
    "extract_call_failed",  # the extractor call failed, or the spend cap refused it
    "extract_failed",  # the walk finished, and an extractor call did not
    "order_page_not_read",  # the walk finished, and an order page it opened was not read
    "page_incomplete",  # the page's orders had not loaded, or a request for them was refused
    "page_unreadable",  # the page showed an error, or nothing that could be made sense of
    "no_history_found",  # after a sign-in: no page with the person's history was found on the site
    "site_not_read",  # in a dream: the site is not one out of the person's password file
    "orders_from_the_list",  # in a dream: this site's purchases are read from its lists of orders
    "orders_one_by_one",  # in a dream: this site's purchases are read from the page of each order
    "find_call_failed",  # after a sign-in: the agent did not get to an end, or the cap refused its model
    "limit_spend",  # the day's spend cap is reached
    "purchases_rejected",  # the page shows purchases, and none passed the checks
    "access_blocked",  # the page says that access is refused, in a line of its own
    "hosts_not_approved",  # signed in: the job's host list cannot be used
    "browser_not_restricted",  # signed in: Kernel did not confirm the restricted browser
    "page_block_not_set",  # signed in: the page block could not be set before the read
    "page_block_lost",  # signed in: the page block was not in place when the read ended
    "write_blocked",  # signed in: the page asked for something other than a read
    "session_not_signed_in",  # the kept session is no longer signed in: the site waits for the user
    "no_kept_session",  # no kept session can be loaded for the job's connection
    "session_error",  # the check of the kept session raised an error
    "session_not_kept",  # welcome: signed in, and Kernel did not confirm the session was kept
)

# A visible CAPTCHA frame is a block only when the page shows less other text than this.
CAPTCHA_BLOCK_TEXT_CHARS = 200

# Browsers read a backslash as a slash and drop control characters; Python's URL parser
# does neither. A URL holding any of them is refused before it is parsed.
_UNSAFE_URL_CHARACTERS = re.compile(r"[\\\x00-\x20\x7f]")

# Never stored in a trace row: control characters and lone surrogates, which the database
# cannot hold as JSON text.
_NOT_STORED = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")


def text_for_trace(text: str, limit: int) -> str:
    """The first characters of a text, safe to store in a trace row."""
    return _NOT_STORED.sub("?", text[:limit])


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""
    code: str = ""  # one of REASON_CODES when refused, empty when allowed


def host_of(url: str) -> str:
    return (urlsplit(url.strip()).hostname or "").lower()


def forbidden_in(text: str) -> str:
    """The first forbidden pattern or word the text holds, or ""."""
    text = text.lower()
    squashed = re.sub(r"[^a-z0-9]", "", text)
    words = re.findall(r"[a-z0-9]+", text)
    return next((p for p in FORBIDDEN_PATTERNS if p in squashed), "") or next((w for w in words if w in FORBIDDEN_WORDS), "")


def check_navigate(url: str, site_host: str) -> Decision:
    """A URL may be opened when it is https, on the site's own host, and matches no
    forbidden pattern.

    The address is judged as it stands, with nothing trimmed: it is the value that is opened.
    """
    if _UNSAFE_URL_CHARACTERS.search(url):
        return Decision(
            False, "the URL holds a backslash, a space or a control character", "url_bad_character"
        )
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return Decision(False, "the URL cannot be parsed", "url_not_parsed")
    if parts.scheme != "https":
        return Decision(False, "only https URLs can be opened", "url_not_https")
    if port not in (None, 443):
        return Decision(False, "the URL uses another port", "url_port")
    if (parts.hostname or "").lower() != site_host.lower():
        return Decision(False, f"the URL is not on {site_host}", "url_off_site")
    found = forbidden_in(unquote(unquote(f"{parts.path}?{parts.query}#{parts.fragment}")))
    if found:
        return Decision(False, f"the URL matches the forbidden pattern '{found}'", "url_forbidden_pattern")
    return Decision(True)


_APPROVED_SEGMENT = re.compile(r"[A-Za-z0-9._~-]{1,100}")
_PATTERN_END = "/*"


def _plain_https(url: object):
    """The parts of an https address with no port other than 443, no login, no query and
    no fragment. None for anything else, and for a value that is not text."""
    if not isinstance(url, str) or _UNSAFE_URL_CHARACTERS.search(url) or "?" in url or "#" in url:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if not url.startswith("https://") or port not in (None, 443) or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None or parts.netloc.endswith(":"):
        return None
    return parts


def _entry_parts(entry: object):
    """(the parts of a list entry, whether it is a pattern), or (None, False)."""
    if not isinstance(entry, str):
        return None, False
    is_pattern = entry.endswith(_PATTERN_END)
    return _plain_https(entry.removesuffix(_PATTERN_END) if is_pattern else entry), is_pattern


def approved_address(url: object, read_addresses: object) -> bool:
    """Whether an address is on a job's list of approved addresses.

    Each entry of the list is an exact https address, or ends in /* for exactly one more
    path segment. The host is the host of the list's first entry. Nothing is trimmed: a
    trailing slash is another address. A wrong type is False, never raised.
    """
    if not isinstance(read_addresses, (list, tuple)) or not read_addresses:
        return False
    parts = _plain_https(url)
    first, _ = _entry_parts(read_addresses[0])
    if parts is None or first is None or parts.hostname.lower() != first.hostname.lower():
        return False
    for entry in read_addresses:
        entry_parts, is_pattern = _entry_parts(entry)
        if entry_parts is None or entry_parts.hostname.lower() != first.hostname.lower():
            continue
        if not is_pattern:
            if parts.path == entry_parts.path:
                return True
            continue
        prefix = entry_parts.path + "/"
        segment = parts.path[len(prefix):]
        if (
            parts.path.startswith(prefix)
            and _APPROVED_SEGMENT.fullmatch(segment)
            and segment not in (".", "..")
        ):
            return True
    return False


MAX_ALLOWED_HOSTS = 20
_ALLOWED_HOST = re.compile(
    r"(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?"
)


def allowed_hosts_ok(hosts: object) -> bool:
    """True only for a host list a signed-in browser can be restricted to: a list of 1 to
    20 host names, each given once. A name may start with one "*." over two labels or
    more. A scheme, a port, a path, an uppercase letter and an IP address are refused."""
    if not isinstance(hosts, list) or not 1 <= len(hosts) <= MAX_ALLOWED_HOSTS:
        return False
    seen: set[str] = set()
    for host in hosts:
        if not isinstance(host, str) or len(host) > 253 or host in seen:
            return False
        if not _ALLOWED_HOST.fullmatch(host):
            return False
        if host.startswith("*.") and host.count(".") < 2:
            return False
        seen.add(host)
    return True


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


# Amazon's terms ask software that acts for a person to name itself in the user agent of
# every request. These are Amazon's hosts, Prime Video's among them.
NAMED_TO = (
    "*.amazon.com", "*.primevideo.com", "*.media-amazon.com", "*.ssl-images-amazon.com", "*.aiv-cdn.net",
)  # fmt: skip
AGENT_NAME = "Agent/Persona"


def with_agent_name(user_agent: str) -> str:
    """The browser's own user agent with Persona's name behind it."""
    return user_agent if AGENT_NAME in user_agent else f"{user_agent} {AGENT_NAME}".strip()


# Last path segments that name a list of what a person bought. The name approves nothing.
HISTORY_SEGMENTS = frozenset({"purchases", "purchasehistory", "purchase-history", "purchase_history"})


def names_history(url: str) -> bool:
    return urlsplit(url).path.casefold().rsplit("/", 1)[-1] in HISTORY_SEGMENTS


# Path segments that name a list of things a person saved on a shop.
SAVED_SEGMENTS = frozenset(
    {"favorites", "favourites", "wishlist", "wishlists", "wish-list", "saved", "saved-items", "saved-for-later"}
)
# Path segments that name a list of things a person looked at on a shop. The whole
# segment has to be one of these: "history" alone is an order history on many shops.
VIEWED_SEGMENTS = frozenset(
    {"recently-viewed", "recently_viewed", "recentlyviewed", "browsing-history", "watch-history"}
)
WATCHED_SEGMENTS = frozenset({"watch-history"})
# What a page that is read can hold: purchases, films, series or music a person watched or
# heard, what they take part in (games, courses, groups, events), things looked at, and things
# saved. The first are the ones a site is least likely to show to a visitor who is not signed in.
PAGE_KINDS = ("orders", "watched", "active", "viewed", "saved")


class ReadAddresses(list):
    """A job's approved addresses with the kind of page behind each, for a site whose pages
    were found after a sign-in (persona/agent.py). A plain list has no kinds: there the
    words of an address say what the page is. A kind approves nothing."""

    def __init__(self, addresses: list[str], kinds: dict[str, str]) -> None:
        super().__init__(addresses)
        self.kinds = dict(kinds)


def kinds_ok(kinds: object, addresses: list[str]) -> bool:
    """Whether this names a kind for every address of the list, and nothing else."""
    return (
        isinstance(kinds, dict)
        and set(kinds) == set(addresses)
        and all(isinstance(kind, str) and kind in PAGE_KINDS for kind in kinds.values())
    )


def _names_list(url: str, names: frozenset) -> bool:
    """Whether a path segment of the address is one of the names."""
    return any(segment in names for segment in urlsplit(url).path.casefold().split("/"))


def page_kind(url: object, read_addresses: object) -> str:
    """What is read from a page: one of PAGE_KINDS, or "" for a page that is not read. A
    page is of one kind only.

    Purchases are read from an approved address that matches a pattern entry, one ending in
    /*, or, on a list with no such pattern, from the approved purchase history itself. With a
    pattern the history only gives the links to the order pages."""
    if not isinstance(url, str) or not approved_address(url, read_addresses):
        return ""
    kinds = getattr(read_addresses, "kinds", None)
    patterns = [entry for entry in read_addresses if isinstance(entry, str) and entry.endswith(_PATTERN_END)]
    if kinds is None:
        if approved_address(url, patterns) if patterns else names_history(url):
            return "orders"
        if _names_list(url, SAVED_SEGMENTS):
            return "saved"
        if _names_list(url, VIEWED_SEGMENTS):
            return "watched" if _names_list(url, WATCHED_SEGMENTS) else "viewed"
        return ""
    if url in kinds:
        one_by_one = any(kinds.get(pattern) == "orders" for pattern in patterns)
        return "" if kinds[url] == "orders" and one_by_one else kinds[url]
    return next((kinds.get(entry, "") for entry in patterns if approved_address(url, [entry])), "")


def history_page(url: object, read_addresses: object) -> bool:
    """Whether an address is a page that lists many orders, and not the page of one."""
    if page_kind(url, read_addresses) != "orders":
        return False
    kinds = getattr(read_addresses, "kinds", None)
    return names_history(url) if kinds is None else url in kinds


def order_page(url: object, read_addresses: object) -> bool:
    """Whether an address is a page purchases are read from."""
    return page_kind(url, read_addresses) == "orders"


def saved_page(url: object, read_addresses: object) -> bool:
    """Whether an address is a page of the list with things the person saved."""
    return page_kind(url, read_addresses) == "saved"


def viewed_page(url: object, read_addresses: object) -> bool:
    """Whether an address is a page of the list with things the person looked at, watched or
    takes part in. They are stored alike."""
    return page_kind(url, read_addresses) in ("viewed", "watched", "active")


def watched_page(url: object, read_addresses: object) -> bool:
    """Whether a page of viewed items lists the films and series a person watched."""
    return page_kind(url, read_addresses) == "watched"


def active_page(url: object, read_addresses: object) -> bool:
    """Whether a page of viewed items lists the games, courses, groups or events a person has
    or takes part in. Only a page found after a sign-in is ever called one."""
    return page_kind(url, read_addresses) == "active"


def read_page(url: object, read_addresses: object) -> bool:
    """Whether a page's text is read: a page of any kind."""
    return bool(page_kind(url, read_addresses))


def is_link(element: dict) -> bool:
    """An <a> element with an href. A click on one is checked, and opened, as an address."""
    return (element.get("tag") or "").lower() == "a" and bool((element.get("href") or "").strip())


def link_address(element: dict, page_url: str) -> str:
    """The absolute address a link opens: the value that is checked and then opened."""
    return urljoin(page_url, (element.get("href") or "").strip())


def button_name(name: str) -> str:
    """Lower-cased and reduced to its words of letters: "Next \u00bb" is "next"."""
    return " ".join(re.findall(r"[a-z]+", name.lower()))


def check_click(element: dict, site_host: str, page_url: str) -> Decision:
    """A click is allowed on a same-host link or on a navigation button, and on nothing else.

    element holds: tag, role, name, href, target, type, in_form, in_frame.
    """
    tag = (element.get("tag") or "").lower()
    role = (element.get("role") or "").lower()
    name = (element.get("name") or "").strip()
    href = (element.get("href") or "").strip()

    if element.get("in_frame"):
        return Decision(False, "an element inside a frame cannot be clicked", "element_in_frame")

    if tag in ("input", "select", "textarea", "option", "form"):
        return Decision(False, f"a <{tag}> element cannot be clicked", "element_not_clickable")

    if is_link(element):
        if _UNSAFE_URL_CHARACTERS.search(href):
            return Decision(
                False,
                "the link holds a backslash, a space or a control character",
                "url_bad_character",
            )
        if (element.get("target") or "").lower() not in ("", "_self"):
            return Decision(False, "the link opens in another tab or frame", "link_new_tab")
        target = link_address(element, page_url)
        decision = check_navigate(target, site_host)
        if not decision.allowed:
            return Decision(False, f"the link is refused: {decision.reason}", decision.code)
        if urldefrag(target).url == urldefrag(page_url).url:
            return Decision(False, "the link does not open another page", "link_same_page")
        return Decision(True)

    if tag == "button" or role == "button":
        if button_name(name) not in NAVIGATION_BUTTON_NAMES:
            return Decision(
                False, "the button's name is not on the navigation allowlist", "button_not_listed"
            )
        button_type = (element.get("type") or "").lower()
        if element.get("in_form") and button_type in ("", "submit"):
            return Decision(False, "the button would submit a form", "button_in_form")
        return Decision(True)

    return Decision(
        False, "only same-site links and navigation buttons can be clicked", "element_not_clickable"
    )


def _whole(value: object, low: int, high: int | None = None) -> bool:
    """A whole number in the range. True and False are not numbers here."""
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return value >= low and (high is None or value <= high)


def _bad_arguments(argument: str, why: str) -> tuple[Decision, dict]:
    """Refuse for an argument. The row records which one: a name check_arguments knows for
    the action, "unknown" for a name it does not know, or "arguments" when they are not an
    object. Never a value, and never a name the model made up."""
    return (
        Decision(False, f"the arguments are not valid: {why}", "args_not_valid"),
        {"argument": argument},
    )


def check_arguments(name: str, params: object) -> tuple[Decision, dict]:
    """Check a kept action's arguments. Return (decision, what the trace row records).

    The arguments are untrusted: a wrong type is refused, never raised. An argument that
    is absent keeps Browser Use's default and is not recorded. For navigate this checks
    the shape only; check_navigate decides on the address.
    """
    allowed_names = {
        "navigate": ("url", "new_tab"),
        "click": ("index",),
        "scroll": ("down", "pages", "index"),
        "extract": (
            "query", "extract_links", "extract_images", "start_from_char", "already_collected",
            "output_schema",
        ),
        "wait": ("seconds",),
        "done": ("data", "success", "files_to_display"),
    }.get(name)  # fmt: skip
    if allowed_names is None:
        return Decision(False, f"the action '{name}' is not available", "action_not_available"), {}
    if not isinstance(params, dict):
        return _bad_arguments("arguments", "they are not an object")
    for key in params:
        if key not in allowed_names:
            return _bad_arguments("unknown", "an argument is not known")

    def is_flag(key: str) -> bool:
        return key not in params or isinstance(params[key], bool)

    if name == "navigate":
        url = params.get("url")
        if not isinstance(url, str):
            return _bad_arguments("url", "url is not text")
        recorded = {"url": text_for_trace(url, 500)}
        if not is_flag("new_tab"):
            return _bad_arguments("new_tab", "new_tab is not true or false")
        if params.get("new_tab"):
            return Decision(False, "new tabs are not available", "new_tab"), recorded
        return Decision(True), recorded

    if name == "click":
        if not _whole(params.get("index"), 1):
            return _bad_arguments("index", "index is not a whole number, 1 or more")
        return Decision(True), {}

    if name == "scroll":
        if not is_flag("down"):
            return _bad_arguments("down", "down is not true or false")
        if "pages" in params:
            pages = params["pages"]
            if isinstance(pages, bool) or not isinstance(pages, (int, float)):
                return _bad_arguments("pages", "pages is not a number")
            if not math.isfinite(pages) or not 0.1 <= pages <= 10:
                return _bad_arguments("pages", "pages is not from 0.1 to 10")
        if params.get("index") is not None and not _whole(params["index"], 1):
            return _bad_arguments("index", "index is not a whole number, 1 or more")
        return Decision(True), {key: params[key] for key in ("down", "pages", "index") if key in params}

    if name == "extract":
        query = params.get("query")
        if not isinstance(query, str) or not 1 <= len(query) <= 1000:
            return _bad_arguments("query", "query is not text of 1 to 1,000 characters")
        for key in ("extract_links", "extract_images"):
            if not is_flag(key):
                return _bad_arguments(key, f"{key} is not true or false")
        if "start_from_char" in params and not _whole(params["start_from_char"], 0, 5_000_000):
            return _bad_arguments(
                "start_from_char", "start_from_char is not a whole number from 0 to 5,000,000"
            )
        collected = params.get("already_collected", [])
        if (
            not isinstance(collected, list)
            or len(collected) > 100
            or not all(isinstance(item, str) and len(item) <= 500 for item in collected)
        ):
            return _bad_arguments(
                "already_collected",
                "already_collected is not a list of at most 100 texts of at most 500 characters",
            )
        if params.get("output_schema") is not None:
            return _bad_arguments("output_schema", "output_schema is not available")
        recorded = {"query": text_for_trace(query, 200)}
        for key in ("extract_links", "extract_images", "start_from_char"):
            if key in params:
                recorded[key] = params[key]
        if collected:
            recorded["already_collected_count"] = len(collected)  # never the items
        return Decision(True), recorded

    if name == "wait":
        if "seconds" in params and not _whole(params["seconds"], 1, 15):
            return _bad_arguments("seconds", "seconds is not a whole number from 1 to 15")
        return Decision(True), {key: params[key] for key in ("seconds",) if key in params}

    # done
    if not isinstance(params.get("data"), dict):
        return _bad_arguments("data", "data is not an object")
    if not is_flag("success"):
        return _bad_arguments("success", "success is not true or false")
    if params.get("files_to_display") not in (None, []):
        return _bad_arguments("files_to_display", "files_to_display is not empty")
    return Decision(True), {key: params[key] for key in ("success",) if key in params}


def check_landing(url: str, site_host: str) -> Decision:
    """After a page load: an address that starts with http must be https on the site's host.

    Other landings, such as about:blank or a browser error page, are not judged here.
    """
    if not url.startswith("http"):
        return Decision(True)
    try:
        parts = urlsplit(url)
        on_site = parts.scheme == "https" and (parts.hostname or "").lower() == site_host.lower()
    except ValueError:
        on_site = False
    if on_site:
        return Decision(True)
    return Decision(False, f"the page that loaded is not https on {site_host}", "left_site")


def block_kind(probe: dict) -> str:
    """Return the danger kind when the loaded page is a block, or "" when it is not.

    probe holds: status (HTTP status of the page), challenge (the title or markers of a
    challenge page were found), captcha_visible (a CAPTCHA frame is visible) and
    text_chars (characters of visible text on the page, outside the CAPTCHA frame).
    A CAPTCHA widget on a page with its own content is not a block.
    """
    status = probe.get("status")
    if status == 403:
        return "http_403"
    if status == 429:
        return "http_429"
    if probe.get("challenge"):
        return "challenge"
    if probe.get("captcha_visible"):
        text_chars = probe.get("text_chars")
        if not isinstance(text_chars, int) or text_chars < CAPTCHA_BLOCK_TEXT_CHARS:
            return "captcha"
    return ""
