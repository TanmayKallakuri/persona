"""Step L: the welcome sign-in for one site. It is the one time a login is typed.

On a founder's laptop it stands in for the screen in the app where the user signs in. The
login comes from the laptop's login store. It is typed once, by code, in a restricted
browser, with no worker and no gateway, and no model but for a code the site mailed (rule
10). When the site shows the user signed in, the browser's session is kept in the
connection's Kernel profile, and dreams read with that kept session from then on. A dream
never signs in.

A session is kept with no page of the site open. The tab is moved to a blank page, the
browser is given a few seconds to write that into its profile, the profile is saved, and
the welcome then looks at the tabs the saved profile brings back. If one of them shows a
web page, the outcome is session_not_kept.

One pass, never repeated by code. When the site blocks the sign-in or rejects the login,
the backend opens a stop, and it refuses a welcome for that site until a founder clears it.

Before anything is typed the welcome marks its start at the backend. The backend refuses
the mark while the site is stopped or another welcome is at work on the connection, so
two never type at once, and a sign-in with no mark is known never to have reached the
site. A welcome a pickup runs names its claim, and is refused once any pass was made.

On a site out of a person's password file (step CI) the login is the one they handed over
for this sign-in, and the site is its domain. Nobody has written down what such a site looks
like or holds. The person's agent (persona/agent.py) signs them in there and finds the pages
of their own history. It sees each page and decides, and never sees the login. Those pages
and the hosts they need are kept with the person's connection, and a dream reads those and no
others. A site where none is found is not kept. Where only the person can go on, at a puzzle
or a code sent to their phone, they are shown the page, and the agent looks for the history
after that. A sign-in made on the way to a dream does not wait for them there, unless they
want to be asked: it ends person_needed, and the app tells them so in one list (step CL).

The password is in nothing this module returns, prints or sends.
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any, Callable
from urllib.parse import urlsplit

from persona.browser import (
    PROFILE_NAME,
    BrowserConnectError,
    BrowserNotRestricted,
    SessionNotKept,
    name_itself,
    open_page,
    signin_browser,
    to_blank_page,
)
from persona.account_name import read_account_name
from persona.agent import NEEDS_PERSON, Visited
from persona.config import Config
from persona.dream_store import DreamStore, DreamStoreError
from persona.guards import allowed_hosts_ok, covered, host_of
from persona.login_store import Login, LoginStoreError
from persona.mapping import SITES, own_site
from persona.profile_read import check_kept_session
from persona.signin import (
    DANGER_KINDS,
    NOT_SIGNED_IN,
    SIGNED_IN,
    CodeDoor,
    SignInResult,
    ViewDoor,
    sign_in,
    user_sign_in,
    web_page_open,
)

_CODE = re.compile(r"[a-z0-9_]{1,40}")

# After the tab is moved off the site, the browser needs a few seconds to write the tab's
# new place into its profile. A save made sooner can keep the tab on the site's page.
SETTLE_SECONDS = 6.0
# How often the cookies are looked at, this far apart, until only the site's are left.
COOKIE_LOOKS = 6
COOKIE_LOOK_SECONDS = 1.0
# The save restarts the browser with the tabs the profile now holds. The welcome looks at
# them once, and then this many more times, this far apart.
RESTORE_LOOKS = 5
RESTORE_LOOK_SECONDS = 1.0
# For a site the person signs in to themselves: how long the address of the browser works.
# A minute more than the welcome waits for them, and Kernel ends it then by itself.
SHOWN_SECONDS = 480
# What the look at a session that was just kept can find that makes it no use to a dream.
KEPT_IS_NO_USE = (NOT_SIGNED_IN, "no_kept_session", "page_block_not_set")


def _code(value: object) -> str:
    """A status or outcome from a reply, when it has the shape of one. Otherwise unknown."""
    return value if isinstance(value, str) and _CODE.fullmatch(value) else "unknown"


def _of_site(domain: str, hosts: list[str]) -> bool:
    """Whether a browser would send a cookie of this domain to one of the approved hosts:
    the domain is one of them or stands above one."""
    name = domain.lstrip(".").lower()
    return covered(name, hosts) or any(f".{host.removeprefix('*.')}".endswith(f".{name}") for host in hosts)


def only_the_sites_cookies(page, hosts: list[str], wait: Callable[[float], Any]) -> bool:
    """Delete every cookie that belongs to no approved host, and say whether only the
    site's are left. The browser a person signs in with has no host list, so other hosts
    left theirs. A dream reaches the approved hosts alone and has no use for them. An answer
    still on its way when the page was left can set one again, so it looks a few times."""
    try:
        browser = page.context.new_cdp_session(page)
        for _ in range(COOKIE_LOOKS):
            held = browser.send("Network.getAllCookies")["cookies"]
            others = [cookie for cookie in held if not _of_site(cookie["domain"], hosts)]
            if not others:
                return True
            for cookie in others:
                named = {key: cookie[key] for key in ("name", "domain", "path", "partitionKey") if key in cookie}
                browser.send("Network.deleteCookies", named)
            wait(COOKIE_LOOK_SECONDS)
    except Exception:
        pass
    return False


def left_the_site(
    page,
    wait: Callable[[float], Any],
    settle_seconds: float = SETTLE_SECONDS,
    hosts: list[str] | None = None,
    out: Callable[[str], Any] = lambda _: None,
) -> bool:
    """Move the tab to a blank page, give the browser time to write that down, and say
    whether no tab shows a web page any more. The kept session is saved with no page open,
    so a browser that loads it starts on a blank tab and opens the site only after the page
    block is set. scripts/kept_tab_check.py passes another wait to compare. With hosts, the
    cookies of every other host are deleted once no page is open to set them again. out is
    told in one fixed word what stood in the way."""
    try:
        to_blank_page(page, wait)
        if web_page_open(page):
            out("Site not left: a page is open")
            return False
        if hosts is not None and not only_the_sites_cookies(page, hosts, wait):
            out("Site not left: cookies of other hosts")
            return False
        wait(settle_seconds)
        return not web_page_open(page)
    except Exception as error:
        out(f"Site not left: {type(error).__name__}")
        return False


def tab_gone(page) -> bool:
    """Whether the tab is closed, as it is when the browser it belongs to has dropped the
    connection. A closed tab still gives the last address it had, so it proves nothing."""
    closed = getattr(page, "is_closed", None)
    return bool(closed()) if callable(closed) else False


def _starts_blank(page: Callable, cdp_url: str, wait: Callable[[float], Any]) -> bool:
    """Whether the session that was just kept starts with no web page open. The save
    restarted this browser with the tabs the profile now holds, so the tabs it shows are
    the tabs a browser that loads the profile would restore. A tab that shows a web page
    at any look, a tab that is gone, or a browser that cannot be reached, counts as not
    blank."""
    try:
        with page(cdp_url) as restored:
            for _ in range(RESTORE_LOOKS):
                if tab_gone(restored) or web_page_open(restored):
                    return False
                wait(RESTORE_LOOK_SECONDS)
            return not (tab_gone(restored) or web_page_open(restored))
    except Exception:
        return False


def _still_connected(store: DreamStore, user_id: str, site: str, profile_name: str) -> bool:
    """Whether the user's connection is still there under the same profile name. The user
    may have deleted everything while the sign-in ran, and a session kept after that
    would have no owner. A backend that does not answer counts as gone."""
    try:
        opened = store.connection_open(user_id, site)
    except DreamStoreError:
        return False
    return opened.get("profile_name") == profile_name


# An address that signs people in. A browser also saves a login on the page where an account was
# opened or changed, years ago for some. There the front door of that host is the better start:
# on some sites every company has a host of its own, and the login is good on that one only.
_SIGNIN_ADDRESS = re.compile(r"log[-_]?[io]n|sign[-_]?[io]n|auth|identity|session|sso|(^|[./])id[./]", re.I)


def own_sign_in(
    site: str, login: Login | None, agent: Callable[..., Visited], person: Callable[[], SignInResult] | None
) -> Visited:
    """Sign the person in to a site out of their password file, and find the pages of their
    history. The agent does it all when there is a login. The person has their turn when it
    needs them or there is none. With no person to wait for it ends there. It is one pass:
    the login is typed once at most."""
    front, steps = f"https://{site}/", []
    if login is not None:
        parts = urlsplit(login.signin_url)
        front = f"https://{parts.hostname or site}/"
        signs_in = _SIGNIN_ADDRESS.search(parts.path if parts.path.strip("/") else parts.hostname or "")
        visited = agent(login.signin_url if signs_in else front, login)
        if visited.outcome not in NEEDS_PERSON:
            return visited
        steps = visited.steps
    if person is None:
        return Visited("person_needed", steps=steps)
    turn = person()
    steps = [*steps, *turn.steps]
    if turn.outcome != SIGNED_IN:
        visited = Visited(turn.outcome)
    else:
        visited = agent(front, None)
        if visited.outcome in NEEDS_PERSON:
            visited.outcome = "user_signin_not_confirmed"  # they were back, and the site still asks
    visited.steps = [{**row, "step": number} for number, row in enumerate([*steps, *visited.steps], 1)]
    return visited


def run_welcome(
    config: Config,
    store: DreamStore,
    logins,
    user_id: str,
    site: str,
    browser: Callable = signin_browser,
    page: Callable = open_page,
    signin: Callable = sign_in,
    new_run_id: Callable[[], str] = lambda: str(uuid.uuid4()),
    out: Callable[[str], Any] = print,
    wait: Callable[[float], Any] = time.sleep,
    claim: str | None = None,
    read_name: Callable = read_account_name,
    person_signin: Callable = user_sign_in,
    mail_code: Callable[[str], str | None] | None = None,
    agent: Callable[..., Visited] | None = None,
    kept_browser: Callable | None = None,
    alone: bool = False,
) -> int:
    """Sign the user in to the site once and keep the session. Returns the exit code:
    0 when the session is kept and recorded, 1 otherwise. logins is the login store.
    claim is given by a pickup: the name of the handing-out this welcome is for. The
    backend then lets it start only while that is the current one and no pass was made.
    After a sign-in the site confirmed, the name the site shows for the account is read
    from the page and stored with the connection. It is never printed.
    mail_code, when given, looks for a code the site mailed the user (persona/code_mail.py).
    It is asked only while the site's page waits for a code.
    agent signs the person in to a site out of their password file and finds the pages of
    their history (persona/agent.py, for_welcome).
    alone: nobody is shown the page and nobody is waited for."""
    try:
        opened = store.connection_open(user_id, site)
    except DreamStoreError as error:
        out(f"The dream endpoint replied {error.status}: {error.text}")
        out("Stopped. Nothing was opened.")
        return 1
    connection_id = opened.get("connection_id")
    profile_name = opened.get("profile_name")
    hosts = opened.get("allowed_hosts")
    if (
        not isinstance(connection_id, str)
        or not connection_id
        or not isinstance(profile_name, str)
        or not PROFILE_NAME.fullmatch(profile_name)
        or not allowed_hosts_ok(hosts)
    ):
        out("The reply to connection_open cannot be used. Stopped. Nothing was opened.")
        return 1

    # For a site a person signs in to with a login of their own, this machine holds none and
    # none is read. The person may have handed theirs over: it is asked for further down.
    by_person = own_site(site)
    if by_person and agent is None:
        out("Nothing here can sign in to this site. Stopped. Nothing was opened.")
        return 1
    login = None
    if not by_person:
        try:
            login = logins.get(site)
        except LoginStoreError:
            login = None  # a saved login that cannot be read is no login
        if login is None:
            out(f"No login is saved for {site}. A founder saves one with scripts/set_login.py.")
            return 1

    # Once the sign-in has ended, what it ended with is recorded whatever happens next:
    # a result that is lost loses its stop, and the login would be typed again.
    outcome: str | None = None
    kept = False  # Kernel confirmed the save and the kept session starts on a blank tab
    steps: list[dict] = []
    pages: list[dict] = []  # on such a site: the pages of the person's history that were found
    name: str | None = None  # the name the site shows for the account, when one was read
    started = False  # the backend took the start mark: from here on the login may be typed
    refused: DreamStoreError | None = None  # the backend did not take the start mark
    stopped: BaseException | None = None  # the welcome is being stopped from outside
    try:
        # A browser the person is let into has a screen and no host list. Any other has no
        # screen and reaches the approved hosts alone.
        made = browser(config.kernel_api_key, hosts, shown=True) if by_person else browser(config.kernel_api_key, hosts)
        with made as restricted:
            left = False
            try:
                with page(restricted.cdp_url) as signin_page:
                    name_itself(signin_page, hosts)
                    # Marked with the page ready and nothing typed yet. Without the mark
                    # nothing is typed.
                    try:
                        store.connection_signin_started(connection_id, claim)
                        started = True
                    except DreamStoreError as error:
                        refused = error
                    if started:
                        if by_person:
                            # Handed out once, and only now that the sign-in has started. A
                            # backend that cannot be asked leaves it all to the person.
                            front = f"https://{site}/"
                            try:
                                given = store.signin_login_take(connection_id)
                            except DreamStoreError:
                                given = None
                            if given:
                                username, password, address = given
                                login = Login(username, password, address or front, front)
                            # For the person's own turn the address of the browser goes from
                            # Kernel to the backend, and is held here no longer than that call.
                            view = ViewDoor(
                                open=lambda: store.signin_view_put(connection_id, restricted.show(SHOWN_SECONDS)),
                                done=lambda: store.signin_view_done(connection_id),
                                close=lambda: store.signin_view_close(connection_id),
                                code=mail_code,
                            )
                            signed = own_sign_in(
                                site, login,
                                lambda start, given: agent(
                                    restricted.cdp_url, site, start, given, mail_code if given else None,
                                    listen=lambda: signin_page.wait_for_timeout(1),
                                ),
                                None if alone else lambda: person_signin(signin_page, front, view, hosts),
                            )  # fmt: skip
                        else:
                            signed = signin(
                                signin_page, login, host_of(SITES[site]),
                                # When the site asks for a code: the app asks the user,
                                # and this is how the code they type there comes back,
                                # or the one the site mailed, whichever is there first.
                                code_door=CodeDoor(
                                    want=lambda: store.signin_code_want(connection_id),
                                    take=lambda: store.signin_code_take(connection_id)
                                    or (mail_code(host_of(SITES[site])) if mail_code else None),
                                    close=lambda: store.signin_code_close(connection_id),
                                ),
                            )  # fmt: skip
                        outcome, steps = signed.outcome, signed.steps
                        if outcome == SIGNED_IN and by_person:
                            pages, hosts = signed.pages, signed.hosts
                            out(f"Pages found: {len(pages)}")
                            try:
                                store.connection_pages_put(connection_id, pages, hosts)
                            except DreamStoreError as error:
                                out(f"The pages were not taken (the dream endpoint replied {error.status}).")
                                outcome = "pages_not_stored"
                        if outcome == SIGNED_IN:
                            # While the page is still the site's. A name that cannot be
                            # read changes nothing about the sign-in.
                            try:
                                name = None if by_person else read_name(signin_page, site, host_of(SITES[site]))
                            except Exception:
                                name = None
                            # A site that shows the username where a name is expected:
                            # a value of the login is never kept as a name.
                            if login is not None and isinstance(name, str) and name.casefold() in (
                                login.username.casefold(), login.password.casefold()
                            ):  # fmt: skip
                                name = None
                        left = outcome == SIGNED_IN and left_the_site(
                            signin_page, wait, hosts=hosts if by_person else None, out=out
                        )
            except BrowserConnectError:
                # Before the start nothing was typed, and there is nothing to record.
                if started and outcome is None:
                    outcome = "user_signin_error" if by_person else "signin_error"
                left = False
            # Playwright has disconnected: the save restarts the browser.
            if outcome == SIGNED_IN:
                try:
                    if not left:
                        raise SessionNotKept()  # a session is never saved with a page open
                    if not _still_connected(store, user_id, site, profile_name):
                        raise SessionNotKept()  # a session is never saved for a connection that is gone
                    restricted.keep(profile_name)
                    if not _starts_blank(page, restricted.cdp_url, wait):
                        # The kept session would open a page of the site before the page
                        # block is set, so it is not called kept.
                        raise SessionNotKept()
                    kept = True
                except SessionNotKept:
                    outcome = "session_not_kept"
        if outcome is not None:
            # What the browser itself has to say, once it has ended: which one it was, and its cost.
            steps = [{**row, "step": number} for number, row in enumerate([*steps, *getattr(restricted, "rows", ())], 1)]
    except BrowserNotRestricted as error:
        out("Kernel did not confirm a browser restricted to the approved hosts.")
        what = getattr(error, "what", None)
        if what:
            out(f"Kernel did not confirm: {what}")  # a fixed word, nothing from the reply
        out("Stopped. Nothing was opened.")
        return 1
    except BaseException as error:
        # The disconnect or the browser's exit failed, or the welcome is being stopped.
        out(f"The browser was not left as it should be: {type(error).__name__}")
        if outcome is None:
            raise  # the sign-in never ended, so there is nothing to record
        if outcome == SIGNED_IN and not kept:
            outcome = "session_not_kept"  # not known to be kept, so not called kept
        if not isinstance(error, Exception):
            stopped = error  # an interrupt: what is known is recorded first, then it goes on

    if outcome is None:
        if refused is not None:
            out(f"The dream endpoint replied {refused.status}: {refused.text}")
        out("Stopped. Nothing was typed.")
        return 1

    # The blank tab only shows that no page was kept open. Whether the kept session is
    # signed in is asked of the site once, in a fresh browser, as a dream will ask it.
    if by_person and outcome == SIGNED_IN and stopped is None:
        found = "session_error"
        try:
            first = pages[0]["address"]
            found = check_kept_session(config, hosts, profile_name, host_of(first), first, browser=kept_browser)
        except BaseException as error:
            stopped = error  # an interrupt: the sign-in is recorded first, then it goes on
        out(f"Kept session check: {_code(found)}")
        if found in DANGER_KINDS:
            outcome = found
        elif found in KEPT_IS_NO_USE:
            outcome = "session_not_kept"
        # Anything else is a browser that could not look. It says nothing about the
        # session, and the person is not asked to sign in again for it.

    try:
        recorded = store.connection_signin(connection_id, new_run_id(), outcome, steps)
    except DreamStoreError as error:
        out(f"The dream endpoint replied {error.status}: {error.text}")
        out(f"The sign-in ended {_code(outcome)} and was not recorded.")
        if stopped is not None:
            raise stopped
        return 1
    said = recorded.get("outcome")
    if outcome == SIGNED_IN and (recorded.get("status") != SIGNED_IN or said not in (None, SIGNED_IN)):
        # The backend has the last word. It asks once more whose login this is, and it
        # did not record this sign-in as signed in: what it recorded is what happened.
        # (A backend that names no outcome is gone by its status alone.)
        outcome = _code(said) if said != SIGNED_IN else "unknown"
    out(f"Welcome sign-in: {site}, {_code(outcome)}, steps {len(steps)}")
    out(f"Connection status: {_code(recorded.get('status'))}")
    if recorded.get("stopped") is True:
        out("The site is now stopped for this user. Only a founder clears a stop.")
    if stopped is not None:
        raise stopped
    if outcome == SIGNED_IN:
        # Only now: the session is kept and recorded. The name itself is never printed.
        if not isinstance(name, str) or not name:
            out("Account name: not read")
        else:
            try:
                store.connection_account_name(connection_id, name)
                out("Account name: stored")
            except DreamStoreError as error:
                out(f"Account name: not stored (the dream endpoint replied {error.status})")
    return 0 if outcome == SIGNED_IN else 1
