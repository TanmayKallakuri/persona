"""Step N: the app's door, tested against a throwaway Postgres.

Not part of the three suites: it needs a Postgres server it may create and drop a database
on, and the driver (pip install "psycopg[binary]"). It never touches Supabase.

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_app_door.py

It makes the database persona_sql_test from bootstrap.sql (a stand-in for what a Supabase
project has before the first migration) and every file in supabase/migrations, in order.
"""

import json
import os
import sys
import threading
import unittest
import uuid
from pathlib import Path

import psycopg

HERE = Path(__file__).resolve().parent
MIGRATIONS = HERE.parent / "migrations"
DSN = os.environ.get("PERSONA_SQL_TEST_DSN", "")
DATABASE = "persona_sql_test"
USER_TABLES = (
    "account_connections", "chat_notes", "danger_ledger", "dreams", "event_labels", "events",
    "github_connections", "github_signins", "google_calendar_events", "google_calendar_reads", "google_connections", "google_signins",
    "mail_reads", "persona_published", "plaid_items", "plaid_links", "plaid_transactions", "saved_logins", "saved_sites", "site_login_owners", "site_stops", "test_users",
    "trace_steps", "traits",
)  # fmt: skip
APP_FUNCTIONS = {
    "app_connect(text)", "app_delete_everything()", "app_start_dream()", "app_state()",
    "app_google_begin(p_return_to text)", "app_google_finish(p_code text)", "app_plaid_begin(p_return_to text)",
    "app_skip_dream()", "app_plaid_finish(p_code text)", "app_signin_code(text, p_code text)",
    "app_signin_view(text)", "app_signin_done(text)",
    "app_github_begin(p_return_to text)", "app_github_finish(p_code text)",
    "app_logins_put(p_logins jsonb)", "app_logins()", "app_logins_forget(text)", "app_logins_sort()", "app_signin_saved(p_login uuid)",
}  # fmt: skip


def test_dsn() -> str:
    return psycopg.conninfo.make_conninfo(DSN, dbname=DATABASE)


def build_database() -> None:
    with psycopg.connect(DSN, autocommit=True) as admin:
        admin.execute(f"drop database if exists {DATABASE} with (force)")
        admin.execute(f"create database {DATABASE}")
    # Dated files in order, then any that is not applied to the project yet.
    files = sorted(MIGRATIONS.glob("2*.sql")) + sorted(MIGRATIONS.glob("PENDING_*.sql"))
    with psycopg.connect(test_dsn(), autocommit=True) as db:
        db.execute((HERE / "bootstrap.sql").read_text(encoding="utf-8"))
        for file in files:
            db.execute(file.read_text(encoding="utf-8"))
        db.execute(
            """
            insert into public.site_registry
              (site, approved_by, approved_at, read_addresses, allowed_hosts, hosts_approved_by, hosts_approved_at)
            values
              ('shop-a', 'test', now(), '["https://shop-a.invalid/orders"]', '["shop-a.invalid"]', 'test', now()),
              ('shop-b', 'test', now(), '["https://shop-b.invalid/orders"]', '["shop-b.invalid"]', 'test', now()),
              ('shop-c', null, null, '[]', '[]', null, null)
            """
        )


def profile() -> str:
    return "persona-" + uuid.uuid4().hex


class Door(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()
        with psycopg.connect(test_dsn(), autocommit=True) as db:
            # Any user may ask for a sign-in on a practice site (step V). A real site is for
            # the user its saved login belongs to (step Y, tested in test_pickup.py).
            db.execute("update public.site_registry set practice = true where site in ('shop-a', 'shop-b')")

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test left open

    # -- helpers ---------------------------------------------------------------------

    def one(self, query: str, *args):
        return self.db.execute(query, args).fetchone()[0]

    def as_user(self, user: str | None, db=None) -> None:
        db = db or self.db
        db.execute("set local role authenticated")
        claims = json.dumps({"sub": user, "role": "authenticated"}) if user else ""
        db.execute("select set_config('request.jwt.claims', %s, true)", (claims,))

    def as_owner(self, db=None) -> None:
        (db or self.db).execute("reset role")

    def call(self, user: str | None, query: str, *args):
        """Run one query as the signed-in user, then go back to the owner."""
        self.as_user(user)
        try:
            return self.one(query, *args)
        finally:
            if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
                self.as_owner()

    def refused(self, user: str | None, query: str, message: str, *args) -> None:
        """The query fails with the message, and the transaction goes on."""
        with self.assertRaises(psycopg.Error) as caught:
            with self.db.transaction():
                self.as_user(user)
                self.db.execute(query, args)
        self.assertIn(message, str(caught.exception))

    def new_user(self, db=None) -> str:
        user = str(uuid.uuid4())
        (db or self.db).execute("insert into auth.users (id) values (%s)", (user,))
        return user

    def connect_site(self, user: str, site: str, status: str = "signed_in", db=None) -> tuple[str, str]:
        name = profile()
        row = (db or self.db).execute(
            "insert into public.account_connections (user_id, site, profile_name, status, signed_in_at)"
            " values (%s, %s, %s, %s, now()) returning id",
            (user, site, name, status),
        ).fetchone()
        return str(row[0]), name

    def full_user(self, db=None) -> tuple[str, list[str]]:
        """A user with a row in every table that holds user rows."""
        db = db or self.db
        user = self.new_user(db)
        connection, first = self.connect_site(user, "shop-a", db=db)
        _, second = self.connect_site(user, "shop-b", "needs_sign_in", db=db)
        dream = str(uuid.uuid4())
        db.execute(
            "insert into public.dreams (id, user_id, sites, max_jobs, status, created_at)"
            " values (%s, %s, array['shop-a'], 2, 'finished', now() - interval '2 days')",
            (dream, user),
        )
        job = db.execute(
            "insert into public.jobs (dream_id, seq, role, site, attempt, state, chosen_by, connection_id)"
            " values (%s, 1, 'account_reader', 'shop-a', 1, 'done', 'rule:test', %s) returning id",
            (dream, connection),
        ).fetchone()[0]
        event = db.execute(
            "insert into public.events (user_id, site, collector, type, occurred_at, item_ref)"
            " values (%s, 'shop-a', 'session', 'searched', now(), %s) returning id",
            (user, uuid.uuid4().hex),
        ).fetchone()[0]
        db.execute(
            "insert into public.event_labels (event_id, user_id, maker, version, state)"
            " values (%s, %s, 'model:test', 1, 'unknown')",
            (event, user),
        )
        db.execute(
            "insert into public.traits (user_id, name, value, confidence, kind, maker)"
            " values (%s, 'test', '{}', 0.5, 'interest', 'rule:test')",
            (user,),
        )
        db.execute(
            "insert into public.trace_steps (user_id, run_id, site, step, tool, allowed)"
            " values (%s, gen_random_uuid(), 'shop-a', 1, 'goto', true)",
            (user,),
        )
        db.execute("insert into public.danger_ledger (user_id, site, kind) values (%s, 'shop-a', 'captcha')", (user,))
        db.execute(
            "insert into public.site_stops (user_id, site, reason_code, job_id) values (%s, 'shop-b', 'captcha', %s)",
            (user, job),
        )
        db.execute(
            "insert into public.persona_published (user_id, maker, version, tz, left_out)"
            " values (%s, 'rule:test', 1, 'UTC', '{}')",
            (user,),
        )
        # A real site whose saved login is this user's (step Y). One user for a site, so
        # each full user gets a site of their own.
        own_site = "own-" + uuid.uuid4().hex[:12]
        db.execute("insert into public.site_registry (site) values (%s)", (own_site,))
        db.execute(
            "insert into public.site_login_owners (site, user_id, added_by) values (%s, %s, 'test')",
            (own_site, user),
        )
        # A connected Google account and a sign-in that is under way (step Z), each with a
        # token in the Vault.
        def vault_secret() -> str:
            return db.execute(
                "select vault.create_secret(%s, %s, 'test')::text", (uuid.uuid4().hex * 2, "test-" + uuid.uuid4().hex)
            ).fetchone()[0]

        db.execute(
            "insert into public.google_connections (user_id, google_sub, scopes, token_secret)"
            " values (%s, '1234567890', array['openid'], %s)",
            (user, vault_secret()),
        )
        # What one read of that account's calendar kept (step AA).
        db.execute(
            "insert into public.google_calendar_events"
            " (user_id, google_sub, event_id, status, all_day, starts_at, ends_at, busy, mine, guests)"
            " values (%s, '1234567890', 'evt-1', 'confirmed', false, now(), now() + interval '1 hour', true, true, 0)",
            (user,),
        )
        db.execute(
            "insert into public.google_calendar_reads (user_id, google_sub, read_from, read_to, events)"
            " values (%s, '1234567890', now() - interval '1 year', now(), 1)",
            (user,),
        )
        db.execute(
            "insert into public.github_connections (user_id, github_id, login, token_secret) values (%s, 42, 'ada', %s)",
            (user, vault_secret()),
        )
        db.execute(
            "insert into public.github_signins (user_id, state, return_to, verifier) values (%s, %s, 'persona://github', %s)",
            (user, uuid.uuid4().hex + uuid.uuid4().hex, uuid.uuid4().hex + uuid.uuid4().hex),
        )
        db.execute(
            "insert into public.google_signins"
            " (user_id, state, return_to, verifier, answered_at, link_code_hash, google_sub, scopes, token_secret)"
            " values (%s, %s, 'persona://google', %s, now(), repeat('0', 64), '1234567890', array['openid'], %s)",
            (user, uuid.uuid4().hex + uuid.uuid4().hex, uuid.uuid4().hex + uuid.uuid4().hex, vault_secret()),
        )
        # A founder marked the account for testing (step AU).
        db.execute("insert into public.test_users (user_id) values (%s)", (user,))
        # A note the chat kept (step AQ).
        db.execute(
            "insert into public.chat_notes (user_id, text, sensitive, model) values (%s, 'The person likes tea.', true, 'made-up-model')",
            (user,),
        )
        # The note as an event, with a label, as after a dream (step AV).
        db.execute("select public.chat_notes_to_events(%s)", (user,))
        db.execute("select public.mail_reads_add(%s, 'made-up-model', '[\"m1\", \"m2\"]'::jsonb)", (user,))
        db.execute(
            "insert into public.event_labels (event_id, user_id, maker, version, state)"
            " select e.id, e.user_id, 'model:test', 1, 'sensitive' from public.events e"
            " where e.user_id = %s and e.type = 'said'",
            (user,),
        )
        # A bank connected through Plaid (step AE), and one that waits for the app (step AX).
        db.execute(
            "insert into public.plaid_items (user_id, item_id, token_secret) values (%s, 'item-0001', %s)",
            (user, vault_secret()),
        )
        db.execute(
            "insert into public.plaid_links"
            " (user_id, state, return_to, answered_at, link_code_hash, item_id, token_secret)"
            " values (%s, %s, 'persona://bank', now(), repeat('0', 64), 'item-0002', %s)",
            (user, uuid.uuid4().hex + uuid.uuid4().hex, vault_secret()),
        )
        # The bank's transaction that names the event (step AY).
        db.execute(
            "insert into public.plaid_transactions (user_id, site, transaction_id, item_id, event_id)"
            " values (%s, 'plaid', 'transaction-0001', 'item-0001', %s)",
            (user, event),
        )
        # A sign-in code the user gave and no welcome took (step BR). It hangs on the connection.
        db.execute(
            "insert into public.signin_codes (connection_id, code, given_at) values (%s, '482913', now())", (connection,)
        )
        # A login out of the person's password file (step CK). Its password is in the Vault.
        db.execute("insert into public.saved_sites (user_id, site) values (%s, 'shop-e.invalid')", (user,))
        db.execute(
            "insert into public.saved_logins (user_id, site, digest, login_secret)"
            " values (%s, 'shop-e.invalid', sha256('ada'), %s)",
            (user, vault_secret()),
        )
        # The address of a browser that was shown for a sign-in by the person (step BS).
        db.execute(
            "insert into public.signin_views (connection_id, url) values (%s, 'https://kernel.invalid/live/1')", (connection,)
        )
        return user, [first, second]

    def rows_of(self, user: str, db=None) -> dict[str, int]:
        db = db or self.db
        counts = {
            table: db.execute(f"select count(*) from public.{table} where user_id = %s", (user,)).fetchone()[0]
            for table in USER_TABLES
        }
        counts["jobs"] = db.execute(
            "select count(*) from public.jobs j join public.dreams d on d.id = j.dream_id where d.user_id = %s",
            (user,),
        ).fetchone()[0]
        counts["signin_views"] = db.execute(
            "select count(*) from public.signin_views w join public.account_connections c on c.id = w.connection_id"
            " where c.user_id = %s",
            (user,),
        ).fetchone()[0]
        counts["signin_codes"] = db.execute(
            "select count(*) from public.signin_codes k join public.account_connections c on c.id = k.connection_id"
            " where c.user_id = %s",
            (user,),
        ).fetchone()[0]
        counts["auth.users"] = db.execute("select count(*) from auth.users where id = %s", (user,)).fetchone()[0]
        return counts

    def queued(self, names: list[str], db=None) -> int:
        return (db or self.db).execute(
            "select count(*) from public.kept_session_deletions where profile_name = any(%s) and done_at is null",
            (names,),
        ).fetchone()[0]

    def plaid_secrets(self, user: str) -> list:
        """The Vault ids of the tokens of a user's bank and of the bank that waits for the app."""
        return [
            row[0]
            for row in self.db.execute(
                "select token_secret from public.plaid_items where user_id = %s"
                " union all select token_secret from public.plaid_links where user_id = %s",
                (user, user),
            ).fetchall()
        ]

    def plaid_queued(self, secrets: list) -> int:
        return self.one("select count(*) from public.plaid_item_removals where token_secret = any(%s)", secrets)

    # -- who may do what ---------------------------------------------------------------

    def test_a_signed_in_user_and_a_visitor_hold_no_table_privilege(self):
        grants = self.db.execute(
            "select grantee, table_name, privilege_type from information_schema.role_table_grants"
            " where table_schema = 'public' and grantee in ('anon', 'authenticated', 'PUBLIC')"
        ).fetchall()
        self.assertEqual(grants, [])
        self.assertEqual(self.one("select count(*) from pg_policies where schemaname = 'public'"), 0)
        self.assertEqual(
            self.one(
                "select count(*) from pg_class c where c.relnamespace = 'public'::regnamespace"
                " and c.relkind = 'r' and not c.relrowsecurity"
            ),
            0,
        )

    def test_a_signed_in_user_may_run_the_four_functions_and_no_other(self):
        def may_run(role: str) -> set[str]:
            rows = self.db.execute(
                "select p.proname || '(' || pg_get_function_identity_arguments(p.oid) || ')' from pg_proc p"
                " where p.pronamespace = 'public'::regnamespace and has_function_privilege(%s, p.oid, 'execute')",
                (role,),
            ).fetchall()
            return {row[0].replace("p_site ", "") for row in rows}

        self.assertEqual(may_run("authenticated"), APP_FUNCTIONS)
        self.assertEqual(may_run("anon"), set())

    def test_a_signed_in_user_reads_no_table(self):
        user, _ = self.full_user()
        for table in (*USER_TABLES, "jobs", "site_registry", "kept_session_deletions", "plaid_item_removals", "signin_codes", "signin_views"):
            self.refused(user, f"select count(*) from public.{table}", "permission denied")

    def test_the_four_functions_refuse_a_caller_who_is_not_signed_in(self):
        for function in (
            "app_state()", "app_connect('shop-a')", "app_start_dream()", "app_delete_everything()",
            "app_google_begin('exp://test/--/google')", "app_google_finish(repeat('0', 64))", "app_plaid_begin('persona://bank')",
            "app_skip_dream()", "app_plaid_finish(repeat('0', 64))", "app_signin_code('shop-a', '482913')",
            "app_signin_view('shop-a')", "app_signin_done('shop-a')",
            "app_logins_put('[]')", "app_logins()", "app_logins_forget()", "app_logins_sort()", "app_signin_saved(gen_random_uuid())",
        ):  # fmt: skip
            self.refused(None, f"select public.{function}", "sign in first")
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute("set local role anon")
                self.db.execute(f"select public.{function}")
            self.assertIn("permission denied", str(caught.exception))

    # -- app_state ---------------------------------------------------------------------

    def test_state_of_a_new_user(self):
        user = self.new_user()
        state = self.call(user, "select public.app_state()")
        self.assertEqual(
            state,
            {
                "sites": [
                    {"site": "shop-a", "status": "not_connected", "paused": False, "code_wanted": False, "view_wanted": False, "login_saved": False},
                    {"site": "shop-b", "status": "not_connected", "paused": False, "code_wanted": False, "view_wanted": False, "login_saved": False},
                ],
                "dream": None,
                "name": None,
                "google": {"status": "not_connected"},
                "bank": {"status": "not_connected"},
                "logins": {"saved": 0, "sites": 0, "waiting": 0, "given_up": False},
                "github": {"status": "not_connected"},
                "testing": False,
            },
        )

    def test_state_shows_only_the_callers_rows(self):
        mine, _ = self.full_user()
        # Another user's rows change nothing: a stop on the other site, and a newer dream.
        other = self.new_user()
        self.connect_site(other, "shop-b")
        self.db.execute("insert into public.site_stops (user_id, site, reason_code) values (%s, 'shop-a', 'captcha')", (other,))
        self.db.execute(
            "insert into public.dreams (id, user_id, sites, max_jobs, status, created_at)"
            " values (gen_random_uuid(), %s, array['shop-b'], 2, 'open', now() + interval '1 minute')",
            (other,),
        )
        state = self.call(mine, "select public.app_state()")
        self.assertEqual(
            state["sites"],
            [
                {"site": "shop-a", "status": "signed_in", "paused": False, "code_wanted": False, "view_wanted": False, "login_saved": False},
                {"site": "shop-b", "status": "needs_sign_in", "paused": True, "code_wanted": False, "view_wanted": False, "login_saved": False},
            ],
        )
        self.assertEqual(
            set(state["dream"]), {"status", "started_at", "finished_at", "sites", "sites_read", "items_kept", "reads", "kept"}
        )
        # No pickup took this dream, so it has no reads.
        self.assertEqual(state["dream"]["reads"], [])
        self.assertEqual((state["dream"]["status"], state["dream"]["sites"], state["dream"]["sites_read"]), ("finished", 1, 1))
        self.assertNotIn("persona-", json.dumps(state))
        self.assertNotIn(mine, json.dumps(state))

    # -- the welcome: a name and a count ---------------------------------------------------

    def name_of(self, user: str):
        return self.call(user, "select public.app_state()")["name"]

    def store_name(self, connection: str, name):
        return self.one("select public.connection_account_name(%s, %s)", connection, name)

    def name_refused(self, message: str, connection: str, name) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.store_name(connection, name)
        self.assertIn(message, str(caught.exception))

    def test_state_gives_the_name_of_the_newest_signed_in_connection_and_no_one_elses(self):
        user = self.new_user()
        self.assertIsNone(self.name_of(user))
        first, _ = self.connect_site(user, "shop-a")
        self.assertIsNone(self.name_of(user))  # signed in, and no name was read
        self.assertEqual(self.store_name(first, "  Ada \t  Lovelace\n"), {"connection_id": first, "stored": True})
        self.assertEqual(self.name_of(user), "Ada Lovelace")
        # A newer connection with no name does not hide the older one. With a name it wins.
        second, _ = self.connect_site(user, "shop-b")
        self.db.execute("update public.account_connections set created_at = now() + interval '1 minute' where id = %s", (second,))
        self.assertEqual(self.name_of(user), "Ada Lovelace")
        self.store_name(second, "Grace O'Neil-Hopper Jr.")
        self.assertEqual(self.name_of(user), "Grace O'Neil-Hopper Jr.")
        # A connection that is no longer signed in gives no name.
        self.db.execute("update public.account_connections set status = 'needs_sign_in' where id = %s", (second,))
        self.assertEqual(self.name_of(user), "Ada Lovelace")
        # Nobody else is shown it, and it is nowhere else in the state.
        other = self.new_user()
        self.connect_site(other, "shop-a")
        self.assertIsNone(self.name_of(other))
        state = self.call(user, "select public.app_state()")
        self.assertEqual(json.dumps(state).count("Lovelace"), 1)

    def test_a_name_is_stored_only_when_it_looks_like_one_and_only_for_a_kept_session(self):
        user = self.new_user()
        connection, _ = self.connect_site(user, "shop-a")
        for bad in ("", "   ", None, "x" * 61, "ada@example.com", "Ada 2", "Ada\x07Lovelace"):
            with self.subTest(bad=bad):
                self.name_refused("not a name", connection, bad)
        self.assertIsNone(self.name_of(user))
        self.assertEqual(self.store_name(connection, "x" * 60)["stored"], True)
        # Not for a connection that is not signed in, and not for one that is not there.
        waiting, _ = self.connect_site(user, "shop-b", "new")
        self.name_refused("connection not found or not signed in", waiting, "Ada Lovelace")
        self.name_refused("connection not found or not signed in", str(uuid.uuid4()), "Ada Lovelace")
        self.assertIsNone(self.one("select account_name from public.account_connections where id = %s", waiting))

    def test_the_name_goes_with_the_connection(self):
        user = self.new_user()
        connection, _ = self.connect_site(user, "shop-a")
        self.store_name(connection, "Ada Lovelace")
        self.assertEqual(self.call(user, "select public.app_delete_everything()"), {"deleted": True})
        self.assertEqual(self.one("select count(*) from public.account_connections where account_name is not null"), 0)

    def test_state_counts_what_the_dreams_reading_jobs_kept(self):
        user = self.new_user()
        connection, _ = self.connect_site(user, "shop-a")
        dream = str(uuid.uuid4())
        self.db.execute(
            "insert into public.dreams (id, user_id, sites, max_jobs, status) values (%s, %s, array['shop-a', 'shop-b'], 9, 'finished')",
            (dream, user),
        )
        self.assertEqual(self.call(user, "select public.app_state()")["dream"]["items_kept"], 0)
        jobs = (  # role, site, attempt, state, counts
            ("account_reader", "shop-a", 1, "done", {"items_kept": 12, "pages_read": 6}),
            ("account_reader", "shop-b", 1, "failed", {"items_kept": 100}),  # a job that did not end well
            ("account_reader", "shop-b", 2, "done", {"items_kept": 5}),
            ("site_mapper", "shop-a", 1, "done", {"items_kept": 1000}),  # not a reading job
            ("account_reader", "shop-a", 2, "done", {"items_kept": "many"}),  # not a number
            ("site_mapper", "shop-b", 1, "done", {}),
        )
        for seq, (role, site, attempt, state, counts) in enumerate(jobs, start=1):
            self.db.execute(
                "insert into public.jobs (dream_id, seq, role, site, attempt, state, chosen_by, connection_id, counts, finished_at)"
                " values (%s, %s, %s, %s, %s, %s, 'rule:test', %s, %s, now())",
                (dream, seq, role, site, attempt, state, connection if role == "account_reader" else None, json.dumps(counts)),
            )
        self.assertEqual(self.call(user, "select public.app_state()")["dream"]["items_kept"], 17)
        # Another dream's jobs are not this dream's.
        other = self.new_user()
        self.connect_site(other, "shop-a")
        self.db.execute(
            "insert into public.dreams (id, user_id, sites, max_jobs, status) values (gen_random_uuid(), %s, array['shop-a'], 2, 'finished')",
            (other,),
        )
        self.assertEqual(self.call(other, "select public.app_state()")["dream"]["items_kept"], 0)

    # -- app_connect -------------------------------------------------------------------

    def test_connect_makes_one_connection_and_tells_no_profile_name(self):
        user = self.new_user()
        first = self.call(user, "select public.app_connect('shop-a')")
        again = self.call(user, "select public.app_connect('shop-a')")
        self.assertEqual(first, {"site": "shop-a", "status": "new"})
        self.assertEqual(again, first)
        self.assertEqual(self.rows_of(user)["account_connections"], 1)

    def test_a_tap_on_a_site_that_was_signed_out_asks_for_one_new_sign_in(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")  # signed in, with a kept session
        before = self.db.execute(
            "select id::text, profile_name, signed_in_at from public.account_connections where user_id = %s", (user,)
        ).fetchone()
        # A tap on a site that is signed in asks for nothing.
        self.assertEqual(self.call(user, "select public.app_connect('shop-a')"), {"site": "shop-a", "status": "signed_in"})
        # A dream found the session signed out.
        self.db.execute("update public.account_connections set status = 'needs_sign_in' where user_id = %s", (user,))
        self.assertEqual(self.call(user, "select public.app_connect('shop-a')"), {"site": "shop-a", "status": "new"})
        row = self.db.execute(
            "select id::text, profile_name, signed_in_at, status, signin_asked_at is not null, signin_claim, signin_claimed_at,"
            " signin_started_at, signin_outcome from public.account_connections where user_id = %s", (user,)
        ).fetchone()
        # The same connection and the same profile, asked for and not yet taken or started.
        self.assertEqual(row, (*before, "new", True, None, None, None, None))
        asked = self.one("select signin_asked_at from public.account_connections where user_id = %s", user)
        # A second tap asks for nothing more.
        self.assertEqual(self.call(user, "select public.app_connect('shop-a')"), {"site": "shop-a", "status": "new"})
        self.assertEqual(self.one("select signin_asked_at from public.account_connections where user_id = %s", user), asked)
        self.assertEqual(self.rows_of(user)["account_connections"], 1)
        # A pickup is handed it, as it is a first sign-in.
        self.db.execute("reset role")
        self.db.execute("set local role service_role")
        claimed = self.one("select public.pickup_claim(array['shop-a'])")
        self.db.execute("reset role")
        work = claimed["work"]
        self.assertEqual((work["kind"], work["user_id"], work["site"]), ("welcome", user, "shop-a"))
        # And the welcome it is handed to may start its one pass on that claim.
        self.db.execute("set local role service_role")
        started = self.one("select public.connection_signin_started(%s, %s)", before[0], work["claim"])
        self.db.execute("reset role")
        self.assertEqual((started["started"], started["claim"]), (True, work["claim"]))

    def test_a_sign_in_that_failed_or_a_site_that_is_stopped_is_not_asked_for_again(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")
        # A sign-in that ended with no session: the app cannot ask again.
        self.db.execute(
            "update public.account_connections set status = 'new', signin_started_at = now(), signin_outcome = 'signin_form_unclear'"
            " where user_id = %s", (user,)
        )
        self.assertEqual(self.call(user, "select public.app_connect('shop-a')"), {"site": "shop-a", "status": "signin_failed"})
        self.assertEqual(self.one("select signin_outcome from public.account_connections where user_id = %s", user), "signin_form_unclear")
        # A site that was signed out and is stopped is refused, and stays as it is.
        self.db.execute("update public.account_connections set status = 'needs_sign_in' where user_id = %s", (user,))
        self.db.execute("insert into public.site_stops (user_id, site, reason_code) values (%s, 'shop-a', 'captcha')", (user,))
        self.refused(user, "select public.app_connect('shop-a')", "this site is stopped")
        self.assertEqual(self.one("select status from public.account_connections where user_id = %s", user), "needs_sign_in")

    def test_connect_refuses_a_site_that_is_not_approved_or_is_stopped(self):
        user, _ = self.full_user()
        self.refused(user, "select public.app_connect('shop-c')", "not approved")
        self.refused(user, "select public.app_connect('nowhere')", "not approved")
        self.refused(user, "select public.app_connect('shop-b')", "this site is stopped")

    def test_connect_refuses_a_token_whose_account_is_gone(self):
        self.refused(str(uuid.uuid4()), "select public.app_connect('shop-a')", "sign in first")

    # -- app_start_dream ---------------------------------------------------------------

    def test_start_needs_google_whatever_else_is_connected(self):
        # A founder's word of 18 December 2026: no dream without Google.
        user = self.new_user()
        self.refused(user, "select public.app_start_dream()", "google is not connected")
        self.call(user, "select public.app_connect('shop-a')")  # connected, not signed in
        self.refused(user, "select public.app_start_dream()", "google is not connected")
        # A site that is signed in is not enough alone.
        self.db.execute("update public.account_connections set status = 'signed_in', signed_in_at = now() where user_id = %s", (user,))
        self.refused(user, "select public.app_start_dream()", "google is not connected")
        self.assertEqual(self.rows_of(user)["dreams"], 0)
        # With Google the same call starts a dream over that site.
        self.google(user)
        self.call(user, "select public.app_start_dream()")
        self.assertEqual(self.db.execute("select sites from public.dreams where user_id = %s", (user,)).fetchall(), [(["shop-a"],)])

    # -- a dream with no site (step BB) ---------------------------------------------------

    def secret(self) -> str:
        return self.one("select vault.create_secret(%s, %s, 'test')::text", uuid.uuid4().hex * 2, "test-" + uuid.uuid4().hex)

    def google(self, user: str, db=None) -> None:
        """A connected Google account: without one no dream starts (step BD)."""
        (db or self.db).execute(
            "insert into public.google_connections (user_id, google_sub, scopes, token_secret)"
            " values (%s, %s, array['openid'], vault.create_secret(%s, %s, 'test'))",
            (user, str(uuid.uuid4().int)[:21], uuid.uuid4().hex * 2, "test-" + uuid.uuid4().hex),
        )

    def test_google_alone_starts_a_dream_with_no_site_and_a_pickup_is_handed_it(self):
        user = self.new_user()
        self.refused(user, "select public.app_start_dream()", "google is not connected")
        self.google(user)
        state = self.call(user, "select public.app_start_dream()")
        self.assertEqual((state["dream"]["status"], state["dream"]["sites"], state["dream"]["sites_read"]), ("open", 0, 0))
        dream = self.db.execute(
            "select id::text, sites, max_jobs, runner_asked_at is not null from public.dreams where user_id = %s", (user,)
        ).fetchall()
        self.assertEqual([row[1:] for row in dream], [([], 1, True)])
        # A second tap opens nothing more.
        self.call(user, "select public.app_start_dream()")
        self.assertEqual(self.rows_of(user)["dreams"], 1)
        # A pickup is handed the dream, as one with sites.
        self.db.execute("set local role service_role")
        claimed = self.one("select public.pickup_claim(array[]::text[])")
        self.db.execute("reset role")
        self.assertEqual(
            (claimed["work"]["kind"], claimed["work"]["user_id"], claimed["work"]["dream_id"]), ("dream", user, dream[0][0])
        )
        # With no site there is no job to start, and the sites are closed as finished. To
        # the person the dream is still open: its five reads wait.
        self.db.execute("set local role service_role")
        self.db.execute("select public.dream_finish(%s, 'finished')", (dream[0][0],))
        self.db.execute("reset role")
        self.assertEqual(self.one("select status from public.dreams where id = %s", dream[0][0]), "finished")
        state = self.call(user, "select public.app_state()")["dream"]
        self.assertEqual((state["status"], state["finished_at"]), ("open", None))
        self.assertEqual(
            state["reads"],
            [{"name": name, "state": "waiting"} for name in ("calendar", "mail", "bank", "github", "traits")],
        )
        # Each read is marked as it runs. The dream is finished when the last has ended.
        for name, ok in (("calendar", True), ("mail", True), ("bank", False), ("github", True), ("traits", True)):
            self.assertEqual(self.read("start", dream[0][0], name), {"start": True})
            self.assertEqual(self.call(user, "select public.app_state()")["dream"]["status"], "open")
            self.read("end", dream[0][0], name, ok)
        state = self.call(user, "select public.app_state()")["dream"]
        self.assertEqual(state["status"], "finished")
        self.assertIsNotNone(state["finished_at"])
        self.assertEqual([read["state"] for read in state["reads"]], ["done", "done", "failed", "done", "done"])

    def read(self, step: str, dream: str, name: str, ok: bool | None = None) -> dict:
        """One of the pickup's three calls about a read, as the pipeline's own role."""
        self.db.execute("set local role service_role")
        try:
            if step == "end":
                return self.one("select public.dream_read_end(%s, %s, %s)", dream, name, ok)
            return self.one(f"select public.dream_read_{step}(%s, %s)", dream, name)
        finally:
            self.db.execute("reset role")

    def picked_up(self, user: str) -> str:
        """A dream of the user that a pickup was handed and whose sites are done."""
        self.call(user, "select public.app_start_dream()")
        self.db.execute("set local role service_role")
        dream = self.one("select public.pickup_claim(array[]::text[])")["work"]["dream_id"]
        self.db.execute("select public.dream_finish(%s, 'finished')", (dream,))
        self.db.execute("reset role")
        return dream

    def test_a_skip_stops_the_reads_of_a_dream_the_pickup_already_took(self):
        user = self.new_user()
        self.google(user)
        self.db.execute("insert into public.test_users (user_id) values (%s)", (user,))
        dream = self.picked_up(user)
        self.read("start", dream, "calendar")
        self.read("end", dream, "calendar", True)
        self.assertEqual(self.read("start", dream, "mail"), {"start": True})
        self.assertEqual(self.read("wanted", dream, "mail"), {"wanted": True})
        # The skip lands while the mail is being read.
        state = self.call(user, "select public.app_skip_dream()")["dream"]
        # Its sites were done, and still it did not finish: the person ended it.
        self.assertEqual(state["status"], "stopped")
        self.assertEqual(self.one("select status from public.dreams where id = %s", dream), "stopped")
        self.assertEqual([read["state"] for read in state["reads"]], ["done", "skipped", "skipped", "skipped", "skipped"])
        self.assertTrue(self.one("select skipped_at is not null from public.dreams where id = %s", dream))
        # The pickup is told the running read is not wanted, and the next ones do not start.
        self.assertEqual(self.read("wanted", dream, "mail"), {"wanted": False})
        self.assertEqual(self.read("start", dream, "bank"), {"start": False})
        self.assertEqual(self.read("start", dream, "traits"), {"start": False})
        # The read that was stopped stays skipped, whatever its script ended with.
        self.assertEqual(self.read("end", dream, "mail", True), {"state": "skipped"})
        self.assertEqual(
            [read["state"] for read in self.call(user, "select public.app_state()")["dream"]["reads"]],
            ["done", "skipped", "skipped", "skipped", "skipped"],
        )

    def test_a_skip_before_the_reads_begin_starts_none_of_them(self):
        user = self.new_user()
        self.google(user)
        self.db.execute("insert into public.test_users (user_id) values (%s)", (user,))
        self.call(user, "select public.app_start_dream()")
        self.db.execute("set local role service_role")
        dream = self.one("select public.pickup_claim(array[]::text[])")["work"]["dream_id"]
        self.db.execute("reset role")
        # The pickup has the dream, and its sites are still open when the skip lands.
        state = self.call(user, "select public.app_skip_dream()")["dream"]
        self.assertEqual(state["status"], "stopped")
        self.assertEqual({read["state"] for read in state["reads"]}, {"skipped"})
        for name in ("calendar", "mail", "bank", "github", "traits"):
            self.assertEqual(self.read("start", dream, name), {"start": False})

    def test_a_dream_that_stopped_on_its_own_still_gets_its_reads(self):
        user = self.new_user()
        self.google(user)
        self.call(user, "select public.app_start_dream()")
        self.db.execute("set local role service_role")
        dream = self.one("select public.pickup_claim(array[]::text[])")["work"]["dream_id"]
        self.db.execute("select public.dream_finish(%s, 'stopped')", (dream,))
        self.db.execute("reset role")
        # Nobody skipped it: the accounts are read, and until then it is open to the person.
        self.assertEqual(self.call(user, "select public.app_state()")["dream"]["status"], "open")
        for name in ("calendar", "mail", "bank", "github", "traits"):
            self.assertEqual(self.read("start", dream, name), {"start": True})
            self.read("end", dream, name, True)
        self.assertEqual(self.call(user, "select public.app_state()")["dream"]["status"], "stopped")

    def test_a_read_is_marked_once_and_a_lost_reply_can_be_asked_for_again(self):
        user = self.new_user()
        self.google(user)
        dream = self.picked_up(user)
        self.assertEqual(self.read("wanted", dream, "calendar"), {"wanted": False})  # not started yet
        self.assertEqual(self.read("start", dream, "calendar"), {"start": True})
        self.assertEqual(self.read("start", dream, "calendar"), {"start": True})  # asked again
        self.assertEqual(self.read("end", dream, "calendar", True), {"state": "done"})
        self.assertEqual(self.read("end", dream, "calendar", False), {"state": "done"})  # marked twice
        self.assertEqual(self.read("start", dream, "calendar"), {"start": False})  # it ended: not run again
        for query, args, message in (
            ("select public.dream_read_start(%s, %s)", (dream, "photos"), "no such read"),
            ("select public.dream_read_end(%s, %s, %s)", (dream, "photos", True), "no such read"),
            ("select public.dream_read_end(%s, %s, %s)", (dream, "mail", None), "ok must be true or false"),
        ):
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.db.execute("set local role service_role")
                self.db.execute(query, args)
            self.assertIn(message, str(caught.exception))
        # Nobody but the backend reaches a read.
        for role in ("anon", "authenticated"):
            for query in (
                "select count(*) from public.dream_reads",
                f"select public.dream_read_start('{dream}', 'mail')",
                f"select public.dream_read_wanted('{dream}', 'mail')",
                f"select public.dream_read_end('{dream}', 'mail', true)",
                f"select public.dream_is_working('{dream}')",
                f"select public.dream_reads_of('{dream}')",
                f"select public.dream_ended_at('{dream}')",
                f"select public.dream_kept('{dream}')",
            ):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=f"{role}: {query}"), self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query)

    def test_reads_whose_pickup_is_gone_are_closed_and_the_dream_ends(self):
        user = self.new_user()
        self.google(user)
        dream = self.picked_up(user)
        self.read("start", dream, "calendar")
        self.assertEqual(self.call(user, "select public.app_state()")["dream"]["status"], "open")
        # Ten hours on, no start of the host can still be running it.
        self.db.execute("update public.dreams set runner_claimed_at = now() - interval '11 hours' where id = %s", (dream,))
        self.assertEqual(self.call(user, "select public.app_state()")["dream"]["status"], "finished")
        self.db.execute("set local role service_role")
        self.db.execute("select public.pickup_claim(array[]::text[])")
        self.db.execute("reset role")
        self.assertEqual(
            self.db.execute("select distinct state from public.dream_reads where dream_id = %s", (dream,)).fetchall(),
            [("failed",)],
        )

    def test_state_says_what_a_dream_brought_in_and_an_older_dream_keeps_its_own_numbers(self):
        user = self.new_user()
        self.google(user)
        self.db.execute("insert into public.test_users (user_id) values (%s)", (user,))
        self.db.execute("insert into public.site_registry (site) values ('gmail') on conflict do nothing")
        first = self.picked_up(user)
        self.db.execute("update public.dreams set created_at = now() - interval '2 hours' where id = %s", (first,))
        # Before the first dream, in it, and in the second.
        for ref, site, when in (
            ("m0", "gmail", "3 hours"), ("m1", "gmail", "90 minutes"), ("m2", "gmail", "80 minutes"),
            ("b1", "plaid", "70 minutes"), ("s1", "shop-a", "60 minutes"), ("m3", "gmail", "0 minutes"),
        ):
            self.db.execute(
                "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, captured_at)"
                f" values (%s, %s, 'session', 'purchased', now(), %s, now() - interval '{when}')",
                (user, site, ref),
            )
        kept = self.call(user, "select public.app_state()")["dream"]["kept"]
        # One dream so far, so everything from its start on is its own. Nothing read the
        # calendar and no trait was made: those two are null.
        self.assertEqual(
            kept, {"calendar_events": None, "mail_purchases": 3, "bank_purchases": 1, "github_items": 0, "site_items": 1, "traits": None}
        )
        for name in ("calendar", "mail", "bank", "github", "traits"):
            self.read("start", first, name)
            self.read("end", first, name, True)
        self.db.execute("update public.dreams set created_at = now() - interval '1 minute' where id = %s", (self.picked_up(user),))
        newest = self.call(user, "select public.app_state()")["dream"]["kept"]
        self.assertEqual((newest["mail_purchases"], newest["bank_purchases"], newest["site_items"]), (1, 0, 0))
        self.db.execute("set local role service_role")
        older = self.one("select public.dream_kept(%s)", first)
        self.db.execute("reset role")
        self.assertEqual((older["mail_purchases"], older["bank_purchases"], older["site_items"]), (2, 1, 1))

    def test_a_bank_alone_starts_no_dream_and_neither_does_a_google_that_needs_a_sign_in(self):
        user = self.new_user()
        self.db.execute(
            "insert into public.plaid_items (user_id, item_id, token_secret) values (%s, 'item-0001', %s)", (user, self.secret())
        )
        self.refused(user, "select public.app_start_dream()", "google is not connected")
        self.db.execute(
            "insert into public.google_connections (user_id, google_sub, scopes, token_secret, status)"
            " values (%s, '1234567890', array['openid'], %s, 'needs_sign_in')", (user, self.secret()),
        )
        self.refused(user, "select public.app_start_dream()", "google is not connected")
        self.assertEqual(self.rows_of(user)["dreams"], 0)
        # Connected again, it starts one, with no site to read.
        self.db.execute("update public.google_connections set status = 'connected' where user_id = %s", (user,))
        state = self.call(user, "select public.app_start_dream()")
        self.assertEqual((state["dream"]["status"], state["dream"]["sites"]), ("open", 0))

    def test_a_site_that_is_signed_in_is_still_read_when_accounts_are_connected(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")
        self.google(user)
        self.db.execute(
            "insert into public.plaid_items (user_id, item_id, token_secret) values (%s, 'item-0001', %s)", (user, self.secret())
        )
        self.call(user, "select public.app_start_dream()")
        self.assertEqual(
            self.db.execute("select sites, max_jobs from public.dreams where user_id = %s", (user,)).fetchall(), [(["shop-a"], 2)]
        )

    def test_start_opens_one_dream_over_the_signed_in_sites_that_are_not_stopped(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")
        self.google(user)
        self.connect_site(user, "shop-b")
        self.db.execute("insert into public.site_stops (user_id, site, reason_code) values (%s, 'shop-b', 'captcha')", (user,))
        state = self.call(user, "select public.app_start_dream()")
        self.assertEqual((state["dream"]["status"], state["dream"]["sites"]), ("open", 1))
        dream = self.db.execute("select sites, max_jobs, status from public.dreams where user_id = %s", (user,)).fetchall()
        self.assertEqual(dream, [(["shop-a"], 2, "open")])
        # A second tap is answered with the state and opens nothing.
        again = self.call(user, "select public.app_start_dream()")
        self.assertEqual(again["dream"]["status"], "open")
        self.assertEqual(self.rows_of(user)["dreams"], 1)

    def test_start_dreams_over_the_callers_sites_only(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")
        self.google(user)
        other = self.new_user()
        self.connect_site(other, "shop-b")
        self.google(other)
        self.call(user, "select public.app_start_dream()")
        dreams = self.db.execute("select user_id::text, sites from public.dreams where user_id in (%s, %s)", (user, other)).fetchall()
        self.assertEqual(dreams, [(user, ["shop-a"])])

    def test_start_is_refused_within_a_day_and_allowed_after(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")
        self.google(user)
        self.call(user, "select public.app_start_dream()")
        self.db.execute("update public.dreams set status = 'finished', finished_at = now() where user_id = %s", (user,))
        self.refused(user, "select public.app_start_dream()", "less than a day ago")
        self.db.execute("update public.dreams set created_at = now() - interval '25 hours' where user_id = %s", (user,))
        self.call(user, "select public.app_start_dream()")
        self.assertEqual(self.rows_of(user)["dreams"], 2)

    # -- test accounts (step AU) ---------------------------------------------------------

    def test_a_test_account_starts_a_dream_within_a_day_and_never_two_at_once(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")
        self.google(user)
        self.assertIs(self.call(user, "select public.app_state()")["testing"], False)
        self.db.execute("insert into public.test_users (user_id) values (%s)", (user,))
        self.assertIs(self.call(user, "select public.app_state()")["testing"], True)
        self.call(user, "select public.app_start_dream()")
        # An open dream is still the answer: no second one beside it.
        self.call(user, "select public.app_start_dream()")
        self.assertEqual(self.rows_of(user)["dreams"], 1)
        # An hour ago, well inside the day. (The test is one transaction, so every now() is the same.)
        self.db.execute(
            "update public.dreams set status = 'finished', finished_at = now(), created_at = now() - interval '1 hour'"
            " where user_id = %s", (user,)
        )
        state = self.call(user, "select public.app_start_dream()")
        self.assertEqual(state["dream"]["status"], "open")
        self.assertEqual(self.rows_of(user)["dreams"], 2)
        # Somebody else's mark does nothing for this caller.
        other = self.new_user()
        self.connect_site(other, "shop-a")
        self.google(other)
        self.call(other, "select public.app_start_dream()")
        self.db.execute("update public.dreams set status = 'finished', finished_at = now() where user_id = %s", (other,))
        self.refused(other, "select public.app_start_dream()", "less than a day ago")

    def test_skip_ends_the_callers_open_dream_and_its_running_job_for_a_test_account_only(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")
        self.google(user)
        other = self.new_user()
        self.connect_site(other, "shop-a")
        self.google(other)
        for one in (user, other):
            self.call(one, "select public.app_start_dream()")
        mine, theirs = (
            self.one("select id from public.dreams where user_id = %s", one) for one in (user, other)
        )
        for dream in (mine, theirs):
            self.db.execute(
                "insert into public.jobs (dream_id, seq, role, site, attempt, chosen_by, state) values (%s, 1, 'site_mapper', 'shop-a', 1, 'test', 'running')",
                (dream,),
            )
        # An account no founder marked is refused, and its dream goes on.
        self.refused(user, "select public.app_skip_dream()", "not a test account")
        self.assertEqual(self.one("select status from public.dreams where id = %s", mine), "open")
        self.db.execute("insert into public.test_users (user_id) values (%s)", (user,))
        state = self.call(user, "select public.app_skip_dream()")
        self.assertEqual((state["dream"]["status"], state["testing"]), ("stopped", True))
        job = self.db.execute(
            "select state, reason_code, finished_at is not null from public.jobs where dream_id = %s", (mine,)
        ).fetchall()
        self.assertEqual(job, [("abandoned", "dream_skipped", True)])
        self.assertTrue(self.one("select finished_at is not null from public.dreams where id = %s", mine))
        # Nobody else's dream or job is touched.
        self.assertEqual(self.one("select status from public.dreams where id = %s", theirs), "open")
        self.assertEqual(self.one("select state from public.jobs where dream_id = %s", theirs), "running")
        self.assertTrue(self.one("select skipped_at is not null from public.dreams where id = %s", mine))
        self.assertIsNone(self.one("select skipped_at from public.dreams where id = %s", theirs))
        # With nothing open a skip changes nothing, and the next dream may start at once.
        again = self.call(user, "select public.app_skip_dream()")
        self.assertEqual(again["dream"]["status"], "stopped")
        self.db.execute("update public.dreams set created_at = now() - interval '1 minute' where id = %s", (mine,))
        self.assertEqual(self.call(user, "select public.app_start_dream()")["dream"]["status"], "open")
        self.assertEqual(self.rows_of(user)["dreams"], 2)

    def test_a_stopped_site_is_left_out_of_the_dream(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")
        self.google(user)
        self.db.execute("insert into public.site_stops (user_id, site, reason_code) values (%s, 'shop-a', 'captcha')", (user,))
        # The dream starts for the accounts. The stopped site is not in it.
        self.call(user, "select public.app_start_dream()")
        self.assertEqual(self.db.execute("select sites from public.dreams where user_id = %s", (user,)).fetchall(), [([],)])

    def test_two_taps_at_once_open_one_dream(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")
        self.google(user)
        self.db.commit()
        self.as_user(user)
        self.one("select public.app_start_dream()")  # holds the user's lock until the commit
        second = psycopg.connect(test_dsn())
        self.addCleanup(second.close)
        answer: list = []

        def tap():
            self.as_user(user, second)
            answer.append(second.execute("select public.app_start_dream()").fetchone()[0])
            second.commit()

        thread = threading.Thread(target=tap)
        thread.start()
        thread.join(1.0)
        self.assertTrue(thread.is_alive())  # the second tap waits for the first
        self.db.commit()
        thread.join(10.0)
        self.assertEqual(answer[0]["dream"]["status"], "open")
        self.assertEqual(self.rows_of(user)["dreams"], 1)

    # -- app_delete_everything ---------------------------------------------------------

    def test_delete_everything_removes_the_callers_rows_and_account_and_no_one_elses(self):
        mine, my_profiles = self.full_user()
        other, other_profiles = self.full_user()
        before = self.rows_of(other)
        self.assertTrue(all(count >= 1 for count in self.rows_of(mine).values()))
        said = "select count(*) from public.events where type = 'said' and payload->>'text' = 'The person likes tea.'"
        self.assertEqual(self.one(said), 2)  # a note of each, made an event (step AV)
        banks = {user: self.plaid_secrets(user) for user in (mine, other)}
        self.assertEqual(self.call(mine, "select public.app_delete_everything()"), {"deleted": True})
        self.assertEqual(set(self.rows_of(mine).values()), {0})
        self.assertEqual(self.one(said), 1)
        self.assertEqual(self.rows_of(other), before)
        self.assertEqual(self.queued(my_profiles), 2)
        self.assertEqual(self.queued(other_profiles), 0)
        # The queue keeps the profile names and nothing of the user.
        columns = self.db.execute(
            "select column_name from information_schema.columns where table_name = 'kept_session_deletions' order by 1"
        ).fetchall()
        self.assertEqual([c[0] for c in columns], ["done_at", "id", "profile_name", "requested_at"])
        # The deleted account's bank, and its bank that waited for the app, are queued for
        # Plaid (step AY). The other user's are not. The same: nothing of the user.
        self.assertEqual((len(banks[mine]), self.plaid_queued(banks[mine]), self.plaid_queued(banks[other])), (2, 2, 0))
        # A queued token stays in the Vault until Plaid was told. Nothing else of the account does.
        self.assertEqual(self.one("select count(*) from vault.secrets where id = any(%s)", banks[mine]), 2)
        columns = self.db.execute(
            "select column_name from information_schema.columns where table_name = 'plaid_item_removals' order by 1"
        ).fetchall()
        self.assertEqual([c[0] for c in columns], ["id", "requested_at", "token_secret"])
        # The token outlives the account: a second call deletes nothing and fails nothing.
        self.assertEqual(self.call(mine, "select public.app_delete_everything()"), {"deleted": True})
        self.assertEqual(self.rows_of(other), before)

    def test_an_account_deleted_any_other_way_queues_its_kept_sessions_too(self):
        user, profiles = self.full_user()
        self.db.execute("delete from auth.users where id = %s", (user,))
        self.assertEqual(set(self.rows_of(user).values()), {0})
        self.assertEqual(self.queued(profiles), 2)

    def test_a_connection_deleted_by_a_role_that_cannot_write_the_queue_is_still_queued(self):
        user = self.new_user()
        _, name = self.connect_site(user, "shop-a")
        self.db.execute("grant delete on public.account_connections to service_role")  # rolled back
        self.db.execute("set local role service_role")
        self.db.execute("delete from public.account_connections where user_id = %s", (user,))
        self.as_owner()
        self.assertEqual(self.queued([name]), 1)

    def test_every_table_with_a_user_id_is_one_this_file_fills_and_checks(self):
        """Deleting the account is the whole delete. A new table that holds user rows has
        to be added to USER_TABLES and full_user, so the delete is checked for it."""
        tables = self.db.execute(
            "select table_name from information_schema.columns"
            " where table_schema = 'public' and column_name = 'user_id' order by 1"
        ).fetchall()
        self.assertEqual([table[0] for table in tables], sorted(USER_TABLES))

    def test_a_stop_or_a_published_persona_needs_an_account(self):
        nobody = str(uuid.uuid4())
        for query in (
            "insert into public.site_stops (user_id, site, reason_code) values (%s, 'shop-a', 'captcha')",
            "insert into public.persona_published (user_id, maker, version, tz, left_out) values (%s, 'rule:test', 1, 'UTC', '{}')",
        ):
            with self.assertRaises(psycopg.errors.ForeignKeyViolation), self.db.transaction():
                self.db.execute(query, (nobody,))

    def racing_delete(self, user: str):
        """Start app_delete_everything for the user on a second connection. It is expected
        to wait for this test's open transaction."""
        second = psycopg.connect(test_dsn())
        self.addCleanup(second.close)

        def delete():
            self.as_user(user, second)
            second.execute("select public.app_delete_everything()")
            second.commit()

        thread = threading.Thread(target=delete)
        thread.start()
        thread.join(1.0)
        self.assertTrue(thread.is_alive())  # waiting for the row this test has not committed
        return thread

    def test_a_stop_written_while_the_delete_runs_goes_with_the_account(self):
        user, _ = self.full_user()
        self.db.commit()
        self.db.execute("insert into public.site_stops (user_id, site, reason_code) values (%s, 'shop-a', 'http_403')", (user,))
        thread = self.racing_delete(user)
        self.db.commit()
        thread.join(10.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(set(self.rows_of(user).values()), {0})

    def test_a_connection_made_while_the_delete_runs_is_deleted_and_queued(self):
        user = self.new_user()
        self.db.commit()
        opened = self.one("select public.connection_open(%s, 'shop-a')", user)
        thread = self.racing_delete(user)
        self.db.commit()
        thread.join(10.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(set(self.rows_of(user).values()), {0})
        self.assertEqual(self.queued([opened["profile_name"]]), 1)

    def test_a_job_that_is_finishing_and_the_delete_do_not_stop_each_other(self):
        """job_finish locks its job row and then writes rows for the user. The delete waits
        for the job row before it locks the account, so Postgres finds no deadlock."""
        user, _ = self.full_user()
        # A job with no connection, so only the delete of the dream reaches it.
        self.db.execute(
            "insert into public.jobs (dream_id, seq, role, site, attempt, state, chosen_by)"
            " select d.id, 2, 'extractor', 'shop-a', 1, 'running', 'rule:test' from public.dreams d where d.user_id = %s",
            (user,),
        )
        self.db.commit()
        self.db.execute(
            "select j.id from public.jobs j join public.dreams d on d.id = j.dream_id"
            " where d.user_id = %s and j.seq = 2 for update of j",
            (user,),
        )
        thread = self.racing_delete(user)
        self.db.execute(
            "insert into public.events (user_id, site, collector, type, occurred_at, item_ref)"
            " values (%s, 'shop-a', 'session', 'searched', now(), 'late')",
            (user,),
        )
        self.db.commit()
        thread.join(10.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(set(self.rows_of(user).values()), {0})

    def test_a_welcome_that_is_being_recorded_and_the_delete_do_not_stop_each_other(self):
        user = self.new_user()
        self.connect_site(user, "shop-a")
        self.db.commit()
        self.db.execute("select id from public.account_connections where user_id = %s for update", (user,))
        thread = self.racing_delete(user)
        self.db.execute(
            "insert into public.trace_steps (user_id, run_id, site, step, tool, allowed)"
            " values (%s, gen_random_uuid(), 'shop-a', 1, 'goto', true)",
            (user,),
        )
        self.db.commit()
        thread.join(10.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(set(self.rows_of(user).values()), {0})

    # -- the queue ---------------------------------------------------------------------

    def test_the_runner_marks_an_entry_done_only_after_its_first_hour(self):
        user, profiles = self.full_user()
        self.call(user, "select public.app_delete_everything()")
        self.db.execute("set local role service_role")
        pending = self.one("select public.kept_sessions_pending()")["pending"]
        mine = [entry for entry in pending if entry["profile_name"] in profiles]
        self.assertEqual(len(mine), 2)
        self.assertEqual(set(mine[0]), {"id", "profile_name"})
        entry = mine[0]["id"]
        self.assertEqual(self.one("select public.kept_session_done(%s)", entry), {"done": False})
        self.as_owner()
        self.db.execute(
            "update public.kept_session_deletions set requested_at = now() - interval '61 minutes' where id = %s", (entry,)
        )
        self.db.execute("set local role service_role")
        self.assertEqual(self.one("select public.kept_session_done(%s)", entry), {"done": True})
        self.assertEqual(self.one("select public.kept_session_done(%s)", entry), {"done": False})
        left = [e["id"] for e in self.one("select public.kept_sessions_pending()")["pending"]]
        self.assertNotIn(entry, left)
        self.assertIn(mine[1]["id"], left)

    def test_the_queue_is_read_a_hundred_at_a_time_from_where_the_last_read_ended(self):
        names = [profile() for _ in range(150)]
        self.db.execute("insert into public.kept_session_deletions (profile_name) select unnest(%s::text[])", (names,))
        total = self.one("select count(*) from public.kept_session_deletions where done_at is null")
        self.assertLess(total, 200)
        self.db.execute("set local role service_role")
        first = self.one("select public.kept_sessions_pending()")["pending"]
        ids = [entry["id"] for entry in first]
        self.assertEqual((len(ids), ids), (100, sorted(ids)))
        second = self.one("select public.kept_sessions_pending(%s)", ids[-1])["pending"]
        self.assertEqual(len(second), total - 100)
        self.assertGreater(second[0]["id"], ids[-1])
        self.assertEqual(self.one("select public.kept_sessions_pending(null)")["pending"], first)
        self.assertEqual(self.one("select public.kept_sessions_pending(%s)", second[-1]["id"])["pending"], [])

    def test_the_runner_can_neither_add_to_the_queue_nor_delete_from_it(self):
        for query in (
            f"insert into public.kept_session_deletions (profile_name) values ('{profile()}')",
            "delete from public.kept_session_deletions",
        ):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.db.transaction():
                self.db.execute("set local role service_role")
                self.db.execute(query)
        # Nor change a name or a time: it could be made to delete a profile that is in use.
        self.db.execute("insert into public.kept_session_deletions (profile_name, done_at) values (%s, now())", (profile(),))
        for change in (f"profile_name = '{profile()}'", "requested_at = now() - interval '2 hours'"):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.db.transaction():
                self.db.execute("set local role service_role")
                self.db.execute(f"update public.kept_session_deletions set {change}")
        user = self.new_user()
        for function in ("kept_sessions_pending()", "kept_sessions_pending(5)", "kept_session_done(1)"):
            self.refused(user, f"select public.{function}", "permission denied")

    def test_a_profile_name_that_was_queued_is_never_given_to_a_new_connection(self):
        user = self.new_user()
        _, name = self.connect_site(user, "shop-a")
        self.db.execute("delete from public.account_connections where user_id = %s", (user,))
        self.db.execute("update public.kept_session_deletions set done_at = now() where profile_name = %s", (name,))
        self.assertEqual(self.queued([name]), 0)
        # Marked done or not, the name stays taken (step Y): its kept session may still
        # be at Kernel, and a new connection under that name would be handed it.
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.db.execute(
                "insert into public.account_connections (user_id, site, profile_name) values (%s, 'shop-a', %s)", (user, name)
            )
        self.assertIn("this profile belonged to a connection that is gone", str(caught.exception))
        self.assertEqual(self.queued([name]), 0)


if __name__ == "__main__":
    if not DSN:
        sys.exit("Set PERSONA_SQL_TEST_DSN to a throwaway Postgres server. See the top of this file.")
    unittest.main()
