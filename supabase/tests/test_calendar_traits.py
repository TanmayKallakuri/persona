"""Step AH: the traits counted from a user's calendar, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_calendar_traits.py
"""

import json
import unittest
import uuid

import psycopg

from test_app_door import build_database, test_dsn

LA = "America/Los_Angeles"


class CalendarTraits(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test did
        self.user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (self.user,))
        self.number = 0

    def event(self, start: str, minutes: int = 60, **more) -> None:
        """One event with a time, by its start in Los Angeles."""
        self.number += 1
        row = {
            "user_id": self.user, "google_sub": "1", "event_id": f"event{self.number}", "status": "confirmed",
            "all_day": False, "busy": True, "mine": False, "guests": 0, "kind": "default",
            "title": "A private title", "place": None, "series_id": None, **more,
        }  # fmt: skip
        names = ", ".join(row)
        self.db.execute(
            f"insert into public.google_calendar_events ({names}, starts_at, ends_at) values "
            f"({', '.join(['%s'] * len(row))}, %s::timestamp at time zone %s, "
            f"%s::timestamp at time zone %s + make_interval(mins => %s))",
            (*row.values(), start, LA, start, LA, minutes),
        )

    def compute(self, tz: str = LA) -> dict:
        self.db.execute("set local role service_role")
        made = self.db.execute("select public.traits_compute_calendar(%s, %s)", (self.user, tz)).fetchone()[0]
        self.db.execute("reset role")
        return made

    def traits(self) -> dict:
        rows = self.db.execute(
            "select name, value, kind, maker, confidence, evidence from public.traits where user_id = %s", (self.user,)
        ).fetchall()
        return {name: {"value": value, "kind": kind, "maker": maker, "confidence": confidence, "evidence": evidence} for name, value, kind, maker, confidence, evidence in rows}

    def a_week(self) -> None:
        # Monday 7 December 2026 to Saturday 12 December, by the clock in Los Angeles.
        self.event("2026-12-07 09:00", 30, series_id="standup", guests=4)
        self.event("2026-12-08 09:00", 30, series_id="standup", guests=4)
        self.event("2026-12-08 14:00", 60, guests=1, place="Room 4", mine=True)
        self.event("2026-12-09 09:00", 30, series_id="standup", guests=4)
        self.event("2026-12-09 18:30", 90, place="Gym", mine=True)
        self.event("2026-12-12 08:00", 120, mine=True)

    def test_too_few_events_make_no_trait(self):
        for start in ("2026-12-07 09:00", "2026-12-08 09:00", "2026-12-09 09:00", "2026-12-10 09:00"):
            self.event(start)
        self.assertEqual(self.compute(), {"maker": "sql:calendar_v1", "events": 4, "traits": 0})
        self.assertEqual(self.traits(), {})

    def test_three_traits_are_counted_from_the_events(self):
        self.a_week()
        self.assertEqual(self.compute(), {"maker": "sql:calendar_v1", "events": 6, "traits": 3})
        traits = self.traits()
        self.assertEqual(sorted(traits), ["calendar_hours", "calendar_load", "calendar_routine"])
        for trait in traits.values():
            self.assertEqual((trait["kind"], trait["maker"], trait["evidence"]), ("behaviour", "sql:calendar_v1", []))
            self.assertAlmostEqual(trait["confidence"], 0.12)
        self.assertEqual(traits["calendar_load"]["value"], {
            "events": 6, "first": "2026-12-07", "last": "2026-12-12", "weeks": 1, "weeks_with_an_event": 1,
            "events_a_week_median": 6.0, "event_hours_a_week_median": 6.0, "days_with_an_event": 4,
            "by_weekday": [1, 2, 2, 0, 0, 1, 0], "busiest_weekday": 2, "weekend_share": 0.167,
        })  # fmt: skip
        hours = traits["calendar_hours"]["value"]
        self.assertEqual(hours["by_hour"], [0] * 8 + [1, 3] + [0] * 4 + [1] + [0] * 3 + [1] + [0] * 5)
        self.assertEqual(
            {key: hours[key] for key in ("busiest_hour", "before_9_share", "from_9_to_17_share", "from_17_share", "typical_first_start", "typical_last_end")},
            {"busiest_hour": 9, "before_9_share": 0.167, "from_9_to_17_share": 0.667, "from_17_share": 0.167, "typical_first_start": "09:00", "typical_last_end": "12:30"},
        )  # fmt: skip
        self.assertEqual(traits["calendar_routine"]["value"], {
            "events": 6, "repeating_share": 0.5, "series": 1, "with_others_share": 0.667, "with_a_place_share": 0.333,
            "set_up_by_the_user_share": 0.5, "minutes_median": 45,
        })  # fmt: skip

    def test_no_title_and_no_place_is_in_a_trait(self):
        self.a_week()
        self.compute()
        stored = json.dumps([trait["value"] for trait in self.traits().values()])
        for hidden in ("A private title", "Room 4", "Gym", "standup"):
            self.assertNotIn(hidden, stored)

    def test_what_does_not_count(self):
        self.a_week()
        before = self.compute()
        self.event("2026-12-10 10:00", busy=False)  # declined, or marked free
        self.event("2026-12-10 10:30", my_answer="needsAction", guests=30)  # an invitation never answered
        self.event("2026-12-10 11:00", status="tentative")
        self.event("2026-12-10 12:00", kind="focusTime")
        self.event("2026-12-10 13:00", kind="outOfOffice")
        self.event("2036-01-01 09:00")  # not begun yet
        self.number += 1
        self.db.execute(
            "insert into public.google_calendar_events (user_id, google_sub, event_id, status, all_day, busy, mine, guests, start_date, end_date) "
            "values (%s, '1', 'whole-day', 'confirmed', true, true, true, 0, '2026-12-10', '2026-12-11')",
            (self.user,),
        )
        other = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (other,))
        mine, self.user = self.user, other
        self.event("2026-12-10 09:00")  # another user's
        self.user = mine
        self.assertEqual(self.compute(), before)

    def test_the_hours_follow_the_time_zone_asked_for(self):
        self.a_week()
        self.compute("UTC")
        hours = self.traits()["calendar_hours"]["value"]
        self.assertEqual((hours["busiest_hour"], hours["time_zone"]), (17, "UTC"))

    def test_the_last_end_is_read_from_the_clock_also_on_the_day_the_clocks_change(self):
        # 8 March 2026: the clocks in Los Angeles go from 02:00 to 03:00.
        for day in ("2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05"):
            self.event(f"{day} 09:00", 30)
        self.event("2026-03-08 01:30", 60)  # ends at 03:30 by the clock
        self.event("2026-03-07 23:00", 120)  # runs past midnight: its day ends at midnight
        self.compute()
        hours = self.traits()["calendar_hours"]["value"]
        self.assertEqual((hours["typical_first_start"], hours["typical_last_end"]), ("09:00", "09:30"))
        self.db.execute("delete from public.google_calendar_events where user_id = %s and starts_at < '2026-03-06'", (self.user,))
        for extra in ("2026-03-08 00:10", "2026-03-08 00:20", "2026-03-08 00:30"):
            self.event(extra, 5)
        self.compute()
        # Two days: the 7th ends at midnight (shown as 23:59), the 8th at 03:30.
        self.assertEqual(self.traits()["calendar_hours"]["value"]["typical_last_end"], "13:45")

    def test_the_traits_go_with_the_calendar(self):
        self.a_week()
        self.db.execute(
            "insert into public.google_connections (user_id, status, google_sub, scopes, token_secret) values (%s, 'connected', '1', %s::text[], gen_random_uuid())",
            (self.user, ["openid", "https://www.googleapis.com/auth/calendar.events.readonly"]),
        )
        self.db.execute("insert into public.traits (user_id, name, kind, maker, value, confidence) values (%s, 'buying_cadence', 'behaviour', 'sql:buying_v1', '{}', 1)", (self.user,))
        self.compute()
        self.assertEqual(self.one_count(), 4)
        # The user connects Google again without the calendar: the events go, and their traits with them.
        self.db.execute("update public.google_connections set scopes = %s::text[] where user_id = %s", (["openid"], self.user))
        self.assertEqual(
            self.db.execute("select array_agg(maker) from public.traits where user_id = %s", (self.user,)).fetchone()[0], ["sql:buying_v1"]
        )

    def test_a_yes_and_a_maybe_count(self):
        self.a_week()
        self.event("2026-12-10 10:00", my_answer="accepted")
        self.event("2026-12-10 11:00", my_answer="tentative")
        self.assertEqual(self.compute()["events"], 8)

    def test_a_week_with_nothing_on_is_a_week(self):
        self.a_week()
        for start in ("2026-11-16 09:00", "2026-11-17 09:00"):  # three weeks before, and two empty weeks between
            self.event(start)
        self.compute()
        load = self.traits()["calendar_load"]["value"]
        self.assertEqual((load["weeks"], load["weeks_with_an_event"], load["events_a_week_median"]), (4, 2, 1.0))

    def test_an_event_that_ends_thousands_of_years_on_breaks_nothing(self):
        self.a_week()
        self.number += 1
        self.db.execute(
            "insert into public.google_calendar_events (user_id, google_sub, event_id, status, all_day, busy, mine, guests, starts_at, ends_at) "
            "values (%s, '1', 'endless', 'confirmed', false, true, true, 0, '2026-12-10 09:00-08', '9999-12-31 00:00+00')",
            (self.user,),
        )
        self.assertEqual(self.compute()["events"], 7)
        self.assertEqual(self.traits()["calendar_routine"]["value"]["minutes_median"], 60)

    def test_a_second_count_takes_the_place_of_the_first(self):
        self.a_week()
        self.compute()
        self.event("2026-12-11 16:00")
        self.assertEqual(self.compute()["events"], 7)
        self.assertEqual(self.one_count(), 3)
        self.db.execute("delete from public.google_calendar_events where user_id = %s", (self.user,))
        self.assertEqual(self.compute()["traits"], 0)
        self.assertEqual(self.one_count(), 0)

    def one_count(self) -> int:
        return self.db.execute("select count(*) from public.traits where user_id = %s", (self.user,)).fetchone()[0]

    def test_a_publish_counts_the_calendar_with_the_rest(self):
        self.a_week()
        self.db.execute("set local role service_role")
        told = self.db.execute("select public.persona_publish(%s, %s, 'model:test-model', 1, '[]'::jsonb)", (self.user, LA)).fetchone()[0]
        self.db.execute("reset role")
        self.assertEqual((told["counted"], told["calendar_events"]), (3, 6))
        self.assertEqual(self.one_count(), 3)

    def test_nobody_but_the_backend_counts(self):
        for role in ("anon", "authenticated"):
            for query in (f"select public.traits_compute_calendar('{self.user}', 'UTC')", f"select count(*) from public.persona_calendar('{self.user}', 'UTC')"):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=f"{role}: {query}"), self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query)


if __name__ == "__main__":
    unittest.main()
