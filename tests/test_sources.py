"""Asking the backend to read a source, with fakes. No network."""

import contextlib
import importlib.util
import io
import json
import unittest
from pathlib import Path

import httpx

from persona import sources
from persona.config import Config
from persona.sources import SOURCES, SourceRead, SourceReadError, function_url, read_source

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
USER = "11111111-1111-1111-1111-111111111111"
READ = "22222222-2222-2222-2222-222222222222"
TOKEN = "made-up-ingest-token"
URL = "https://backend.example/functions/v1/google"
CONFIG = Config("made-up-key", "made-up-key", "https://backend.example/functions/v1/ingest", TOKEN)
WINDOW = {"from": "2025-12-15T20:00:00.000Z", "to": "2027-02-13T20:00:00.000Z"}
DONE = {"kept": 412, **WINDOW, "cut_short": False, "next": None}
CALENDAR, GMAIL = SOURCES["google_calendar"], SOURCES["gmail"]
# Nothing of a row, and nothing the provider or the function said, may be passed on.
MARKER = "SECRET-EVENT-TITLE ya29.made-up-access-token"


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = load_script("read_source")


def page(kept: int, cursor: str | None, **more) -> tuple[int, str]:
    return 200, json.dumps({"read_id": READ, "kept": kept, **WINDOW, "cut_short": False, "next": cursor, **more})


class Asked(unittest.TestCase):
    """A stand-in for the backend: it answers each call with the next reply in line."""

    def setUp(self):
        self.calls: list[tuple] = []
        self.replies: list = [(200, json.dumps(DONE))]
        self.slept: list[float] = []

    def post(self, url, token, body):
        self.calls.append((url, token, body))
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def read(self, source=CALENDAR, **more) -> SourceRead:
        return read_source(source, URL, TOKEN, USER, post=self.post, sleep=self.slept.append, **more)

    def fails(self, source=CALENDAR) -> SourceReadError:
        with self.assertRaises(SourceReadError) as caught:
            self.read(source)
        self.assertNotIn("SECRET", str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))
        return caught.exception


class OneCallTest(Asked):
    def test_a_function_sits_beside_ingest(self):
        for ingest in (CONFIG.ingest_url, CONFIG.ingest_url + "/", "  " + CONFIG.ingest_url + "?x=1#y "):
            self.assertEqual(function_url(ingest, "google"), URL)
        self.assertEqual(function_url(CONFIG.ingest_url, "plaid"), "https://backend.example/functions/v1/plaid")

    def test_every_source_names_its_provider_its_function_and_what_it_counts(self):
        self.assertEqual(sorted(SOURCES), ["gmail", "google_calendar"])
        for name, source in SOURCES.items():
            self.assertEqual(source.name, name)
            for value in (source.provider, source.function, source.op, source.counted, source.what, source.not_given, source.not_kept):
                self.assertTrue(value and isinstance(value, str), name)
        self.assertEqual((CALENDAR.op, GMAIL.op), ("read_calendar", "read_mail"))
        # The calendar is one call and is never asked for twice. A page of mail may be.
        self.assertEqual((CALENDAR.pauses, GMAIL.pauses), ((), (2, 10, 30)))

    def test_a_calendar_is_asked_for_once_and_answers_with_counts(self):
        self.assertEqual(self.read(), SourceRead(412, WINDOW["from"], WINDOW["to"], False, 1))
        self.assertEqual(self.calls, [(URL, TOKEN, {"op": "read_calendar", "user_id": USER})])
        self.replies = [(200, json.dumps({**DONE, "kept": 0, "cut_short": True, "title": MARKER}))]
        self.assertEqual(self.read(), SourceRead(0, WINDOW["from"], WINDOW["to"], True, 1))

    def test_a_refusal_is_told_in_fixed_words_and_never_tried_again(self):
        for status, body, said in (
            (409, {"error": "not_connected"}, "Google is not connected for this user."),
            (409, {"error": "needs_sign_in"}, "Google no longer accepts Persona's access. The user has to connect again."),
            (409, {"error": "calendar_not_granted"}, "The user did not let Persona read the calendar."),
            (409, {"error": "mail_not_granted"}, "the calendar was not read"),  # another source's word
            (502, {"error": "Google did not give the calendar"}, "the calendar was not read"),
            (502, {"error": f"something else {MARKER}"}, "the calendar was not read"),
            (401, {"error": "invalid token"}, "the calendar was not read"),
            (500, MARKER, "the calendar was not read"),
            (409, {"error": ["not_connected"]}, "the calendar was not read"),
        ):
            with self.subTest(status=status, body=body):
                self.setUp()
                self.replies = [(status, body if isinstance(body, str) else json.dumps(body))]
                error = self.fails()
                self.assertEqual((error.status, error.reason, error.kept), (status, said, None))
                self.assertEqual((len(self.calls), self.slept), (1, []))  # a failed calendar read is not sent again

    def test_a_connection_that_fails_is_told_without_its_details(self):
        for failure in (httpx.ConnectError(f"could not reach {URL} with {TOKEN}"), httpx.ConnectTimeout("x"), httpx.InvalidURL("x")):
            self.setUp()
            self.replies = [failure]
            error = self.fails()
            self.assertEqual((error.status, error.reason, error.unknown), (0, f"the connection failed ({type(failure).__name__})", False))
            self.assertEqual(len(self.calls), 1)

    def test_a_request_that_went_out_and_got_no_answer_may_have_been_kept(self):
        """The function goes on after the caller gave up: the read is not known to have failed."""
        for failure in (httpx.ReadTimeout(f"slow {TOKEN}"), httpx.ReadError("cut"), httpx.RemoteProtocolError("closed"), httpx.WriteTimeout("x")):
            self.setUp()
            self.replies = [failure]
            error = self.fails()
            self.assertEqual((error.status, error.reason, error.unknown), (0, f"no answer came ({type(failure).__name__})", True))
            self.assertEqual(len(self.calls), 1)  # and the calendar is not asked for again

    def test_a_failure_of_the_backend_that_is_not_the_functions_own_word_may_have_come_after_the_read_was_kept(self):
        for status, body, unknown in (
            (502, {"error": "Google did not give the calendar"}, False),
            (502, {"error": "the calendar was not kept"}, False),
            (502, {"error": "the mail was not kept"}, True),  # not this source's word
            (502, {"error": "Bad Gateway"}, True),  # not the function speaking
            (502, "<html>Bad Gateway</html>", True),
            (500, {"error": "the google function failed"}, True),
            (504, {"error": "Gateway Timeout"}, True),
            (546, "", True),  # the platform ended the function
            (503, {"error": "Google is not set up for this function"}, True),
            (409, {"error": "not_connected"}, False),
            (400, {"error": "user_id must be a UUID"}, False),
            (401, {"error": "invalid token"}, False),
        ):
            with self.subTest(status=status, body=body):
                self.setUp()
                self.replies = [(status, body if isinstance(body, str) else json.dumps(body))]
                self.assertEqual(self.fails().unknown, unknown)
                self.assertEqual(len(self.calls), 1)

    def test_a_page_is_waited_for_longer_than_the_platform_lets_it_run(self):
        self.assertGreater(sources.READ_TIMEOUT_SECONDS, 150)
        seen = {}

        class Client:
            def __init__(self, **options):
                seen.update(options)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def post(self, url, json, headers):
                seen.update(url=url, json=json, headers=headers)
                return httpx.Response(200, text="{}")

        real, sources.httpx.Client = sources.httpx.Client, Client
        try:
            self.assertEqual(sources.http_post(URL, TOKEN, {"op": "read_calendar"}), (200, "{}"))
        finally:
            sources.httpx.Client = real
        self.assertEqual((seen["timeout"], seen["trust_env"]), (sources.READ_TIMEOUT_SECONDS, False))
        self.assertEqual(seen["headers"]["x-ingest-token"], TOKEN)

    def test_a_reply_that_is_no_count_of_a_read_is_not_taken_for_one(self):
        for body in (
            "not json", [], {}, {**DONE, "kept": "412"}, {**DONE, "kept": -1}, {**DONE, "kept": True},
            {**DONE, "kept": 1.5}, {**DONE, "from": None}, {**DONE, "to": 7}, {**DONE, "cut_short": "no"},
            {k: v for k, v in DONE.items() if k != "cut_short"}, {k: v for k, v in DONE.items() if k != "kept"},
            {**DONE, "events": 412, "kept": None}, {**DONE, "next": 7}, {**DONE, "next": ""}, {**DONE, "next": ["all:x"]},
            {**DONE, "next": "x" * (sources.CURSOR_LONGEST + 1)},
        ):  # fmt: skip
            with self.subTest(body=body):
                self.replies = [(200, body if isinstance(body, str) else json.dumps(body))]
                error = self.fails()
                self.assertEqual((error.status, error.reason), (200, "the reply holds no count of a read"))


class ManyPagesTest(Asked):
    def test_a_read_of_many_pages_hands_each_cursor_back_with_the_read_it_named(self):
        self.replies = [page(100, "all:t1"), page(180, "purchases:"), page(180, "reservations:"), page(175, None, cut_short=True)]
        seen: list[tuple] = []
        done = self.read(GMAIL, progress=lambda calls, kept: seen.append((calls, kept)))
        self.assertEqual(done, SourceRead(175, WINDOW["from"], WINDOW["to"], True, 4))
        first = {"op": "read_mail", "user_id": USER}
        self.assertEqual(
            [call[2] for call in self.calls],
            [first, {**first, "read_id": READ, "next": "all:t1"}, {**first, "read_id": READ, "next": "purchases:"},
             {**first, "read_id": READ, "next": "reservations:"}],
        )  # fmt: skip
        self.assertEqual(seen, [(1, 100), (2, 180), (3, 180)])
        self.assertEqual(self.slept, [])
        self.assertTrue(all(call[:2] == (URL, TOKEN) for call in self.calls))

    def test_a_page_that_failed_is_asked_for_again_as_it_was(self):
        for failure in (
            (502, json.dumps({"error": "Google did not give the mail"})),
            (502, json.dumps({"error": "the mail was not kept"})),
            (500, json.dumps({"error": "the google function failed"})),
            (546, ""),
            httpx.ReadTimeout("slow"),
            httpx.ConnectError("down"),
        ):
            with self.subTest(failure=failure):
                self.setUp()
                self.replies = [page(100, "all:t1"), failure, failure, page(200, "all:t2"), page(200, None)]
                self.assertEqual(self.read(GMAIL).kept, 200)
                bodies = [call[2] for call in self.calls]
                self.assertEqual(len(bodies), 5)
                self.assertEqual(bodies[1], bodies[2])
                self.assertEqual(bodies[2], bodies[3])
                self.assertEqual(bodies[3]["next"], "all:t1")
                self.assertEqual(self.slept, [2, 10])

    def test_a_page_that_keeps_failing_ends_the_read_and_says_how_far_it_came(self):
        self.replies = [page(100, "all:t1"), (502, json.dumps({"error": "Google did not give the mail"}))]
        error = self.fails(GMAIL)
        self.assertEqual((error.status, error.reason, error.unknown, error.kept), (502, "the mail was not read", False, 100))
        self.assertEqual((len(self.calls), self.slept), (5, [2, 10, 30]))  # one try and three more
        # Nothing was kept when the first page never came.
        self.setUp()
        self.replies = [httpx.ReadTimeout("slow")]
        error = self.fails(GMAIL)
        self.assertEqual((error.unknown, error.kept, len(self.calls)), (True, None, 4))

    def test_a_refusal_is_never_asked_for_again(self):
        for status, body, said in (
            (409, {"error": "read_replaced"}, "Another read of this user's mail began. This one stopped."),
            (409, {"error": "mail_not_granted"}, "The user did not let Persona read the mail."),
            (409, {"error": "needs_sign_in"}, "Google no longer accepts Persona's access. The user has to connect again."),
            (401, {"error": "invalid token"}, "the mail was not read"),
            (400, {"error": "next must be a cursor a reply named"}, "the mail was not read"),
        ):
            with self.subTest(status=status):
                self.setUp()
                self.replies = [page(100, "all:t1"), (status, json.dumps(body))]
                error = self.fails(GMAIL)
                self.assertEqual((error.status, error.reason, error.kept), (status, said, 100))
                self.assertEqual((len(self.calls), self.slept), (2, []))

    def test_a_next_page_needs_the_read_it_belongs_to(self):
        for read_id in (None, "", "one", 7, ["x"]):
            with self.subTest(read_id=read_id):
                self.setUp()
                self.replies = [page(100, "all:t1", read_id=read_id)]
                error = self.fails(GMAIL)
                self.assertEqual((error.reason, error.kept, len(self.calls)), ("the reply names a next page and no read", 100, 1))

    def test_a_read_that_never_ends_is_stopped(self):
        self.replies = [page(100, "all:again")]
        real, sources.MAX_CALLS = sources.MAX_CALLS, 7
        try:
            error = self.fails(GMAIL)
        finally:
            sources.MAX_CALLS = real
        self.assertEqual((error.reason, error.kept, len(self.calls)), ("the read did not come to an end", 100, 7))
        self.assertGreaterEqual(sources.MAX_CALLS, 600)  # 50,000 mails are 500 pages and the marks


class ScriptTest(unittest.TestCase):
    def run_script(self, argv, result, pages=()) -> tuple[int, list[str], list[tuple]]:
        printed: list[str] = []
        calls: list[tuple] = []

        def read(source, url, token, user_id, progress=None):
            calls.append((source.name, url, token, user_id))
            for at in pages:
                progress(*at)
            if isinstance(result, Exception):
                raise result
            return result

        code = script.main(argv, read=read, out=printed.append, config=CONFIG)
        return code, printed, calls

    def test_it_prints_how_much_was_kept_and_the_days_covered(self):
        done = SourceRead(412, WINDOW["from"], WINDOW["to"], False)
        code, printed, calls = self.run_script(["--source", "google_calendar", "--user", USER.upper()], done)
        self.assertEqual((code, printed), (0, ["Read of google_calendar: 412 events kept, 2025-12-15 to 2027-02-13"]))
        self.assertEqual(calls, [("google_calendar", URL, TOKEN, USER)])  # the id as a UUID is written, the endpoint beside ingest
        code, printed, calls = self.run_script(["--source", "gmail", "--user", USER], done)
        self.assertEqual((code, printed), (0, ["Read of gmail: 412 mails kept, 2025-12-15 to 2027-02-13"]))
        self.assertEqual(calls[0][0], "gmail")

    def test_a_long_read_says_how_far_it_is_now_and_then(self):
        done = SourceRead(4100, WINDOW["from"], WINDOW["to"], False, 44)
        pages = [(n, n * 100) for n in range(1, 42)]
        _, printed, _ = self.run_script(["--source", "gmail", "--user", USER], done, pages)
        self.assertEqual(printed, ["... 2000 mails kept so far", "... 4000 mails kept so far", "Read of gmail: 4100 mails kept, 2025-12-15 to 2027-02-13"])

    def test_it_says_when_a_read_was_cut_short_and_prints_no_moment_it_cannot_read(self):
        code, printed, _ = self.run_script(["--source", "gmail", "--user", USER], SourceRead(50000, f"x{MARKER}", "", True))
        self.assertEqual(code, 0)
        self.assertEqual(
            printed,
            ["Read of gmail: 50000 mails kept, unknown to unknown", "There is more than one read takes: some mails are missing."],
        )

    def test_a_read_that_was_refused_ends_with_1_and_says_why(self):
        refusal = SourceReadError(409, "Google is not connected for this user.")
        code, printed, _ = self.run_script(["--source", "google_calendar", "--user", USER], refusal)
        self.assertEqual(code, 1)
        self.assertEqual(printed, ["The google endpoint replied 409: Google is not connected for this user.", "Nothing was changed."])
        self.assertNotIn(TOKEN, "\n".join(printed))

    def test_a_read_with_no_answer_is_not_called_unchanged(self):
        lost = SourceReadError(0, "no answer came (ReadTimeout)", unknown=True)
        code, printed, calls = self.run_script(["--source", "google_calendar", "--user", USER], lost)
        self.assertEqual(code, 1)
        self.assertEqual(printed, ["The google endpoint replied 0: no answer came (ReadTimeout)", "It is not known whether the last page was kept."])
        self.assertEqual(len(calls), 1)

    def test_a_read_that_stopped_part_way_says_how_far_it_came(self):
        stopped = SourceReadError(502, "the mail was not read", kept=1200)
        code, printed, _ = self.run_script(["--source", "gmail", "--user", USER], stopped)
        self.assertEqual(code, 1)
        self.assertEqual(
            printed,
            ["The google endpoint replied 502: the mail was not read",
             "The read stopped part way: 1200 mails are kept so far, and it has not ended."],
        )  # fmt: skip
        lost = SourceReadError(0, "no answer came (ReadTimeout)", unknown=True, kept=300)
        _, printed, _ = self.run_script(["--source", "gmail", "--user", USER], lost)
        self.assertEqual(printed[1:], ["The read stopped part way: 300 mails are kept so far, and it has not ended.", "It is not known whether the last page was kept."])

    def test_a_user_that_is_no_uuid_or_a_source_that_is_not_one_is_refused_before_anything_is_sent(self):
        done = SourceRead(1, WINDOW["from"], WINDOW["to"], False)
        for argv in (
            ["--source", "gmail", "--user", "me"], ["--source", "gmail", "--user", ""], ["--source", "gmail"],
            ["--user", USER], ["--source", "everything", "--user", USER], ["--source", "", "--user", USER], [],
        ):  # fmt: skip
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
                self.run_script(argv, done)
            self.assertEqual(stopped.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
