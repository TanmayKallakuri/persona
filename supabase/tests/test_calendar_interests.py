"""Step CB: what a person did, out of their calendar, as evidence. Against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_calendar_interests.py
"""

import json
import sys
import unittest
import uuid

import psycopg

from test_app_door import DSN, build_database, test_dsn

FROM, TO = "2026-01-01T00:00:00Z", "2027-02-01T00:00:00Z"
CALENDAR = "https://www.googleapis.com/auth/calendar.events.readonly"
MAKER, VERSION = "model:kimi-test", 3


def did(event_id: str, title: str | None = "Evening yoga", at: str = "2026-03-05T18:00:00Z", **changes) -> dict:
    """An event as the google function sends it, with a time and long begun."""
    return {
        "event_id": event_id, "status": "confirmed", "title": title, "place": "A private place", "all_day": False,
        "starts_at": at, "ends_at": at, "kind": "default", "busy": True, "mine": True, "guests": 2,
        "my_answer": "accepted", **changes,
    }  # fmt: skip


def whole_day(event_id: str, title: str, day: str, **changes) -> dict:
    return did(event_id, title, all_day=True, starts_at=None, ends_at=None, start_date=day, end_date=day, busy=False, **changes)


class CalendarInterests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()
        with psycopg.connect(test_dsn(), autocommit=True) as db:
            db.execute("insert into public.site_registry (site) values ('gmail') on conflict do nothing")  # made by the first receipt

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test did
        self.user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (self.user,))
        self.db.execute(
            "insert into public.google_connections (user_id, google_sub, scopes, token_secret) values (%s, '1', %s, gen_random_uuid())",
            (self.user, ["openid", CALENDAR]),
        )

    def one(self, query: str, *args):
        return self.db.execute(query, args).fetchone()[0]

    def pipeline(self, query: str, *args):
        """One call as the pipeline's own role."""
        self.db.execute("set local role service_role")
        found = self.one(query, *args)
        self.db.execute("reset role")
        return found

    def read(self, *events: dict, start: str = FROM, cut_short: bool = False) -> dict:
        secret = self.one("select token_secret::text from public.google_connections where user_id = %s", self.user)
        return self.pipeline(
            "select public.google_calendar_replace(%s, %s, %s, %s, %s::jsonb, %s)",
            self.user, secret, start, TO, json.dumps(events), cut_short,
        )  # fmt: skip

    def evidence(self) -> list[tuple[str, str]]:
        """The title and the day of each event of the line, by day."""
        return self.db.execute(
            "select payload->>'name', to_char(occurred_at at time zone 'UTC', 'YYYY-MM-DD') from public.events"
            " where user_id = %s and site = 'google_calendar' order by occurred_at, 1", (self.user,),
        ).fetchall()  # fmt: skip

    def items(self) -> list[dict]:
        return self.pipeline("select public.trait_inputs_page(%s, 'UTC', %s, %s, 0)", self.user, MAKER, VERSION)["items"]

    def label(self, *labels: tuple, maker: str = MAKER) -> None:
        given = [{"id": found, "state": "labelled" if subject else "sensitive", "subject": subject, "brand": None} for found, subject in labels]
        self.pipeline("select public.labels_store(%s, %s, %s, %s::jsonb)", self.user, maker, VERSION, json.dumps(given))

    def publish(self, name: str, ids: list[str]) -> dict:
        trait = {"kind": "interest", "name": f"interest:{name}", "value": {"calendar": len(ids)}, "confidence": 0.5, "evidence": ids}
        return self.pipeline("select public.persona_publish(%s, 'UTC', %s, %s, %s::jsonb)", self.user, MAKER, VERSION, json.dumps([trait]))

    def bought(self, name: str = "Yoga mat") -> str:
        return str(self.one(
            "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload)"
            " values (%s, 'gmail', 'email', 'purchased', '2026-03-01', %s, %s::jsonb) returning id",
            self.user, name, json.dumps({"name": name}),
        ))  # fmt: skip

    def test_a_read_makes_one_event_of_a_title_and_a_month(self):
        told = self.read(
            did("a1"), did("a2", at="2026-03-12T18:00:00Z"), did("a3", "  evening YOGA ", at="2026-03-19T18:00:00Z"),
            did("b", at="2026-04-02T18:00:00Z"), did("c", "Jazz night", at="2026-04-03T20:00:00Z"),
            whole_day("d", "Trip to the coast", "2026-05-01", my_answer=None),
        )  # fmt: skip
        self.assertEqual(told, {"events": 6})  # the pipeline is told what it was told before
        self.assertEqual(self.evidence(), [
            ("Evening yoga", "2026-03-05"), ("Evening yoga", "2026-04-02"), ("Jazz night", "2026-04-03"),
            ("Trip to the coast", "2026-05-01"),
        ])  # fmt: skip
        kept = self.db.execute(
            "select distinct collector, type, payload - 'name', merchant, raw_ref from public.events where user_id = %s", (self.user,)
        ).fetchall()
        self.assertEqual(kept, [("api", "booked", {}, None, None)], "the title and nothing else of an event")

    def test_only_what_the_person_did_is_an_event(self):
        self.read(
            did("future", "Next year", at="2099-01-01T10:00:00Z"), did("declined", "Said no", my_answer="declined", busy=False),
            did("open", "Not answered", my_answer="needsAction"), did("free", "Marked free", busy=False),
            did("focus", "Deep work", kind="focusTime"), did("place", "Office", kind="workingLocation"),
            did("maybe", "Maybe there", my_answer="tentative"), did("none", None), did("unsure", "Pencilled in", status="tentative"),
            did("mail", "Flight to Boston", kind="fromGmail", my_answer=None), whole_day("off", "Declined trip", "2026-03-01", my_answer="declined"),
        )  # fmt: skip
        self.assertEqual([title for title, _ in self.evidence()], ["Flight to Boston", "Maybe there"])

    def test_a_second_read_adds_only_what_is_new_and_takes_out_what_is_gone(self):
        self.read(did("a"), did("b", "Jazz night"), did("c", "Book club"))
        before = dict(self.db.execute("select payload->>'name', id::text from public.events where user_id = %s", (self.user,)).fetchall())
        # Book club was called off, and pottery is new.
        self.read(did("a"), did("b", "Jazz night"), did("d", "Pottery class"))
        after = dict(self.db.execute("select payload->>'name', id::text from public.events where user_id = %s", (self.user,)).fetchall())
        self.assertEqual(sorted(after), ["Evening yoga", "Jazz night", "Pottery class"])
        self.assertEqual({name: after[name] for name in ("Evening yoga", "Jazz night")}, {name: before[name] for name in ("Evening yoga", "Jazz night")})

    def test_what_left_the_window_stays_and_a_read_cut_short_takes_nothing_out(self):
        self.read(did("a", "Marathon", at="2026-01-10T09:00:00Z"), did("b"))
        self.read(did("b"), start="2026-02-01T00:00:00Z")
        self.assertEqual([title for title, _ in self.evidence()], ["Marathon", "Evening yoga"])
        self.read(start="2026-02-01T00:00:00Z", cut_short=True)
        self.assertEqual(len(self.evidence()), 2)

    def test_it_is_handed_out_as_calendar_with_its_month_and_no_part_of_the_week(self):
        mat = self.bought()
        self.read(did("a"))
        items = {item["kind"]: item for item in self.items()}
        self.assertEqual(sorted(items), ["calendar", "purchased"])
        self.assertEqual(items["purchased"]["id"], mat)
        found = items["calendar"]
        self.assertEqual((found["words"], found["month"], found["slot"], found["sitting"], found["label"]), ("Evening yoga", "2026-03", None, None, None))

    def test_one_interest_stands_on_a_purchase_and_on_what_the_person_did(self):
        mat = self.bought()
        self.read(did("a"), did("b", at="2026-04-02T18:00:00Z"))
        ids = [item["id"] for item in self.items()]
        self.label(*[(found, "yoga") for found in ids])
        told = self.publish("yoga", ids)
        self.assertEqual((told["stored"], told["purchases"], told["searches"]), (1, 1, 0), "a calendar event is no search and no purchase")
        self.assertIn(mat, ids)
        read = self.pipeline("select public.persona_read_scoped(%s)", self.user)
        (trait,) = [trait for trait in read["traits"] if trait["name"] == "interest:yoga"]
        self.assertEqual({item["site"] for item in trait["evidence"]}, {"gmail", "google_calendar"})

    def test_a_title_marked_sensitive_is_in_no_trait_for_any_model(self):
        self.read(did("a", "Doctor"), did("b"), did("c", at="2026-04-02T18:00:00Z"))
        ids = {item["words"] + item["month"]: item["id"] for item in self.items()}
        hidden = ids.pop("Doctor2026-03")
        self.label((hidden, None), maker="model:an-older-one")
        self.assertEqual({item["id"]: item["label"] for item in self.items()}[hidden], {"state": "sensitive", "subject": None, "brand": None})
        self.label((hidden, "health"), *[(found, "health") for found in ids.values()])
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.publish("health", [hidden, *ids.values()])
        self.assertIn("not one of this user's events", str(caught.exception))

    def test_it_goes_with_the_google_connection_and_so_do_the_traits_on_it(self):
        for ending in (
            "delete from public.google_connections where user_id = %s",
            "update public.google_connections set google_sub = '2' where user_id = %s",
            "update public.google_connections set scopes = '{openid}' where user_id = %s",
        ):
            with self.subTest(ending=ending), self.db.transaction(force_rollback=True):
                mat = self.bought()
                self.read(did("a"))
                self.label(*[(item["id"], "yoga") for item in self.items()])
                self.publish("yoga", [item["id"] for item in self.items()])
                self.db.execute(ending, (self.user,))
                self.assertEqual(self.evidence(), [])
                self.assertEqual(self.one("select count(*) from public.traits where user_id = %s and maker like 'model:%%'", self.user), 0)
                self.assertEqual(self.one("select count(*) from public.events where id = %s", mat), 1, "a purchase stays")
        # Connecting the same account again changes nothing.
        self.read(did("a"))
        self.db.execute("update public.google_connections set token_secret = gen_random_uuid(), scopes = scopes where user_id = %s", (self.user,))
        self.assertEqual(len(self.evidence()), 1)

    def test_deleting_the_account_takes_it_along(self):
        self.read(did("a"))
        self.db.execute("select set_config('request.jwt.claim.sub', %s, true)", (self.user,))
        self.assertEqual(self.one("select public.app_delete_everything()"), {"deleted": True})
        self.assertEqual(self.evidence(), [])

    def test_it_is_not_counted_as_kept_from_a_site(self):
        dream = str(uuid.uuid4())
        self.db.execute("insert into public.dreams (id, user_id, sites, max_jobs) values (%s, %s, '{}', 1)", (dream, self.user))
        self.read(did("a"))
        self.assertEqual(self.one("select public.dream_kept(%s)", dream)["site_items"], 0)
        self.assertEqual(self.one("select public.chat_context(%s)", self.user)["held"]["items_from_sites"], 0)

    def test_nobody_calls_the_two_new_functions_from_outside(self):
        for name in ("calendar_done(uuid)", "calendar_to_events(uuid,timestamptz,boolean)"):
            for role in ("anon", "authenticated", "service_role"):
                self.assertFalse(self.one("select has_function_privilege(%s, %s, 'execute')", role, f"public.{name}"), f"{role} {name}")

    def test_another_users_events_are_left_alone(self):
        self.read(did("a"))
        other, self.user = self.user, str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (self.user,))
        self.db.execute(
            "insert into public.google_connections (user_id, google_sub, scopes, token_secret) values (%s, '3', %s, gen_random_uuid())",
            (self.user, ["openid", CALENDAR]),
        )
        self.read(did("a", "Pottery class"))
        self.read()
        self.assertEqual(self.evidence(), [])
        self.user = other
        self.assertEqual(self.evidence(), [("Evening yoga", "2026-03-05")])


if __name__ == "__main__":
    if not DSN:
        sys.exit("Set PERSONA_SQL_TEST_DSN to a throwaway Postgres server first.")
    unittest.main()
