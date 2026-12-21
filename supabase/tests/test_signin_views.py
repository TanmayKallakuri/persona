"""Step BS: a sign-in the person does themselves, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_signin_views.py
"""

import json
import unittest
import uuid

import psycopg

from test_app_door import build_database, profile, test_dsn

URL = "https://kernel.invalid/live/view?token=made-up-token"
SITE = "shop-a"
AGAIN = ("user_signin_not_finished", "user_signin_not_confirmed", "user_signin_error", "signin_view_failed")


class SigninViews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()
        with psycopg.connect(test_dsn(), autocommit=True) as db:
            db.execute("update public.site_registry set practice = true where site in ('shop-a', 'shop-b')")

    def setUp(self):
        # One transaction a test, so now() stands still: time passes by moving the rows.
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test left open
        self.user = self.new_user()
        self.connection = self.signing_in(self.user)

    # -- helpers ---------------------------------------------------------------------

    def new_user(self) -> str:
        user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        return user

    def signing_in(self, user: str, site: str = SITE, started: str | None = "now()") -> str:
        """A connection whose welcome is at work, as connection_signin_started leaves it."""
        row = self.db.execute(
            "insert into public.account_connections (user_id, site, profile_name, status, signin_asked_at, signin_started_at)"
            f" values (%s, %s, %s, 'new', now(), {started or 'null'}) returning id",
            (user, site, profile()),
        ).fetchone()
        return str(row[0])

    def pipeline(self, query: str, *args):
        """As the dream function calls the database: with the service role."""
        self.db.execute("set local role service_role")
        try:
            return self.db.execute(query, args).fetchone()[0]
        finally:
            if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
                self.db.execute("reset role")

    def app(self, user: str | None, query: str, *args):
        """As the app calls the database: signed in as the user."""
        self.db.execute("set local role authenticated")
        claims = json.dumps({"sub": user, "role": "authenticated"}) if user else ""
        self.db.execute("select set_config('request.jwt.claims', %s, true)", (claims,))
        try:
            return self.db.execute(query, args).fetchone()[0]
        finally:
            if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
                self.db.execute("reset role")

    def refused(self, run, message: str) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            run()
        self.assertIn(message, str(caught.exception))
        self.db.execute("reset role")

    def put(self, connection: str | None = None, url: str | None = URL):
        return self.pipeline("select public.signin_view_put(%s, %s)", connection or self.connection, url)

    def done(self, connection: str | None = None) -> bool:
        return self.pipeline("select public.signin_view_done(%s)", connection or self.connection)["done"]

    def close(self, connection: str | None = None):
        return self.pipeline("select public.signin_view_close(%s)", connection or self.connection)

    def view(self, user: str | None = None, site: str = SITE):
        return self.app(user or self.user, "select public.app_signin_view(%s)", site)["url"]

    def say_done(self, user: str | None = None, site: str = SITE) -> bool:
        return self.app(user or self.user, "select public.app_signin_done(%s)", site)["done"]

    def site_state(self, user: str | None = None, site: str = SITE) -> dict:
        sites = self.app(user or self.user, "select public.app_state()")["sites"]
        return {entry["site"]: entry for entry in sites}[site]

    def row(self, connection: str | None = None):
        return self.db.execute(
            "select url, done_at is not null from public.signin_views where connection_id = %s",
            (connection or self.connection,),
        ).fetchone()

    def age(self, minutes: int) -> None:
        """The page was shown so many minutes ago, in a sign-in that started a minute before."""
        self.db.execute(
            "update public.signin_views set put_at = now() - make_interval(mins => %s) where connection_id = %s",
            (minutes, self.connection),
        )
        self.db.execute(
            "update public.account_connections set signin_started_at = now() - make_interval(mins => %s) where id = %s",
            (minutes + 1, self.connection),
        )

    def end(self, outcome: str) -> None:
        self.db.execute("update public.account_connections set signin_outcome = %s where id = %s", (outcome, self.connection))

    # -- the whole way -----------------------------------------------------------------

    def test_shown_opened_done_and_the_address_is_wiped(self):
        self.assertFalse(self.site_state()["view_wanted"])
        self.assertIsNone(self.view())
        self.assertEqual(self.put(), {"put": True})
        self.assertTrue(self.site_state()["view_wanted"])
        self.assertFalse(self.done())
        self.assertEqual(self.view(), URL)
        self.assertEqual(self.view(), URL)  # the person may open it again while it waits
        self.assertTrue(self.say_done())
        self.assertTrue(self.done())
        # Once they said so the app offers the page no more and hands out no address.
        self.assertFalse(self.site_state()["view_wanted"])
        self.assertIsNone(self.view())
        self.assertFalse(self.say_done())  # said once
        self.assertEqual(self.close(), {"closed": True})
        self.assertEqual(self.row(), (None, True))

    def test_the_table_holds_an_address_and_two_moments(self):
        columns = self.db.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'public' and table_name = 'signin_views' order by 1"
        ).fetchall()
        self.assertEqual([column[0] for column in columns], ["connection_id", "done_at", "put_at", "url"])

    # -- the put ---------------------------------------------------------------------------

    def test_only_a_sign_in_that_is_running_shows_a_page_and_only_once(self):
        self.refused(lambda: self.put(str(uuid.uuid4())), "connection not found")
        other = self.new_user()
        self.refused(lambda: self.put(self.signing_in(other, started=None)), "no sign-in is running")
        self.refused(
            lambda: self.put(self.signing_in(other, "shop-b", started="now() - interval '16 minutes'")), "no sign-in is running"
        )
        for address in (None, "", "http://kernel.invalid/live", "https://", "https://kernel.invalid/a b", "javascript:alert(1)", "https://" + "a" * 2000):
            self.refused(lambda: self.put(url=address), "https address")
        self.put()
        self.refused(self.put, "shown its page already")
        self.end("user_signin_not_finished")
        self.refused(self.put, "no sign-in is running")

    # -- the person --------------------------------------------------------------------------

    def test_the_address_goes_only_to_the_person_whose_connection_it_is(self):
        self.put()
        stranger = self.new_user()
        self.assertIsNone(self.view(stranger))
        self.assertFalse(self.say_done(stranger))
        self.assertFalse(self.site_state(stranger)["view_wanted"])
        self.assertIsNone(self.view(site="shop-b"))
        self.assertIsNone(self.view(site="no-such-site"))
        self.assertFalse(self.done())  # a stranger's word ends nobody's wait
        self.refused(lambda: self.app(None, "select public.app_signin_view(%s)", SITE), "sign in first")
        self.refused(lambda: self.app(None, "select public.app_signin_done(%s)", SITE), "sign in first")
        # A stranger whose own sign-in waits gets their own address, and theirs only.
        theirs = self.signing_in(stranger)
        self.put(theirs, "https://kernel.invalid/live/theirs")
        self.assertEqual((self.view(stranger), self.view()), ("https://kernel.invalid/live/theirs", URL))

    def test_no_address_eight_minutes_after_it_was_put_or_once_the_sign_in_ended(self):
        self.put()
        self.age(9)
        self.assertIsNone(self.view())
        self.assertFalse(self.site_state()["view_wanted"])
        self.age(1)
        self.assertEqual(self.view(), URL)
        self.end("user_signin_not_finished")
        self.assertIsNone(self.view())
        self.assertFalse(self.say_done())
        self.assertFalse(self.site_state()["view_wanted"])

    def test_a_closed_page_is_offered_to_nobody_and_a_new_sign_in_shows_its_own(self):
        self.put()
        self.close()
        self.assertIsNone(self.view())
        self.assertFalse(self.site_state()["view_wanted"])
        self.assertFalse(self.say_done())
        # The next sign-in of the same connection starts later and shows a new page.
        self.db.execute(
            "update public.signin_views set put_at = now() - interval '10 minutes', done_at = now() - interval '9 minutes'"
            " where connection_id = %s", (self.connection,))  # fmt: skip
        self.assertFalse(self.done())  # the old sign-in's word is not this sign-in's
        self.assertEqual(self.put(url="https://kernel.invalid/live/second"), {"put": True})
        self.assertEqual(self.view(), "https://kernel.invalid/live/second")
        self.assertFalse(self.done())

    # -- asking again ------------------------------------------------------------------------

    def test_a_sign_in_the_person_did_not_finish_may_be_asked_for_again_from_the_app(self):
        for outcome in AGAIN:
            self.db.execute(
                "update public.account_connections set signin_outcome = %s, signin_started_at = now() - interval '5 minutes',"
                " signin_claimed_at = now() - interval '6 minutes', signin_claim = gen_random_uuid() where id = %s",
                (outcome, self.connection),
            )
            self.assertEqual(self.site_state()["status"], "signin_retry", outcome)
            self.assertEqual(self.app(self.user, "select public.app_connect(%s)", SITE)["status"], "new", outcome)
            row = self.db.execute(
                "select signin_asked_at = now(), signin_claimed_at, signin_claim, signin_started_at, signin_outcome"
                " from public.account_connections where id = %s", (self.connection,)).fetchone()  # fmt: skip
            self.assertEqual(row, (True, None, None, None, None), outcome)

    def test_a_sign_in_persona_typed_and_that_failed_is_still_not_asked_for_again(self):
        for outcome in ("signin_rejected", "signin_not_confirmed", "signin_error", "signin_code_not_received", "unexpected_mfa"):
            self.end(outcome)
            self.assertEqual(self.site_state()["status"], "signin_failed", outcome)
            self.assertEqual(self.app(self.user, "select public.app_connect(%s)", SITE)["status"], "signin_failed", outcome)
            self.assertEqual(
                self.db.execute("select signin_outcome from public.account_connections where id = %s", (self.connection,)).fetchone()[0],
                outcome,
            )

    # -- who may do what -------------------------------------------------------------------

    def test_a_user_and_a_visitor_reach_the_table_and_the_pipelines_functions_in_no_way(self):
        self.put()
        for role in ("authenticated", "anon"):
            for query in (
                "select url from public.signin_views",
                f"select public.signin_view_put('{self.connection}', '{URL}')",
                f"select public.signin_view_done('{self.connection}')",
                f"select public.signin_view_close('{self.connection}')",
            ):
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query)
                self.assertIn("permission denied", str(caught.exception), (role, query))
                self.db.execute("reset role")
        for function in ("app_signin_view", "app_signin_done"):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute("set local role anon")
                self.db.execute(f"select public.{function}(%s)", (SITE,))
            self.assertIn("permission denied", str(caught.exception))
            self.db.execute("reset role")
            arguments = self.db.execute(
                f"select pg_get_function_identity_arguments('public.{function}(text)'::regprocedure)"
            ).fetchone()[0]
            self.assertEqual(arguments, "p_site text")  # a site, and no user id

    def test_a_connection_that_goes_takes_its_address_with_it(self):
        self.put()
        self.db.execute("delete from public.account_connections where id = %s", (self.connection,))
        self.assertEqual(self.db.execute("select count(*) from public.signin_views").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
