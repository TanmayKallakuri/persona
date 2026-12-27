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
from pathlib import Path

import psycopg

from test_app_door import DSN, build_database, profile, test_dsn

NOTHING = {"work": None}
SITES = ["shop-a", "shop-b"]  # the sites the pickup in these tests holds a login for


class Pickup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()
        with psycopg.connect(test_dsn(), autocommit=True) as db:
            # shop-a and shop-b are practice sites. shop-d is approved like them and is a
            # real site: the login saved for it is one person's own (step Y).
            db.execute("update public.site_registry set practice = true where site in ('shop-a', 'shop-b')")
            db.execute(
                """
                insert into public.site_registry
                  (site, approved_by, approved_at, read_addresses, allowed_hosts, hosts_approved_by, hosts_approved_at)
                values ('shop-d', 'test', now(), '["https://shop-d.invalid/orders"]', '["shop-d.invalid"]', 'test', now())
                """
            )

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test left open

    # -- helpers ---------------------------------------------------------------------

    def one(self, query: str, *args, db=None):
        return (db or self.db).execute(query, args).fetchone()[0]

    def back_to_owner(self, db=None) -> None:
        """Drop the role a helper took. After a refusal the transaction block is rolled
        back by whoever expected it, and the role goes with it."""
        db = db or self.db
        if db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
            db.execute("reset role")

    def call(self, user: str, query: str, *args):
        """Run one query as the signed-in user, then go back to the owner."""
        self.db.execute("set local role authenticated")
        claims = json.dumps({"sub": user, "role": "authenticated"})
        self.db.execute("select set_config('request.jwt.claims', %s, true)", (claims,))
        try:
            return self.one(query, *args)
        finally:
            self.back_to_owner()

    def claim(self, db=None, sites=SITES) -> dict:
        """One claim as the pipeline's own role, by a pickup that can sign in to `sites`.
        A sign-in comes with the name of its claim: it is kept in self.claim_name and left
        out of what is returned, so the tests that are not about it stay plain."""
        db = db or self.db
        db.execute("set local role service_role")
        try:
            reply = self.one("select public.pickup_claim(%s::text[])", sites, db=db)
        finally:
            self.back_to_owner(db)
        if reply.get("work") and reply["work"]["kind"] == "welcome":
            self.claim_name = reply["work"].pop("claim")
        return reply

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

    def google(self, user: str) -> None:
        """A connected Google account: without one no dream starts (step BD)."""
        self.db.execute(
            "insert into public.google_connections (user_id, google_sub, scopes, token_secret)"
            " values (%s, %s, array['openid'], vault.create_secret(%s, %s, 'test'))"
            " on conflict (user_id) do nothing",
            (user, str(uuid.uuid4().int)[:21], uuid.uuid4().hex * 2, "test-" + uuid.uuid4().hex),
        )

    def dreaming(self, claimed_minutes_ago: int | None = None) -> tuple[str, str]:
        """A user whose dream was opened from the app. Returns the user and the dream."""
        user = self.new_user()
        self.signed_in(user, "shop-a")
        self.google(user)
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

    def connection_id(self, user: str, site: str = "shop-a") -> str:
        return self.one("select id::text from public.account_connections where user_id = %s and site = %s", user, site)

    def start(self, user: str, site: str = "shop-a", claim: str | None = None) -> dict:
        """What a welcome sends before it types: the start mark, as the pipeline's own
        role. A pickup's welcome names its claim, and a founder's names none."""
        self.db.execute("set local role service_role")
        try:
            return self.one(
                "select public.connection_signin_started(%s, %s::uuid)", self.connection_id(user, site), claim
            )
        finally:
            self.back_to_owner()

    def start_refused(self, words: str, user: str, site: str = "shop-a", claim: str | None = None) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.start(user, site, claim)
        self.assertIn(words, str(caught.exception))

    def started(self, user: str, site: str = "shop-a") -> bool:
        return self.one(
            "select signin_started_at is not null from public.account_connections where user_id = %s and site = %s", user, site
        )

    def age(self, user: str, minutes: int, site: str = "shop-a") -> None:
        """Move the connection's claim and start that many minutes into the past."""
        self.db.execute(
            "update public.account_connections set signin_claimed_at = signin_claimed_at - make_interval(mins => %s),"
            " signin_started_at = signin_started_at - make_interval(mins => %s) where user_id = %s and site = %s",
            (minutes, minutes, user, site),
        )

    def status_of(self, user: str, site: str = "shop-a") -> str:
        state = self.call(user, "select public.app_state()")
        return next(entry["status"] for entry in state["sites"] if entry["site"] == site)

    def owns(self, user: str, site: str = "shop-d") -> None:
        """What a founder writes by hand: the login saved for the site is this user's."""
        self.db.execute(
            "insert into public.site_login_owners (site, user_id, added_by) values (%s, %s, 'test')", (site, user)
        )

    def sites_shown(self, user: str) -> list[str]:
        return [entry["site"] for entry in self.call(user, "select public.app_state()")["sites"]]

    def asked_by_hand(self, user: str, site: str = "shop-d") -> None:
        """A sign-in marked as asked for without the app, as if app_connect had let it through."""
        self.db.execute(
            "insert into public.account_connections (user_id, site, profile_name, signin_asked_at) values (%s, %s, %s, now())",
            (user, site, profile()),
        )

    def open_as_pipeline(self, user: str, site: str = "shop-d") -> dict:
        """What a welcome sends first, and again before it saves a session."""
        self.db.execute("set local role service_role")
        try:
            return self.one("select public.connection_open(%s, %s)", user, site)
        finally:
            self.back_to_owner()

    def status_in_database(self, user: str, site: str = "shop-d") -> str:
        return self.one("select status from public.account_connections where user_id = %s and site = %s", user, site)

    def connect_refused(self, user: str, site: str) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.call(user, "select public.app_connect(%s)", site)
        self.assertIn("not approved for a sign-in from the app", str(caught.exception))

    def connection(self, user: str, site: str = "shop-a") -> tuple:
        return self.db.execute(
            "select status, signin_outcome, signin_asked_at is not null, signin_claimed_at is not null"
            " from public.account_connections where user_id = %s and site = %s",
            (user, site),
        ).fetchone()

    # -- a mail is read once (step BN) --------------------------------------------------

    def test_the_mails_read_are_kept_by_id_for_the_user_and_known_to_every_model(self):
        user, other = self.new_user(), self.new_user()
        known = lambda who, maker: self.one("select public.mail_reads_known(%s, %s)", who, maker)["ids"]  # noqa: E731
        self.assertEqual(known(user, "model-a"), [])
        marked = self.one("select public.mail_reads_add(%s, %s, %s::jsonb)", user, "model-a", json.dumps(["m2", "m1", "m2"]))
        self.assertEqual(marked, {"marked": 2})
        self.assertEqual(known(user, "model-a"), ["m1", "m2"])
        # Another user has read nothing. Another model is told of the same mails.
        self.assertEqual((known(other, "model-a"), known(user, "model-b")), ([], ["m1", "m2"]))
        self.assertIs(self.one("select public.mail_reads_known(%s, %s)", other, "model-a")["every_model"], True)
        # Marking again changes nothing but the model named.
        self.one("select public.mail_reads_add(%s, %s, %s::jsonb)", user, "model-b", json.dumps(["m1"]))
        self.assertEqual((known(user, "model-a"), known(user, "model-b")), (["m1", "m2"], ["m1", "m2"]))
        self.assertEqual(self.one("select count(*) from public.mail_reads where user_id = %s", user), 2)
        # An id and nothing else: the table has no other column that could hold a mail's words.
        columns = self.db.execute(
            "select column_name from information_schema.columns where table_schema = 'public' and table_name = 'mail_reads' order by 1"
        ).fetchall()
        self.assertEqual([column for (column,) in columns], ["mail_id", "maker", "read_at", "user_id"])
        # The rows go with the user.
        self.db.execute("delete from auth.users where id = %s", (user,))
        self.assertEqual(self.one("select count(*) from public.mail_reads where user_id = %s", user), 0)

    def test_what_is_no_list_of_ids_is_refused_and_only_the_pipeline_may_ask(self):
        user = self.new_user()
        for ids, why in (
            ('"m1"', "ids must be a list"), ("null", "ids must be a list"), ("[1]", "every id must be text"),
            ('["has space"]', "mail_reads_mail_id"), (json.dumps(["m"] * 2001), "ids must be a list"),
        ):  # fmt: skip
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute("select public.mail_reads_add(%s, %s, %s::jsonb)", (user, "model-a", ids))
            self.assertIn(why, str(caught.exception), ids)
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.db.execute("select public.mail_reads_add(%s, %s, '[]'::jsonb)", (user, "a model"))  # nothing to insert: allowed
            self.db.execute("select public.mail_reads_add(%s, %s, '[\"m1\"]'::jsonb)", (user, "a model"))
        self.assertIn("mail_reads_maker", str(caught.exception))
        for signature in ("public.mail_reads_known(uuid, text)", "public.mail_reads_add(uuid, text, jsonb)"):
            may = {
                role: self.one("select has_function_privilege(%s, %s, 'execute')", role, signature)
                for role in ("service_role", "authenticated", "anon")
            }
            self.assertEqual(may, {"service_role": True, "authenticated": False, "anon": False}, signature)
        for role in ("authenticated", "anon"):
            self.assertFalse(self.one("select has_table_privilege(%s, 'public.mail_reads', 'select')", role))
        self.assertTrue(self.one("select relrowsecurity from pg_class where oid = 'public.mail_reads'::regclass"))

    # -- who may claim -----------------------------------------------------------------

    def test_only_the_pipeline_may_claim(self):
        may = {
            role: self.one("select has_function_privilege(%s, 'public.pickup_claim(text[])', 'execute')", role)
            for role in ("service_role", "authenticated", "anon")
        }
        self.assertEqual(may, {"service_role": True, "authenticated": False, "anon": False})
        for role in ("authenticated", "anon"):
            self.assertFalse(
                self.one(
                    "select has_function_privilege(%s, 'public.app_site_status(text, timestamptz, timestamptz, text)', 'execute')",
                    role,
                )
            )
            self.assertFalse(
                self.one(
                    "select has_function_privilege(%s, 'public.connection_signin_started(uuid, uuid)', 'execute')", role
                )
            )
        user = self.new_user()
        for role in ("authenticated", "anon"):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute(f"set local role {role}")
                self.db.execute("select set_config('request.jwt.claims', %s, true)", (json.dumps({"sub": user}),))
                self.db.execute("select public.pickup_claim(array['shop-a'])")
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
        self.assertEqual(self.status_of(user), "signin_retry")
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

    # -- which sign-ins a pickup is handed ----------------------------------------------

    def test_a_pickup_is_handed_sign_ins_only_for_the_sites_it_names(self):
        first = self.asked()
        second = self.asked("shop-b")
        self.db.execute(
            "update public.account_connections set signin_asked_at = now() - interval '5 minutes' where user_id = %s",
            (first,),
        )
        for none in (None, [], ["shop-c"], ["SHOP-A"], [None]):
            self.assertEqual(self.claim(sites=none), NOTHING, none)
        # The older one is on a site this pickup has no login for: it is passed over, not taken.
        self.assertEqual(self.claim(sites=["shop-b"])["work"], {"kind": "welcome", "user_id": second, "site": "shop-b"})
        self.assertEqual(self.connection(first), ("new", None, True, False))
        self.assertEqual(self.claim(sites=["shop-b"]), NOTHING)
        self.assertEqual(self.claim(sites=["shop-a"])["work"]["user_id"], first)

    def test_a_pickup_with_no_login_still_takes_dreams(self):
        waiting = self.asked()
        _, dream = self.dreaming()
        self.assertEqual(self.claim(sites=[])["work"]["dream_id"], dream)
        self.assertEqual(self.claim(sites=None), NOTHING)
        self.assertEqual(self.connection(waiting), ("new", None, True, False))

    # -- a real site: the saved login is one person's own ---------------------------------

    def test_with_nobody_named_no_one_is_signed_in_to_a_real_site(self):
        user = self.new_user()
        self.assertNotIn("shop-d", self.sites_shown(user))
        # The app cannot ask for a sign-in, and nothing is made by trying. The words are
        # the same as for a site that does not exist.
        self.connect_refused(user, "shop-d")
        self.connect_refused(user, "no-such-shop")
        self.assertEqual(self.one("select count(*) from public.account_connections where user_id = %s", user), 0)
        # And if one were asked for anyway, no pickup is handed it and no welcome starts.
        self.asked_by_hand(user)
        self.assertEqual(self.claim(sites=["shop-d", *SITES]), NOTHING)
        self.assertEqual(self.connection(user, "shop-d"), ("new", None, True, False))
        self.start_refused("not this user's", user, "shop-d")
        self.assertFalse(self.started(user, "shop-d"))
        # The shared login of a practice site is another matter.
        with self.db.transaction(force_rollback=True):
            self.db.execute("update public.site_registry set practice = true where site = 'shop-d'")
            self.assertEqual(self.claim(sites=["shop-d"])["work"]["user_id"], user)

    def test_a_real_site_is_not_shown_asked_for_or_handed_out_for_a_user_whose_login_it_is_not(self):
        user = self.new_user()
        self.owns(self.new_user())  # the login saved for shop-d is somebody else's
        self.owns(user, "shop-c")  # and being named for another real site changes nothing
        self.assertNotIn("shop-d", self.sites_shown(user))
        self.connect_refused(user, "shop-d")
        self.assertEqual(self.one("select count(*) from public.account_connections where user_id = %s", user), 0)
        self.asked_by_hand(user)
        self.assertEqual(self.claim(sites=["shop-d", *SITES]), NOTHING)
        self.assertEqual(self.connection(user, "shop-d"), ("new", None, True, False))
        self.start_refused("not this user's", user, "shop-d")
        self.assertFalse(self.started(user, "shop-d"))

    def test_the_user_whose_login_is_saved_connects_a_real_site_and_is_handed_the_sign_in(self):
        user = self.new_user()
        self.owns(user)
        self.assertEqual(self.status_of(user, "shop-d"), "not_connected")
        self.assertEqual(self.call(user, "select public.app_connect('shop-d')"), {"site": "shop-d", "status": "new"})
        self.assertEqual(self.claim(sites=SITES), NOTHING)  # a pickup without that login leaves it
        self.assertEqual(
            self.claim(sites=["shop-d"]), {"work": {"kind": "welcome", "user_id": user, "site": "shop-d"}}
        )
        self.assertEqual(self.start(user, "shop-d", self.claim_name)["claim"], self.claim_name)
        self.assertTrue(self.started(user, "shop-d"))

    def test_a_row_that_is_taken_away_stops_a_sign_in_that_was_asked_for(self):
        user = self.new_user()
        self.owns(user)
        self.call(user, "select public.app_connect('shop-d')")
        self.db.execute("delete from public.site_login_owners where site = 'shop-d'")
        self.assertEqual(self.claim(sites=["shop-d"]), NOTHING)
        self.assertEqual(self.connection(user, "shop-d"), ("new", None, True, False))
        self.assertNotIn("shop-d", self.sites_shown(user))

    def test_a_row_that_is_taken_away_stops_a_sign_in_that_was_handed_out(self):
        user = self.new_user()
        self.owns(user)
        self.call(user, "select public.app_connect('shop-d')")
        self.assertEqual(self.claim(sites=["shop-d"])["work"]["user_id"], user)
        self.db.execute("delete from public.site_login_owners where site = 'shop-d'")
        self.start_refused("not this user's", user, "shop-d", self.claim_name)
        self.assertFalse(self.started(user, "shop-d"))

    def test_a_row_that_names_another_user_moves_the_site_to_that_user(self):
        first, second = self.new_user(), self.new_user()
        self.owns(first)
        self.call(first, "select public.app_connect('shop-d')")
        self.db.execute("update public.site_login_owners set user_id = %s where site = 'shop-d'", (second,))
        self.assertEqual(self.claim(sites=["shop-d"]), NOTHING)
        self.start_refused("not this user's", first, "shop-d")
        self.assertNotIn("shop-d", self.sites_shown(first))
        self.assertEqual(self.call(second, "select public.app_connect('shop-d')")["status"], "new")
        self.assertEqual(self.claim(sites=["shop-d"])["work"]["user_id"], second)

    def test_a_welcome_run_by_hand_on_a_real_site_starts_for_the_owner_only(self):
        owner, other = self.new_user(), self.new_user()
        self.owns(owner)
        for user in (owner, other):
            self.db.execute(
                "insert into public.account_connections (user_id, site, profile_name) values (%s, 'shop-d', %s)",
                (user, profile()),
            )
        self.start_refused("not this user's", other, "shop-d")
        self.assertTrue(self.start(owner, "shop-d")["started"])
        self.assertEqual((self.started(owner, "shop-d"), self.started(other, "shop-d")), (True, False))

    def test_a_welcome_opens_a_connection_on_a_real_site_for_the_named_user_only(self):
        owner, other = self.new_user(), self.new_user()
        self.owns(owner)
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.open_as_pipeline(other)
        self.assertIn("not this user's", str(caught.exception))
        self.assertEqual(self.one("select count(*) from public.account_connections where user_id = %s", other), 0)
        self.assertEqual(self.open_as_pipeline(owner)["status"], "new")
        # The row goes while a welcome is at work: its last look before it saves a session
        # is refused, so no session is kept.
        self.db.execute("delete from public.site_login_owners where site = 'shop-d'")
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.open_as_pipeline(owner)
        self.assertIn("not this user's", str(caught.exception))
        # A practice site opens for anybody.
        self.assertEqual(self.open_as_pipeline(other, "shop-a")["status"], "new")

    def test_a_connection_of_a_user_the_row_does_not_name_is_no_longer_signed_in(self):
        early, first, second = self.new_user(), self.new_user(), self.new_user()
        self.signed_in(early, "shop-d")  # made before anybody was named
        self.owns(first)  # writing the row cuts whoever else was signed in there
        self.assertEqual(self.status_in_database(early), "needs_sign_in")
        self.owns(first, "shop-c")
        for site in ("shop-d", "shop-c", "shop-a"):
            self.signed_in(first, site)
        self.signed_in(second, "shop-a")
        stray = self.new_user()
        self.signed_in(stray, "shop-c")  # put there by hand: a write for another site leaves it
        # The row is moved to another user.
        self.db.execute("update public.site_login_owners set user_id = %s where site = 'shop-d'", (second,))
        self.assertEqual(self.status_in_database(first), "needs_sign_in")
        # Nothing else is touched: the same user's other real site, and a practice site.
        self.assertEqual(
            [self.status_in_database(first, "shop-c"), self.status_in_database(first, "shop-a"),
             self.status_in_database(second, "shop-a"), self.status_in_database(stray, "shop-c")],
            ["signed_in"] * 4,
        )  # fmt: skip
        # The named user stays signed in when the row is written again.
        self.signed_in(second, "shop-d")
        self.db.execute("update public.site_login_owners set added_by = 'again' where site = 'shop-d'")
        self.assertEqual(self.status_in_database(second), "signed_in")
        # The row is removed: nobody is named, so that one is cut too.
        self.db.execute("delete from public.site_login_owners where site = 'shop-d'")
        self.assertEqual(self.status_in_database(second), "needs_sign_in")

    def test_a_row_moved_to_another_site_cuts_at_both_sites(self):
        named, left, found = self.new_user(), self.new_user(), self.new_user()
        self.owns(named)
        self.signed_in(named, "shop-d")
        self.signed_in(left, "shop-d")  # put there by hand
        self.signed_in(found, "shop-c")  # put there by hand
        self.signed_in(named, "shop-c")
        self.db.execute("update public.site_login_owners set site = 'shop-c' where site = 'shop-d'")
        # shop-d has no row now, and shop-c names one user.
        self.assertEqual(
            [self.status_in_database(named, "shop-d"), self.status_in_database(left, "shop-d"),
             self.status_in_database(found, "shop-c"), self.status_in_database(named, "shop-c")],
            ["needs_sign_in", "needs_sign_in", "needs_sign_in", "signed_in"],
        )  # fmt: skip

    def record(self, user: str, outcome: str, site: str = "shop-d") -> dict:
        """What a welcome sends after its one pass."""
        self.db.execute("set local role service_role")
        try:
            return self.one(
                "select public.connection_signin(%s, gen_random_uuid(), %s)", self.connection_id(user, site), outcome
            )
        finally:
            self.back_to_owner()

    def test_a_sign_in_the_site_confirmed_is_not_kept_when_the_row_was_taken_away_while_it_ran(self):
        user, other = self.new_user(), self.new_user()
        self.owns(user)
        self.call(user, "select public.app_connect('shop-d')")
        self.claim(sites=["shop-d"])
        self.start(user, "shop-d", self.claim_name)
        self.db.execute("update public.site_login_owners set user_id = %s where site = 'shop-d'", (other,))
        reply = self.record(user, "signed_in")
        # The reply says what was recorded, so the welcome does not call it signed in.
        self.assertEqual((reply["status"], reply["outcome"]), ("new", "login_not_this_users"))
        self.assertEqual(self.connection(user, "shop-d")[:2], ("new", "login_not_this_users"))
        self.assertFalse(self.one("select signed_in_at is not null from public.account_connections where user_id = %s", user))
        # Any other outcome is recorded as it came, and the named user's sign-in counts.
        self.call(other, "select public.app_connect('shop-d')")
        self.claim(sites=["shop-d"])
        self.start(other, "shop-d", self.claim_name)
        reply = self.record(other, "signed_in")
        self.assertEqual((reply["status"], reply["outcome"]), ("signed_in", "signed_in"))
        self.assertEqual(self.connection(other, "shop-d")[:2], ("signed_in", "signed_in"))
        third = self.asked("shop-a")
        self.assertEqual(self.record(third, "signed_in", "shop-a")["status"], "signed_in")
        fourth = self.asked("shop-a")
        self.assertEqual(self.record(fourth, "session_not_kept", "shop-a")["status"], "new")
        self.assertEqual(self.connection(fourth)[:2], ("new", "session_not_kept"))
        # A rejection is recorded as it came whoever the row names now, and still stops the site.
        fifth = self.new_user()
        self.db.execute("update public.site_login_owners set user_id = %s where site = 'shop-d'", (fifth,))
        self.call(fifth, "select public.app_connect('shop-d')")
        self.claim(sites=["shop-d"])
        self.start(fifth, "shop-d", self.claim_name)
        self.db.execute("delete from public.site_login_owners where site = 'shop-d'")
        self.assertTrue(self.record(fifth, "signin_rejected")["stopped"])
        self.assertEqual(self.connection(fifth, "shop-d")[:2], ("new", "signin_rejected"))

    def reader_job(self, dream: str, site: str) -> dict:
        """What a dream sends to start a signed-in read, as the pipeline's own role. The
        reply names the profile whose kept session the reader loads."""
        self.db.execute("set local role service_role")
        try:
            return self.one("select public.job_start(%s::uuid, 'account_reader', %s, 'rule:test')", dream, site)
        finally:
            self.back_to_owner()

    def dream_of(self, user: str) -> str:
        self.google(user)
        self.call(user, "select public.app_start_dream()")
        return self.one("select id::text from public.dreams where user_id = %s", user)

    def profile_of(self, user: str, site: str) -> str:
        return self.one("select profile_name from public.account_connections where user_id = %s and site = %s", user, site)

    def test_a_reader_is_handed_a_kept_session_on_a_real_site_for_the_named_user_only(self):
        named, other = self.new_user(), self.new_user()
        self.owns(named)
        self.signed_in(named, "shop-d")
        # A status written by hand, past every door: the other user's connection says signed in.
        self.signed_in(other, "shop-d")
        self.signed_in(other, "shop-a")
        theirs = self.dream_of(other)
        self.assertEqual(self.one("select sites from public.dreams where id = %s", theirs), ["shop-a", "shop-d"])
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.reader_job(theirs, "shop-d")
        self.assertIn("the login saved for this site is not this user's", str(caught.exception))
        self.assertEqual(self.one("select count(*) from public.jobs where dream_id = %s", theirs), 0)
        # Their practice site is read as before, and the real site by the user the row names.
        # Each reader is handed its own user's profile and nobody else's.
        third = self.new_user()
        self.signed_in(third, "shop-a")
        self.assertEqual(self.reader_job(theirs, "shop-a")["profile_name"], self.profile_of(other, "shop-a"))
        self.assertEqual(self.reader_job(self.dream_of(third), "shop-a")["profile_name"], self.profile_of(third, "shop-a"))
        self.assertEqual(self.reader_job(self.dream_of(named), "shop-d")["profile_name"], self.profile_of(named, "shop-d"))

    def test_a_connection_keeps_its_user_its_site_and_its_profile(self):
        first, second = self.new_user(), self.new_user()
        self.owns(first)
        connection = self.signed_in(first, "shop-d")
        before = self.one("select to_jsonb(c) from public.account_connections c where id = %s", connection)
        changes = (("user_id", second), ("site", "shop-a"), ("profile_name", profile()), ("id", str(uuid.uuid4())))
        for role in ("service_role", None):  # the pipeline's own role, and the owner too
            for column, value in changes:
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    if role:
                        self.db.execute(f"set local role {role}")
                    self.db.execute(f"update public.account_connections set {column} = %s where id = %s", (value, connection))
                self.assertIn("a connection keeps its user, its site and its profile", str(caught.exception), (role, column))
        self.assertEqual(self.one("select to_jsonb(c) from public.account_connections c where id = %s", connection), before)
        # The rest of the row is written as before, also when the same values are named again.
        self.db.execute("set local role service_role")
        self.db.execute(
            "update public.account_connections set status = 'needs_sign_in', user_id = user_id, site = site,"
            " profile_name = profile_name where id = %s",
            (connection,),
        )
        self.back_to_owner()
        self.assertEqual(self.status_in_database(first), "needs_sign_in")

    def test_a_profile_whose_connection_is_gone_is_never_given_to_a_new_one(self):
        gone, next_user = self.new_user(), self.new_user()
        self.owns(gone)
        self.signed_in(gone, "shop-d")
        old = self.profile_of(gone, "shop-d")
        self.db.execute("delete from auth.users where id = %s", (gone,))  # the account goes, its rows with it
        self.assertEqual(self.one("select count(*) from public.kept_session_deletions where profile_name = %s", old), 1)
        # The pipeline's role can mark the deletion done without doing it. The name stays taken.
        self.db.execute("set local role service_role")
        self.db.execute("update public.kept_session_deletions set done_at = now() where profile_name = %s", (old,))
        self.back_to_owner()
        for role in ("service_role", None):
            for site in ("shop-a", "shop-d"):
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    if role:
                        self.db.execute(f"set local role {role}")
                    self.db.execute(
                        "insert into public.account_connections (user_id, site, profile_name, status) values (%s, %s, %s, 'signed_in')",
                        (next_user, site, old),
                    )
                self.assertIn("this profile belonged to a connection that is gone", str(caught.exception), (role, site))
        # A connection of its own, with a profile of its own, is made as before.
        self.assertEqual(self.open_as_pipeline(next_user, "shop-a")["status"], "new")

    def test_connections_signed_in_before_the_migration_are_cut_once_when_it_is_applied(self):
        (migration,) = (Path(__file__).resolve().parent.parent / "migrations").glob("*own_login.sql")
        text = migration.read_text(encoding="utf-8")
        last = [line for line in text.splitlines() if line and not line.startswith("--")][-1]
        self.assertEqual(last, "select public.site_login_cut(s.site) from public.site_registry s where not s.practice;")
        named, early = self.new_user(), self.new_user()
        # As things were before: rows put in with the triggers off.
        self.db.execute("alter table public.site_login_owners disable trigger site_login_owners_cut")
        self.owns(named)
        self.db.execute("alter table public.site_login_owners enable trigger site_login_owners_cut")
        for user, site in ((named, "shop-d"), (early, "shop-d"), (early, "shop-c"), (early, "shop-a")):
            self.signed_in(user, site)
        self.db.execute(last)
        self.assertEqual(
            [self.status_in_database(named), self.status_in_database(early), self.status_in_database(early, "shop-c"),
             self.status_in_database(early, "shop-a")],
            ["signed_in", "needs_sign_in", "needs_sign_in", "signed_in"],
        )  # fmt: skip

    def test_the_owner_of_the_table_is_let_through_without_being_a_superuser(self):
        """On Supabase the owner of the tables, postgres, is not a superuser. Here the role
        the tests connect as is one, so the table is handed to an owner that is not."""
        with self.db.transaction(force_rollback=True):
            self.db.execute("create role persona_test_owner nologin nosuperuser bypassrls")
            self.db.execute("grant usage on schema public to persona_test_owner")
            self.db.execute("alter table public.site_registry owner to persona_test_owner")
            self.assertFalse(self.one("select rolsuper from pg_roles where rolname = 'persona_test_owner'"))
            self.db.execute("set local role persona_test_owner")
            self.db.execute("insert into public.site_registry (site, practice) values ('shop-owned', true)")
            self.db.execute("update public.site_registry set practice = false where site = 'shop-owned'")
            self.db.execute("update public.site_registry set site = 'shop-owned-2' where site = 'shop-owned'")
            self.db.execute("reset role")
            self.assertEqual(self.one("select practice from public.site_registry where site = 'shop-owned-2'"), False)
            # A superuser that does not own the table is let through as well (Supabase's own admin role).
            self.db.execute("update public.site_registry set summary = 'x', practice = true where site = 'shop-owned-2'")
            self.db.execute("update public.site_registry set practice = false where site = 'shop-owned-2'")
            # The pipeline's role is refused as before, whoever owns the table.
            for query in (
                "update public.site_registry set practice = true where site = 'shop-owned-2'",
                "update public.site_registry set site = 'shop-owned-3' where site = 'shop-owned-2'",
            ):
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    self.db.execute("set local role service_role")
                    self.db.execute(query)
                self.assertIn("only the database owner", str(caught.exception), query)

    def test_a_user_whose_only_site_was_cut_starts_no_dream(self):
        user = self.new_user()
        self.owns(user)
        self.signed_in(user, "shop-d")
        self.db.execute("delete from public.site_login_owners where site = 'shop-d'")
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.call(user, "select public.app_start_dream()")
        self.assertIn("google is not connected", str(caught.exception))
        # With Google a dream starts for the accounts, and the cut site is not in it.
        self.google(user)
        self.call(user, "select public.app_start_dream()")
        self.assertEqual(self.db.execute("select sites from public.dreams where user_id = %s", (user,)).fetchall(), [([],)])

    def test_only_the_database_owner_says_which_sites_are_practice_sites(self):
        for query in (
            "update public.site_registry set practice = true where site = 'shop-d'",
            "update public.site_registry set practice = false where site = 'shop-a'",
            "insert into public.site_registry (site, practice) values ('shop-new', true)",
        ):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute("set local role service_role")
                self.db.execute(query)
            self.assertIn("only the database owner marks a practice site", str(caught.exception), query)
        # The pipeline still writes the rest of a site's row.
        self.db.execute("set local role service_role")
        self.db.execute("insert into public.site_registry (site) values ('shop-new')")
        self.db.execute("update public.site_registry set summary = 'x', practice = false where site = 'shop-new'")
        self.back_to_owner()
        self.assertEqual(self.one("select summary from public.site_registry where site = 'shop-new'"), "x")
        # It does not rename a site: a practice site's row under a real site's key would
        # hand that site's login to everybody.
        self.db.execute("insert into public.site_registry (site, practice) values ('shop-spare', true)")
        for query in (
            "update public.site_registry set site = 'shop-real' where site = 'shop-spare'",
            "update public.site_registry set site = 'shop-other' where site = 'shop-new'",
        ):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute("set local role service_role")
                self.db.execute(query)
            self.assertIn("only the database owner marks a practice site or renames a site", str(caught.exception), query)
        # A role that is added later is refused like the pipeline's. The owner is not.
        self.db.execute("create role persona_test_later nologin bypassrls")
        self.db.execute("grant select, insert, update on public.site_registry to persona_test_later")
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.db.execute("set local role persona_test_later")
            self.db.execute("update public.site_registry set practice = true where site = 'shop-new'")
        self.assertIn("only the database owner", str(caught.exception))
        self.db.execute("update public.site_registry set site = 'shop-renamed' where site = 'shop-new'")
        self.assertEqual(self.one("select count(*) from public.site_registry where site = 'shop-renamed'"), 1)

    def test_a_site_that_stops_being_a_practice_site_cuts_its_signed_in_connections(self):
        user = self.new_user()
        self.signed_in(user, "shop-b")
        with self.db.transaction(force_rollback=True):
            self.db.execute("update public.site_registry set summary = 'still practice' where site = 'shop-b'")
            self.assertEqual(self.status_in_database(user, "shop-b"), "signed_in")
            self.db.execute("update public.site_registry set practice = false where site = 'shop-b'")
            self.assertEqual(self.status_in_database(user, "shop-b"), "needs_sign_in")
        self.assertEqual(self.status_in_database(user, "shop-b"), "signed_in")

    def test_a_practice_site_is_for_every_user_whoever_is_named_for_it(self):
        named, other = self.new_user(), self.new_user()
        self.owns(named, "shop-a")
        self.assertIn("shop-a", self.sites_shown(other))
        self.assertEqual(self.call(other, "select public.app_connect('shop-a')")["status"], "new")
        self.assertEqual(self.claim()["work"]["user_id"], other)
        self.assertTrue(self.start(other, "shop-a", self.claim_name)["started"])

    def test_one_user_for_a_site_with_a_note_of_who_said_so(self):
        first, second = self.new_user(), self.new_user()
        self.owns(first)
        with self.assertRaises(psycopg.errors.UniqueViolation), self.db.transaction():
            self.owns(second)
        with self.assertRaises(psycopg.errors.CheckViolation), self.db.transaction():
            self.db.execute(
                "insert into public.site_login_owners (site, user_id, added_by) values ('shop-b', %s, ' ')", (first,)
            )
        with self.assertRaises(psycopg.errors.ForeignKeyViolation), self.db.transaction():
            self.owns(first, "no-such-shop")

    def test_only_the_database_owner_writes_whose_login_is_saved(self):
        user = self.new_user()
        for role in ("service_role", "authenticated", "anon"):
            for query in (
                "insert into public.site_login_owners (site, user_id, added_by) values ('shop-d', %s, 'test')",
                "update public.site_login_owners set user_id = %s",
                "delete from public.site_login_owners where user_id = %s",
            ):
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query, (user,))
                self.assertIn("permission denied", str(caught.exception), (role, query))
        # The pipeline reads the table and asks the question. A user and a visitor do neither.
        self.owns(user)
        self.db.execute("set local role service_role")
        self.assertEqual(self.one("select count(*) from public.site_login_owners where user_id = %s", user), 1)
        self.assertTrue(self.one("select public.site_login_is_for('shop-d', %s)", user))
        self.back_to_owner()
        for role in ("authenticated", "anon"):
            for query in (
                "select count(*) from public.site_login_owners where user_id = %s",
                "select public.site_login_is_for('shop-d', %s)",
            ):
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query, (user,))
                self.assertIn("permission denied", str(caught.exception), (role, query))

    def test_the_one_question_says_yes_for_a_practice_site_and_for_the_named_user_only(self):
        named, other = self.new_user(), self.new_user()
        self.owns(named)
        answers = [
            self.one("select public.site_login_is_for(%s, %s)", site, user)
            for site, user in (
                ("shop-a", other), ("shop-d", named), ("shop-d", other), ("no-such-shop", named),
                ("shop-d", None), (None, named),
                ("shop-c", named),  # another real site: being named for one site is not being named for all
            )
        ]  # fmt: skip
        self.assertEqual(answers, [True, True, False, False, False, False, False])

    # -- a welcome's start --------------------------------------------------------------

    def test_a_start_is_marked_once_and_a_second_welcome_is_refused_while_the_first_is_at_work(self):
        user = self.new_user()
        self.call(user, "select public.app_connect('shop-a')")
        self.claim()
        self.assertFalse(self.started(user))
        self.assertEqual(self.start(user), {"connection_id": self.connection_id(user), "started": True, "claim": None})
        self.assertTrue(self.started(user))
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.start(user)
        self.assertIn("a sign-in is already running for this connection", str(caught.exception))
        self.age(user, 14)
        with self.assertRaises(psycopg.Error), self.db.transaction():
            self.start(user)
        # Once the first has ended, by its record or by its time, a welcome may start again.
        with self.db.transaction(force_rollback=True):
            self.db.execute("select public.connection_signin(%s, gen_random_uuid(), 'signin_error')", (self.connection_id(user),))
            self.start(user)  # a founder runs it again by hand
            self.assertEqual(self.connection(user)[:2], ("new", None))  # the outcome is the new pass's
        self.age(user, 2)  # 16 minutes after the start: no welcome takes that long
        self.start(user)

    def test_a_start_for_a_connection_that_is_gone_is_refused(self):
        self.db.execute("set local role service_role")
        for claim in (None, str(uuid.uuid4())):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute("select public.connection_signin_started(gen_random_uuid(), %s::uuid)", (claim,))
            self.assertIn("connection not found", str(caught.exception))
        self.db.execute("reset role")

    def test_a_welcome_run_by_hand_keeps_a_pickup_away_and_is_shown_as_signing_in(self):
        user = self.new_user()
        self.db.execute("set local role service_role")
        self.one("select public.connection_open(%s, 'shop-a')", user)
        self.db.execute("reset role")
        self.start(user)  # a founder's welcome is about to type
        self.assertEqual(self.status_of(user), "new")
        # The user taps Connect meanwhile: nothing is asked for, and no pickup is handed it.
        self.assertEqual(self.call(user, "select public.app_connect('shop-a')"), {"site": "shop-a", "status": "new"})
        self.assertEqual(self.connection(user), ("new", None, False, False))
        self.assertEqual(self.claim(), NOTHING)

    def test_a_sign_in_that_waits_for_a_pickup_is_not_handed_out_once_a_founder_started_on_it(self):
        user = self.new_user()
        self.call(user, "select public.app_connect('shop-a')")  # asked for, and no pickup has come yet
        self.start(user)  # a founder runs the welcome by hand meanwhile
        self.assertEqual(self.claim(), NOTHING)
        self.assertEqual(self.connection(user), ("new", None, True, False))
        self.assertEqual(self.status_of(user), "new")
        # Nor after it ended: the pass was made.
        self.db.execute("select public.connection_signin(%s, gen_random_uuid(), 'signin_error')", (self.connection_id(user),))
        self.assertEqual(self.claim(), NOTHING)
        self.assertEqual(self.status_of(user), "signin_failed")

    def test_a_pickup_that_was_handed_a_sign_in_a_founder_then_started_by_hand_is_refused_its_start(self):
        user = self.new_user()
        self.call(user, "select public.app_connect('shop-a')")
        self.claim()  # the pickup has it, and its welcome is not at the page yet
        self.start(user)  # a founder's welcome got there first
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.start(user)  # the pickup's welcome: refused, so it types nothing
        self.assertIn("already running", str(caught.exception))

    def test_a_welcome_that_started_and_never_reported_is_closed_for_good(self):
        by_hand = self.new_user()
        self.db.execute("set local role service_role")
        self.one("select public.connection_open(%s, 'shop-a')", by_hand)
        self.db.execute("reset role")
        self.start(by_hand)
        claimed = self.new_user()
        self.call(claimed, "select public.app_connect('shop-b')")
        self.claim()
        self.start(claimed, "shop-b")
        for user, site in ((by_hand, "shop-a"), (claimed, "shop-b")):
            self.age(user, 14, site)
        self.claim()
        self.assertEqual(self.connection(by_hand)[:2], ("new", None))  # not before its time
        for user, site in ((by_hand, "shop-a"), (claimed, "shop-b")):
            self.age(user, 2, site)
        self.claim()
        for user, site in ((by_hand, "shop-a"), (claimed, "shop-b")):
            with self.subTest(site=site):
                self.assertEqual(self.connection(user, site)[:2], ("new", "process_ended"))
                # It may have typed the login, so the app cannot ask again: a founder decides.
                self.assertEqual(self.status_of(user, site), "signin_failed")
                before = self.connection(user, site)
                self.assertEqual(self.call(user, "select public.app_connect(%s)", site), {"site": site, "status": "signin_failed"})
                self.assertEqual(self.connection(user, site), before)
        self.assertEqual(self.claim(), NOTHING)

    # -- a pickup's welcome is tied to its claim ---------------------------------------

    def claimed(self, site: str = "shop-a") -> tuple[str, str]:
        """A user whose sign-in a pickup was just handed. Returns the user and the claim's name."""
        user = self.new_user()
        self.call(user, "select public.app_connect(%s)", site)
        self.assertEqual(self.claim()["work"], {"kind": "welcome", "user_id": user, "site": site})
        return user, self.claim_name

    def test_a_sign_in_is_handed_out_with_the_name_of_its_claim(self):
        user, claim = self.claimed()
        self.assertEqual(str(uuid.UUID(claim)), claim)
        self.assertEqual(self.one("select signin_claim::text from public.account_connections where user_id = %s", user), claim)
        # A claim is made new each time, also within one moment: it is no time and no counter.
        other, second = self.claimed("shop-b")
        self.assertNotEqual(second, claim)

    def test_a_pickups_welcome_starts_once_on_its_own_claim(self):
        user, claim = self.claimed()
        # The reply gives the claim back: that is how the welcome knows it was checked.
        self.assertEqual(self.start(user, claim=claim), {"connection_id": self.connection_id(user), "started": True, "claim": claim})
        self.assertTrue(self.started(user))
        self.start_refused("already running", user, claim=claim)
        self.age(user, 16)  # even when the first is long gone: one pass by code, ever
        self.start_refused("no longer the one that was handed out", user, claim=claim)

    def test_a_pickups_welcome_is_refused_with_a_claim_that_is_not_the_current_one(self):
        user, claim = self.claimed()
        self.start_refused("no longer the one that was handed out", user, claim=str(uuid.uuid4()))
        self.assertFalse(self.started(user))
        self.start(user, claim=claim)

    def test_a_pickups_welcome_does_not_start_after_a_founder_ran_the_sign_in_by_hand(self):
        """The pickup's welcome was held up, and a pass by hand started and ended meanwhile."""
        for outcome, words in (("signin_error", "no longer the one"), ("signin_rejected", "this site is stopped"), ("signed_in", "no longer the one")):
            with self.subTest(outcome=outcome), self.db.transaction(force_rollback=True):
                user, claim = self.claimed()
                self.start(user)  # a founder's welcome, with no claim
                self.start_refused("already running", user, claim=claim)  # while it is at work
                self.db.execute("select public.connection_signin(%s, gen_random_uuid(), %s)", (self.connection_id(user), outcome))
                self.start_refused(words, user, claim=claim)  # and after it ended
                self.assertEqual(self.connection(user)[1], outcome)  # the outcome was not cleared by the refused start

    def test_a_pickups_welcome_that_was_held_up_does_not_start_after_its_sign_in_was_closed_and_asked_for_again(self):
        user, old = self.claimed()
        self.age(user, 16)  # held up: a laptop that slept, a pickup that was killed
        self.claim()  # another pickup's claim closes it
        self.assertEqual(self.connection(user), ("new", "process_ended", True, True))
        self.start_refused("no longer the one", user, claim=old)
        self.call(user, "select public.app_connect('shop-a')")  # the user taps again
        self.start_refused("no longer the one", user, claim=old)  # asked for again, not yet taken
        self.assertEqual(self.claim()["work"]["user_id"], user)
        new = self.claim_name
        self.assertNotEqual(new, old)
        self.start_refused("no longer the one", user, claim=old)  # taken by the new pickup
        self.start(user, claim=new)
        self.start_refused("already running", user, claim=old)  # while the new pass is at work
        self.db.execute("select public.connection_signin(%s, gen_random_uuid(), 'signin_error')", (self.connection_id(user),))
        self.start_refused("no longer the one", user, claim=old)  # and after it ended
        self.assertFalse(self.one("select count(*) > 1 from public.account_connections where user_id = %s", user))

    def test_no_welcome_starts_on_a_site_that_is_stopped_for_the_user(self):
        user, claim = self.claimed()
        self.db.execute("insert into public.site_stops (user_id, site, reason_code) values (%s, 'shop-a', 'captcha')", (user,))
        self.start_refused("this site is stopped", user, claim=claim)
        self.start_refused("this site is stopped", user)  # nor a founder's
        self.assertFalse(self.started(user))
        self.db.execute("update public.site_stops set cleared_at = now(), cleared_by = 'test' where user_id = %s", (user,))
        self.start(user)  # a founder cleared the stop and runs it by hand

    def test_only_a_founder_starts_a_welcome_on_a_connection_that_is_past_new(self):
        for status in ("signed_in", "needs_sign_in"):
            with self.subTest(status=status), self.db.transaction(force_rollback=True):
                user, claim = self.claimed()
                self.db.execute("update public.account_connections set status = %s where user_id = %s", (status, user))
                self.start_refused("no longer the one", user, claim=claim)
                self.start(user)  # signing in again by hand stays possible

    # -- asking again ------------------------------------------------------------------

    def lost(self) -> str:
        """A user whose sign-in was taken by a pickup and closed with no welcome ever started."""
        user = self.new_user()
        self.call(user, "select public.app_connect('shop-a')")
        self.claim()
        self.age(user, 16)
        self.claim()
        self.assertEqual(self.connection(user), ("new", "process_ended", True, True))
        self.assertFalse(self.started(user))
        return user

    def test_a_sign_in_that_never_started_can_be_asked_for_again_by_the_user(self):
        user = self.lost()
        self.assertEqual(self.status_of(user), "signin_retry")
        self.assertEqual(self.claim(), NOTHING)  # not by code: only a tap asks again
        again = self.call(user, "select public.app_connect('shop-a')")
        self.assertEqual(again, {"site": "shop-a", "status": "new"})
        self.assertEqual(self.connection(user), ("new", None, True, False))
        self.assertEqual(self.claim()["work"], {"kind": "welcome", "user_id": user, "site": "shop-a"})
        self.assertEqual(self.claim(), NOTHING)

    def test_a_sign_in_that_ended_with_a_record_cannot_be_asked_for_again_from_the_app(self):
        for outcome in ("signin_error", "session_not_kept", "signin_rejected", "captcha"):
            with self.subTest(outcome=outcome), self.db.transaction(force_rollback=True):
                user = self.new_user()
                self.call(user, "select public.app_connect('shop-a')")
                self.claim()
                self.start(user)
                self.db.execute("select public.connection_signin(%s, gen_random_uuid(), %s)", (self.connection_id(user), outcome))
                before = self.connection(user)
                if outcome in ("signin_rejected", "captcha"):  # these open a stop, and Connect is refused
                    with self.assertRaises(psycopg.Error), self.db.transaction():
                        self.call(user, "select public.app_connect('shop-a')")
                else:
                    self.assertEqual(self.call(user, "select public.app_connect('shop-a')"), {"site": "shop-a", "status": "signin_failed"})
                self.assertEqual(self.connection(user), before)
                self.assertEqual(self.claim(), NOTHING)

    def test_an_end_that_is_recorded_late_replaces_process_ended(self):
        user = self.new_user()
        self.call(user, "select public.app_connect('shop-a')")
        self.claim()
        self.start(user)
        self.age(user, 16)
        self.claim()
        self.assertEqual(self.connection(user)[:2], ("new", "process_ended"))
        # The welcome was alive after all, and its result arrives.
        self.db.execute("select public.connection_signin(%s, gen_random_uuid(), 'signed_in')", (self.connection_id(user),))
        self.assertEqual(self.connection(user)[:2], ("signed_in", "signed_in"))
        self.assertEqual(self.status_of(user), "signed_in")
        self.assertEqual(self.claim(), NOTHING)

    def test_a_block_that_is_recorded_after_the_user_asked_again_still_stops_the_site(self):
        user = self.lost()
        self.call(user, "select public.app_connect('shop-a')")  # asked again, waiting for a pickup
        self.db.execute("select public.connection_signin(%s, gen_random_uuid(), 'signin_rejected')", (self.connection_id(user),))
        self.assertEqual(self.connection(user)[:2], ("new", "signin_rejected"))
        self.assertEqual(self.one("select count(*) from public.site_stops where user_id = %s and cleared_at is null", user), 1)
        self.assertEqual(self.claim(), NOTHING)

    def test_connect_answers_with_what_the_state_says(self):
        user = self.new_user()
        self.db.execute("set local role service_role")
        self.one("select public.connection_open(%s, 'shop-a')", user)  # made by hand: nobody asked
        self.db.execute("reset role")
        self.assertEqual(self.status_of(user), "not_connected")
        self.assertEqual(self.call(user, "select public.app_connect('shop-a')"), {"site": "shop-a", "status": "new"})
        signed_in = self.new_user()
        self.signed_in(signed_in, "shop-a")
        self.assertEqual(self.call(signed_in, "select public.app_connect('shop-a')"), {"site": "shop-a", "status": "signed_in"})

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
