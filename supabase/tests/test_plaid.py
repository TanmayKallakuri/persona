"""Steps AE, AX and AY: connecting a bank through Plaid, what is kept of it and how it is
let go, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_plaid.py
"""

import hashlib
import json
import unittest
import uuid

import psycopg

from test_app_door import MIGRATIONS, build_database, test_dsn

BACK = "exp://127.0.0.1:8081/--/bank"
TOKEN = "access-sandbox-1b2c3d4e-0000-4000-8000-000000000001"
OTHER = "access-sandbox-1b2c3d4e-0000-4000-8000-000000000002"


class Plaid(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test left open
        self.user = self.new_user()

    def new_user(self) -> str:
        user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        return user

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

    def as_app(self, query: str, *args, user: str | None = None):
        """As the app calls the database: signed in as the user."""
        claims = json.dumps({"sub": user or self.user, "role": "authenticated"})
        self.db.execute("select set_config('request.jwt.claims', %s, true)", (claims,))
        self.db.execute("set local role authenticated")
        try:
            return self.db.execute(query, args).fetchone()[0]
        finally:
            if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
                self.db.execute("reset role")

    def refused(self, words: str, run, *args, **more) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            run(*args, **more)
        self.assertIn(words, str(caught.exception))

    def begin(self, user: str | None = None, back: str | None = BACK) -> str:
        """The app begins a try. Gives its state."""
        return self.as_app("select public.app_plaid_begin(%s)", back, user=user)["state"]

    def page(self, state: str) -> str:
        """The plaid function's start: Plaid's page is made for the try. Gives the key of
        the address the browser comes back to."""
        key = uuid.uuid4().hex + uuid.uuid4().hex
        user = self.call("select public.plaid_link_peek(%s)", state)
        self.assertIs(self.call("select public.plaid_link_begin(%s, %s, %s)", user, f"link-sandbox-{uuid.uuid4()}", key), True)
        return key

    def answer(self, key: str, item: str = "item-0001", token: str | None = TOKEN, bank: str | None = "First Platypus Bank") -> dict:
        """The plaid function's done: the browser came back and the bank is kept to wait."""
        self.call("select public.plaid_link_back(%s)", key)
        return self.call("select public.plaid_link_answer(%s, %s, %s, %s)", key, item, token, bank)

    def finish(self, code: str | None, user: str | None = None) -> bool:
        return self.as_app("select public.app_plaid_finish(%s)", code, user=user)["connected"]

    def waiting(self, user: str | None = None, **bank) -> str:
        """A try whose bank waits for the app. Gives the link code."""
        return self.answer(self.page(self.begin(user)), **bank)["link_code"]

    def keep(self, item: str = "item-0001", token: str | None = TOKEN, bank: str | None = "First Platypus Bank"):
        """A bank connected the whole way: begun, answered and finished by the same user."""
        self.assertTrue(self.finish(self.waiting(item=item, token=token, bank=bank)))

    def link(self, user: str | None = None) -> tuple | None:
        return self.db.execute(
            "select back_at is not null, answered_at is not null, token_secret is not null from public.plaid_links where user_id = %s",
            (user or self.user,),
        ).fetchone()

    def banks(self, user: str | None = None) -> int:
        return self.one("select count(*) from public.plaid_items where user_id = %s", user or self.user)

    def secrets(self) -> list[str]:
        """The tokens a bank or a try holds. One that only waits for Plaid to be told
        (step AY) is held by nobody."""
        return sorted(
            row[0]
            for row in self.db.execute(
                "select s.secret from vault.secrets s"
                " where not exists (select 1 from public.plaid_item_removals r where r.token_secret = s.id)"
            ).fetchall()
        )

    def queued(self) -> list[str]:
        """The tokens that wait in the Vault for Plaid to be told to remove their Item."""
        return sorted(
            row[0]
            for row in self.db.execute(
                "select s.secret from public.plaid_item_removals r join vault.secrets s on s.id = r.token_secret"
            ).fetchall()
        )

    def bought(self, ref: str, at: str = "2026-12-01T16:15:00Z", merchant: str | None = "Blue Bottle Coffee", amount: float = 12.5) -> dict:
        """One transaction as the plaid function writes it."""
        return {
            "collector": "api", "type": "purchased", "occurred_at": at, "item_ref": ref, "merchant": merchant,
            "category": "FOOD_AND_DRINK", "amount": amount, "currency": "USD",
            "payload": {"description": "SQ *BLUE BOTTLE"}, "raw_ref": f"plaid:{ref}",
        }  # fmt: skip

    def read(self, item: str, events=(), removed=(), site: str = "plaid", user: str | None = None) -> dict:
        """One read of a bank, as the plaid function hands it over."""
        return self.call(
            "select public.plaid_events_keep(%s, %s, %s, %s::jsonb, %s::jsonb)",
            user or self.user, site, item, json.dumps(list(events)), json.dumps(list(removed)),
        )  # fmt: skip

    def events(self, site: str = "plaid") -> list[tuple]:
        return self.db.execute(
            "select item_ref, merchant, amount::text from public.events where user_id = %s and site = %s order by occurred_at, item_ref",
            (self.user, site),
        ).fetchall()

    def event(self, ref: str, item: str | None = None) -> str:
        """The event a transaction names: of one bank, or of whichever bank sent the id."""
        if item:
            return str(self.one("select public.plaid_event_of(%s, 'plaid', %s, %s)", self.user, item, ref))
        return str(self.one("select event_id from public.plaid_transactions where user_id = %s and site = 'plaid' and transaction_id = %s", self.user, ref))

    def trait(self, name: str, *events: str, maker: str = "model:test") -> None:
        self.db.execute(
            "insert into public.traits (user_id, name, value, confidence, kind, maker, evidence)"
            " values (%s, %s, '{}', 0.5, 'brand', %s, %s::uuid[])",
            (self.user, name, maker, list(events)),
        )

    def traits(self) -> list[str]:
        return sorted(row[0] for row in self.db.execute("select name from public.traits where user_id = %s", (self.user,)).fetchall())

    # -- beginning ---------------------------------------------------------------------

    def test_the_app_begins_and_the_state_names_the_user_once(self):
        first = self.begin()
        begun = self.as_app("select public.app_plaid_begin(%s)", BACK)
        self.assertEqual(sorted(begun), ["state"])  # the app gets the state and nothing of the key
        state = begun["state"]
        self.assertRegex(state, "^[0-9a-f]{64}$")
        self.assertNotEqual(first, state)
        # A new try took the place of the first.
        self.assertIsNone(self.call("select public.plaid_link_peek(%s)", first))
        self.assertEqual(str(self.call("select public.plaid_link_peek(%s)", state)), self.user)
        key = "c" * 64
        self.assertIs(self.call("select public.plaid_link_begin(%s, %s, %s)", self.user, "link-sandbox-the-first-page-0000", key), True)
        # A second page for the same try is not kept, and the function says so.
        self.assertIs(self.call("select public.plaid_link_begin(%s, %s, %s)", self.user, "link-sandbox-a-second-page-0000", "d" * 64), False)
        # With Plaid's page made, the state opens nothing more.
        self.assertIsNone(self.call("select public.plaid_link_peek(%s)", state))
        self.assertEqual(self.one("select count(*) from public.plaid_links where user_id = %s", self.user), 1)
        # The key is kept as a hash only.
        row = self.db.execute("select * from public.plaid_links where user_id = %s", (self.user,)).fetchone()
        self.assertNotIn(key, json.dumps([str(value) for value in row]))
        self.assertEqual(self.one("select back_key_hash from public.plaid_links where user_id = %s", self.user), hashlib.sha256(key.encode()).hexdigest())

    def test_a_page_is_not_kept_with_something_that_is_no_key(self):
        self.begin()
        for key in (None, "", "short", "C" * 64, "c" * 65):
            self.assertIs(self.call("select public.plaid_link_begin(%s, %s, %s)", self.user, "link-sandbox-the-first-page-0000", key), False)

    def test_the_return_address_is_the_apps_own_and_never_one_somebody_else_chose(self):
        for back in (
            "https://evil.example/collect", "", None, "persona://google", "exp://127.0.0.1:8081/--/google",
            "exp://127.0.0.1:8081/--/bank?next=https://evil.example", "exp://127.0.0.1:8081/--/bank#x", "persona://bank/more",
            "PERSONA://bank", "persona://bank\n", "xpersona://bank", "https://evil.example/persona://bank",
            # A host the one who began could choose, or an address on the network.
            "exp://evil.example:8081/--/bank", "exp://127.0.0.1.evil.example:8081/--/bank", "exp://192.168.1.20:8081/--/bank",
        ):  # fmt: skip
            self.refused("the return address is not the app's", self.begin, back=back)
        self.assertIsNone(self.link())
        # The built app, and Expo Go on the machine it runs on.
        for back in ("persona://bank", "exp://127.0.0.1:8081/--/bank", "exp://localhost:19000/--/bank"):
            self.assertEqual(self.call("select public.plaid_link_back(%s)", self.page(self.begin(back=back)))["return_to"], back)
        # The column holds the same line, whoever writes the row.
        self.refused(
            "plaid_links_return_to", self.db.execute,
            "update public.plaid_links set return_to = 'exp://evil.example:8081/--/bank' where user_id = %s", (self.user,),
        )  # fmt: skip

    def test_nobody_begins_or_finishes_who_is_not_signed_in(self):
        self.refused("sign in first", self.begin, user=str(uuid.uuid4()))
        self.db.execute("select set_config('request.jwt.claims', '', true)")
        for query in ("select public.app_plaid_begin('persona://bank')", "select public.app_plaid_finish(repeat('0', 64))"):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute("set local role authenticated")
                self.db.execute(query)
            self.assertIn("sign in first", str(caught.exception))
        self.assertEqual(self.one("select count(*) from public.plaid_links"), 0)

    def test_a_new_try_replaces_the_one_before_and_throws_its_token_away(self):
        self.waiting()
        self.assertEqual(self.secrets(), [TOKEN])
        self.begin()
        self.assertEqual((self.link(), self.secrets()), ((False, False, False), []))

    def test_tries_nobody_finished_are_cleared_after_two_hours_with_their_tokens(self):
        old, older, fresh = self.new_user(), self.new_user(), self.new_user()
        self.waiting(old, token=OTHER)
        self.begin(older)
        self.waiting(fresh)
        self.db.execute(
            "update public.plaid_links set created_at = now() - interval '121 minutes' where user_id = any(%s)", ([old, older],)
        )
        self.begin()
        self.assertEqual((self.link(old), self.link(older), self.link(fresh)), (None, None, (True, True, True)))
        self.assertEqual(self.secrets(), [TOKEN])

    # -- the plaid function's side -----------------------------------------------------

    def test_a_try_runs_out(self):
        state = self.begin()
        self.db.execute("update public.plaid_links set created_at = now() - interval '31 minutes' where user_id = %s", (self.user,))
        self.assertIsNone(self.call("select public.plaid_link_peek(%s)", state))
        key = self.page(self.begin())
        self.db.execute("update public.plaid_links set created_at = now() - interval '61 minutes' where user_id = %s", (self.user,))
        self.refused("not waiting", self.call, "select public.plaid_link_back(%s)", key)

    def test_the_key_is_taken_once_and_a_key_nobody_made_finds_nothing(self):
        key = self.page(self.begin())
        for unknown in ("0" * 64, "", None):
            self.refused("not waiting", self.call, "select public.plaid_link_back(%s)", unknown)
        # A bank is not kept for a key the browser did not come back with.
        self.refused("not waiting", self.call, "select public.plaid_link_answer(%s, 'item-0001', %s, null)", key, TOKEN)
        self.assertEqual(sorted(self.call("select public.plaid_link_back(%s)", key)), ["link_token", "return_to"])
        self.refused("not waiting", self.call, "select public.plaid_link_back(%s)", key)
        self.assertEqual((self.link(), self.secrets()), ((True, False, False), []))

    def test_an_answer_puts_the_token_in_the_vault_and_attaches_nothing(self):
        reply = self.answer(self.page(self.begin()))
        self.assertEqual(set(reply), {"return_to", "link_code"})
        self.assertEqual(reply["return_to"], BACK)
        self.assertRegex(reply["link_code"], "^[0-9a-f]{64}$")
        row = self.db.execute("select * from public.plaid_links where user_id = %s", (self.user,)).fetchone()
        text = json.dumps([str(value) for value in row])
        self.assertNotIn(TOKEN, text)
        self.assertNotIn(reply["link_code"], text)
        self.assertEqual(
            self.one("select link_code_hash from public.plaid_links where user_id = %s", self.user),
            hashlib.sha256(reply["link_code"].encode()).hexdigest(),
        )
        self.assertEqual(self.secrets(), [TOKEN])
        # Nothing is attached yet: no bank, nothing for a read, and the app is told of none.
        self.assertEqual(self.banks(), 0)
        self.assertEqual(self.call("select public.plaid_items_held(%s)", self.user), [])
        self.assertEqual(self.as_app("select public.app_state()")["bank"], {"status": "not_connected"})

    def test_a_try_is_answered_once(self):
        key = self.page(self.begin())
        self.answer(key)
        self.refused("not waiting", self.call, "select public.plaid_link_answer(%s, 'item-0002', %s, null)", key, OTHER)
        self.assertEqual(self.secrets(), [TOKEN])

    def test_a_page_that_ended_with_no_bank_ends_the_try(self):
        key = self.page(self.begin())
        self.call("select public.plaid_link_back(%s)", key)
        self.call("select public.plaid_link_refused(%s)", key)
        self.assertIsNone(self.link())
        # One that was answered is not ended this way: its token waits for the app.
        key = self.page(self.begin())
        self.answer(key)
        self.call("select public.plaid_link_refused(%s)", key)
        self.assertEqual((self.link(), self.secrets()), ((True, True, True), [TOKEN]))

    # -- finishing ---------------------------------------------------------------------

    def test_the_user_who_began_finishes_with_the_link_code_and_the_bank_is_theirs(self):
        code = self.waiting()
        self.assertTrue(self.finish(code))
        self.assertEqual(self.as_app("select public.app_state()")["bank"], {"status": "connected", "name": "First Platypus Bank"})
        self.assertEqual(self.call("select public.plaid_items_held(%s)", self.user), [{"item_id": "item-0001", "access_token": TOKEN, "cursor": None}])
        self.assertIsNone(self.link())
        self.assertEqual(self.secrets(), [TOKEN])
        # The code works once.
        self.assertFalse(self.finish(code))
        self.assertEqual(self.banks(), 1)

    def test_a_link_code_in_somebody_elses_hands_attaches_nothing(self):
        other = self.new_user()
        code = self.waiting()
        # The other user's app is handed the code, with no try of its own and with one.
        self.assertFalse(self.finish(code, user=other))
        self.begin(other)
        self.assertFalse(self.finish(code, user=other))
        self.assertEqual((self.banks(other), self.banks()), (0, 0))
        # The one who began is not hurt by it, and still finishes.
        self.assertEqual(self.link(), (True, True, True))
        self.assertTrue(self.finish(code))
        self.assertEqual((self.banks(other), self.banks(), self.secrets()), (0, 1, [TOKEN]))

    def test_a_bank_somebody_else_connected_on_my_start_address_is_never_mine_without_their_code(self):
        # The flaw of step AE: one user begins and sends the start address to another, who
        # connects their own bank on Plaid's page. The link code goes to the other one's
        # browser. The one who began has the state and nothing else.
        state = self.begin()
        self.answer(self.page(state))
        for guess in (state, "0" * 64):
            self.assertFalse(self.finish(guess))
            self.assertEqual((self.banks(), self.link(), self.secrets()), (0, None, []))

    def test_a_wrong_code_ends_the_try_and_throws_the_token_away(self):
        for wrong in ("0" * 64, "f" * 63, "", None, "not hex" * 10):
            code = self.waiting()
            self.assertFalse(self.finish(wrong))
            self.assertEqual((self.link(), self.secrets()), (None, []))
            self.assertFalse(self.finish(code))  # the right one comes too late
            self.assertEqual(self.banks(), 0)

    def test_a_code_that_comes_after_ten_minutes_or_before_any_answer_attaches_nothing(self):
        code = self.waiting()
        self.db.execute("update public.plaid_links set answered_at = now() - interval '11 minutes'")
        self.assertFalse(self.finish(code))
        self.assertEqual((self.banks(), self.secrets()), (0, []))
        self.page(self.begin())
        self.assertFalse(self.finish("0" * 64))
        self.assertEqual((self.banks(), self.link()), (0, None))

    # -- what is kept ------------------------------------------------------------------

    def test_the_app_is_told_of_the_bank_by_its_name_and_never_a_token(self):
        self.assertEqual(self.as_app("select public.app_state()")["bank"], {"status": "not_connected"})
        self.keep()
        state = self.as_app("select public.app_state()")
        self.assertEqual(state["bank"], {"status": "connected", "name": "First Platypus Bank"})
        self.assertNotIn(TOKEN, json.dumps(state))
        self.assertEqual(state["google"], {"status": "not_connected"})

    def test_a_banks_token_is_in_the_vault_and_in_no_table_of_ours(self):
        self.keep()
        row = self.db.execute("select * from public.plaid_items where user_id = %s", (self.user,)).fetchone()
        self.assertNotIn(TOKEN, json.dumps([str(value) for value in row]))
        self.assertEqual(self.one("select decrypted_secret from vault.decrypted_secrets where id = (select token_secret from public.plaid_items where user_id = %s)", self.user), TOKEN)
        self.assertEqual(self.one("select institution from public.plaid_items where user_id = %s", self.user), "First Platypus Bank")
        # The try is done with.
        self.assertIsNone(self.link())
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
            self.refused("Plaid gave no access token", self.keep, token=token)
        for item in (None, "", "four", "an item with a space", "x" * 101):
            self.refused("Plaid named no bank", self.keep, item=item)
        self.assertEqual((self.banks(), self.secrets()), (0, []))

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
        self.waiting(item="item-0002", token=OTHER)  # a second bank that still waits for the app
        self.read("item-0001", [self.bought("transaction-0001")])
        self.assertEqual(self.secrets(), [TOKEN, OTHER])
        self.db.execute("delete from auth.users where id = %s", (self.user,))
        for table in ("plaid_items", "plaid_links", "plaid_transactions", "events"):
            self.assertEqual(self.one(f"select count(*) from public.{table} where user_id = %s", self.user), 0)
        # Nobody holds the tokens now. They wait for Plaid to be told (step AY).
        self.assertEqual((self.secrets(), self.queued()), ([], [TOKEN, OTHER]))

    def test_nobody_but_the_backend_reaches_any_of_it(self):
        self.keep()
        for role in ("anon", "authenticated"):
            for query in (
                "select count(*) from public.plaid_items", "select count(*) from public.plaid_links",
                f"select public.plaid_items_held('{self.user}')", f"select public.plaid_synced('{self.user}', 'item-0001', 'c')",
                f"select public.plaid_link_peek('{'0' * 64}')",
                f"select public.plaid_link_begin('{self.user}', 'link-sandbox-a-page-0000-0000', '{'0' * 64}')",
                f"select public.plaid_link_back('{'0' * 64}')", f"select public.plaid_link_refused('{'0' * 64}')",
                f"select public.plaid_link_answer('{'0' * 64}', 'item-0009', '{TOKEN}', null)",
                "select public.plaid_is_app_address('persona://bank')",
                "select count(*) from public.plaid_transactions", "select count(*) from public.plaid_item_removals",
                f"select public.plaid_event_of('{self.user}', 'plaid', 'item-0001', 'transaction-0001')",
                f"select public.plaid_events_keep('{self.user}', 'plaid', 'item-0001', '[]', '[]')",
                "select public.plaid_removals_held('sandbox')", "select public.plaid_removal_done(1)",
            ):  # fmt: skip
                with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=f"{role}: {query}"), self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query)

    def test_what_attached_a_bank_with_no_word_from_the_app_is_gone(self):
        for function in (
            "plaid_item_keep(uuid, text, text, text)", "plaid_link_user(text)", "plaid_link_held(uuid)",
            "plaid_link_begin(uuid, text)", "app_plaid_begin()",
        ):  # fmt: skip
            self.assertIsNone(self.one("select to_regprocedure(%s)", f"public.{function}"), function)

    # -- the same purchase is one event (step AY) ------------------------------------------

    def test_a_bank_connected_again_stores_each_purchase_once(self):
        self.keep()
        first = [self.bought("transaction-a001"), self.bought("transaction-a002", at="2026-12-02T00:00:00Z", merchant="Corner Market", amount=30)]
        self.assertEqual(self.read("item-0001", first), {"inserted": 2, "changed": 0, "removed": 0})
        # The same bank again: Plaid makes a new Item, and every transaction has a new id.
        self.keep(item="item-0002", token=OTHER)
        again = [
            self.bought("transaction-b001"), self.bought("transaction-b002", at="2026-12-02T00:00:00Z", merchant="Corner Market", amount=30),
            self.bought("transaction-b003", at="2026-12-03T00:00:00Z"),  # bought since
        ]  # fmt: skip
        self.assertEqual(self.read("item-0002", again), {"inserted": 1, "changed": 0, "removed": 0})
        self.assertEqual(self.events(), [
            ("transaction-a001", "Blue Bottle Coffee", "12.50"), ("transaction-a002", "Corner Market", "30.00"),
            ("transaction-b003", "Blue Bottle Coffee", "12.50"),
        ])  # fmt: skip
        # Both ids name the one event, and a read that comes again changes nothing.
        self.assertEqual(self.event("transaction-a001"), self.event("transaction-b001"))
        for item, events in (("item-0001", first), ("item-0002", again)):
            self.assertEqual(self.read(item, events), {"inserted": 0, "changed": 0, "removed": 0})
        self.assertEqual(self.one("select count(*) from public.events where user_id = %s", self.user), 3)

    def test_a_second_purchase_that_looks_the_same_is_never_taken_for_the_first(self):
        self.keep()
        # Two coffees at the same place, at the same price, on the same day.
        self.assertEqual(self.read("item-0001", [self.bought("transaction-a001"), self.bought("transaction-a002")])["inserted"], 2)
        # A third the next read brings.
        self.assertEqual(self.read("item-0001", [self.bought("transaction-a003")])["inserted"], 1)
        self.assertEqual(len({self.event(f"transaction-a00{n}") for n in (1, 2, 3)}), 3)
        # The bank connected again brings the three, and a fourth: three are known, each
        # named once more, and the fourth is new.
        self.keep(item="item-0002", token=OTHER)
        self.assertEqual(self.read("item-0002", [self.bought(f"transaction-b00{n}") for n in (1, 2, 3, 4)])["inserted"], 1)
        self.assertEqual(len(self.events()), 4)
        self.assertEqual(len({self.event(f"transaction-b00{n}") for n in (1, 2, 3, 4)}), 4)
        self.assertEqual(
            self.db.execute("select count(*) from public.plaid_transactions where user_id = %s group by event_id order by 1", (self.user,)).fetchall(),
            [(1,), (2,), (2,), (2,)],
        )

    def test_two_banks_are_never_taken_for_one(self):
        # The same coffee paid with a card of each of two banks: two purchases.
        self.keep()
        self.keep(item="item-0002", token=OTHER, bank="Tartan Bank")
        self.assertEqual(self.read("item-0001", [self.bought("transaction-a001")])["inserted"], 1)
        self.assertEqual(self.read("item-0002", [self.bought("transaction-b001")])["inserted"], 1)
        # A bank Plaid gave no name for is the same as no other, itself included.
        for item in ("item-0003", "item-0004"):
            self.keep(item=item, token=f"access-sandbox-no-name-{item}", bank=None)
            self.assertEqual(self.read(item, [self.bought(f"transaction-{item}")])["inserted"], 1)
        self.assertEqual(len(self.events()), 4)
        # And what differs is another purchase: the moment, the amount or the merchant.
        self.keep(item="item-0005", token="access-sandbox-the-first-bank-again", bank="First Platypus Bank")
        others = [
            self.bought("transaction-c001", at="2026-12-01T16:16:00Z"), self.bought("transaction-c002", amount=12.51),
            self.bought("transaction-c003", merchant="Blue Bottle"), self.bought("transaction-c004", merchant=None),
        ]  # fmt: skip
        self.assertEqual(self.read("item-0005", others)["inserted"], 4)

    def test_what_was_kept_before_this_step_is_known_for_a_user_with_one_bank(self):
        """The one statement of the migration that fills plaid_transactions, run here on
        rows as the plaid function wrote them before step AY."""
        one, two = self.user, self.new_user()
        self.keep()
        self.assertTrue(self.finish(self.waiting(two), user=two))
        self.assertTrue(self.finish(self.waiting(two, item="item-0002", token=OTHER), user=two))
        self.db.execute("set local role service_role")
        for user in (one, two):
            self.db.execute("select inserted from public.ingest_events(%s, 'plaid', null, %s::jsonb)", (user, json.dumps([self.bought("transaction-a001")])))
        self.db.execute("reset role")
        text = (MIGRATIONS / "20261218224037_step_ay_plaid_read.sql").read_text(encoding="utf-8")
        start = text.index("insert into public.plaid_transactions (user_id, site, transaction_id, item_id, institution, event_id)\nselect")
        self.db.execute(text[start : text.index(";", start)])
        # One bank: the event is named, with the bank it came from. Two: it is not, yet.
        self.assertEqual(
            self.db.execute("select user_id::text, transaction_id, item_id, institution from public.plaid_transactions").fetchall(),
            [(one, "transaction-a001", "item-0001", "First Platypus Bank")],
        )
        # So the bank connected again finds its purchase kept.
        self.keep(item="item-0002", token=OTHER)
        self.assertEqual(self.read("item-0002", [self.bought("transaction-b001")])["inserted"], 0)
        self.assertEqual(len(self.events()), 1)

    # -- changed and removed (step AY) -----------------------------------------------------

    def test_a_changed_transaction_changes_its_event_and_no_second_one_is_made(self):
        self.keep()
        self.read("item-0001", [self.bought("transaction-a001"), self.bought("transaction-a002", at="2026-12-02T00:00:00Z")])
        event = self.event("transaction-a001")
        self.db.execute(
            "insert into public.event_labels (event_id, user_id, maker, version, state, subject) values (%s, %s, 'model:test', 1, 'labelled', 'coffee')",
            (event, self.user),
        )
        self.trait("brand:blue bottle", event, self.event("transaction-a002"))
        self.trait("brand:other", self.event("transaction-a002"))
        self.trait("search_to_purchase", maker="sql:behaviour_v1")
        # The amount, the time and Plaid's category change: the event is brought up to
        # date. Its id stays, so the label and the traits that name it still hold.
        changed = {**self.bought("transaction-a001", at="2026-12-01T17:00:00Z", amount=14), "category": "GENERAL_MERCHANDISE", "currency": None}
        self.assertEqual(self.read("item-0001", [changed]), {"inserted": 0, "changed": 1, "removed": 0})
        self.assertEqual(self.event("transaction-a001"), event)
        self.assertEqual(
            self.db.execute("select (occurred_at at time zone 'UTC')::text, amount::text, category, currency, item_ref from public.events where id = %s", (event,)).fetchone(),
            ("2026-12-01 17:00:00", "14.00", "GENERAL_MERCHANDISE", None, "transaction-a001"),
        )
        self.assertEqual(
            (self.one("select count(*) from public.event_labels where event_id = %s", event), self.traits()),
            (1, ["brand:blue bottle", "brand:other", "search_to_purchase"]),
        )
        self.assertEqual(self.read("item-0001", [changed]), {"inserted": 0, "changed": 0, "removed": 0})
        # The merchant changes: that is the word the label was made from. The label goes,
        # and with it every trait that can count a bank purchase, whether it names the
        # event or not. One counted from searches stays.
        renamed = {**changed, "merchant": "Blue Bottle Oakland"}
        self.assertEqual(self.read("item-0001", [renamed]), {"inserted": 0, "changed": 1, "removed": 0})
        self.assertEqual((self.one("select count(*) from public.event_labels where event_id = %s", event), self.traits()), (0, ["search_to_purchase"]))
        self.assertEqual(len(self.events()), 2)

    def test_a_removed_transaction_takes_its_event_and_no_trait_keeps_its_id(self):
        self.keep()
        self.read("item-0001", [self.bought("transaction-a001"), self.bought("transaction-a002", at="2026-12-02T00:00:00Z")])
        gone, stays = self.event("transaction-a001"), self.event("transaction-a002")
        self.db.execute(
            "insert into public.event_labels (event_id, user_id, maker, version, state) values (%s, %s, 'model:test', 1, 'unknown')", (gone, self.user)
        )
        self.trait("brand:blue bottle", stays, gone)
        self.trait("brand:other", stays)
        self.trait("buying_rhythm", stays, maker="sql:buying_v1")
        self.trait("search_to_purchase", maker="sql:behaviour_v1")
        self.trait("calendar_load", maker="sql:calendar_v1")
        other = self.new_user()
        self.db.execute(
            "insert into public.traits (user_id, name, value, confidence, kind, maker, evidence) values (%s, 'brand:theirs', '{}', 0.5, 'brand', 'model:test', %s::uuid[])",
            (other, [gone]),
        )
        # With one that was never kept (a pending one, money that came in): nothing to do.
        self.assertEqual(self.read("item-0001", removed=["transaction-a001", "transaction-never-kept"]), {"inserted": 0, "changed": 0, "removed": 1})
        self.assertEqual(self.events(), [("transaction-a002", "Blue Bottle Coffee", "12.50")])
        self.assertEqual(self.one("select count(*) from public.event_labels where event_id = %s", gone), 0)
        # No trait that can count a bank purchase is left, whether it named the event or
        # not. What is counted from searches and from the calendar stays.
        self.assertEqual(self.traits(), ["calendar_load", "search_to_purchase"])
        self.assertEqual(self.one("select count(*) from public.traits where %s::uuid = any (evidence)", gone), 1)  # another user's is not touched
        self.assertEqual(self.read("item-0001", removed=["transaction-a001"])["removed"], 0)

    def test_a_purchase_two_connections_name_goes_when_the_last_of_them_says_so(self):
        self.keep()
        self.keep(item="item-0002", token=OTHER)
        self.read("item-0001", [self.bought("transaction-a001")])
        self.read("item-0002", [self.bought("transaction-b001")])
        self.assertEqual(self.read("item-0002", removed=["transaction-b001"])["removed"], 0)
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.read("item-0001", removed=["transaction-a001"])["removed"], 1)
        self.assertEqual((self.events(), self.one("select count(*) from public.plaid_transactions")), ([], 0))

    def test_an_event_kept_before_this_step_is_changed_and_removed_like_any_other(self):
        self.keep()
        self.db.execute("set local role service_role")
        old = [self.bought("transaction-a001"), self.bought("transaction-a002", at="2026-12-02T00:00:00Z")]
        self.db.execute("select inserted from public.ingest_events(%s, 'plaid', null, %s::jsonb)", (self.user, json.dumps(old)))
        self.db.execute("reset role")
        self.assertEqual(self.one("select count(*) from public.plaid_transactions"), 0)
        event = self.event("transaction-a001", "item-0001")
        self.assertEqual(self.read("item-0001", [self.bought("transaction-a001", amount=13)], ["transaction-a002"]), {"inserted": 0, "changed": 1, "removed": 1})
        self.assertEqual(self.events(), [("transaction-a001", "Blue Bottle Coffee", "13.00")])
        self.assertEqual(
            self.db.execute("select transaction_id, item_id, event_id::text from public.plaid_transactions").fetchall(),
            [("transaction-a001", "item-0001", event)],
        )

    def test_what_one_bank_says_never_changes_or_removes_another_banks_event(self):
        self.keep()
        self.keep(item="item-0002", token=OTHER, bank="Tartan Bank")
        self.assertEqual(self.read("item-0001", [self.bought("transaction-a001")])["inserted"], 1)
        mine = self.event("transaction-a001")
        kept = [("transaction-a001", "Blue Bottle Coffee", "12.50")]
        # The other bank sends the first bank's id as removed: nothing of the first goes.
        self.assertEqual(self.read("item-0002", removed=["transaction-a001"]), {"inserted": 0, "changed": 0, "removed": 0})
        self.assertEqual((self.events(), self.event("transaction-a001", "item-0001")), (kept, mine))
        # And as changed, at the same moment: the first bank's event keeps its name and its
        # amount, and no second event takes the id at that moment.
        theirs = self.bought("transaction-a001", merchant="Somebody Else", amount=99)
        self.assertEqual(self.read("item-0002", [theirs]), {"inserted": 0, "changed": 0, "removed": 0})
        self.assertEqual((self.events(), self.event("transaction-a001", "item-0001")), (kept, mine))
        # At another moment it is the other bank's own purchase, under its own name.
        later = self.bought("transaction-a001", at="2026-12-05T10:00:00Z", merchant="Somebody Else", amount=99)
        self.assertEqual(self.read("item-0002", [later]), {"inserted": 1, "changed": 0, "removed": 0})
        self.assertEqual(self.events(), kept + [("transaction-a001", "Somebody Else", "99.00")])
        self.assertNotEqual(self.event("transaction-a001", "item-0002"), mine)
        # Which the other bank may change and remove. The first bank's stays.
        self.assertEqual(self.read("item-0002", [{**later, "amount": 98}])["changed"], 1)
        self.assertEqual(self.read("item-0002", removed=["transaction-a001"])["removed"], 1)
        self.assertEqual((self.events(), self.event("transaction-a001", "item-0001")), (kept, mine))
        # The first bank still removes its own.
        self.assertEqual(self.read("item-0001", removed=["transaction-a001"])["removed"], 1)
        self.assertEqual(self.events(), [])

    def test_a_trait_that_counts_a_removed_purchase_without_naming_it_goes_too(self):
        """Rule 13. The buying traits name the 200 newest purchases and count them all."""
        self.keep()
        days = [f"2026-{month:02}-{day:02}T12:00:00Z" for month in range(1, 9) for day in range(1, 27)]  # 208 days
        self.read("item-0001", [self.bought(f"transaction-{n:04}", at=at) for n, at in enumerate(days)])
        self.assertEqual(self.call("select public.traits_compute_buying(%s, 'UTC')", self.user)["purchases"], 208)
        oldest, newest = self.event("transaction-0000"), self.event("transaction-0207")
        named = self.db.execute(
            "select bool_or(%s::uuid = any (evidence)), bool_or(%s::uuid = any (evidence)), max(cardinality(evidence)), count(*)"
            " from public.traits where user_id = %s and maker = 'sql:buying_v1'",
            (oldest, newest, self.user),
        ).fetchone()
        self.assertEqual(named[:3], (False, True, 200))  # counted, and not among the ids
        self.assertGreaterEqual(named[3], 1)
        self.trait("brand:blue bottle", newest)
        self.trait("search_to_purchase", maker="sql:behaviour_v1")
        # The test bank's line is in no trait: what goes there takes none with it.
        self.read("item-0001", [self.bought("transaction-0000")], site="plaid_sandbox")
        self.assertEqual(self.read("item-0001", removed=["transaction-0000"], site="plaid_sandbox")["removed"], 1)
        self.assertEqual(self.one("select count(*) from public.traits where user_id = %s", self.user), named[3] + 2)
        # The oldest purchase goes. No trait names it, and none that counted it is left.
        self.assertEqual(self.read("item-0001", removed=["transaction-0000"])["removed"], 1)
        self.assertEqual(self.traits(), ["search_to_purchase"])
        # The next count is of what is there.
        self.assertEqual(self.call("select public.traits_compute_buying(%s, 'UTC')", self.user)["purchases"], 207)

    def test_the_test_bank_never_writes_to_the_real_banks_line(self):
        self.keep()
        self.assertEqual(self.read("item-0001", [self.bought("transaction-a001")])["inserted"], 1)
        # The same ids on the test bank's line: a line of their own.
        self.assertEqual(self.read("item-0001", [self.bought("transaction-a001", amount=99)], site="plaid_sandbox"), {"inserted": 1, "changed": 0, "removed": 0})
        self.assertEqual(self.read("item-0001", removed=["transaction-a001"], site="plaid_sandbox")["removed"], 1)
        self.assertEqual((self.events(), self.events("plaid_sandbox")), ([("transaction-a001", "Blue Bottle Coffee", "12.50")], []))
        # No other line, no bank that is not the user's, and no more than ingest_events takes.
        for site in ("shop-a", "gmail", None):
            self.refused("not one of Plaid's lines", self.read, "item-0001", [self.bought("transaction-a009")], site=site)
        self.refused("this bank is not connected", self.read, "item-0009", [self.bought("transaction-a009")])
        self.refused("this bank is not connected", self.read, "item-0001", [self.bought("transaction-a009")], user=self.new_user())
        self.refused("at most 500", self.read, "item-0001", [self.bought(f"transaction-{n:04}") for n in range(501)])
        self.refused("at most 500", self.read, "item-0001", removed=[f"transaction-{n:04}" for n in range(501)])
        self.refused("no id or no time", self.read, "item-0001", [{"merchant": "x"}])
        self.assertEqual(len(self.events()), 1)

    # -- a bank is let go at Plaid (step AY) -----------------------------------------------

    def test_a_try_that_ends_with_a_bank_nobody_attached_is_queued_for_plaid(self):
        # Replaced by a new try.
        self.waiting()
        self.begin()
        self.assertEqual(self.queued(), [TOKEN])
        # A wrong code.
        self.waiting(token=OTHER)
        self.assertFalse(self.finish("0" * 64))
        self.assertEqual(self.queued(), [TOKEN, OTHER])
        # Never finished, and cleared away when somebody else begins.
        third = "access-sandbox-1b2c3d4e-0000-4000-8000-000000000003"
        self.waiting(token=third)
        self.db.execute("update public.plaid_links set created_at = now() - interval '121 minutes' where user_id = %s", (self.user,))
        self.begin(self.new_user())
        self.assertEqual((self.queued(), self.secrets()), ([TOKEN, OTHER, third], []))

    def test_a_try_nobody_finished_is_queued_when_the_queue_is_read_though_nobody_begins_again(self):
        old, fresh = self.new_user(), self.new_user()
        self.waiting(old)
        self.waiting(fresh, token=OTHER)
        self.db.execute("update public.plaid_links set created_at = now() - interval '121 minutes' where user_id = %s", (old,))
        self.assertEqual(self.queued(), [])
        self.assertEqual([row["access_token"] for row in self.call("select public.plaid_removals_held('sandbox')")], [TOKEN])
        # The one that may still be finished is left alone.
        self.assertEqual((self.link(old), self.link(fresh), self.secrets()), (None, (True, True, True), [OTHER]))

    def test_a_try_for_a_bank_that_is_connected_already_never_has_the_connected_bank_removed(self):
        self.keep()
        # A second try comes back with the Item the user has connected, and is never
        # finished: replaced, ended by a wrong code, or cleared away.
        again = "access-sandbox-1b2c3d4e-0000-4000-8000-000000000003"
        self.waiting(token=again)
        self.begin()
        self.waiting(token=again)
        self.assertFalse(self.finish("0" * 64))
        self.waiting(token=again)
        self.db.execute("update public.plaid_links set created_at = now() - interval '121 minutes' where user_id = %s", (self.user,))
        self.assertEqual(self.call("select public.plaid_removals_held('sandbox')"), [])
        # Nothing is queued: Plaid is never told to remove the bank that is connected. The
        # try's token is thrown away, and the bank's own stays.
        self.assertEqual((self.queued(), self.secrets(), self.one("select count(*) from vault.secrets")), ([], [TOKEN], 1))
        self.assertEqual(self.call("select public.plaid_items_held(%s)", self.user)[0]["access_token"], TOKEN)
        # A try with another bank is queued as before.
        self.waiting(item="item-0002", token=OTHER)
        self.begin()
        self.assertEqual(self.queued(), [OTHER])

    def test_a_bank_that_is_attached_is_not_queued_and_neither_is_the_old_token_of_the_same_bank(self):
        self.keep()
        self.assertEqual((self.queued(), self.secrets()), ([], [TOKEN]))
        # The same Item with a newer token: telling Plaid to remove it would end the bank
        # that is connected. The old token is thrown away, as before.
        self.keep(token=OTHER)
        self.assertEqual((self.queued(), self.secrets(), self.one("select count(*) from vault.secrets")), ([], [OTHER], 1))

    def test_the_queue_gives_the_tokens_of_one_environment_and_a_removed_item_takes_its_token(self):
        real = "access-production-1b2c3d4e-0000-4000-8000-000000000009"
        self.keep()
        self.keep(item="item-0002", token=real)
        self.waiting(token=OTHER)
        self.db.execute("delete from auth.users where id = %s", (self.user,))
        held = self.call("select public.plaid_removals_held('sandbox')")
        self.assertEqual(sorted(row["access_token"] for row in held), [TOKEN, OTHER])
        self.assertEqual([sorted(row) for row in held], [["access_token", "id"]] * 2)
        self.assertEqual([row["access_token"] for row in self.call("select public.plaid_removals_held('production')")], [real])
        for env in ("", "development", "%", None):
            self.assertEqual(self.call("select public.plaid_removals_held(%s)", env), [])
        # The queue's own rows hold the secret's id and a time: no token and no user.
        rows = self.db.execute("select * from public.plaid_item_removals").fetchall()
        text = json.dumps([[str(value) for value in row] for row in rows])
        for hidden in (TOKEN, OTHER, real, self.user):
            self.assertNotIn(hidden, text)
        # Plaid was told: the token and the row go. Once.
        done = next(row["id"] for row in held if row["access_token"] == TOKEN)
        self.assertIs(self.call("select public.plaid_removal_done(%s)", done), True)
        self.assertIs(self.call("select public.plaid_removal_done(%s)", done), False)
        self.assertEqual(self.queued(), sorted([OTHER, real]))
        self.assertEqual(self.one("select count(*) from vault.secrets"), 2)

    def test_the_backend_reads_the_queue_and_writes_it_only_through_its_functions(self):
        self.waiting()
        self.begin()
        for query in (
            "insert into public.plaid_item_removals (token_secret) values (gen_random_uuid())",
            "update public.plaid_item_removals set requested_at = now()", "delete from public.plaid_item_removals",
        ):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=query), self.db.transaction():
                self.db.execute("set local role service_role")
                self.db.execute(query)
        self.assertEqual(self.call("select count(*) from public.plaid_item_removals"), 1)


if __name__ == "__main__":
    unittest.main()
