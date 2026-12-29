"""The import of a viewing history. Every title here is made up."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from persona.collectors.history import (
    SKIP_EMPTY,
    SKIP_OLD,
    SKIP_SAME,
    SOURCES,
    HistoryError,
    build_events,
    read_dates,
    watched_title,
)
from persona.config import Config

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "import_history.py"
_spec = importlib.util.spec_from_file_location("import_history", SCRIPT_PATH)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

USER = "11111111-2222-4333-8444-555555555555"
NETFLIX = SOURCES["netflix"]
TODAY = date(2026, 12, 29)
FILE = """Title,Date
"Zorblat: Season 2: Chapter One: The Quib","12/28/26"
"Zorblat: Season 2: Chapter Two","12/27/26"
"Quibblex","12/13/26"
"Zorblat: Season 1: The End","11/30/26"
"Quibblex","1/2/20"
"""


def rows(*pairs) -> list[dict]:
    return [{"Title": title, "Date": day} for title, day in pairs]


class CollectorTest(unittest.TestCase):
    def test_a_season_in_a_month_is_one_event_with_nothing_but_its_name(self):
        events, skipped = build_events(
            rows(("Zorblat: Season 2: Chapter One: The Quib", "12/28/26"), ("Zorblat: Season 2: Chapter Two", "12/27/26"),
                 ("Zorblat: Season 2: Chapter Two", "11/30/26"), ("Quibblex", "12/13/26")), NETFLIX, TODAY)  # fmt: skip
        self.assertEqual(
            [(e["occurred_at"], e["payload"]) for e in events],
            [("2026-11-01T00:00:00Z", {"name": "watched on Netflix: Zorblat: Season 2"}),
             ("2026-12-01T00:00:00Z", {"name": "watched on Netflix: Quibblex"}),
             ("2026-12-01T00:00:00Z", {"name": "watched on Netflix: Zorblat: Season 2"})],
        )  # fmt: skip
        self.assertEqual({(e["collector"], e["type"]) for e in events}, {("export", "viewed")})
        self.assertEqual(len({e["item_ref"] for e in events}), 3)
        self.assertEqual(skipped, {SKIP_EMPTY: 0, SKIP_OLD: 0, SKIP_SAME: 1})

    def test_a_newer_file_gives_the_same_events_for_what_it_shares(self):
        old = rows(("Zorblat: Season 2: One", "12/3/26"), ("Quibblex", "12/13/26"))
        # The title was watched again, and an episode was added.
        new = rows(("Zorblat: Season 2: Two", "12/28/26"), ("Zorblat: Season 2: One", "12/20/26"), ("Quibblex", "12/13/26"))
        self.assertEqual(build_events(old, NETFLIX, TODAY)[0], build_events(new, NETFLIX, TODAY)[0])

    def test_the_name_of_a_title(self):
        for title, name in (
            ("Quibblex", "Quibblex"),
            ("Quibblex: The Return", "Quibblex: The Return"),
            ("Zorblat: Season 1: One", "Zorblat: Season 1"),
            ("Zorblat: Temporada 3: Uno: Dos", "Zorblat: Temporada 3"),
            ("Star Zorb: Discovery: Season 4: One", "Star Zorb: Discovery: Season 4"),
            ("Zorblat: Limited Series: One", "Zorblat: Limited Series"),
        ):
            self.assertEqual(watched_title(title), name)

    def test_a_year_back_from_the_first_of_the_month(self):
        events, skipped = build_events(rows(("A", "12/1/25"), ("B", "11/30/25"), ("C", "12/29/26")), NETFLIX, TODAY)
        self.assertEqual([e["occurred_at"][:7] for e in events], ["2025-12", "2026-12"])
        self.assertEqual(skipped[SKIP_OLD], 1)

    def test_a_row_with_no_title_or_no_date_makes_no_event_and_no_failure(self):
        events, skipped = build_events(rows((" ", "12/28/26"), ("A", ""), (None, None)), NETFLIX, TODAY)
        self.assertEqual((events, skipped[SKIP_EMPTY]), ([], 3))

    def test_the_dates_are_read_in_the_one_order_that_fits_the_whole_file(self):
        want = [date(2026, 12, 28), date(2026, 3, 4)]
        for values in (["12/28/26", "3/4/26"], ["12/28/2026", "03/04/2026"], ["28/12/26", "4/3/26"],
                       ["28.12.2026", "4.3.2026"], ["2026-12-28", "2026-03-04"], ["28. 12. 26", "4. 3. 26"]):  # fmt: skip
            self.assertEqual(read_dates(values, TODAY), want, values)
        # Read as day and month the first of these would lie ahead.
        self.assertEqual(read_dates(["3/12/26"], date(2026, 6, 1)), [date(2026, 3, 12)])

    def test_dates_that_fit_no_order_or_two_stop_the_import(self):
        for values in (["12/28/26", "28/12/26"], ["yesterday"], ["1/1/40"], ["3/4/26"]):
            with self.assertRaises(HistoryError) as caught:
                read_dates(values, TODAY)
            self.assertNotIn(values[0], str(caught.exception))


class ScriptTest(unittest.TestCase):
    def run_script(self, text: str | bytes, *more: str, replies=None) -> tuple[int, str]:
        self.sent: list[dict] = []

        def send(url, token, body):
            self.sent.append(body)
            n = len(body["events"])
            return replies or (200, json.dumps({"received": n, "inserted": n, "duplicates": 0, "site_record": "proposed"}))

        class Now:
            @staticmethod
            def now(zone):
                return mock.Mock(date=lambda: TODAY)

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.csv"
            path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8-sig"))
            config = Config(**{**dict.fromkeys(Config.__dataclass_fields__), "ingest_url": "u", "ingest_token": "t"})
            with (
                mock.patch.object(script, "load_config", lambda: config),
                mock.patch.object(script, "datetime", Now),
                mock.patch.object(script.ingest, "send", send),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(out),
            ):
                code = script.main(["--source", "netflix", "--file", str(path), "--user", USER, *more])
        for word in ("Zorblat", "Quib", "12/28"):
            self.assertNotIn(word, out.getvalue())
        return code, out.getvalue()

    def test_a_dry_run_counts_and_sends_nothing(self):
        code, printed = self.run_script(FILE)
        self.assertEqual((code, self.sent), (0, []))
        self.assertIn("rows read: 5\nevents built: 3\nrows that made no event: 2\n", printed)
        self.assertIn("Dry run: nothing was stored.", printed)

    def test_send_stores_the_events_with_the_line_of_the_site(self):
        code, printed = self.run_script(FILE, "--send")
        self.assertEqual(code, 0)
        (body,) = self.sent
        self.assertEqual((body["site"], body["user_id"], len(body["events"])), ("netflix", USER, 3))
        # The row is a proposal: it names no address and no host, so no browser reads the site.
        self.assertEqual(body["site_record"], {"summary": NETFLIX.summary})
        self.assertIn("Totals: received 3, inserted 3, duplicates 0", printed)

    def test_a_long_history_goes_in_batches(self):
        many = "Title,Date\n" + "".join(f"Made up {n},12/28/26\n" for n in range(1100))
        self.assertEqual(self.run_script(many, "--send")[0], 0)
        self.assertEqual([len(body["events"]) for body in self.sent], [500, 500, 100])

    def test_a_file_that_is_not_the_history_is_refused(self):
        for text in ("Name,When\nZorblat,12/28/26\n", "", b"\xff\xfe\x00", "Title,Date\nZorblat,soon\n"):
            code, _ = self.run_script(text, "--send")
            self.assertEqual((code, self.sent), (1, []))

    def test_a_refusal_ends_the_import_with_1(self):
        code, printed = self.run_script(FILE, "--send", replies=(400, "no such user"))
        self.assertEqual(code, 1)
        self.assertIn("Ingest replied 400: no such user", printed)

    def test_a_file_that_is_not_there(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(script.main(["--source", "netflix", "--file", "/no/such/file.csv", "--user", USER]), 1)
        self.assertEqual(err.getvalue(), "The file could not be read.\n")


if __name__ == "__main__":
    unittest.main()
