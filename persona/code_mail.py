"""The sign-in code a practice site mails to the test mailbox, read by code (rule 10).

On a practice site, in a welcome a founder runs by hand, the one-time code the site mails
after the password may be read from the test mailbox in place of a person typing it into
the app. The test mailbox is one made for this and nothing else: no person's mail is in
it. It is no user's Google account, and rule 18 stands: no mail of a user is ever read for
a code.

What is read is narrow. Only mail that arrived after this sign-in began, only from an
address on the site's own host, and of it only the digits that stand by a word for a
sign-in code. The mailbox is opened read-only, over IMAP, from the main process: no
worker, no gateway and no model. Nothing of a mail is printed, logged, stored or put in an
error, and neither is the code: it goes to the welcome, which types it once on the site's
host. One code is handed out for a sign-in and never a second (rule 15).

The sender's address is what the mail itself says. A mailbox that only practice sites
write to is what makes that enough; it would not be for a person's mail.
"""

from __future__ import annotations

import email
import html
import imaplib
import re
import time
from email.header import decode_header, make_header
from email.utils import parseaddr
from typing import Callable

from persona.signin import CodeDoor

IMAP_HOST = "imap.gmail.com"
IMAP_TIMEOUT_SECONDS = 20
# Mail that came this long before the door was made still counts: the two clocks differ.
CLOCK_SLACK_SECONDS = 30
NEWEST_LOOKED_AT = 10

_KEYWORD = re.compile(r"code|otp|passcode|verif|sign[- ]?in|log[- ]?in|one[- ]time|\bpin\b|authenticat", re.I)
_NUMBER = re.compile(r"(?<![\w$€£#.,/])(\d{3}[ -]\d{3}|\d{4,8})(?![\w/-]|[.,:]\d)")
_MAX_DISTANCE = 120  # characters between a number and the nearest keyword
_YEAR_PENALTY = 60
_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")


def extract_code(subject: str, body: str) -> str | None:
    """The number in a mail most likely to be its sign-in code: four to eight digits near
    a word for one. None when there is no such word or no such number."""
    text = f"{subject}\n{body}"
    keywords = [(found.start(), found.end()) for found in _KEYWORD.finditer(text)]
    if not keywords:
        return None
    best: tuple[int, str] | None = None
    for found in _NUMBER.finditer(text):
        digits = re.sub(r"\D", "", found.group(1))
        distance = min(min(abs(found.start() - end), abs(start - found.end())) for start, end in keywords)
        if len(digits) == 4 and 1900 <= int(digits) <= 2099:
            distance += _YEAR_PENALTY  # a year in a footer is no code
        if found.start() < len(subject):
            distance -= 20  # a number in the subject line is almost always the code
        if distance <= _MAX_DISTANCE and (best is None or distance < best[0]):
            best = (distance, digits)
    return best[1] if best else None


def _body_text(message) -> str:
    plain: list[str] = []
    rich: list[str] = []
    for part in message.walk():
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html") or part.get_filename():
            continue
        payload = part.get_payload(decode=True) or b""
        try:
            text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        except LookupError:  # a charset name Python does not know
            text = payload.decode("utf-8", errors="replace")
        (plain if kind == "text/plain" else rich).append(text)
    if any(text.strip() for text in plain):
        text = "\n".join(plain)
    else:
        text = "\n".join(rich)
        text = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        text = html.unescape(text)
    return re.sub(r"\s+", " ", text)


def _from_site(message, site_host: str) -> bool:
    """Whether the mail says it is from an address on the site's host or a host under it."""
    domain = parseaddr(message.get("From", ""))[1].rpartition("@")[2].lower()
    return domain == site_host or domain.endswith("." + site_host)


def _site_host(host: str) -> str:
    host = host.lower().removeprefix("www.")
    if not _HOST.fullmatch(host) or "." not in host:
        raise ValueError("The site's host cannot be used to look for its mail.")
    return host


def _newest_code(box, site_host: str, since: float) -> str | None:
    """The code in the newest mail from the site that arrived at or after `since`."""
    box.noop()  # mail that came since the last look
    day = imaplib.Time2Internaldate(since - 86_400)[1:12]  # a day early: the search knows no time zone
    kind, found = box.uid("SEARCH", "SINCE", day, "FROM", f'"{site_host}"')
    if kind != "OK" or not found or not found[0]:
        return None
    for uid in reversed(found[0].split()[-NEWEST_LOOKED_AT:]):
        kind, parts = box.uid("FETCH", uid, "(INTERNALDATE BODY.PEEK[])")
        if kind != "OK" or not parts:
            continue
        raw = next((part[1] for part in parts if isinstance(part, tuple)), None)
        about = b" ".join(part[0] if isinstance(part, tuple) else part for part in parts if part)
        arrived = imaplib.Internaldate2tuple(about)
        if raw is None or arrived is None:
            continue
        if time.mktime(arrived) < since:
            return None  # this one and all before it are from an earlier sign-in
        message = email.message_from_bytes(raw)
        if not _from_site(message, site_host):
            continue
        subject = str(make_header(decode_header(message.get("Subject", ""))))
        code = extract_code(subject, _body_text(message))
        if code:
            return code
    return None


def mailbox_door(
    address: str,
    app_password: str,
    site_host: str,
    connect: Callable = imaplib.IMAP4_SSL,
    now: Callable[[], float] = time.time,
) -> CodeDoor:
    """A code door for the welcome (persona/signin.py) that reads the test mailbox. Make
    it before the sign-in starts: mail older than that is from an earlier sign-in and is
    never read for a code. `take` gives a code once, and None from then on. Whatever goes
    wrong at the mailbox counts as no code yet, and nothing of it is kept. A login the
    mailbox refuses is not tried again: the welcome asks every few seconds, and a wrong
    password sent each time could lock the mailbox."""
    host = _site_host(site_host)
    since = now() - CLOCK_SLACK_SECONDS
    held: dict = {"box": None, "over": False}

    def drop() -> None:
        box, held["box"] = held["box"], None
        if box is not None:
            try:
                box.logout()
            except Exception:
                pass

    def take() -> str | None:
        if held["over"]:
            return None
        try:
            if held["box"] is None:
                box = connect(IMAP_HOST, timeout=IMAP_TIMEOUT_SECONDS)
                held["box"] = box
                try:
                    box.login(address, app_password.replace(" ", ""))
                except imaplib.IMAP4.error as refusal:
                    # A dropped line is an abort, and may be tried again. A refusal is not.
                    held["over"] = not isinstance(refusal, imaplib.IMAP4.abort)
                    raise
                if box.select("INBOX", readonly=True)[0] != "OK":
                    raise imaplib.IMAP4.error
            code = _newest_code(held["box"], host, since)
        except Exception:
            drop()  # the error may hold a line of the mailbox's answer: none of it is kept
            return None
        if code is not None:
            held["over"] = True
        return code

    return CodeDoor(want=lambda: None, take=take, close=drop)
