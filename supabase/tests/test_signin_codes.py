"""Step BR: a sign-in code the user types into the app, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_signin_codes.py
"""

import json
import unittest
import uuid

import psycopg

from test_app_door import build_database, profile, test_dsn

CODE = "482913"
SITE = "shop-a"


class SigninCodes(unittest.TestCase):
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

    def want(self, connection: str | None = None):
        return self.pipeline("select public.signin_code_want(%s)", connection or self.connection)

    def take(self, connection: str | None = None):
        return self.pipeline("select public.signin_code_take(%s)", connection or self.connection)

    def give(self, code: str | None = CODE, user: str | None = None, site: str = SITE):
        return self.app(user or self.user, "select public.app_signin_code(%s, %s)", site, code)

    def row(self, connection: str | None = None):
        return self.db.execute(
            "select code, given_at is not null, taken_at is not null from public.signin_codes where connection_id = %s",
            (connection or self.connection,),
        ).fetchone()

    def code_wanted(self, user: str | None = None, site: str = SITE) -> bool:
        sites = self.app(user or self.user, "select public.app_state()")["sites"]
        return {entry["site"]: entry["code_wanted"] for entry in sites}[site]

    def age(self, minutes: int, connection: str | None = None) -> None:
        """The ask was made so many minutes ago, in a sign-in that started a minute before it."""
        connection = connection or self.connection
        self.db.execute(
            "update public.signin_codes set wanted_at = now() - make_interval(mins => %s) where connection_id = %s",
            (minutes, connection),
        )
        self.db.execute(
            "update public.account_connections set signin_started_at = now() - make_interval(mins => %s) where id = %s",
            (minutes + 1, connection),
        )

    # -- the whole way -----------------------------------------------------------------

    def test_asked_for_given_taken_once_and_nothing_of_the_code_is_left(self):
        self.assertFalse(self.code_wanted())
        self.assertEqual(self.want(), {"wanted": True})
        self.assertEqual(self.row(), (None, False, False))
        self.assertTrue(self.code_wanted())
        self.assertEqual(self.take(), {"code": None})  # nothing given yet, and the ask stays open
        self.assertTrue(self.code_wanted())
        # Written the way a text shows it.
        self.assertEqual(self.give("482 913"), {"taken": True})
        self.assertEqual(self.row(), (CODE, True, False))
        self.assertFalse(self.code_wanted())  # the box goes away once a code is given
        self.assertEqual(self.take(), {"code": CODE})
        self.assertEqual(self.row(), (None, True, True))  # wiped as it was handed out
        self.assertEqual(self.take(), {"code": None})
        self.assertEqual(self.pipeline("select public.signin_code_close(%s)", self.connection), {"closed": True})

    def test_the_table_holds_a_code_and_three_moments_and_no_message(self):
        columns = self.db.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'public' and table_name = 'signin_codes' order by 1"
        ).fetchall()
        self.assertEqual([column[0] for column in columns], ["code", "connection_id", "given_at", "taken_at", "wanted_at"])

    # -- the ask -----------------------------------------------------------------------

    def test_only_a_sign_in_that_is_running_asks_and_only_once(self):
        self.refused(lambda: self.want(str(uuid.uuid4())), "connection not found")
        other = self.new_user()
        never_started = self.signing_in(other, started=None)
        self.refused(lambda: self.want(never_started), "no sign-in is running")
        long_ago = self.signing_in(other, "shop-b", started="now() - interval '16 minutes'")
        self.refused(lambda: self.want(long_ago), "no sign-in is running")
        self.want()
        self.refused(self.want, "asked for its code already")
        self.db.execute("update public.account_connections set signin_outcome = 'signin_rejected' where id = %s", (self.connection,))
        self.refused(self.want, "no sign-in is running")

    def test_a_new_sign_in_asks_again_and_starts_with_nothing(self):
        self.want()
        self.give()
        # The first sign-in ended without taking its code. A second one starts later.
        self.db.execute(
            "update public.signin_codes set wanted_at = now() - interval '10 minutes', given_at = now() - interval '9 minutes'"
            " where connection_id = %s", (self.connection,))  # fmt: skip
        self.assertEqual(self.take(), {"code": None})  # the old sign-in's code is not this sign-in's
        self.assertEqual(self.want(), {"wanted": True})
        self.assertEqual(self.row(), (None, False, False))
        self.assertTrue(self.code_wanted())

    # -- the user's code ---------------------------------------------------------------

    def test_a_code_is_taken_only_from_the_user_it_was_asked_of_for_that_site(self):
        self.want()
        stranger = self.new_user()
        self.assertEqual(self.give(user=stranger), {"taken": False})
        # A stranger whose own sign-in waits gives a code for their own connection only.
        theirs = self.signing_in(stranger)
        self.want(theirs)
        self.assertEqual(self.give("111111", user=stranger), {"taken": True})
        self.assertEqual((self.row(), self.row(theirs)), ((None, False, False), ("111111", True, False)))
        self.assertEqual(self.give(site="shop-b"), {"taken": False})
        self.assertEqual(self.give(site="no-such-site"), {"taken": False})
        self.assertEqual(self.take(), {"code": None})
        self.assertFalse(self.code_wanted(stranger, "shop-b"))
        self.refused(lambda: self.app(None, "select public.app_signin_code(%s, %s)", SITE, CODE), "sign in first")

    def test_what_is_no_code_is_not_taken_and_the_ask_stays_open(self):
        self.want()
        for value in ("12", "123", "123456789", "abcdef", "12ab56", "", None, "482913; drop", "４８２９１３"):
            self.assertEqual(self.give(value), {"taken": False}, value)
        self.assertEqual(self.row(), (None, False, False))
        for value in ("4829", "48291300", "482-913", " 482913 "):
            self.db.execute("update public.signin_codes set code = null, given_at = null where connection_id = %s", (self.connection,))
            self.assertEqual(self.give(value), {"taken": True}, value)

    def test_one_code_a_sign_in_and_none_that_comes_late_or_unasked(self):
        self.assertEqual(self.give(), {"taken": False})  # nobody asked
        self.assertIsNone(self.row())
        self.want()
        self.assertEqual(self.give(), {"taken": True})
        self.assertEqual(self.give("222222"), {"taken": False})  # a second code is not a correction
        self.assertEqual(self.row()[0], CODE)
        self.assertEqual(self.take(), {"code": CODE})
        self.assertEqual(self.give("333333"), {"taken": False})  # the code step is over
        self.assertEqual(self.row(), (None, True, True))

    def test_a_code_is_not_taken_three_minutes_after_the_ask_or_once_the_sign_in_ended(self):
        self.want()
        self.age(4)
        self.assertFalse(self.code_wanted())
        self.assertEqual(self.give(), {"taken": False})
        self.age(1)
        self.assertTrue(self.code_wanted())
        self.db.execute("update public.account_connections set signin_outcome = 'signin_code_not_received' where id = %s", (self.connection,))
        self.assertFalse(self.code_wanted())
        self.assertEqual(self.give(), {"taken": False})
        self.assertEqual(self.row(), (None, False, False))

    # -- the take ------------------------------------------------------------------------

    def test_a_code_is_never_handed_out_five_minutes_after_the_ask_and_is_wiped_all_the_same(self):
        self.want()
        self.give()
        self.age(6)
        self.assertEqual(self.take(), {"code": None})
        self.assertEqual(self.row(), (None, True, True))

    def test_a_sign_in_that_ended_takes_no_code_and_closing_wipes_what_is_left(self):
        self.want()
        self.give()
        self.db.execute("update public.account_connections set signin_outcome = 'signin_error' where id = %s", (self.connection,))
        self.assertEqual(self.take(), {"code": None})
        self.assertEqual(self.row()[0], CODE)  # still there: the welcome's close wipes it
        self.pipeline("select public.signin_code_close(%s)", self.connection)
        self.assertEqual(self.row(), (None, True, True))
        # Closing a connection that never asked is nothing.
        self.assertEqual(self.pipeline("select public.signin_code_close(%s)", str(uuid.uuid4())), {"closed": True})
        self.refused(lambda: self.pipeline("select public.signin_code_take(null)"), "connection_id is required")

    # -- who may do what -------------------------------------------------------------------

    def test_a_user_and_a_visitor_reach_the_table_and_the_pipelines_functions_in_no_way(self):
        self.want()
        self.give()
        for role in ("authenticated", "anon"):
            for query in (
                "select code from public.signin_codes",
                f"select public.signin_code_want('{self.connection}')",
                f"select public.signin_code_take('{self.connection}')",
                f"select public.signin_code_close('{self.connection}')",
            ):
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query)
                self.assertIn("permission denied", str(caught.exception), (role, query))
                self.db.execute("reset role")
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.db.execute("set local role anon")
            self.db.execute("select public.app_signin_code(%s, %s)", (SITE, CODE))
        self.assertIn("permission denied", str(caught.exception))
        self.db.execute("reset role")
        # The function takes a site and a code, and no user id.
        arguments = self.db.execute(
            "select pg_get_function_identity_arguments('public.app_signin_code(text, text)'::regprocedure)"
        ).fetchone()[0]
        self.assertEqual(arguments, "p_site text, p_code text")

    def test_a_connection_that_goes_takes_its_code_with_it(self):
        self.want()
        self.give()
        self.db.execute("delete from public.account_connections where id = %s", (self.connection,))
        self.assertEqual(self.db.execute("select count(*) from public.signin_codes").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
