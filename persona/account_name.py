"""The name a site shows for the signed-in account.

The app has no sign-up, so it knows no name. The welcome reads one from the page it is on
after the site confirmed the sign-in: by code, from one element, with no model. It is
kept with the connection and shown to the user it belongs to, in the app's greeting. It
is never printed or logged, and never read from the login.
"""

from __future__ import annotations

from persona.signin import on_site

# Where each site shows the account's name once signed in. A site with no entry gives none.
NAME_SELECTORS: dict[str, str] = {
    "practicesoftwaretesting": '[data-test="nav-menu"]',
}
MAX_NAME_CHARS = 60
# What a name may hold besides letters and single blanks.
NAME_MARKS = ".'\u2019-"
READ_MS = 2000


def clean_name(text: object) -> str | None:
    """The text as a name, or None when it does not look like one: letters first, then
    letters, blanks and a few marks, and short. An email address, a number or a menu's
    whole text is not a name."""
    if not isinstance(text, str):
        return None
    name = " ".join(text.split())
    if not 1 <= len(name) <= MAX_NAME_CHARS or not name[0].isalpha():
        return None
    if not all(letter.isalpha() or letter == " " or letter in NAME_MARKS for letter in name):
        return None
    return name


def read_account_name(page, site: str, site_host: str) -> str | None:
    """The account's name as the page shows it, or None. It never raises: a name that
    cannot be read changes nothing about the sign-in. Read only from a page on the site's
    own host, and only when exactly one element is where the name is expected. It waits
    for that element to show and then for its text, READ_MS at most for each."""
    selector = NAME_SELECTORS.get(site)
    if selector is None:
        return None
    try:
        if not on_site(page.url, site_host):
            return None
        found = page.locator(selector)
        # A page may draw the name a moment after it has loaded.
        found.first.wait_for(state="visible", timeout=READ_MS)
        if found.count() != 1:
            return None
        return clean_name(found.inner_text(timeout=READ_MS))
    except Exception:
        return None
