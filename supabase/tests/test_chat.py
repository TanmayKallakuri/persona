"""Step AQ: the chat's notes, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_chat.py
"""

import json
import unittest
import uuid

import psycopg

from test_app_door import build_database, test_dsn

MODEL = "deepseek-v4-1-flash"


class ChatNotes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test did
        self.user = self.new_user(dream=True)
        self.db.execute("set local role service_role")  # the backend's own role

    def new_user(self, dream: bool = False) -> str:
        user = str(uuid.uuid4())
        self.db.execute("reset role")
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        if dream:
            self.db.execute(
                "insert into public.dreams (id, user_id, sites, max_jobs, status) values (%s, %s, array['shop-a'], 9, 'finished')",
                (str(uuid.uuid4()), user),
            )
        self.db.execute("set local role service_role")
        return user

    def one(self, query: str, *args):
        return self.db.execute(query, args).fetchone()[0]

    def put(self, notes, user: str | None = None) -> int:
        return self.one("select public.chat_notes_put(%s, %s, %s::jsonb)", user or self.user, MODEL, json.dumps(notes))

    def refused(self, message: str, notes, user: str | None = None) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.put(notes, user)
        self.assertIn(message, str(caught.exception))

    def test_a_chat_opens_once_a_dream_has_started(self):
        other = self.new_user()
        self.assertIs(self.one("select public.chat_begin(%s)", self.user), True)
        self.assertIs(self.one("select public.chat_begin(%s)", other), False)
        self.refused("no dream yet", [{"text": "The person likes tea.", "sensitive": False}], other)

    def test_notes_are_stored_and_a_dream_gets_the_sensitive_ones_first(self):
        self.assertEqual(self.put([{"text": "The person runs every morning.", "sensitive": False}]), 1)
        self.assertEqual(self.put([]), 0)
        self.assertEqual(
            self.put([{"text": "The person has asthma.", "sensitive": True}, {"text": "The person likes tea.", "sensitive": False}]), 2
        )
        self.db.execute("update public.chat_notes set created_at = now() + interval '1 minute' where text like '%%tea%%'")
        rows = self.db.execute("select text, sensitive from public.chat_notes_for_dream(%s)", (self.user,)).fetchall()
        self.assertEqual(
            rows,
            [("The person has asthma.", True), ("The person likes tea.", False), ("The person runs every morning.", False)],
        )
        self.assertEqual(self.one("select count(*) from public.chat_notes_for_dream(%s, 1)", self.user), 1)
        self.assertEqual(self.one("select distinct model from public.chat_notes where user_id = %s", self.user), MODEL)
        # Another user's dream gets none of them.
        self.assertEqual(self.one("select count(*) from public.chat_notes_for_dream(%s)", self.new_user(dream=True)), 0)

    def test_what_is_not_a_note_is_refused_and_nothing_of_the_call_is_stored(self):
        good = {"text": "The person likes tea.", "sensitive": False}
        self.refused("three at most", [good] * 4)
        self.refused("three at most", {"text": "x"})
        for bad in ({"text": 5, "sensitive": False}, {"text": "x"}, {"text": "x", "sensitive": "yes"}, "a note"):
            self.refused("a note needs", [good, bad])
        for text in ("", "x" * 201, "two\nlines"):
            self.refused("chat_notes_text", [good, {"text": text, "sensitive": False}])
        self.assertEqual(self.one("select count(*) from public.chat_notes where user_id = %s", self.user), 0)

    def test_a_user_holds_two_thousand_notes_and_no_more(self):
        self.db.execute(
            "insert into public.chat_notes (user_id, text, model) select %s, 'note ' || n, %s from generate_series(1, 1999) n",
            (self.user, MODEL),
        )
        two = [{"text": "One.", "sensitive": False}, {"text": "Two.", "sensitive": False}]
        self.assertEqual(self.put(two), 0)  # all of them or none
        self.assertEqual(self.put(two[:1]), 1)
        self.assertEqual(self.put(two[:1]), 0)
        self.assertEqual(self.one("select count(*) from public.chat_notes where user_id = %s", self.user), 2000)

    def test_a_deleted_account_takes_its_notes_with_it(self):
        self.put([{"text": "The person likes tea.", "sensitive": False}])
        self.db.execute("reset role")
        self.db.execute("delete from auth.users where id = %s", (self.user,))
        self.assertEqual(self.one("select count(*) from public.chat_notes where user_id = %s", self.user), 0)

    def test_nobody_but_the_backend_reaches_any_of_it(self):
        self.db.execute("reset role")
        for role in ("anon", "authenticated"):
            for query in (
                "select count(*) from public.chat_notes",
                f"select public.chat_begin('{self.user}')",
                f"select public.chat_notes_put('{self.user}', 'm', '[]')",
                f"select * from public.chat_notes_for_dream('{self.user}')",
            ):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=f"{role}: {query}"), self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query)


if __name__ == "__main__":
    unittest.main()
