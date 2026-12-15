"""Step Z: connecting Google, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_google.py

The Vault here is the stand-in from bootstrap.sql: the same names and rights, with no
encryption. What is tested is who may reach a token and when one is thrown away.
"""

import hashlib
import json
import re
import sys
import unittest
import uuid

import psycopg

from test_app_door import DSN, build_database, profile, test_dsn

BACK = "exp://127.0.0.1:8081/--/google"
HEX64 = re.compile(r"[0-9a-f]{64}")
TOKEN = "1//test-refresh-token-" + "x" * 40
SCOPES = ["openid", "email", "https://www.googleapis.com/auth/calendar.events.readonly"]


class Google(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()
        with psycopg.connect(test_dsn(), autocommit=True) as db:
            db.execute("update public.site_registry set practice = true where site in ('shop-a', 'shop-b')")

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test left open

    # -- helpers ---------------------------------------------------------------------

    def one(self, query: str, *args):
        return self.db.execute(query, args).fetchone()[0]

    def back_to_owner(self) -> None:
        if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
            self.db.execute("reset role")

    def call(self, user: str | None, query: str, *args):
        """Run one query as the signed-in user, then go back to the owner."""
        self.db.execute("set local role authenticated")
        claims = json.dumps({"sub": user, "role": "authenticated"}) if user else ""
        self.db.execute("select set_config('request.jwt.claims', %s, true)", (claims,))
        try:
            return self.one(query, *args)
        finally:
            self.back_to_owner()

    def pipeline(self, query: str, *args):
        """Run one query as the google function does: the service role."""
        self.db.execute("set local role service_role")
        try:
            return self.one(query, *args)
        finally:
            self.back_to_owner()

    def refused(self, words: str, run, *args) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            run(*args)
        self.assertIn(words, str(caught.exception))

    def new_user(self) -> str:
        user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        return user

    def begin(self, user: str, back: str = BACK) -> str:
        return self.call(user, "select public.app_google_begin(%s)", back)["state"]

    def answer(self, state: str, token: str = TOKEN, name: str | None = "Ada Lovelace", sub: str = "1234567890") -> dict:
        return self.pipeline(
            "select public.google_signin_answer(%s, %s, %s, %s, %s::text[], %s)",
            state, sub, "ada@example.com", name, SCOPES, token,
        )  # fmt: skip

    def finish(self, user: str, code: str | None) -> bool:
        return self.call(user, "select public.app_google_finish(%s)", code)["connected"]

    def connected(self, token: str = TOKEN) -> str:
        """A user who went through the whole sign-in."""
        user = self.new_user()
        self.assertTrue(self.finish(user, self.answer(self.begin(user), token)["link_code"]))
        return user

    def secrets(self) -> list[str]:
        return sorted(row[0] for row in self.db.execute("select secret from vault.secrets").fetchall())

    def signin(self, user: str) -> tuple | None:
        return self.db.execute(
            "select answered_at is not null, token_secret is not null from public.google_signins where user_id = %s", (user,)
        ).fetchone()

    def connection(self, user: str) -> tuple | None:
        return self.db.execute(
            "select status, google_sub, email, name, scopes from public.google_connections where user_id = %s", (user,)
        ).fetchone()

    def google_in_state(self, user: str) -> dict:
        return self.call(user, "select public.app_state()")["google"]

    # -- beginning -------------------------------------------------------------------

    def test_a_sign_in_begins_with_a_state_only_its_user_holds(self):
        user = self.new_user()
        state = self.begin(user)
        self.assertRegex(state, HEX64)
        self.assertEqual(self.signin(user), (False, False))
        self.assertEqual(self.pipeline("select public.google_signin_peek(%s)", state), {"waiting": True})
        self.assertEqual(self.google_in_state(user), {"status": "not_connected"})
        # Another user's begin gives another state.
        self.assertNotEqual(self.begin(self.new_user()), state)

    def test_the_return_address_is_the_apps_own_and_never_a_web_page(self):
        user = self.new_user()
        for back in (
            "https://evil.example/collect", "http://127.0.0.1/", "javascript:alert(1)", "", None,
            "exp://host/--/google?next=https://evil.example", "exp://host/--/google#x", "exp://host/a b",
            "persona:google", "EXP://host/--/google", "exp://" + "a" * 301,
        ):  # fmt: skip
            self.refused("the return address is not the app's", self.begin, user, back)
        self.assertIsNone(self.signin(user))
        for back in ("exp://192.168.1.20:8081/--/google", "persona://google"):
            self.assertRegex(self.begin(user, back), HEX64)

    def test_a_caller_who_is_not_signed_in_or_whose_account_is_gone_begins_nothing(self):
        self.refused("sign in first", self.begin, None)
        self.refused("sign in first", self.begin, str(uuid.uuid4()))
        self.assertEqual(self.one("select count(*) from public.google_signins"), 0)

    def test_a_new_sign_in_replaces_the_one_before_and_throws_its_token_away(self):
        user = self.new_user()
        first = self.begin(user)
        self.answer(first)
        self.assertEqual(self.secrets(), [TOKEN])
        second = self.begin(user)
        self.assertNotEqual(second, first)
        self.assertEqual(self.secrets(), [])
        self.refused("not waiting", self.pipeline, "select public.google_signin_peek(%s)", first)
        self.assertEqual(self.pipeline("select public.google_signin_peek(%s)", second), {"waiting": True})

    def test_sign_ins_nobody_finished_are_cleared_after_an_hour_with_their_tokens(self):
        old, older, fresh = self.new_user(), self.new_user(), self.new_user()
        self.answer(self.begin(old), "1//old-token-" + "o" * 30)
        self.begin(older)
        self.answer(self.begin(fresh), "1//fresh-token-" + "f" * 30)
        self.db.execute(
            "update public.google_signins set created_at = now() - interval '61 minutes' where user_id = any(%s)",
            ([old, older],),
        )
        self.begin(self.new_user())
        self.assertEqual((self.signin(old), self.signin(older), self.signin(fresh)), (None, None, (True, True)))
        self.assertEqual(self.secrets(), ["1//fresh-token-" + "f" * 30])

    # -- the google function's side ----------------------------------------------------

    def test_a_state_that_is_unknown_late_or_answered_is_not_waiting(self):
        user = self.new_user()
        state = self.begin(user)
        self.refused("not waiting", self.pipeline, "select public.google_signin_peek(%s)", "0" * 64)
        self.refused("not waiting", self.pipeline, "select public.google_signin_peek(%s)", None)
        with self.db.transaction(force_rollback=True):
            self.db.execute("update public.google_signins set created_at = now() - interval '11 minutes'")
            self.refused("not waiting", self.pipeline, "select public.google_signin_peek(%s)", state)
            self.refused("not waiting", self.answer, state)
            self.assertEqual(self.secrets(), [])
        self.answer(state)
        self.refused("not waiting", self.pipeline, "select public.google_signin_peek(%s)", state)

    def test_an_answer_puts_the_token_in_the_vault_and_gives_back_a_link_code_kept_only_as_a_hash(self):
        user = self.new_user()
        reply = self.answer(self.begin(user))
        self.assertEqual(set(reply), {"return_to", "link_code"})
        self.assertEqual(reply["return_to"], BACK)
        self.assertRegex(reply["link_code"], HEX64)
        self.assertEqual(self.secrets(), [TOKEN])
        row = self.db.execute(
            "select link_code_hash, google_sub, email, name, scopes, token_secret::text from public.google_signins"
            " where user_id = %s",
            (user,),
        ).fetchone()
        self.assertEqual(row[0], hashlib.sha256(reply["link_code"].encode()).hexdigest())
        self.assertEqual(row[1:5], ("1234567890", "ada@example.com", "Ada Lovelace", SCOPES))
        # The token is in no column of ours: only the id of its secret is.
        text = json.dumps([str(value) for value in row])
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(reply["link_code"], text)
        self.assertEqual(self.one("select decrypted_secret from vault.decrypted_secrets where id = %s::uuid", row[5]), TOKEN)
        # Nothing is connected yet.
        self.assertIsNone(self.connection(user))
        self.assertEqual(self.google_in_state(user), {"status": "not_connected"})

    def test_a_state_is_answered_once(self):
        user = self.new_user()
        state = self.begin(user)
        self.answer(state)
        self.refused("not waiting", self.answer, state, "1//another-token-" + "y" * 30)
        self.assertEqual(self.secrets(), [TOKEN])

    def test_an_answer_that_names_no_account_token_or_scope_stores_nothing(self):
        user = self.new_user()
        state = self.begin(user)
        for words, sub, token, scopes in (
            ("Google named no account", None, TOKEN, SCOPES),
            ("Google named no account", "abc", TOKEN, SCOPES),
            ("Google named no account", "1" * 41, TOKEN, SCOPES),
            ("Google gave no refresh token", "123", None, SCOPES),
            ("Google gave no refresh token", "123", "short", SCOPES),
            ("Google gave no refresh token", "123", "with a blank in it " + "x" * 20, SCOPES),
            ("Google gave no refresh token", "123", "x" * 2001, SCOPES),
            ("Google named no scope", "123", TOKEN, []),
            ("Google named no scope", "123", TOKEN, None),
        ):
            self.refused(
                words, self.pipeline,
                "select public.google_signin_answer(%s, %s, 'a@b.co', 'A', %s::text[], %s)", state, sub, scopes, token,
            )  # fmt: skip
        self.assertEqual((self.signin(user), self.secrets()), ((False, False), []))

    def test_a_name_or_an_address_that_cannot_be_kept_is_left_out_and_the_sign_in_goes_on(self):
        user = self.new_user()
        reply = self.pipeline(
            "select public.google_signin_answer(%s, '123', %s, %s, %s::text[], %s)",
            self.begin(user), "x" * 321, "  Ada \n  " + "L" * 80, SCOPES, TOKEN,
        )  # fmt: skip
        self.assertTrue(self.finish(user, reply["link_code"]))
        self.assertEqual(self.connection(user)[2:4], (None, None))
        other = self.new_user()
        reply = self.answer(self.begin(other), name="  Ada   Lovelace \n")
        self.assertTrue(self.finish(other, reply["link_code"]))
        self.assertEqual(self.connection(other)[3], "Ada Lovelace")

    def test_a_sign_in_the_user_refused_at_google_is_over(self):
        user = self.new_user()
        state = self.begin(user)
        self.assertEqual(self.pipeline("select public.google_signin_refused(%s)", state), {"return_to": BACK})
        self.assertIsNone(self.signin(user))
        self.refused("not waiting", self.pipeline, "select public.google_signin_refused(%s)", state)
        # One that was answered is not ended this way: its token waits for the app.
        state = self.begin(user)
        self.answer(state)
        self.refused("not waiting", self.pipeline, "select public.google_signin_refused(%s)", state)
        self.assertEqual((self.signin(user), self.secrets()), ((True, True), [TOKEN]))

    # -- finishing ---------------------------------------------------------------------

    def test_the_user_who_began_finishes_with_the_link_code_and_is_connected(self):
        user = self.new_user()
        code = self.answer(self.begin(user))["link_code"]
        self.assertTrue(self.finish(user, code))
        self.assertEqual(self.connection(user), ("connected", "1234567890", "ada@example.com", "Ada Lovelace", SCOPES))
        self.assertIsNone(self.signin(user))
        self.assertEqual(self.secrets(), [TOKEN])
        self.assertEqual(self.google_in_state(user), {"status": "connected", "email": "ada@example.com"})
        # The code works once.
        self.assertFalse(self.finish(user, code))
        self.assertEqual(self.connection(user)[0], "connected")

    def test_a_link_code_in_somebody_elses_hands_connects_nobody(self):
        began, other = self.new_user(), self.new_user()
        code = self.answer(self.begin(began))["link_code"]
        # The other user's app is handed the code, with no sign-in of its own and with one.
        self.assertFalse(self.finish(other, code))
        self.begin(other)
        self.assertFalse(self.finish(other, code))
        self.assertEqual((self.connection(other), self.connection(began)), (None, None))
        # The one who began is not hurt by it, and still finishes.
        self.assertEqual(self.signin(began), (True, True))
        self.assertTrue(self.finish(began, code))
        self.assertEqual(self.secrets(), [TOKEN])

    def test_a_wrong_code_ends_the_sign_in_and_throws_the_token_away(self):
        for wrong in ("0" * 64, "f" * 63, "", None, "not hex" * 10):
            user = self.new_user()
            code = self.answer(self.begin(user))["link_code"]
            self.assertFalse(self.finish(user, wrong))
            self.assertEqual((self.signin(user), self.secrets()), (None, []))
            self.assertFalse(self.finish(user, code))  # the right one comes too late
            self.assertIsNone(self.connection(user))

    def test_a_code_that_comes_after_ten_minutes_or_before_any_answer_connects_nobody(self):
        user = self.new_user()
        code = self.answer(self.begin(user))["link_code"]
        self.db.execute("update public.google_signins set answered_at = now() - interval '11 minutes'")
        self.assertFalse(self.finish(user, code))
        self.assertEqual((self.connection(user), self.secrets()), (None, []))
        self.begin(user)
        self.assertFalse(self.finish(user, "0" * 64))
        self.assertIsNone(self.connection(user))

    def test_connecting_again_replaces_the_account_and_throws_the_old_token_away(self):
        user = self.connected("1//first-token-" + "a" * 30)
        reply = self.pipeline(
            "select public.google_signin_answer(%s, '987', 'new@example.com', 'New Name', %s::text[], %s)",
            self.begin(user), ["openid"], "1//second-token-" + "b" * 30,
        )  # fmt: skip
        # Until the app finishes, the account that was connected stays as it was.
        self.assertEqual(self.connection(user)[1], "1234567890")
        self.assertEqual(self.pipeline("select public.google_refresh_token(%s)", user)["refresh_token"], "1//first-token-" + "a" * 30)
        self.assertTrue(self.finish(user, reply["link_code"]))
        self.assertEqual(self.connection(user), ("connected", "987", "new@example.com", "New Name", ["openid"]))
        self.assertEqual(self.secrets(), ["1//second-token-" + "b" * 30])

    # -- the token ---------------------------------------------------------------------

    def test_the_pipeline_reads_the_token_of_a_connected_account_only(self):
        user = self.connected()
        self.assertEqual(
            self.pipeline("select public.google_refresh_token(%s)", user), {"refresh_token": TOKEN, "scopes": SCOPES}
        )
        self.refused("not connected", self.pipeline, "select public.google_refresh_token(%s)", str(uuid.uuid4()))
        self.refused("not connected", self.pipeline, "select public.google_refresh_token(%s)", None)
        # A sign-in that was answered and not finished gives no token.
        waiting = self.new_user()
        self.answer(self.begin(waiting), "1//waiting-token-" + "w" * 30)
        self.refused("not connected", self.pipeline, "select public.google_refresh_token(%s)", waiting)

    def test_a_token_google_no_longer_takes_marks_the_account_and_is_not_handed_out_again(self):
        user = self.connected()
        self.assertEqual(self.pipeline("select public.google_token_checked(%s, true)", user), {"status": "connected"})
        self.assertTrue(self.one("select checked_at is not null from public.google_connections where user_id = %s", user))
        self.assertEqual(self.pipeline("select public.google_token_checked(%s, false)", user), {"status": "needs_sign_in"})
        self.assertEqual(self.google_in_state(user), {"status": "needs_sign_in", "email": "ada@example.com"})
        self.refused("not connected", self.pipeline, "select public.google_refresh_token(%s)", user)
        # A later good word does not bring it back: only a new sign-in does.
        self.assertEqual(self.pipeline("select public.google_token_checked(%s, true)", user), {"status": "needs_sign_in"})
        self.assertTrue(self.finish(user, self.answer(self.begin(user), "1//new-token-" + "n" * 30)["link_code"]))
        self.assertEqual(self.google_in_state(user)["status"], "connected")
        self.assertEqual(self.secrets(), ["1//new-token-" + "n" * 30])
        self.refused("not connected", self.pipeline, "select public.google_token_checked(%s, false)", str(uuid.uuid4()))

    def test_the_token_goes_with_the_connection_and_with_the_account(self):
        first, second, third = self.connected("1//token-one-" + "1" * 30), self.connected("1//token-two-" + "2" * 30), self.new_user()
        self.answer(self.begin(third), "1//token-three-" + "3" * 30)
        self.db.execute("delete from public.google_connections where user_id = %s", (first,))
        self.assertEqual(self.secrets(), ["1//token-three-" + "3" * 30, "1//token-two-" + "2" * 30])
        self.assertEqual(self.call(second, "select public.app_delete_everything()"), {"deleted": True})
        self.assertEqual(self.secrets(), ["1//token-three-" + "3" * 30])
        self.db.execute("delete from auth.users where id = %s", (third,))
        self.assertEqual(self.secrets(), [])

    # -- what the app is told ----------------------------------------------------------

    def test_the_greeting_uses_googles_name_when_no_site_gave_one(self):
        user = self.connected()
        self.assertEqual(self.call(user, "select public.app_state()")["name"], "Ada Lovelace")
        self.db.execute(
            "insert into public.account_connections (user_id, site, profile_name, status, signed_in_at, account_name)"
            " values (%s, 'shop-a', %s, 'signed_in', now(), 'Site Name')",
            (user, profile()),
        )
        self.assertEqual(self.call(user, "select public.app_state()")["name"], "Site Name")
        nobody = self.new_user()
        self.assertIsNone(self.call(nobody, "select public.app_state()")["name"])

    def test_the_state_holds_no_token_no_state_and_no_code(self):
        user = self.new_user()
        state = self.begin(user)
        code = self.answer(state)["link_code"]
        told = json.dumps(self.call(user, "select public.app_state()"))
        self.assertTrue(self.finish(user, code))
        told += json.dumps(self.call(user, "select public.app_state()"))
        for secret in (TOKEN, state, code, "1234567890"):
            self.assertNotIn(secret, told)
        self.assertNotIn("scopes", told)

    # -- who may do what ---------------------------------------------------------------

    def test_a_user_and_a_visitor_reach_no_table_no_vault_and_no_function_of_the_pipeline(self):
        user = self.connected()
        for role in ("authenticated", "anon"):
            for query in (
                "select count(*) from public.google_connections",
                "select count(*) from public.google_signins",
                "select count(*) from vault.secrets",
                "select count(*) from vault.decrypted_secrets",
                "select vault.create_secret('x')",
                "select public.google_refresh_token(%s)",
                "select public.google_token_checked(%s, false)",
                "select public.google_signin_peek(%s)",
                "select public.google_signin_refused(%s)",
                "select public.google_signin_answer(%s, '1', 'a@b.co', 'A', array['openid'], 'x')",
                "select public.google_random_hex()",
                "select public.google_code_hash(%s)",
            ):
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query, (user,) if "%s" in query else None)
                # Refused at the door itself: a function that could be entered and then
                # failed on a table inside would be one mistake away from open.
                if "vault." in query:
                    door = "schema vault"
                elif "select public." in query:
                    door = "function"
                else:
                    door = "table"
                self.assertIn(f"permission denied for {door}", str(caught.exception), (role, query))

    def test_the_pipeline_begins_and_finishes_nothing_and_writes_no_connection_by_hand(self):
        user = self.new_user()
        for query in (
            "insert into public.google_connections (user_id, google_sub, scopes, token_secret)"
            " values (%s, '1', array['openid'], gen_random_uuid())",
            "insert into public.google_signins (user_id, state, return_to) values (%s, repeat('a', 64), 'exp://x')",
            "delete from public.google_connections where user_id = %s",
        ):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute("set local role service_role")
                self.db.execute(query, (user,))
            self.assertIn("permission denied", str(caught.exception), query)
        # The app's two functions go by the caller's own sign-in: with no user there is none.
        self.refused("sign in first", self.pipeline, "select public.app_google_begin(%s)", BACK)
        self.refused("sign in first", self.pipeline, "select public.app_google_finish(%s)", "0" * 64)


if __name__ == "__main__":
    if not DSN:
        sys.exit("Set PERSONA_SQL_TEST_DSN to a throwaway Postgres. Nothing was run.")
    unittest.main()
