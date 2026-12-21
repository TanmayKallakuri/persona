"""Step AW: a viewed item is stored once, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_viewed_items.py
"""

import json
import unittest
import uuid

import psycopg

from test_app_door import build_database, test_dsn


class ViewedItems(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test did
        self.db.execute("set local role service_role")  # the pipeline's own role

    def new_user(self) -> str:
        user = str(uuid.uuid4())
        self.db.execute("reset role")
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        self.db.execute("set local role service_role")
        return user

    def listed(
        self, user: str, ref: str, day: str = "2026-03-05", site: str = "shop-a",
        kind: str = "viewed", collector: str = "session",
    ) -> int:  # fmt: skip
        """One item of a list page, as the reader stores it: the day of the read. The
        reply is how many rows were inserted."""
        event = {"collector": collector, "type": kind, "occurred_at": f"{day}T00:00:00Z", "item_ref": ref,
                 "payload": {"name": "Cordless drill"}, "raw_ref": f"https://{site}.invalid/account/recently-viewed"}  # fmt: skip
        return self.db.execute(
            "select inserted from public.ingest_events(%s, %s, null, %s::jsonb)", (user, site, json.dumps([event]))
        ).fetchone()[0]

    def count(self, user: str) -> int:
        return self.db.execute("select count(*) from public.events where user_id = %s", (user,)).fetchone()[0]

    def test_a_viewed_item_is_stored_once_for_its_user_and_site(self):
        user, other = self.new_user(), self.new_user()
        self.assertEqual(self.listed(user, "recently-viewed:1"), 1)
        # The same list read on a later day adds nothing.
        self.assertEqual(self.listed(user, "recently-viewed:1", day="2026-03-09"), 0)
        self.assertEqual(self.count(user), 1)
        # Another item, another site and another user are each stored.
        self.assertEqual(self.listed(user, "recently-viewed:2"), 1)
        self.assertEqual(self.listed(user, "recently-viewed:1", site="shop-b"), 1)
        self.assertEqual(self.listed(other, "recently-viewed:1"), 1)
        self.assertEqual((self.count(user), self.count(other)), (3, 1))

    def test_the_index_holds_only_viewed_items_of_a_signed_in_read(self):
        user = self.new_user()
        self.assertEqual(self.listed(user, "recently-viewed:1"), 1)
        # A saved item with the same key is another thing.
        self.assertEqual(self.listed(user, "recently-viewed:1", kind="saved"), 1)
        # A viewed event from an export is held to its time only, as before.
        self.assertEqual(self.listed(user, "recently-viewed:1", collector="export", day="2026-03-06"), 1)
        self.assertEqual(self.listed(user, "recently-viewed:1", collector="export", day="2026-03-07"), 1)
        self.assertEqual(self.listed(user, "recently-viewed:1", collector="export", day="2026-03-07"), 0)
        self.assertEqual(self.count(user), 4)
        # A direct insert of the same viewed item is refused by the index.
        with self.assertRaises(psycopg.errors.UniqueViolation) as caught, self.db.transaction():
            self.db.execute(
                "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload, raw_ref)"
                " values (%s, 'shop-a', 'session', 'viewed', '2026-04-01T00:00:00Z', 'recently-viewed:1', '{}', 'x')",
                (user,),
            )
        self.assertIn("events_session_viewed_once", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
