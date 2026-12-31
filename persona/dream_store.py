"""Stores a dreaming phase through the dream endpoint: one function per op.

The endpoint sits beside ingest: same host, same x-ingest-token header, same token. Every
200 reply is the read-back of the dream, except the replies to clear_stop, to claim, to
the two connection ops and to the two kept-session ops. The token is never printed or put
in an error.
"""

from __future__ import annotations

import json
import time
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

import httpx

FINISH_JOB_TRIES = 3
FINISH_JOB_WAIT_SECONDS = 2.0
# What a claim hands out, and the fields each kind comes with.
WORK_FIELDS = {"sort": ("user_id",), "welcome": ("user_id", "site", "claim"), "dream": ("dream_id", "user_id")}


class DreamStoreError(Exception):
    """The endpoint did not answer 200. Carries the status (0 when no reply came) and the
    error text, with the token removed."""

    def __init__(self, status: int, text: str) -> None:
        super().__init__(f"The dream endpoint replied {status}: {text}")
        self.status = status
        self.text = text


def dream_url(ingest_url: str) -> str:
    """INGEST_URL with its last path segment replaced by dream."""
    parts = urlsplit(ingest_url.strip())
    path = parts.path.rstrip("/").rsplit("/", 1)[0] + "/dream"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def http_post(url: str, token: str, body: dict) -> tuple[int, str]:
    """POST the body and return (status code, response text). Raises httpx.TransportError
    when the connection fails.

    trust_env=False: connect directly and use httpx's own certificate bundle.
    """
    with httpx.Client(trust_env=False, timeout=30) as client:
        response = client.post(
            url,
            json=body,
            headers={"Content-Type": "application/json", "x-ingest-token": token},
        )
    return response.status_code, response.text


class DreamStore:
    def __init__(
        self,
        url: str,
        token: str,
        post: Callable[[str, str, dict], tuple[int, str]] = http_post,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._url = url
        self._token = token
        self._post = post
        self._sleep = sleep

    def _clean(self, text: str) -> str:
        return text.replace(self._token, "<token redacted>") if self._token else text

    def _send(self, body: dict, tries: int = 1) -> str:
        """One op. A 200 returns the reply's text; anything else raises DreamStoreError."""
        for attempt in range(1, tries + 1):
            try:
                status, text = self._post(self._url, self._token, body)
            except (httpx.HTTPError, httpx.InvalidURL) as error:
                status, text = 0, f"the connection failed ({type(error).__name__})"
            if status == 200:
                break
            if attempt < tries and (status == 0 or status >= 500):
                self._sleep(FINISH_JOB_WAIT_SECONDS)
                continue
            try:
                reply = json.loads(text)
                if isinstance(reply, dict) and isinstance(reply.get("error"), str):
                    text = reply["error"]
            except ValueError:
                pass
            raise DreamStoreError(status, self._clean(text)[:800])
        return text

    def _call(self, body: dict, tries: int = 1) -> dict:
        """One op. A 200 returns the read-back; anything else raises DreamStoreError."""
        text = self._send(body, tries)
        try:
            readback = json.loads(text)
        except ValueError:
            readback = None
        if not isinstance(readback, dict) or not isinstance(readback.get("jobs"), list):
            raise DreamStoreError(200, "the reply is not a read-back of the dream")
        return readback

    def open(
        self,
        dream_id: str,
        user_id: str,
        sites: list[str] | None = None,
        max_jobs: int | None = None,
    ) -> dict:
        """Create the dream, or pick an existing one up again. sites and max_jobs are for
        a new dream."""
        body: dict = {"op": "open", "dream_id": dream_id, "user_id": user_id}
        if sites is not None:
            body["sites"] = sites
        if max_jobs is not None:
            body["max_jobs"] = max_jobs
        return self._call(body)

    def start_job(self, dream_id: str, role: str, site: str, chosen_by: str, fallback: bool) -> dict:
        return self._call(
            {
                "op": "start_job",
                "dream_id": dream_id,
                "role": role,
                "site": site,
                "chosen_by": chosen_by,
                "fallback": fallback,
            }
        )

    def finish_job(
        self,
        job_id: str,
        state: str,
        reason_code: str | None,
        counts: dict,
        trace_steps: list | None = None,
        danger: list | None = None,
        site_record: dict | None = None,
        events: list | None = None,
    ) -> dict:
        """Store what the job produced and its end state. A part with nothing in it is
        left out. Tried again when the connection fails or the status is 500 or above:
        a repeated finish changes nothing."""
        body: dict = {
            "op": "finish_job",
            "job_id": job_id,
            "state": state,
            "reason_code": reason_code,
            "counts": counts,
        }
        if trace_steps:
            body["trace_steps"] = trace_steps
        if danger:
            body["danger"] = danger
        if site_record:
            body["site_record"] = site_record
        if events:
            body["events"] = events
        return self._call(body, tries=FINISH_JOB_TRIES)

    def finish(self, dream_id: str, status: str) -> dict:
        return self._call({"op": "finish", "dream_id": dream_id, "status": status})

    def state(self, dream_id: str) -> dict:
        return self._call({"op": "state", "dream_id": dream_id})

    def _object(self, body: dict, needed: str, tries: int = 1) -> dict:
        """One op whose 200 reply is an object that holds the needed key."""
        text = self._send(body, tries)
        try:
            reply = json.loads(text)
        except ValueError:
            reply = None
        if not isinstance(reply, dict) or needed not in reply:
            raise DreamStoreError(200, f"the reply holds no {needed}")
        return reply

    def connection_open(self, user_id: str, site: str) -> dict:
        """Make the user's connection to the site, or return the one there is. The reply
        holds connection_id, site, profile_name, status and allowed_hosts."""
        return self._object(
            {"op": "connection_open", "user_id": user_id, "site": site}, "connection_id"
        )

    def connection_signin_started(self, connection_id: str, claim: str | None = None) -> dict:
        """Mark that a welcome is about to type the login for this connection. The backend
        refuses while the site is stopped or another welcome is at work on the connection.
        claim is what a pickup's welcome was handed: with it the mark is given only while
        that claim is the current one and no pass was made on it. Sent once: a mark that
        may or may not have landed is not sent again, and the welcome stops without typing."""
        body = {"op": "connection_signin_started", "connection_id": connection_id}
        if claim is not None:
            body["claim"] = claim
        reply = self._object(body, "started")
        if reply["started"] is not True:
            raise DreamStoreError(200, "the reply does not say the start was marked")
        # The backend gives back the claim it checked. One that never saw the claim (an
        # endpoint that does not pass it on) would have marked this as a founder's pass.
        if claim is not None and reply.get("claim") != claim:
            raise DreamStoreError(200, "the reply does not say the claim was checked")
        return reply

    def connection_account_name(self, connection_id: str, name: str) -> None:
        """Store the name the site shows for the signed-in account. Sent once, by the
        welcome, after a sign-in whose session was kept. The name is never printed and is
        in no error: an error holds the endpoint's own words."""
        reply = self._object({"op": "connection_account_name", "connection_id": connection_id, "name": name}, "stored")
        if reply["stored"] is not True:
            raise DreamStoreError(200, "the reply does not say the name was stored")

    def signin_code_want(self, connection_id: str) -> None:
        """Tell the backend that the site asked for a code in the sign-in that is running
        for this connection. The app then asks the user for it. Once a sign-in: the
        backend refuses a second ask."""
        reply = self._object({"op": "signin_code_want", "connection_id": connection_id}, "wanted")
        if reply["wanted"] is not True:
            raise DreamStoreError(200, "the reply does not say the code was asked for")

    def signin_code_take(self, connection_id: str) -> str | None:
        """The code the user typed into the app for this sign-in, or None while none has
        come. The backend hands a code out once and keeps nothing of it. The code is never
        printed and is in no error: an error holds the endpoint's own words."""
        code = self._object({"op": "signin_code_take", "connection_id": connection_id}, "code")["code"]
        return code if isinstance(code, str) else None

    def signin_code_close(self, connection_id: str) -> None:
        """The code step of this connection's sign-in is over: the backend wipes whatever
        is left of a code."""
        self._object({"op": "signin_code_close", "connection_id": connection_id}, "closed")

    def signin_login_take(self, connection_id: str) -> tuple[str, str, str] | None:
        """The username and password stored for this sign-in, and the address they were saved
        on or "", or None. The backend hands them out once for each sign-in the person asks
        for. Sent once, and never printed or put in an error."""
        login = self._object({"op": "signin_login_take", "connection_id": connection_id}, "login")["login"]
        if not isinstance(login, dict):
            return None
        username, password, address = (login.get(name) for name in ("username", "password", "address"))
        if not isinstance(username, str) or not isinstance(password, str):
            return None
        return username, password, address if isinstance(address, str) else ""

    def saved_sites_sort(self, user_id: str, shown: list[str], read: list[str], other: list[str]) -> list[str]:
        """Keep what the model made of the sites it was shown, and get the next ones of the
        user's password file to show it: their domains. None are left when the list is empty.
        Not sent again by itself: each handing-out counts as one of a site's three tries."""
        body = {"op": "saved_sites_sort", "user_id": user_id, "shown": shown, "read": read, "other": other}
        sites = self._object(body, "next")["next"]
        if not isinstance(sites, list) or not all(isinstance(site, str) for site in sites):
            raise DreamStoreError(200, "the reply holds no sites that can be used")
        return sites

    def connection_pages_put(self, connection_id: str, pages: list[dict], hosts: list[str]) -> None:
        """Keep what the welcome found on a site out of the person's password file: the pages
        of their history, each with its kind, and the hosts a dream needs for them. Sent
        before the sign-in is recorded."""
        self._object({"op": "connection_pages_put", "connection_id": connection_id, "pages": pages, "hosts": hosts}, "pages")

    def signin_view_put(self, connection_id: str, url: str) -> None:
        """Hand the backend the address at which the welcome's browser can be used, for a
        site the person signs in to themselves. The app gives it to that person only.
        Once a sign-in. The address is never printed and is in no error: an error holds
        the endpoint's own words."""
        reply = self._object({"op": "signin_view_put", "connection_id": connection_id, "url": url}, "put")
        if reply["put"] is not True:
            raise DreamStoreError(200, "the reply does not say the address was taken")

    def signin_view_done(self, connection_id: str) -> bool:
        """Whether the person said they were done on the site's page."""
        return self._object({"op": "signin_view_done", "connection_id": connection_id}, "done")["done"] is True

    def signin_view_close(self, connection_id: str) -> None:
        """The wait for the person is over: the backend wipes the address."""
        self._object({"op": "signin_view_close", "connection_id": connection_id}, "closed")

    def connection_signin(
        self, connection_id: str, run_id: str, outcome: str, trace_steps: list | None = None
    ) -> dict:
        """Record what a welcome sign-in ended with. The reply holds the connection's
        status and whether the site is now stopped."""
        body: dict = {
            "op": "connection_signin",
            "connection_id": connection_id,
            "run_id": run_id,
            "outcome": outcome,
        }
        if trace_steps:
            body["trace_steps"] = trace_steps
        # Tried again like finish_job: a result that is lost loses its stop. The same
        # run_id stores nothing twice.
        return self._object(body, "status", tries=FINISH_JOB_TRIES)

    def kept_sessions_pending(self, after: int = 0) -> list:
        """The kept sessions queued for deletion at Kernel whose id is above after, oldest
        first and 100 at most: a list of objects with an id and a profile_name."""
        pending = self._object({"op": "kept_sessions_pending", "after": after}, "pending")["pending"]
        if not isinstance(pending, list):
            raise DreamStoreError(200, "the reply holds no list of kept sessions")
        return pending

    def kept_session_done(self, entry_id: int) -> bool:
        """Mark one queued kept session as deleted at Kernel. False when it is not marked:
        the database refuses in an entry's first hour. Tried again like finish_job:
        marking twice changes nothing."""
        reply = self._object(
            {"op": "kept_session_done", "id": entry_id}, "done", tries=FINISH_JOB_TRIES
        )
        return reply["done"] is True

    def read_start(self, dream_id: str, name: str) -> bool:
        """Mark that a read that follows a dream is about to run. False: it must not run,
        because the person skipped the dream or the read already ended. Tried again like
        finish_job: asking twice for a read that runs says yes twice."""
        reply = self._object({"op": "read_start", "dream_id": dream_id, "name": name}, "start", tries=FINISH_JOB_TRIES)
        return reply["start"] is True

    def read_wanted(self, dream_id: str, name: str) -> bool:
        """Whether a read that runs is still wanted. False once the person skipped the
        dream. Asked once: the pickup asks again a little later anyway."""
        return self._object({"op": "read_wanted", "dream_id": dream_id, "name": name}, "wanted")["wanted"] is True

    def read_end(self, dream_id: str, name: str, ok: bool) -> str:
        """Mark how a read ended and return the state it now has. A read the person
        skipped stays skipped. Tried again like finish_job: marking twice changes nothing."""
        reply = self._object(
            {"op": "read_end", "dream_id": dream_id, "name": name, "ok": ok}, "state", tries=FINISH_JOB_TRIES
        )
        return str(reply["state"])

    def dream_ready(self, dream_id: str) -> str:
        """Have the backend tell the person that their dream is ready: one mail, with counts
        and no site in it. Returns what came of it in one word. Asked once: a mail is not
        sent a second time."""
        return str(self._object({"op": "ready", "dream_id": dream_id}, "told")["told"])

    def mail_known(self, user_id: str, maker: str) -> set[str]:
        """The ids of the user's mails that were dealt with before, by whichever model. A
        reply that is not a list of ids is an error and never an empty list. So is one that
        does not say it holds the ids of every model: a backend from before that change
        leaves out what another model read, and those mails would be opened again."""
        reply = self._object({"op": "mail_known", "user_id": user_id, "maker": maker}, "ids")
        ids = reply["ids"]
        if not isinstance(ids, list) or not all(isinstance(found, str) and found for found in ids):
            raise DreamStoreError(200, "the reply holds no list of mail ids")
        if reply.get("every_model") is not True:
            raise DreamStoreError(200, "the reply does not say that the ids are those of every model")
        return set(ids)

    def mail_read(self, user_id: str, maker: str, ids: list[str]) -> None:
        """Mark mails as dealt with: ids and nothing else of a mail. Tried again like
        finish_job: marking twice changes nothing."""
        self._object({"op": "mail_read", "user_id": user_id, "maker": maker, "ids": list(ids)}, "marked", tries=FINISH_JOB_TRIES)

    def claim(self, signin_sites: list[str], beside: bool = False) -> dict | None:
        """Take one piece of work the app asked for, or None when nothing waits. The work
        is the sorting of a stored password file (user_id), a welcome (user_id, site, the
        claim that names this handing-out, and alone when nobody is to be waited for) or a dream (dream_id, user_id), and the database has
        marked it as taken. signin_sites are the sites the caller can sign in to: a welcome is
        handed out for those only. beside says that sign-ins are running: no dream is handed out
        then. Sent once: a claim whose reply is lost is not
        asked for again, because the work it took would be handed out to nobody a second
        time."""
        asked = {"op": "claim", "signin_sites": list(signin_sites), **({"beside": True} if beside else {})}
        work = self._object(asked, "work")["work"]
        if work is None:
            return None
        if not isinstance(work, dict) or work.get("kind") not in WORK_FIELDS:
            raise DreamStoreError(200, "the reply holds no work that can be used")
        fields = WORK_FIELDS[work["kind"]]
        if any(not isinstance(work.get(name), str) or not work[name] for name in fields):
            raise DreamStoreError(200, "the reply holds no work that can be used")
        alone = {"alone": True} if work["kind"] == "welcome" and work.get("alone") is True else {}
        return {"kind": work["kind"], **{name: work[name] for name in fields}, **alone}

    def clear_stop(self, user_id: str, site: str, cleared_by: str) -> int:
        """Clear the stop on a site for a user. Returns the number of stops cleared."""
        text = self._send(
            {"op": "clear_stop", "user_id": user_id, "site": site, "cleared_by": cleared_by}
        )
        try:
            reply = json.loads(text)
        except ValueError:
            reply = None
        cleared = reply.get("cleared") if isinstance(reply, dict) else None
        if isinstance(cleared, bool) or not isinstance(cleared, int):
            raise DreamStoreError(200, "the reply holds no cleared count")
        return cleared
