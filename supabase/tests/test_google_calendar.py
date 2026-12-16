"""Step AA: what is kept of a Google calendar, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_google_calendar.py
"""

import json
import sys
import unittest
import uuid
from pathlib import Path

import psycopg

from test_app_door import DSN, build_database, test_dsn

(MIGRATION,) = (Path(__file__).resolve().parent.parent / "migrations").glob("*step_aa_google_calendar.sql")
FROM, TO = "2026-01-01T00:00:00Z", "2027-02-01T00:00:00Z"
SUB = "1234567890"


def timed(event_id: str = "evt-1", **changes) -> dict:
    """An event with a time, as the google function sends it."""
    event = {
        "event_id": event_id, "series_id": None, "status": "confirmed", "title": "Coffee", "place": "Cafe Strada",
        "all_day": False, "starts_at": "2026-12-15T15:00:00-08:00", "ends_at": "2026-12-15T15:30:00-08:00",
        "start_date": None, "end_date": None, "time_zone": "America/Los_Angeles", "kind": "default",
        "busy": True, "mine": True, "guests": 1, "my_answer": "accepted",
        "made_at": "2026-12-01T10:00:00Z", "changed_at": "2026-12-02T10:00:00Z",
    }  # fmt: skip
    return {**event, **changes}


def whole_day(event_id: str = "day-1", **changes) -> dict:
    day = dict(
        all_day=True, starts_at=None, ends_at=None, start_date="2026-12-24", end_date="2026-12-26",
        title="Trip", place=None, busy=False, guests=0, my_answer=None,
    )  # fmt: skip
    return timed(event_id, **{**day, **changes})


class Calendar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test left open

    # -- helpers ---------------------------------------------------------------------

    def one(self, query: str, *args):
        return self.db.execute(query, args).fetchone()[0]

    def back_to_owner(self) -> None:
        if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
            self.db.execute("reset role")

    def connected(self, sub: str = SUB, status: str = "connected") -> str:
        """A user with a Google account in the given state."""
        user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        self.db.execute(
            "insert into public.google_connections (user_id, status, google_sub, scopes, token_secret)"
            " values (%s, %s, %s, array['openid'], gen_random_uuid())",
            (user, status, sub),
        )
        return user

    def read(self, user: str, events: object, start: str | None = FROM, end: str | None = TO, cut_short: bool | None = False) -> dict:
        """What the google function sends after one read, as the pipeline's own role."""
        self.db.execute("set local role service_role")
        try:
            return self.one(
                "select public.google_calendar_replace(%s, %s, %s, %s::jsonb, %s)",
                user, start, end, None if events is None else json.dumps(events), cut_short,
            )  # fmt: skip
        finally:
            self.back_to_owner()

    def refused(self, words: str, run, *args, **more) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            run(*args, **more)
        self.assertIn(words, str(caught.exception))

    def kept(self, user: str) -> list[str]:
        rows = self.db.execute(
            "select event_id from public.google_calendar_events where user_id = %s order by event_id", (user,)
        )
        return [row[0] for row in rows.fetchall()]

    def last_read(self, user: str) -> tuple | None:
        return self.db.execute(
            "select google_sub, events, cut_short, read_from = %s::timestamptz, read_to = %s::timestamptz"
            " from public.google_calendar_reads where user_id = %s",
            (FROM, TO, user),
        ).fetchone()

    # -- one read ----------------------------------------------------------------------

    def test_a_read_is_kept_with_the_account_it_came_from_and_what_it_covered(self):
        user = self.connected()
        self.assertEqual(self.read(user, [timed(), whole_day()]), {"events": 2})
        self.assertEqual(self.kept(user), ["day-1", "evt-1"])
        self.assertEqual(self.last_read(user), (SUB, 2, False, True, True))
        row = self.db.execute(
            "select google_sub, status, title, place, all_day, starts_at = %s::timestamptz, ends_at - starts_at,"
            " start_date, time_zone, kind, busy, mine, guests, my_answer, made_at is not null, changed_at is not null"
            " from public.google_calendar_events where user_id = %s and event_id = 'evt-1'",
            ("2026-12-15T23:00:00Z", user),
        ).fetchone()
        self.assertEqual(row[:6], (SUB, "confirmed", "Coffee", "Cafe Strada", False, True))
        self.assertEqual(row[6].total_seconds(), 1800)
        self.assertEqual(row[7:], (None, "America/Los_Angeles", "default", True, True, 1, "accepted", True, True))
        day = self.db.execute(
            "select all_day, start_date::text, end_date::text, starts_at, ends_at, busy, guests, my_answer"
            " from public.google_calendar_events where user_id = %s and event_id = 'day-1'",
            (user,),
        ).fetchone()
        self.assertEqual(day, (True, "2026-12-24", "2026-12-26", None, None, False, 0, None))

    def test_a_new_read_replaces_the_one_before_as_a_whole(self):
        user, other = self.connected(), self.connected("999")
        self.read(user, [timed("a"), timed("b"), whole_day("c")])
        self.read(other, [timed("a"), timed("z")])
        self.assertEqual(self.read(user, [timed("b", title="Moved"), timed("d")], cut_short=True), {"events": 2})
        self.assertEqual(self.kept(user), ["b", "d"])
        self.assertEqual(self.one("select title from public.google_calendar_events where user_id = %s and event_id = 'b'", user), "Moved")
        self.assertEqual(self.last_read(user), (SUB, 2, True, True, True))
        # Another user's calendar is not touched, also when it holds an event of the same id.
        self.assertEqual(self.kept(other), ["a", "z"])
        self.assertEqual(self.last_read(other)[:2], ("999", 2))
        # An empty calendar is a read too.
        self.assertEqual(self.read(user, []), {"events": 0})
        self.assertEqual((self.kept(user), self.last_read(user)[1]), ([], 0))

    def test_only_what_has_a_column_is_kept(self):
        """The function does not ask Google for a description or for who the guests are.
        Sent anyway, they have nowhere to go."""
        user = self.connected()
        extra = {"description": "SECRET-NOTES", "attendees": [{"email": "guest@example.com"}], "link": "https://meet.example/x"}
        self.read(user, [timed(**extra)])
        everything = self.one("select to_jsonb(e)::text from public.google_calendar_events e where user_id = %s", user)
        for hidden in ("SECRET-NOTES", "guest@example.com", "meet.example"):
            self.assertNotIn(hidden, everything)
        columns = self.db.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'public' and table_name = 'google_calendar_events' order by ordinal_position"
        ).fetchall()
        self.assertEqual(
            [column[0] for column in columns],
            ["user_id", "google_sub", "event_id", "series_id", "status", "title", "place", "all_day", "starts_at",
             "ends_at", "start_date", "end_date", "time_zone", "kind", "busy", "mine", "guests", "my_answer",
             "made_at", "changed_at", "read_at"],
        )  # fmt: skip

    def test_a_read_with_one_event_that_is_not_understood_keeps_nothing_of_it(self):
        user = self.connected()
        self.read(user, [timed("before")])
        long = "x" * 501
        for what, bad in (
            ("a cancelled event", timed(status="cancelled")),
            ("no id", timed(event_id=None)),
            ("no start", timed(starts_at=None)),
            ("an end before the start", timed(ends_at="2026-12-15T14:00:00-08:00")),
            ("a time and a date", timed(start_date="2026-12-15", end_date="2026-12-16")),
            ("a whole day with a time", whole_day(starts_at="2026-12-24T00:00:00Z", ends_at="2026-12-25T00:00:00Z")),
            ("a whole day that ends before it starts", whole_day(end_date="2026-12-23")),
            ("a title that is too long", timed(title=long)),
            ("an empty title", timed(title="")),
            ("a place that is too long", timed(place=long)),
            ("guests below zero", timed(guests=-1)),
            ("guests that are no number", timed(guests="many")),
            ("no word on whether it is busy", timed(busy=None)),
            ("no word on whose it is", timed(mine=None)),
            ("no word on whether it lasts all day", timed(all_day=None)),
            ("an answer Google does not give", timed(my_answer="maybe")),
            ("a time zone that is no name", timed(time_zone="America/Los Angeles; drop")),
            ("a kind that is no word", timed(kind="default; drop")),
            ("a start that is no time", timed(starts_at="tomorrow")),
            ("the same event twice", timed("twice")),
        ):
            events = [timed("good"), bad] if what != "the same event twice" else [bad, bad]
            with self.assertRaises(psycopg.Error, msg=what), self.db.transaction():
                self.read(user, events)
            # The read before is still what is kept.
            self.assertEqual((self.kept(user), self.last_read(user)[1]), (["before"], 1), what)

    def test_a_read_is_refused_without_a_window_a_list_or_a_connected_account(self):
        user = self.connected()
        self.refused("the read has no window", self.read, user, [], None, TO)
        self.refused("the read has no window", self.read, user, [], FROM, None)
        self.refused("the read has no window", self.read, user, [], TO, FROM)
        self.refused("the read has no window", self.read, user, [], FROM, FROM)
        for events in (None, {"event_id": "x"}, "events", 7):
            self.refused("events must be a list", self.read, user, events)
        self.refused("too many events for one read", self.read, user, [timed(f"e{n}") for n in range(10001)])
        self.assertIsNone(self.last_read(user))
        # No account, an account of nobody, and one Google no longer accepts.
        nobody = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (nobody,))
        for who in (nobody, str(uuid.uuid4()), None, self.connected(status="needs_sign_in")):
            self.refused("Google is not connected for this user", self.read, who, [timed()])
        self.assertEqual(self.one("select count(*) from public.google_calendar_events"), 0)
        # A read without the last word is one that was not cut short.
        self.read(user, [timed()], cut_short=None)
        self.assertEqual(self.last_read(user)[2], False)

    def test_the_account_is_the_connections_own_and_not_the_callers_to_name(self):
        user = self.connected("42")
        self.read(user, [timed(google_sub="666", user_id=str(uuid.uuid4()), read_at="2001-01-01T00:00:00Z")])
        row = self.db.execute(
            "select google_sub, user_id::text, read_at > now() - interval '1 minute' from public.google_calendar_events"
        ).fetchall()
        self.assertEqual(row, [("42", user, True)])

    # -- when the calendar goes ----------------------------------------------------------

    def test_the_calendar_goes_with_the_connection_and_with_another_account_in_its_place(self):
        gone, moved, same, other = self.connected(), self.connected(), self.connected(), self.connected()
        for user in (gone, moved, same, other):
            self.read(user, [timed(), whole_day()])
        self.db.execute("delete from public.google_connections where user_id = %s", (gone,))
        self.db.execute("update public.google_connections set google_sub = '555' where user_id = %s", (moved,))
        # The same account connected again, a status, a check: the calendar stays.
        self.db.execute(
            "update public.google_connections set google_sub = google_sub, status = 'needs_sign_in', checked_at = now(),"
            " token_secret = gen_random_uuid() where user_id = %s",
            (same,),
        )
        self.assertEqual([self.kept(gone), self.kept(moved)], [[], []])
        self.assertEqual([self.last_read(gone), self.last_read(moved)], [None, None])
        self.assertEqual([self.kept(same), self.kept(other)], [["day-1", "evt-1"]] * 2)
        self.assertEqual([self.last_read(same)[1], self.last_read(other)[1]], [2, 2])

    def test_the_calendar_goes_with_the_account(self):
        user, other = self.connected(), self.connected()
        self.read(user, [timed()])
        self.read(other, [timed()])
        self.db.execute("delete from auth.users where id = %s", (user,))
        self.assertEqual(self.one("select count(*) from public.google_calendar_events where user_id = %s", user), 0)
        self.assertEqual(self.one("select count(*) from public.google_calendar_reads where user_id = %s", user), 0)
        self.assertEqual(self.kept(other), ["evt-1"])
        # The rows are tied to the account itself, not only to its Google connection: an
        # event that was left behind with no connection still goes with the account.
        stray = self.connected()
        self.db.execute("alter table public.google_connections disable trigger google_calendar_forget")
        self.read(stray, [timed("left")])
        self.db.execute("delete from public.google_connections where user_id = %s", (stray,))
        self.db.execute("alter table public.google_connections enable trigger google_calendar_forget")
        self.assertEqual(self.kept(stray), ["left"])
        self.db.execute("delete from auth.users where id = %s", (stray,))
        self.assertEqual(self.one("select count(*) from public.google_calendar_events where event_id = 'left'"), 0)
        self.assertEqual(self.one("select count(*) from public.google_calendar_reads where user_id = %s", stray), 0)
        for table, columns, values in (
            ("google_calendar_events", "google_sub, event_id, status, all_day, starts_at, ends_at, busy, mine, guests",
             "'1', 'nobody', 'confirmed', false, now(), now(), true, true, 0"),
            ("google_calendar_reads", "google_sub, read_from, read_to, events", "'1', now() - interval '1 day', now(), 0"),
        ):  # fmt: skip
            with self.assertRaises(psycopg.errors.ForeignKeyViolation), self.db.transaction():
                self.db.execute(f"insert into public.{table} (user_id, {columns}) values (gen_random_uuid(), {values})")

    # -- who may do what ---------------------------------------------------------------

    def test_a_user_and_a_visitor_reach_neither_table_nor_the_function(self):
        user = self.connected()
        self.read(user, [timed()])
        for role in ("authenticated", "anon"):
            for query, door in (
                ("select count(*) from public.google_calendar_events", "table"),
                ("select count(*) from public.google_calendar_reads", "table"),
                ("delete from public.google_calendar_events", "table"),
                ("select public.google_calendar_replace(%s, now() - interval '1 day', now(), '[]'::jsonb)", "function"),
                ("select public.google_calendar_forget()", "function"),
            ):
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    claims = json.dumps({"sub": user, "role": role})
                    self.db.execute("select set_config('request.jwt.claims', %s, true)", (claims,))
                    self.db.execute(query, (user,) if "%s" in query else None)
                self.assertIn(f"permission denied for {door}", str(caught.exception), (role, query))
        self.assertEqual(self.kept(user), ["evt-1"])

    def test_the_pipeline_reads_what_is_kept_and_changes_it_only_through_a_read(self):
        user = self.connected()
        self.read(user, [timed()])
        self.db.execute("set local role service_role")
        self.assertEqual(self.one("select title from public.google_calendar_events where user_id = %s", user), "Coffee")
        self.back_to_owner()
        for query in (
            "update public.google_calendar_events set title = 'Changed' where user_id = %s",
            "update public.google_calendar_events set user_id = gen_random_uuid() where user_id = %s",
            "delete from public.google_calendar_reads where user_id = %s",
            "select public.google_calendar_forget()",
        ):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute("set local role service_role")
                self.db.execute(query, (user,) if "%s" in query else None)
            self.assertIn("permission denied", str(caught.exception), query)

    def test_both_tables_have_row_level_security_and_no_policy(self):
        rows = self.db.execute(
            "select c.relname, c.relrowsecurity, (select count(*) from pg_policy p where p.polrelid = c.oid)"
            " from pg_class c where c.oid in ('public.google_calendar_events'::regclass, 'public.google_calendar_reads'::regclass)"
            " order by 1"
        ).fetchall()
        self.assertEqual(rows, [("google_calendar_events", True, 0), ("google_calendar_reads", True, 0)])

    def test_the_migration_refuses_to_run_before_step_z(self):
        text = MIGRATION.read_text(encoding="utf-8")
        check = text[text.index("do $$") : text.index("$$;", text.index("do $$")) + 3]
        self.assertIn("public.google_connections", check)
        self.db.execute(check)  # step Z is there: nothing happens
        with self.db.transaction(force_rollback=True):
            self.db.execute("alter table public.google_connections rename to google_connections_gone")
            self.refused("apply the step Z migration (step_z_google) first", self.db.execute, check)
        statements = [line for line in text.splitlines() if line and not line.startswith("--")]
        self.assertEqual(statements[0], "do $$")


if __name__ == "__main__":
    if not DSN:
        sys.exit("Set PERSONA_SQL_TEST_DSN to a throwaway Postgres server. See the top of this file.")
    unittest.main()
