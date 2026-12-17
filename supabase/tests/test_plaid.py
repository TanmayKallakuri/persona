"""Step AE: what is kept of a bank connected through Plaid, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_plaid.py
"""

import json
import unittest
import uuid

import psycopg

from test_app_door import build_database, test_dsn

LINK = "link-sandbox-af1a0311-da53-4636-b754-dd15cc058176"
TOKEN = "access-sandbox-1b2c3d4e-0000-4000-8000-000000000001"
OTHER = "access-sandbox-1b2c3d4e-0000-4000-8000-000000000002"


class Plaid(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test left open
        self.user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (self.user,))

    def call(self, query: str, *args):
        """As the plaid function calls the database: with the service role."""
        self.db.execute("set local role service_role")
        try:
            return self.db.execute(query, args).fetchone()[0]
        finally:
            if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
                self.db.execute("reset role")

    def one(self, query: str, *args):
        return self.db.execute(query, args).fetchone()[0]

    def keep(self, item: str = "item-0001", token: str = TOKEN, bank: str | None = "First Platypus Bank"):
        self.call("select public.plaid_item_keep(%s, %s, %s, %s)", self.user, item, token, bank)

    def as_app(self, query: str, user: str | None = None):
        """As the app calls the database: signed in as the user."""
        claims = json.dumps({"sub": user or self.user, "role": "authenticated"})
        self.db.execute("select set_config('request.jwt.claims', %s, true)", (claims,))
        self.db.execute("set local role authenticated")
        try:
            return self.db.execute(query).fetchone()[0]
        finally:
            if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
                self.db.execute("reset role")

    def begin(self) -> str:
        """The app begins, and Plaid's page is made for the try."""
        state = self.as_app("select public.app_plaid_begin()")["state"]
        self.call("select public.plaid_link_begin(%s, %s)", self.call("select public.plaid_link_peek(%s)", state), LINK)
        return state

    def test_the_app_begins_and_the_state_names_the_user_once(self):
        first = self.as_app("select public.app_plaid_begin()")["state"]
        state = self.as_app("select public.app_plaid_begin()")["state"]
        self.assertRegex(state, "^[0-9a-f]{64}$")
        self.assertNotEqual(first, state)
        # A new try took the place of the first.
        self.assertIsNone(self.call("select public.plaid_link_peek(%s)", first))
        self.assertEqual(str(self.call("select public.plaid_link_peek(%s)", state)), self.user)
        self.assertIsNone(self.call("select public.plaid_link_held(%s)", self.user))
        self.assertIs(self.call("select public.plaid_link_begin(%s, %s)", self.user, LINK), True)
        # A second page for the same try is not kept, and the function says so.
        self.assertIs(self.call("select public.plaid_link_begin(%s, %s)", self.user, "link-sandbox-a-second-page-0000"), False)
        self.assertIsNone(self.call("select public.plaid_link_user(%s)", "link-sandbox-a-second-page-0000"))
        # With Plaid's page made, the state opens nothing more.
        self.assertIsNone(self.call("select public.plaid_link_peek(%s)", state))
        self.assertEqual(self.call("select public.plaid_link_held(%s)", self.user), LINK)
        self.assertEqual(str(self.call("select public.plaid_link_user(%s)", LINK)), self.user)
        self.assertEqual(self.one("select count(*) from public.plaid_links where user_id = %s", self.user), 1)

    def test_a_try_runs_out(self):
        state = self.as_app("select public.app_plaid_begin()")["state"]
        self.db.execute("update public.plaid_links set created_at = now() - interval '31 minutes' where user_id = %s", (self.user,))
        self.assertIsNone(self.call("select public.plaid_link_peek(%s)", state))
        self.db.execute("update public.plaid_links set created_at = now(), link_token = %s where user_id = %s", (LINK, self.user))
        self.assertEqual(self.call("select public.plaid_link_held(%s)", self.user), LINK)
        self.db.execute("update public.plaid_links set created_at = now() - interval '7 hours' where user_id = %s", (self.user,))
        self.assertIsNone(self.call("select public.plaid_link_held(%s)", self.user))
        self.assertIsNone(self.call("select public.plaid_link_user(%s)", LINK))

    def test_nobody_begins_who_is_not_signed_in(self):
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.as_app("select public.app_plaid_begin()", user=str(uuid.uuid4()))
        self.assertIn("sign in first", str(caught.exception))

    def test_the_app_is_told_of_the_bank_by_its_name_and_never_a_token(self):
        self.assertEqual(self.as_app("select public.app_state()")["bank"], {"status": "not_connected"})
        self.keep()
        state = self.as_app("select public.app_state()")
        self.assertEqual(state["bank"], {"status": "connected", "name": "First Platypus Bank"})
        self.assertNotIn(TOKEN, json.dumps(state))
        self.assertEqual(state["google"], {"status": "not_connected"})

    def test_a_banks_token_is_in_the_vault_and_in_no_table_of_ours(self):
        self.begin()
        self.keep()
        row = self.db.execute("select * from public.plaid_items where user_id = %s", (self.user,)).fetchone()
        self.assertNotIn(TOKEN, json.dumps([str(value) for value in row]))
        self.assertEqual(self.one("select decrypted_secret from vault.decrypted_secrets where id = (select token_secret from public.plaid_items where user_id = %s)", self.user), TOKEN)
        self.assertEqual(self.one("select institution from public.plaid_items where user_id = %s", self.user), "First Platypus Bank")
        # The page is done with.
        self.assertIsNone(self.call("select public.plaid_link_held(%s)", self.user))
        self.assertEqual(
            self.call("select public.plaid_items_held(%s)", self.user),
            [{"item_id": "item-0001", "access_token": TOKEN, "cursor": None}],
        )

    def test_the_same_bank_again_puts_the_new_token_in_place_of_the_old(self):
        self.keep()
        old = self.one("select token_secret from public.plaid_items where user_id = %s", self.user)
        self.keep(token=OTHER, bank=None)
        self.assertEqual(self.call("select public.plaid_items_held(%s)", self.user), [{"item_id": "item-0001", "access_token": OTHER, "cursor": None}])
        self.assertEqual(self.one("select count(*) from vault.secrets where id = %s", old), 0)
        self.keep(item="item-0002", token=TOKEN)
        self.assertEqual(len(self.call("select public.plaid_items_held(%s)", self.user)), 2)

    def test_a_token_that_is_none_is_refused(self):
        for token in (None, "", "short", "a token with spaces in it, long enough", "x" * 501):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.keep(token=token)
            self.assertIn("Plaid gave no access token", str(caught.exception))
        self.assertEqual(self.one("select count(*) from public.plaid_items where user_id = %s", self.user), 0)

    def test_where_a_read_ended_is_kept_and_an_empty_cursor_changes_nothing(self):
        self.keep()
        self.call("select public.plaid_synced(%s, 'item-0001', 'cursor-1')", self.user)
        self.call("select public.plaid_synced(%s, 'item-0001', '')", self.user)
        self.assertEqual(self.call("select public.plaid_items_held(%s)", self.user)[0]["cursor"], "cursor-1")
        self.assertIsNotNone(self.one("select synced_at from public.plaid_items where user_id = %s", self.user))

    def test_what_was_bought_goes_into_events_on_the_line_of_its_own(self):
        event = {
            "collector": "api", "type": "purchased", "occurred_at": "2026-12-01T16:15:00.000Z", "item_ref": "transaction-0001",
            "merchant": "Blue Bottle Coffee", "category": "FOOD_AND_DRINK", "amount": 12.5, "currency": "USD",
            "payload": {"description": "SQ *BLUE BOTTLE", "detail": "FOOD_AND_DRINK_COFFEE", "channel": "in store"},
            "raw_ref": "plaid:transaction-0001",
        }  # fmt: skip
        for site in ("plaid_sandbox", "plaid"):
            for expected in (1, 0):  # the same transaction a second time is not kept twice
                self.db.execute("set local role service_role")
                inserted = self.db.execute(
                    "select inserted from public.ingest_events(%s, %s, null, %s::jsonb)", (self.user, site, json.dumps([event]))
                ).fetchone()[0]
                self.db.execute("reset role")
                self.assertEqual(inserted, expected)
        self.assertEqual(
            self.db.execute("select merchant, amount::text, currency, category from public.events where user_id = %s and site = 'plaid'", (self.user,)).fetchone(),
            ("Blue Bottle Coffee", "12.50", "USD", "FOOD_AND_DRINK"),
        )

    def test_a_bank_purchase_is_named_by_its_merchant_and_a_day_is_not_a_time(self):
        def bought(ref: str, at: str, merchant: str | None, site: str = "plaid", payload: dict | None = None) -> None:
            event = {"collector": "api", "type": "purchased", "occurred_at": at, "item_ref": ref, "amount": 4, "payload": payload or {}}
            if merchant is not None:
                event["merchant"] = merchant
            self.db.execute("set local role service_role")
            self.db.execute("select inserted from public.ingest_events(%s, %s, null, %s::jsonb)", (self.user, site, json.dumps([event])))
            self.db.execute("reset role")

        bought("t-1", "2026-12-01T16:15:00Z", "Blue Bottle Coffee")  # the bank gave the moment
        bought("t-2", "2026-12-02T00:00:00Z", "  Corner Market ")  # the bank gave the day only
        bought("t-3", "2026-12-03T16:15:00Z", None)  # no merchant: nothing to name it by
        bought("t-4", "2026-12-04T16:15:00Z", "   ")
        bought("t-5", "2026-12-05T16:15:00Z", "Test Bank Cafe", site="plaid_sandbox")  # the test bank stays out
        bought("t-6", "2026-12-06T16:15:00Z", "Elsewhere", site="shop-a")  # another source still needs an item name
        bought("t-7", "2026-12-07T16:15:00Z", "Some Shop", payload={"name": "Oat Milk"})  # an item name comes first
        self.db.execute("set local role service_role")
        rows = self.db.execute(
            "select name, has_time from public.persona_purchases(%s) order by occurred_at", (self.user,)
        ).fetchall()
        self.assertEqual(rows, [("Blue Bottle Coffee", True), ("Corner Market", False), ("Oat Milk", True)])
        words = self.db.execute(
            "select kind, words from public.persona_words(%s) order by occurred_at", (self.user,)
        ).fetchall()
        self.assertEqual([word for _, word in words], ["Blue Bottle Coffee", "Corner Market", "Oat Milk"])
        self.db.execute("reset role")

    def test_the_test_banks_made_up_spending_is_in_no_persona(self):
        self.assertEqual(
            self.db.execute("select site, practice from public.site_registry where site like 'plaid%' order by site").fetchall(),
            [("plaid", False), ("plaid_sandbox", True)],
        )
        event = {"collector": "email", "type": "purchased", "occurred_at": "2026-12-01T16:15:00Z", "item_ref": "x-0001", "payload": {"name": "Flat White"}}
        for site in ("plaid_sandbox", "plaid"):
            self.db.execute("set local role service_role")
            self.db.execute("select inserted from public.ingest_events(%s, %s, null, %s::jsonb)", (self.user, site, json.dumps([event])))
            self.db.execute("reset role")
        self.assertEqual(self.one("select count(*) from public.persona_purchases(%s)", self.user), 1)
        self.assertEqual(self.one("select string_agg(distinct site, ',') from public.persona_events(%s)", self.user), "plaid")

    def test_a_deleted_account_takes_its_banks_and_their_tokens_with_it(self):
        self.keep()
        self.begin()
        secret = self.one("select token_secret from public.plaid_items where user_id = %s", self.user)
        self.db.execute("delete from auth.users where id = %s", (self.user,))
        for table in ("plaid_items", "plaid_links"):
            self.assertEqual(self.one(f"select count(*) from public.{table} where user_id = %s", self.user), 0)
        self.assertEqual(self.one("select count(*) from vault.secrets where id = %s", secret), 0)

    def test_nobody_but_the_backend_reaches_any_of_it(self):
        self.keep()
        for role in ("anon", "authenticated"):
            for query in (
                "select count(*) from public.plaid_items", "select count(*) from public.plaid_links",
                f"select public.plaid_items_held('{self.user}')", f"select public.plaid_link_held('{self.user}')",
                f"select public.plaid_link_begin('{self.user}', '{LINK}')", f"select public.plaid_synced('{self.user}', 'item-0001', 'c')",
                f"select public.plaid_link_peek('{'0' * 64}')", f"select public.plaid_link_user('{LINK}')",
                f"select public.plaid_item_keep('{self.user}', 'item-0009', '{TOKEN}', null)",
            ):  # fmt: skip
                with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=f"{role}: {query}"), self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query)


if __name__ == "__main__":
    unittest.main()
