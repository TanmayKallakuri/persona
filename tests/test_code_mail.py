"""A sign-in code a site mailed, found in the user's connected mail, with fakes. No network."""

import base64
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from persona import code_mail
from persona.code_mail import code_in, from_site, goes_by, mailed_code, sender_confirmed, shown
from persona.config import Config
from persona.mail import MailError
from persona.models import Model
from persona.spend import SpendCapReached

BEGAN = 1_800_000_000.0
CODE = "482913"
PAGE, SITE = "www.shop.example", "www.shop.example"
PASSED = "mx.google.com; dkim=pass header.i=@shop.example; spf=pass (google.com: domain of a@shop.example) smtp.mailfrom=a@shop.example; dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=shop.example"
BODY = f"<p>Hi Sam,</p><p>Your sign-in code is</p><h1>{CODE}</h1><p>It works for 10 minutes. See https://shop.example/help?t=SECRET</p>"
MODEL = Model("test-model", "tinfoil", 1.0, 2.0)


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def message(found="m1", html=BODY, subject="Your code", sender="Shop <no-reply@mail.shop.example>", results=PASSED, after=5.0) -> dict:
    headers = [("From", sender), ("Subject", subject), ("Authentication-Results", results)]
    return {
        "id": found, "internalDate": str(int((BEGAN + after) * 1000)),
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [{"name": name, "value": value} for name, value in headers],
            "parts": [{"mimeType": "text/html", "body": {"data": b64(html)}}],
        },
    }  # fmt: skip


class Guard:
    def __init__(self):
        self.calls, self.full = 0, False

    def call(self, model, make):
        if self.full:
            raise SpendCapReached("full")
        self.calls += 1
        return make()


class LookTest(unittest.TestCase):
    def setUp(self):
        self.mails: list[dict] = []
        self.asked: list[tuple] = []  # what was asked of Gmail
        self.read: list[str] = []  # what the model was shown
        self.says: object = CODE  # the code the model names, or what its call raises
        self.tokens = 0
        self.status = 200
        self.guard = Guard()
        self.look = mailed_code(self.token, SITE, self.guard, MODEL, self.model, get=self.get, now=lambda: BEGAN)

    def token(self) -> str:
        self.tokens += 1
        return "made-up-access"

    def get(self, access, path, params):
        self.asked.append((path, dict(params)))
        if self.status != 200:
            return self.status, {"error": CODE}
        if not path:
            return 200, {"messages": [{"id": each["id"]} for each in self.mails]}
        return 200, next(each for each in self.mails if f"/{each['id']}" == path)

    def model(self, model_id, messages, schema, name):
        self.read.append(messages[1]["content"])
        if isinstance(self.says, Exception):
            raise self.says
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({"code": self.says})))])

    def test_the_code_the_site_mailed_is_given_once(self):
        self.assertEqual((self.tokens, self.asked), (0, []))  # the mail is not touched before the page asks
        self.assertIsNone(self.look(PAGE))
        self.mails = [message()]
        self.assertEqual(self.look(PAGE), CODE)
        self.assertEqual(self.asked[0], ("", {"q": f"after:{int(BEGAN)}", "maxResults": "10", "fields": "messages(id)"}))
        self.mails = [message("m2"), message()]
        self.assertIsNone(self.look(PAGE))
        self.assertEqual((self.tokens, self.guard.calls), (1, 1))

    def test_the_model_is_shown_no_link_no_address_and_no_password(self):
        self.mails = [message(html=BODY + "<p>Your new password is</p><p>horsebattery9</p><p>Write to help@shop.example</p>")]
        self.assertEqual(self.look(PAGE), CODE)
        self.assertIn(CODE, self.read[0])
        for hidden in ("http", "SECRET", "horsebattery9", "password", "@"):
            self.assertNotIn(hidden, self.read[0])

    def test_a_mail_that_is_not_the_sites_or_came_before_is_never_shown_to_the_model(self):
        self.mails = [
            message("m1", after=-1),
            message("m2", sender="Phone <15550100@txt.voice.google.com>"),  # a text a phone forwarded
            message("m3", sender="no-reply@shop.example.evil.example"),
            message("m4", sender='"no-reply@shop.example" <x@evil.example>'),
            message("m5", results=PASSED.replace("dmarc=pass", "dmarc=fail")),
        ]
        self.assertIsNone(self.look(PAGE))
        self.mails = [message("m6", results=""), message("m7", html="<p>Someone signed in.</p>", subject="Hello")]
        self.assertIsNone(self.look(PAGE))
        self.assertEqual((self.read, self.guard.calls), ([], 0))

    def test_a_mail_service_that_goes_by_the_sites_name_counts_and_its_mail_has_to_be_confirmed_too(self):
        service = "Shop <store+123@t.service.example>"
        self.mails = [message(sender=service, results=PASSED.replace("dmarc=pass", "dmarc=fail"))]
        self.assertIsNone(self.look(PAGE))
        self.assertEqual(self.read, [])
        self.mails = [message("m2", sender=service)]
        self.assertEqual(self.look(PAGE), CODE)
        self.assertIn("Website: shop.example", self.read[0])  # so that the model can say that it is another's

    def test_of_a_mail_from_somebody_else_only_the_sender_is_asked_for_and_once(self):
        self.mails = [message(sender="Bank <no-reply@bank.example>")]
        self.assertIsNone(self.look(PAGE))
        self.assertIsNone(self.look(PAGE))
        opened = [params for path, params in self.asked if path]
        self.assertEqual([(each["format"], each["fields"]) for each in opened], [("metadata", "internalDate,payload/headers")])
        self.assertEqual(self.guard.calls, 0)

    def test_digits_the_mail_does_not_show_are_no_code(self):
        self.mails = [message()]
        for says in ("482914", "4829", None, 482913, "abcdef", ""):
            self.setUp()
            self.mails, self.says = [message()], says
            self.assertIsNone(self.look(PAGE), says)
            self.assertIsNone(self.look(PAGE), says)
            self.assertEqual(self.guard.calls, 1, says)  # a mail the model answered for is not shown again

    def test_a_mail_whose_code_has_letters_is_looked_in(self):
        self.mails, self.says = [message(html="<p>Hi Sam,</p><p>Here is the code</p><h1>K7F3Q</h1>")], "K7F3Q"
        self.assertEqual(self.look(PAGE), "K7F3Q")
        self.assertEqual(self.guard.calls, 1)

    def test_a_call_that_fails_is_made_again_and_never_more_than_four_times(self):
        self.mails, self.says = [message()], RuntimeError(CODE)
        for _ in range(8):
            self.assertIsNone(self.look(PAGE))
        self.assertEqual(self.guard.calls, 4)

    def test_a_full_days_cap_means_no_code(self):
        self.mails, self.guard.full = [message()], True
        self.assertIsNone(self.look(PAGE))
        self.assertEqual(self.read, [])

    def test_mail_that_is_not_connected_is_asked_for_once_and_a_dropped_line_again(self):
        for status, asks in ((404, 1), (0, 3)):
            token = mock.Mock(side_effect=MailError(status, "made-up"))
            look = mailed_code(token, SITE, self.guard, MODEL, self.model, get=self.get, now=lambda: BEGAN)
            self.assertEqual([look(PAGE) for _ in range(3)], [None] * 3)
            self.assertEqual(token.call_count, asks)

    def test_a_token_google_does_not_take_is_not_sent_again(self):
        self.status = 401
        self.assertEqual([self.look(PAGE) for _ in range(3)], [None] * 3)
        self.assertEqual(len(self.asked), 1)


class PartsTest(unittest.TestCase):
    def test_who_counts_as_the_site(self):
        hosts = ("www.amazon.com", "www.primevideo.com", "login.target.com")
        for domain in ("amazon.com", "mail.amazon.com", "primevideo.com", "target.com"):
            self.assertTrue(from_site(domain, hosts), domain)
        for domain in (None, "", "com", "notamazon.com", "amazon.com.evil.example", "oe.target.com"):
            self.assertFalse(from_site(domain, hosts), domain)

    def test_a_sender_goes_by_the_name_of_the_site_in_whole_words(self):
        for sender, site in (
            ("nordic <store+1@t.service.example>", "nordic.example"), ("Fashion Nova Support <a@b.example>", "fashionnova.example"),
            ('"H&M" <a@b.example>', "www.hm.example"), ("The Old-Shop <a@b.example>", "old-shop.example"),
        ):  # fmt: skip
            self.assertTrue(goes_by(sender, site), sender)
        for sender, site in (
            ("Motorola <a@b.example>", "ola.example"), ("Shop <a@b.example>", "shopping.example"), ("a@shop.example", "shop.example"),
            ('"no-reply@shop.example" <x@evil.example>', "shop.example"), ("", "shop.example"),
        ):  # fmt: skip
            self.assertFalse(goes_by(sender, site), sender)

    def test_only_gmails_own_note_confirms_a_sender(self):
        self.assertTrue(sender_confirmed(PASSED))
        for results in (
            "", "mx.google.com; spf=pass", PASSED.replace("mx.google.com", "mx.evil.example", 1),
            PASSED.replace("dmarc=pass", "dmarc=none"),
            'mx.google.com; spf=fail smtp.mailfrom="a; dmarc=pass"@evil.example; dmarc=fail header.from=shop.example',
            "mx.google.com; spf=fail (a; dmarc=pass) smtp.mailfrom=x",
        ):  # fmt: skip
            self.assertFalse(sender_confirmed(results), results)

    def test_a_code_counts_only_as_a_whole_number_of_the_mail(self):
        for text in ("Code: 482913.", "482 913 is your code", "4\n8\n2\n9\n1\n3", "Use 482-913"):
            self.assertEqual(code_in(text, "482 913"), CODE, text)
        for text in ("Order 1482913", "$482913", "4829134", "482913.50", "ref-482913", ""):
            self.assertIsNone(code_in(text, CODE), text)

    def test_a_code_of_capitals_and_digits_counts_as_the_mail_shows_it(self):
        for code, text in (("K7F3Q", "Your code:\nK7F3Q\nBye"), ("K7F3Q", "Use K7F3Q to sign in."), ("BDFGH", "Your code:\nBDFGH\nBye")):
            self.assertEqual(code_in(text, code), code, text)
        # A word in a sentence, a part of something longer, and what the mail writes otherwise.
        for code, text in (
            ("STEAM", "Your STEAM account"), ("K7F3Q", "Order AK7F3Q"), ("K7F3Q", "ref-K7F3Q"), ("K7F3Q", "k7f3q"),
            ("k7f3q", "K7F3Q"), ("K7F", "K7F"), ("K7F3Q", ""),
        ):  # fmt: skip
            self.assertIsNone(code_in(text, code), text)

    def test_a_one_time_password_is_a_code_and_the_line_below_a_password_is_kept_when_it_is_a_sentence(self):
        self.assertIn(CODE, shown("Hello", f"Your one-time password is {CODE}"))
        self.assertIn(CODE, shown("Hello", f"Never share your password.\nUse {CODE} to sign in"))
        self.assertNotIn("Hunter", shown("Hello", "Your password:\n\nHunter2x\nBye now"))

    def test_no_private_provider_means_no_mail_is_read(self):
        config = Config("made-up-key", "made-up-key", "https://backend.example/functions/v1/ingest", "made-up-token")
        self.assertIsNotNone(code_mail.for_welcome(config, "u", "https://www.shop.example/"))
        models = SimpleNamespace(provider_for=lambda role: SimpleNamespace(private=False))
        with mock.patch.object(code_mail, "load_models", lambda: models):
            self.assertIsNone(code_mail.for_welcome(config, "u", "https://www.shop.example/"))


if __name__ == "__main__":
    unittest.main()
