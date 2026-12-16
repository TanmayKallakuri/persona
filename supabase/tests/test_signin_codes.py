"""Step AL: a forwarded sign-in code, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_signin_codes.py
"""

import hashlib
import unittest
import uuid

import psycopg

from test_app_door import build_database, test_dsn

TOKEN = "forwarding-token-0001-" + "a" * 40
TEXT = "Your Example code is 482913. Do not share it."
OTHER_TOKEN = "another-users-token-0002-" + "b" * 40


class SigninCodes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test left open
        self.user = self.new_user(TOKEN)

    def new_user(self, token: str) -> str:
        user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        self.db.execute(
            "insert into public.signin_code_tokens (user_id, token_hash) values (%s, %s)",
            (user, hashlib.sha256(token.encode()).hexdigest()),
        )
        return user

    def call(self, query: str, *args):
        """As the code and dream functions call the database: with the service role."""
        self.db.execute("set local role service_role")
        try:
            return self.db.execute(query, args).fetchone()[0]
        finally:
            if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
                self.db.execute("reset role")

    def stored(self) -> list[tuple]:
        return self.db.execute("select user_id::text, code from public.signin_codes order by received_at").fetchall()

    def test_a_forwarded_code_is_kept_without_its_message_and_taken_once(self):
        self.call("select public.signin_code_put(%s, %s)", TOKEN, TEXT)
        self.assertEqual(self.stored(), [(self.user, "482913")])
        columns = self.db.execute(
            "select column_name from information_schema.columns"
            " where table_schema = 'public' and table_name = 'signin_codes' order by 1"
        ).fetchall()
        self.assertEqual([column[0] for column in columns], ["code", "id", "received_at", "user_id"])
        self.assertEqual(self.call("select public.signin_code_take(%s)", self.user), {"code": "482913"})
        self.assertEqual(self.call("select public.signin_code_take(%s)", self.user), {"code": None})

    def test_a_wrong_token_and_a_text_with_no_code_store_nothing_and_say_nothing(self):
        for token, text in (("not-the-token-" + "c" * 40, TEXT), ("short", TEXT), (None, TEXT),
                            (TOKEN, "no code here 12"), (TOKEN, None),
                            (TOKEN, "a number too long 123456789"),
                            # Two numbers and no way to tell which is the code: none is kept.
                            (TOKEN, "Your card ending 4321: the code is 884211"),
                            (TOKEN, TEXT + " Call 415-555-0010 with questions.")):  # fmt: skip
            self.assertEqual(self.call("select public.signin_code_put(%s, %s)::text", token, text), "")
        self.assertEqual(self.stored(), [])

    def test_the_newest_code_is_taken_an_old_one_is_not_and_another_users_stays(self):
        other = self.new_user(OTHER_TOKEN)
        self.call("select public.signin_code_put(%s, %s)", OTHER_TOKEN, "code 7777")
        self.db.execute(
            "insert into public.signin_codes (user_id, code, received_at) values"
            " (%s, '1111', now() - interval '6 minutes'), (%s, '2222', now() - interval '2 minutes'),"
            " (%s, '3333', now() - interval '1 minute')",
            (self.user, self.user, self.user),
        )
        self.assertEqual(self.call("select public.signin_code_take(%s)", self.user), {"code": "3333"})
        self.assertEqual(self.stored(), [(other, "7777")])  # every code of the user is gone
        self.db.execute("insert into public.signin_codes (user_id, code, received_at) values (%s, '1111', now() - interval '6 minutes')", (self.user,))
        self.assertEqual(self.call("select public.signin_code_take(%s)", self.user), {"code": None})
        # A message with a good token clears anybody's code older than five minutes.
        self.db.execute("insert into public.signin_codes (user_id, code, received_at) values (%s, '1111', now() - interval '6 minutes')", (self.user,))
        self.call("select public.signin_code_put(%s, %s)", OTHER_TOKEN, "code 8888")
        self.assertEqual(self.stored(), [(other, "7777"), (other, "8888")])

    def test_the_line_a_site_writes_for_the_phone_wins_over_other_numbers(self):
        texts = {
            "Your code expires 12/16/2026.\n\n@example.com #747723": "747723",
            "747723 is your Example code. Ref 55501234\n@example.com #747723 %pay.example.com\n": "747723",
            "Use 4821 to sign in.": "4821",
        }
        for text, code in texts.items():
            self.call("select public.signin_code_put(%s, %s)", TOKEN, text)
            self.assertEqual(self.call("select public.signin_code_take(%s)", self.user), {"code": code}, text)

    def test_a_strangers_call_writes_nothing(self):
        # An old code stays where it is: only a message with a good token clears it.
        self.db.execute("insert into public.signin_codes (user_id, code, received_at) values (%s, '1111', now() - interval '6 minutes')", (self.user,))
        self.call("select public.signin_code_put(%s, %s)", "not-the-token-" + "c" * 40, TEXT)
        self.assertEqual(self.stored(), [(self.user, "1111")])

    def test_a_user_and_a_visitor_reach_neither_the_tables_nor_the_functions(self):
        for role in ("authenticated", "anon"):
            for query in (
                "select count(*) from public.signin_codes",
                "select count(*) from public.signin_code_tokens",
                f"select public.signin_code_take('{self.user}')",
                "select public.signin_code_put('x', '123456')",
            ):
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query)
                self.assertIn("permission denied", str(caught.exception), (role, query))
        # The pipeline's role reads the hashes and writes none.
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.db.execute("set local role service_role")
            self.db.execute("delete from public.signin_code_tokens")
        self.assertIn("permission denied", str(caught.exception))

    def test_the_codes_and_the_token_go_with_the_account(self):
        self.call("select public.signin_code_put(%s, %s)", TOKEN, TEXT)
        self.db.execute("delete from auth.users where id = %s", (self.user,))
        self.assertEqual(self.stored(), [])
        self.assertEqual(self.db.execute("select count(*) from public.signin_code_tokens").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
