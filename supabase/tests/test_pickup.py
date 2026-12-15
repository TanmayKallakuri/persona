"""Step V: work the app asks for and the claim that hands it out, tested against a
throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_pickup.py
"""

import json
import sys
import unittest
import uuid

import psycopg

from test_app_door import DSN, build_database, profile, test_dsn

NOTHING = {"work": None}


class Pickup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test left open

    # -- helpers ---------------------------------------------------------------------

    def one(self, query: str, *args, db=None):
        return (db or self.db).execute(query, args).fetchone()[0]

    def call(self, user: str, query: str, *args):
        """Run one query as the signed-in user, then go back to the owner."""
        self.db.execute("set local role authenticated")
        claims = json.dumps({"sub": user, "role": "authenticated"})
        self.db.execute("select set_config('request.jwt.claims', %s, true)", (claims,))
        try:
            return self.one(query, *args)
        finally:
            self.db.execute("reset role")

    def claim(self, db=None) -> dict:
        """One claim as the pipeline's own role."""
        db = db or self.db
        db.execute("set local role service_role")
        try:
            return self.one("select public.pickup_claim()", db=db)
        finally:
            db.execute("reset role")

    def new_user(self, db=None) -> str:
        user = str(uuid.uuid4())
        (db or self.db).execute("insert into auth.users (id) values (%s)", (user,))
        return user

    def signed_in(self, user: str, site: str) -> str:
        return self.one(
            "insert into public.account_connections (user_id, site, profile_name, status, signed_in_at)"
            " values (%s, %s, %s, 'signed_in', now()) returning id::text",
            user, site, profile(),
        )  # fmt: skip

    def asked(self, site: str = "shop-a", db=None) -> str:
        """A user who tapped Connect for the site."""
        db = db or self.db
        user = self.new_user(db)
        db.execute(
            "insert into public.account_connections (user_id, site, profile_name, signin_asked_at)"
            " values (%s, %s, %s, now())",
            (user, site, profile()),
        )
        return user

    def dreaming(self, claimed_minutes_ago: int | None = None) -> tuple[str, str]:
        """A user whose dream was opened from the app. Returns the user and the dream."""
        user = self.new_user()
        self.signed_in(user, "shop-a")
        self.call(user, "select public.app_start_dream()")
        dream = self.one("select id::text from public.dreams where user_id = %s", user)
        if claimed_minutes_ago is not None:
            self.db.execute(
                "update public.dreams set runner_claimed_at = now() - make_interval(mins => %s) where id = %s",
                (claimed_minutes_ago, dream),
            )
        return user, dream

    def job(self, dream: str, state: str, started_minutes_ago: int, finished_minutes_ago: int | None = None) -> str:
        return self.one(
            "insert into public.jobs (dream_id, seq, role, site, attempt, state, chosen_by, started_at, finished_at)"
            " values (%s, 1, 'site_mapper', 'shop-a', 1, %s, 'rule:test',"
            "         now() - make_interval(mins => %s), now() - make_interval(mins => %s)) returning id::text",
            dream, state, started_minutes_ago, finished_minutes_ago,
        )  # fmt: skip

    def status_of(self, user: str, site: str = "shop-a") -> str:
        state = self.call(user, "select public.app_state()")
        return next(entry["status"] for entry in state["sites"] if entry["site"] == site)

    def connection(self, user: str, site: str = "shop-a") -> tuple:
        return self.db.execute(
            "select status, signin_outcome, signin_asked_at is not null, signin_claimed_at is not null"
            " from public.account_connections where user_id = %s and site = %s",
            (user, site),
        ).fetchone()

    # -- who may claim -----------------------------------------------------------------

    def test_only_the_pipeline_may_claim(self):
        may = {
            role: self.one("select has_function_privilege(%s, 'public.pickup_claim()', 'execute')", role)
            for role in ("service_role", "authenticated", "anon")
        }
        self.assertEqual(may, {"service_role": True, "authenticated": False, "anon": False})
        user = self.new_user()
        for role in ("authenticated", "anon"):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute(f"set local role {role}")
                self.db.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": user}),))
                self.db.execute("select public.pickup_claim()")
            self.assertIn("permission denied", str(caught.exception))

    def test_nothing_waits_when_nobody_asked(self):
        self.assertEqual(self.claim(), NOTHING)

    # -- a sign-in ---------------------------------------------------------------------

    def test_connect_asks_for_a_sign_in_and_the_claim_hands_it_out_once(self):
        user = self.new_user()
        self.call(user, "select public.app_connect('shop-a')")
        self.assertEqual(self.connection(user), ("new", None, True, False))
        self.assertEqual(self.status_of(user), "new")
        self.assertEqual(self.claim(), {"work": {"kind": "welcome", "user_id": user, "site": "shop-a"}})
        self.assertEqual(self.connection(user), ("new", None, True, True))
        self.assertEqual(self.claim(), NOTHING)

    def test_a_second_tap_asks_for_no_second_pass(self):
        user = self.new_user()
        self.call(user, "select public.app_connect('shop-a')")
        first = self.one("select signin_asked_at from public.account_connections where user_id = %s", user)
        self.db.execute("update public.account_connections set signin_asked_at = %s - interval '1 minute'", (first,))
        self.call(user, "select public.app_connect('shop-a')")  # before the claim
        again = self.one("select signin_asked_at from public.account_connections where user_id = %s", user)
        self.assertEqual(again, self.one("select %s::timestamptz - interval '1 minute'", first))
        self.claim()
        self.call(user, "select public.app_connect('shop-a')")  # after the claim
        self.assertEqual(self.claim(), NOTHING)

    def test_a_connection_made_by_hand_is_not_handed_out_until_the_user_asks(self):
        user = self.new_user()
        self.db.execute("set local role service_role")
        self.one("select public.connection_open(%s, 'shop-a')", user)  # the welcome script's own call
        self.db.execute("reset role")
        self.assertEqual(self.claim(), NOTHING)
        self.assertEqual(self.status_of(user), "not_connected")  # so the app still offers Connect
        self.call(user, "select public.app_connect('shop-a')")
        self.assertEqual(self.status_of(user), "new")
        self.assertEqual(self.claim()["work"]["user_id"], user)

    def test_a_sign_in_that_ended_is_never_handed_out_again(self):
        for outcome, shown in (("signin_error", "signin_failed"), ("session_not_kept", "signin_failed"), ("signed_in", "signed_in")):
            with self.subTest(outcome=outcome):
                user = self.new_user()
                self.call(user, "select public.app_connect('shop-a')")
                self.claim()
                connection = self.one("select id from public.account_connections where user_id = %s", user)
                self.db.execute("select public.connection_signin(%s, gen_random_uuid(), %s)", (connection, outcome))
                self.assertEqual(self.status_of(user), shown)
                self.call(user, "select public.app_connect('shop-a')")  # a tap after the end
                self.assertEqual(self.claim(), NOTHING)

    def test_a_sign_in_that_was_asked_for_and_ended_before_any_claim_is_not_handed_out(self):
        user = self.new_user()
        self.call(user, "select public.app_connect('shop-a')")
        connection = self.one("select id from public.account_connections where user_id = %s", user)
        # A founder ran the welcome by hand for it, and it failed.
        self.db.execute("select public.connection_signin(%s, gen_random_uuid(), 'signin_error')", (connection,))
        self.assertEqual(self.connection(user), ("new", "signin_error", True, False))
        self.assertEqual(self.claim(), NOTHING)  # no second pass by code
        self.assertEqual(self.status_of(user), "signin_failed")

    def test_a_welcome_run_by_hand_that_failed_is_shown_as_failed_and_not_handed_out(self):
        user = self.new_user()
        self.db.execute("select public.connection_open(%s, 'shop-a')", (user,))
        connection = self.one("select id from public.account_connections where user_id = %s", user)
        self.db.execute("select public.connection_signin(%s, gen_random_uuid(), 'signin_error')", (connection,))
        self.assertEqual(self.status_of(user), "signin_failed")
        self.call(user, "select public.app_connect('shop-a')")
        self.assertEqual(self.connection(user), ("new", "signin_error", False, False))
        self.assertEqual(self.claim(), NOTHING)

    def test_a_site_that_is_stopped_for_the_user_or_no_longer_approved_is_not_handed_out(self):
        user = self.asked()
        self.db.execute("insert into public.site_stops (user_id, site, reason_code) values (%s, 'shop-a', 'captcha')", (user,))
        self.assertEqual(self.claim(), NOTHING)
        self.db.execute("update public.site_stops set cleared_at = now(), cleared_by = 'test' where user_id = %s", (user,))
        with self.db.transaction(force_rollback=True):
            self.db.execute("update public.site_registry set hosts_approved_at = null where site = 'shop-a'")
            self.assertEqual(self.claim(), NOTHING)
        with self.db.transaction(force_rollback=True):
            self.db.execute("update public.site_registry set approved_at = null where site = 'shop-a'")
            self.assertEqual(self.claim(), NOTHING)
        self.assertEqual(self.claim()["work"]["user_id"], user)

    def test_the_oldest_sign_in_goes_first(self):
        late, early = self.asked(), self.asked("shop-b")
        self.db.execute(
            "update public.account_connections set signin_asked_at = now() - interval '5 minutes' where user_id = %s",
            (early,),
        )
        self.assertEqual([self.claim()["work"]["user_id"] for _ in range(2)], [early, late])
        self.assertEqual(self.claim(), NOTHING)

    def test_a_claimed_sign_in_with_no_outcome_is_closed_after_15_minutes_and_not_before(self):
        user = self.asked()
        self.claim()
        self.db.execute("update public.account_connections set signin_claimed_at = now() - interval '14 minutes' where user_id = %s", (user,))
        self.assertEqual(self.claim(), NOTHING)
        self.assertEqual(self.connection(user), ("new", None, True, True))
        self.assertEqual(self.status_of(user), "new")
        self.db.execute("update public.account_connections set signin_claimed_at = now() - interval '16 minutes' where user_id = %s", (user,))
        self.assertEqual(self.claim(), NOTHING)  # closed, and not run again
        self.assertEqual(self.connection(user), ("new", "process_ended", True, True))
        self.assertEqual(self.status_of(user), "signin_failed")
        self.assertEqual(self.claim(), NOTHING)

    def test_a_sign_in_that_was_recorded_is_not_closed_as_lost(self):
        user = self.asked()
        self.claim()
        self.db.execute(
            "update public.account_connections set signin_claimed_at = now() - interval '2 hours',"
            " signin_outcome = 'signin_error' where user_id = %s",
            (user,),
        )
        kept = self.asked("shop-b")
        self.claim()
        self.db.execute(
            "update public.account_connections set signin_claimed_at = now() - interval '2 hours',"
            " signin_outcome = 'signed_in', status = 'signed_in' where user_id = %s",
            (kept,),
        )
        # A connection that is past new is never touched, whatever else it holds.
        older = self.new_user()
        for site, status in (("shop-a", "signed_in"), ("shop-b", "needs_sign_in")):
            self.db.execute(
                "insert into public.account_connections (user_id, site, profile_name, status, signin_asked_at, signin_claimed_at)"
                " values (%s, %s, %s, %s, now() - interval '3 hours', now() - interval '2 hours')",
                (older, site, profile(), status),
            )
        self.claim()
        self.assertEqual(self.connection(user)[:2], ("new", "signin_error"))
        self.assertEqual(self.connection(kept, "shop-b")[:2], ("signed_in", "signed_in"))
        self.assertEqual(self.connection(older)[:2], ("signed_in", None))
        self.assertEqual(self.connection(older, "shop-b")[:2], ("needs_sign_in", None))

    # -- a dream -----------------------------------------------------------------------

    def test_start_marks_the_dream_and_the_claim_hands_it_out_once(self):
        user, dream = self.dreaming()
        self.assertEqual(self.claim(), {"work": {"kind": "dream", "dream_id": dream, "user_id": user}})
        self.assertEqual(self.claim(), NOTHING)
        self.assertEqual(self.one("select status from public.dreams where id = %s", dream), "open")

    def test_a_dream_opened_by_hand_is_never_handed_out(self):
        user = self.new_user()
        self.signed_in(user, "shop-a")
        self.db.execute("set local role service_role")
        self.one("select public.dream_open(gen_random_uuid(), %s, array['shop-a'], 2)", user)
        self.db.execute("reset role")
        self.assertEqual(self.claim(), NOTHING)

    def test_a_dream_that_is_no_longer_open_is_not_handed_out(self):
        for status in ("finished", "stopped"):
            _, dream = self.dreaming()
            self.db.execute("update public.dreams set status = %s, finished_at = now() where id = %s", (status, dream))
        self.assertEqual(self.claim(), NOTHING)

    def test_a_sign_in_goes_before_a_dream_and_the_oldest_dream_goes_first(self):
        _, late = self.dreaming()
        _, early = self.dreaming()
        self.db.execute("update public.dreams set runner_asked_at = now() - interval '5 minutes' where id = %s", (early,))
        waiting = self.asked("shop-b")
        kinds = [self.claim()["work"] for _ in range(3)]
        self.assertEqual(kinds[0], {"kind": "welcome", "user_id": waiting, "site": "shop-b"})
        self.assertEqual([work["dream_id"] for work in kinds[1:]], [early, late])
        self.assertEqual(self.claim(), NOTHING)

    def test_a_claimed_dream_with_an_hour_of_silence_is_stopped_and_its_running_job_abandoned(self):
        user, dream = self.dreaming(claimed_minutes_ago=180)
        job = self.job(dream, "running", started_minutes_ago=61)
        self.assertEqual(self.claim(), NOTHING)  # stopped, and not run again
        self.assertEqual(
            self.db.execute("select status, finished_at is not null from public.dreams where id = %s", (dream,)).fetchone(),
            ("stopped", True),
        )
        self.assertEqual(
            self.db.execute("select state, reason_code, finished_at is not null from public.jobs where id = %s", (job,)).fetchone(),
            ("abandoned", "process_ended", True),
        )
        self.assertEqual(self.call(user, "select public.app_state()")["dream"]["status"], "stopped")
        self.assertEqual(self.claim(), NOTHING)

    def test_a_claimed_dream_with_no_job_is_stopped_an_hour_after_the_claim(self):
        _, young = self.dreaming(claimed_minutes_ago=59)
        _, old = self.dreaming(claimed_minutes_ago=61)
        self.assertEqual(self.claim(), NOTHING)
        self.assertEqual(self.one("select status from public.dreams where id = %s", young), "open")
        self.assertEqual(self.one("select status from public.dreams where id = %s", old), "stopped")

    def test_a_dream_whose_job_started_or_ended_in_the_last_hour_is_left_alone(self):
        _, running = self.dreaming(claimed_minutes_ago=600)
        self.job(running, "running", started_minutes_ago=15)
        _, between = self.dreaming(claimed_minutes_ago=600)
        self.job(between, "done", started_minutes_ago=75, finished_minutes_ago=59)
        self.assertEqual(self.claim(), NOTHING)
        for dream in (running, between):
            self.assertEqual(self.one("select status from public.dreams where id = %s", dream), "open")
        self.assertEqual(self.one("select count(*) from public.jobs where state = 'abandoned'"), 0)

    def test_a_dream_nobody_claimed_is_never_stopped_by_the_claim(self):
        user = self.new_user()
        self.signed_in(user, "shop-a")
        by_hand = str(uuid.uuid4())
        self.db.execute(
            "insert into public.dreams (id, user_id, sites, max_jobs, created_at)"
            " values (%s, %s, array['shop-a'], 2, now() - interval '5 hours')",
            (by_hand, user),
        )
        self.job(by_hand, "running", started_minutes_ago=240)
        _, waiting = self.dreaming()
        self.db.execute(
            "update public.dreams set runner_asked_at = now() - interval '5 hours', created_at = now() - interval '5 hours'"
            " where id = %s",
            (waiting,),
        )
        self.assertEqual(self.claim()["work"]["dream_id"], waiting)  # old and unclaimed: handed out, not stopped
        self.assertEqual(self.one("select status from public.dreams where id = %s", by_hand), "open")
        self.assertEqual(self.one("select count(*) from public.jobs where state = 'abandoned'"), 0)

    # -- two pickups -------------------------------------------------------------------

    def test_two_pickups_at_once_never_get_the_same_work(self):
        first = self.asked()
        second = self.asked("shop-b")
        self.db.execute(
            "update public.account_connections set signin_asked_at = now() - interval '5 minutes' where user_id = %s",
            (first,),
        )
        self.db.commit()
        other = psycopg.connect(test_dsn())
        self.addCleanup(other.close)
        # A claim that waited for the other one's row would hang here: it has to skip it.
        other.execute("set lock_timeout = '3s'")
        other.commit()

        def forget():
            # A test that failed half way still holds its rows: let go of them first.
            self.db.rollback()
            other.rollback()
            with psycopg.connect(test_dsn(), autocommit=True) as db:
                db.execute("delete from auth.users where id = any(%s)", ([first, second],))

        self.addCleanup(forget)
        mine = self.claim()  # not committed yet: the row is locked
        theirs = self.claim(other)  # does not wait, and gets the next one
        self.assertEqual((mine["work"]["user_id"], theirs["work"]["user_id"]), (first, second))
        self.assertEqual(self.claim(other), NOTHING)  # the locked row is skipped, not handed out twice
        self.db.commit()
        other.commit()
        self.assertEqual(self.claim(), NOTHING)


if __name__ == "__main__":
    if not DSN:
        sys.exit("Set PERSONA_SQL_TEST_DSN to a throwaway Postgres server. See the top of this file.")
    unittest.main()
