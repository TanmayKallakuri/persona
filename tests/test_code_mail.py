"""The code a practice site mails to the test mailbox. No network and no mailbox:
a made-up IMAP connection that answers in the shapes imaplib gives."""

import ast
import contextlib
import imaplib
import io
import unittest
from email.message import EmailMessage
from pathlib import Path

from persona import code_mail
from persona.code_mail import extract_code, mailbox_door
from persona.signin import _CODE, CodeDoor, _given_code

HOST = "practicesoftwaretesting.com"
ADDRESS = "made-up-box@example.com"
SECRET = "abcd efgh ijkl mnop"  # a made-up app password, with the spaces it is shown with
NOW = 1_800_000_000.0
MAILED = "730915"


def mail(sender: str, subject: str, text: str | None = None, page: str | None = None) -> bytes:
    message = EmailMessage()
    message["From"], message["Subject"] = sender, subject
    if text is not None:
        message.set_content(text)
    else:
        message.set_content(page, subtype="html")
    return message.as_bytes()


class FakeBox:
    """One made-up mailbox. `mails` is uid -> (arrival time, raw mail)."""

    def __init__(self, mails: dict, fail: str = ""):
        self.mails, self.fail, self.calls, self.logged_out = dict(mails), fail, [], 0

    def __call__(self, host, timeout=None):  # stands in for imaplib.IMAP4_SSL
        self.calls.append(("connect", host, timeout))
        if self.fail == "connect":
            raise OSError("made-up network failure")
        return self

    def login(self, address, password):
        self.calls.append(("login", address, password))
        if self.fail == "login":
            raise imaplib.IMAP4.error(f"made-up refusal that names {password}")
        if self.fail == "dropped":
            raise imaplib.IMAP4.abort("made-up dropped line")
        return "OK", [b""]

    def select(self, name, readonly=False):
        self.calls.append(("select", name, readonly))
        return ("NO" if self.fail == "select" else "OK"), [b"1"]

    def noop(self):
        return "OK", [b""]

    def logout(self):
        self.logged_out += 1
        return "BYE", [b""]

    def uid(self, command, *args):
        self.calls.append((command, *args))
        if command == "SEARCH":
            return "OK", [b" ".join(str(uid).encode() for uid in sorted(self.mails))]
        uid = int(args[0])
        arrived, raw = self.mails[uid]
        head = b"%d (UID %d INTERNALDATE %s BODY[] {%d}" % (
            uid, uid, imaplib.Time2Internaldate(arrived).encode(), len(raw))  # fmt: skip
        return "OK", [(head, raw), b")"]


SITE_MAIL = mail(f"Practice Store <no-reply@{HOST}>", "Your sign-in code", f"Use {MAILED} to sign in. It ends in 10 minutes.")


class ExtractCodeTest(unittest.TestCase):
    def test_the_code_is_found_and_other_numbers_are_not(self):
        cases = [
            ("Your sign-in code", "Enter this code to sign in 4821 This code expires in 15 minutes. (c) 2026 Shop, 121 Way", "4821"),
            ("123456 is your verification code", "Hi, use 123456. Call 555-0199 for help.", "123456"),
            ("Verify your email", "Your code is G-482913. Sent 2026-12-28. Order #99812 total $1499.00", "482913"),
            ("Security alert", "Your one-time passcode: 739 204 expires soon", "739204"),
            ("Weekly newsletter", "We shipped 2500 features in 2026", None),
            ("Receipt", "Thanks for your payment of 1299 on 12/28/2026", None),
        ]  # fmt: skip
        for subject, body, want in cases:
            with self.subTest(subject=subject):
                self.assertEqual(extract_code(subject, body), want)

    def test_what_it_finds_is_a_code_the_welcome_would_type(self):
        self.assertTrue(_CODE.fullmatch(extract_code("Your code", "Your code is 730 915")))


class MailboxDoorTest(unittest.TestCase):
    def door(self, mails: dict, fail: str = "", host: str = HOST) -> tuple[CodeDoor, FakeBox]:
        box = FakeBox(mails, fail)
        return mailbox_door(ADDRESS, SECRET, host, connect=box, now=lambda: NOW), box

    def test_the_code_of_a_mail_from_the_site_is_given_once(self):
        door, box = self.door({7: (NOW + 20, SITE_MAIL)})
        self.assertIsNone(door.want())
        self.assertEqual(door.take(), MAILED)
        # One code for a sign-in and never a second, whatever is asked.
        self.assertIsNone(door.take())
        door.close()
        self.assertEqual(box.logged_out, 1)

    def test_the_mailbox_is_opened_read_only_and_only_the_sites_mail_is_asked_for(self):
        door, box = self.door({7: (NOW + 20, SITE_MAIL)})
        door.take()
        self.assertEqual(box.calls[0], ("connect", code_mail.IMAP_HOST, code_mail.IMAP_TIMEOUT_SECONDS))
        self.assertEqual(box.calls[1], ("login", ADDRESS, SECRET.replace(" ", "")))
        self.assertEqual(box.calls[2], ("select", "INBOX", True))
        search = box.calls[3]
        self.assertEqual((search[0], search[1], search[3], search[4]), ("SEARCH", "SINCE", "FROM", f'"{HOST}"'))
        # Read without marking the mail as seen.
        self.assertEqual(box.calls[4][2], "(INTERNALDATE BODY.PEEK[])")

    def test_mail_from_before_this_sign_in_is_never_read_for_a_code(self):
        door, box = self.door({3: (NOW - 600, SITE_MAIL)})
        self.assertIsNone(door.take())
        # A newer mail with no code does not send the look back to an older one.
        newsletter = mail(f"news@{HOST}", "This week", "We added 2500 tools in 2026.")
        door, box = self.door({3: (NOW - 600, SITE_MAIL), 9: (NOW + 5, newsletter)})
        self.assertIsNone(door.take())

    def test_a_mail_that_only_looks_like_the_sites_is_passed_over(self):
        for sender in (
            f"Practice Store <attacker@evil.example>",
            f"{HOST} <someone@example.com>",
            f"no-reply@{HOST}.evil.example",
            f"no-reply@not{HOST}",
        ):  # fmt: skip
            with self.subTest(sender=sender):
                door, box = self.door({7: (NOW + 20, mail(sender, "Your sign-in code", "Use 999999 to sign in."))})
                self.assertIsNone(door.take())
        door, box = self.door({7: (NOW + 20, mail(f"no-reply@mail.{HOST}", "Your sign-in code", f"Use {MAILED}"))})
        self.assertEqual(door.take(), MAILED)  # a host under the site's own is the site's

    def test_a_page_only_mail_is_read_as_its_text(self):
        page = f"<html><head><style>.a{{width:600px}}</style></head><body><p>Your sign-in code</p><b>{MAILED}</b></body></html>"
        door, box = self.door({7: (NOW + 20, mail(f"no-reply@{HOST}", "Sign in", page=page))})
        self.assertEqual(door.take(), MAILED)

    def test_the_sites_www_is_dropped_and_a_host_that_is_none_is_refused(self):
        door, box = self.door({7: (NOW + 20, SITE_MAIL)}, host=f"www.{HOST}")
        self.assertEqual(door.take(), MAILED)
        for host in ("", "localhost", 'x" OR ALL "y.com', "a b.com"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                mailbox_door(ADDRESS, SECRET, host, connect=FakeBox({}), now=lambda: NOW)

    def test_a_mailbox_that_fails_is_no_code_yet_and_says_nothing(self):
        for fail in ("connect", "login", "dropped", "select"):
            with self.subTest(fail=fail):
                door, box = self.door({7: (NOW + 20, SITE_MAIL)}, fail=fail)
                said = io.StringIO()
                with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                    self.assertIsNone(door.take())
                    door.close()
                self.assertEqual(said.getvalue(), "")
        # The next ask starts again from a new connection, and can still find the code.
        for fail in ("connect", "dropped", "select"):
            with self.subTest(again_after=fail):
                door, box = self.door({7: (NOW + 20, SITE_MAIL)}, fail=fail)
                self.assertIsNone(door.take())
                box.fail = ""
                self.assertEqual(door.take(), MAILED)

    def test_a_login_the_mailbox_refuses_is_never_sent_again(self):
        # The welcome asks about 36 times: a wrong password must not go out each time.
        door, box = self.door({7: (NOW + 20, SITE_MAIL)}, fail="login")
        for _ in range(36):
            self.assertIsNone(door.take())
        self.assertEqual([call[0] for call in box.calls], ["connect", "login"])
        self.assertEqual(box.logged_out, 1)

    def test_the_welcomes_code_step_takes_the_door_as_it_takes_the_apps(self):
        class Page:
            waits = 0

            def wait_for_timeout(self, ms):
                Page.waits += 1

        box = FakeBox({})
        door = mailbox_door(ADDRESS, SECRET, HOST, connect=box, now=lambda: NOW)
        late = iter([None, None, MAILED])
        slow = CodeDoor(want=door.want, take=lambda: next(late) and door.take(), close=door.close)
        box.mails = {7: (NOW + 20, SITE_MAIL)}
        self.assertEqual(_given_code(Page(), slow), MAILED)  # asked until the mail has come
        self.assertEqual(Page.waits, 2)
        self.assertEqual(box.logged_out, 1)  # the code step closed the mailbox


class NothingKeptTest(unittest.TestCase):
    def test_the_module_prints_logs_and_writes_nothing(self):
        tree = ast.parse(Path(code_mail.__file__).read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {name.name for name in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
        # No worker, no gateway, no backend, no model, no logging and no file: only these.
        self.assertEqual(
            imported,
            {"__future__", "email", "email.header", "email.utils", "html", "imaplib", "re", "time", "typing",
             "persona.signin"},
        )  # fmt: skip
        called = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertFalse(called & {"print", "open", "exec", "eval"})
        # Read-only by construction: the only commands sent are a search and a fetch that
        # leaves the mail unread.
        words = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        self.assertEqual(words & {"SEARCH", "FETCH", "STORE", "EXPUNGE", "COPY", "APPEND"}, {"SEARCH", "FETCH"})
        self.assertIn("(INTERNALDATE BODY.PEEK[])", words)


if __name__ == "__main__":
    unittest.main()
