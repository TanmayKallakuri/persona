"""Step CI: every site in a person's password file works from the import alone. Against a
throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_own_logins.py

The Vault here is the stand-in from bootstrap.sql, with no encryption. Every login is made up.
"""

import json
import unittest
import uuid

import psycopg

from test_app_door import build_database, test_dsn

SITE, OTHER_SITE = "hulu.com", "shop.example.co.uk".removeprefix("shop.")
USERNAME, PASSWORD = "ada@example.com", 'made up, "quoted" \\ pass-91c'
ADDRESS = "https://auth.hulu.com/web/login"
LOGIN = {"username": USERNAME, "password": PASSWORD, "address": ADDRESS}
PAGES = [
    {"address": "https://secure.hulu.com/account/history", "kind": "watched"},
    {"address": "https://secure.hulu.com/my-stuff/*", "kind": "saved"},
]
HOSTS = ["hulu.com", "*.hulu.com", "assets.huluim.com"]


class OwnLogins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        # One transaction a test, so now() stands still: time passes by moving the rows.
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test did
        self.user = self.new_user()

    # -- helpers ---------------------------------------------------------------------

    def one(self, query: str, *args):
        return self.db.execute(query, args).fetchone()[0]

    def as_role(self, role: str, user: str | None, query: str, *args):
        self.db.execute(f"set local role {role}")
        claims = json.dumps({"sub": user, "role": role}) if user else ""
        self.db.execute("select set_config('request.jwt.claims', %s, true)", (claims,))
        try:
            return self.one(query, *args)
        finally:
            if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
                self.db.execute("reset role")

    def app(self, user: str | None, query: str, *args):
        return self.as_role("authenticated", user, query, *args)

    def pipeline(self, query: str, *args):
        return self.as_role("service_role", None, query, *args)

    def refused(self, run, *words: str) -> str:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            run()
        for word in words:
            self.assertIn(word, str(caught.exception))
        self.db.execute("reset role")
        return str(caught.exception)

    def new_user(self, google: bool = True) -> str:
        user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        if google:
            self.db.execute(
                "insert into public.google_connections (user_id, google_sub, scopes, token_secret) values (%s, %s, '{}', gen_random_uuid())",
                (user, str(uuid.uuid4().int)[:20]),
            )
        return user

    def hand_over(self, user=None, site=SITE, username=USERNAME, password=PASSWORD, address=ADDRESS):
        return self.app(user or self.user, "select public.app_signin_login(%s, %s, %s, %s)", site, username, password, address)

    def claim(self):
        return self.pipeline("select public.pickup_claim(%s)", [])["work"]

    def connection(self, user=None, site=SITE) -> str:
        return str(self.one("select id from public.account_connections where user_id = %s and site = %s", user or self.user, site))

    def start(self, connection: str) -> None:
        self.pipeline("select public.connection_signin_started(%s)", connection)

    def take(self, connection: str):
        return self.pipeline("select public.signin_login_take(%s)", connection)["login"]

    def held(self) -> tuple[int, int]:
        """How many logins wait, by our table and by the Vault."""
        return (
            self.one("select count(*) from public.signin_logins"),
            self.one("select count(*) from vault.secrets where name like 'persona-login-%%'"),
        )

    def find(self, connection: str, pages=PAGES, hosts=HOSTS):
        return self.pipeline("select public.connection_pages_put(%s, %s::jsonb, %s::jsonb)", connection, json.dumps(pages), json.dumps(hosts))

    def end(self, connection: str, outcome: str = "signed_in"):
        return self.pipeline("select public.connection_signin(%s, gen_random_uuid(), %s)", connection, outcome)

    def signed_in(self, user=None, site=SITE, pages=None) -> str:
        """The whole way of one sign-in that was good."""
        self.hand_over(user, site)
        connection = self.connection(user, site)
        self.start(connection)
        self.find(connection, pages or [{"address": f"https://www.{site}/orders", "kind": "orders"}])
        self.end(connection)
        return connection

    def sites_of(self, user=None) -> dict:
        return {entry["site"]: entry for entry in self.app(user or self.user, "select public.app_state()")["sites"]}

    def row(self, site: str) -> dict:
        return self.one("select to_jsonb(s) from public.site_registry s where s.site = %s", site)

    # -- a site ----------------------------------------------------------------------

    def test_a_site_nobody_named_works_from_the_import_alone(self):
        self.assertEqual(self.one("select count(*) from public.site_registry where site = %s", SITE), 0)
        self.assertEqual(self.hand_over(), {"site": SITE, "status": "new", "given": True})
        self.assertEqual(self.sites_of()[SITE]["status"], "new")
        self.assertEqual(self.claim()["site"], SITE)  # no pickup has to say it holds a login for it
        connection = self.connection()
        opened = self.pipeline("select public.connection_open(%s, %s)", self.user, SITE)
        self.assertEqual(opened["allowed_hosts"], [SITE, f"*.{SITE}"])
        self.start(connection)
        self.assertEqual(self.take(connection), LOGIN)
        self.assertEqual(self.find(connection), {"pages": 2})
        self.assertEqual(self.end(connection)["status"], "signed_in")
        self.assertEqual(self.sites_of()[SITE]["status"], "signed_in")

        self.app(self.user, "select public.app_start_dream()")
        dream = self.claim()["dream_id"]
        job = self.pipeline("select public.job_start(%s, 'account_reader', %s, 'test')", dream, SITE)
        self.assertEqual(job["reader_sites"], [SITE])
        self.assertEqual(job["read_addresses"], [page["address"] for page in PAGES])
        self.assertEqual(job["read_kinds"], {page["address"]: page["kind"] for page in PAGES})
        self.assertEqual(job["allowed_hosts"], HOSTS)

    def test_a_site_is_seen_only_by_who_brought_it(self):
        self.signed_in()
        other = self.new_user()
        self.assertNotIn(SITE, self.sites_of(other))
        self.assertNotIn("hulu", json.dumps(self.app(other, "select public.app_state()")))
        self.signed_in(other, pages=[{"address": "https://www.hulu.com/other", "kind": "viewed"}])
        self.assertEqual(self.one("select read_pages from public.account_connections where id = %s", self.connection())[0]["kind"], "orders")

    def test_own_logins_need_a_connected_google_account(self):
        stranger = self.new_user(google=False)
        self.refused(lambda: self.hand_over(stranger), "google is not connected")
        self.assertEqual(self.one("select count(*) from public.site_registry where own_login"), 0)
        self.hand_over()
        self.refused(lambda: self.app(stranger, "select public.app_connect(%s)", SITE), "not approved")
        # One who takes Google away again is signed in nowhere new.
        self.db.execute("delete from public.google_connections where user_id = %s", (self.user,))
        self.assertIsNone(self.claim())
        self.assertNotIn(SITE, self.sites_of())

    def test_some_names_are_no_site_for_a_login_of_ones_own(self):
        self.db.execute("insert into public.site_registry (site, summary) values ('taken.example', 'made up')")
        for site in (
            "google.com", "accounts.google.com", "google.co.uk", "youtube.com", "gmail.com", "github.com", "gist.github.com",
            "co.uk", "com.au", "ne.jp", "go.jp", "com", "localhost", "shop-a", "Hulu.com", "hulu.com/", "hulu.com ", "*.hulu.com", "-a.com",
            "1.2.3.4", "a" * 60 + ".com", "taken.example", "", None,
        ):  # fmt: skip
            with self.subTest(site=site):
                self.refused(lambda: self.hand_over(site=site), "not one for a login of your own")
        for site in ("notgoogle.com", "t-mobile.com", "bbc.co.uk", "x.com", "gold.co"):
            with self.subTest(site=site):
                self.assertTrue(self.hand_over(site=site)["given"])

    def test_the_rows_that_were_approved_by_hand_are_closed(self):
        self.assertEqual(self.one("select count(*) from public.site_registry where site in ('bestbuy', 'target', 'primevideo') and approved_at is not null"), 0)

    # -- the pages -------------------------------------------------------------------

    def test_pages_are_kept_only_while_their_sign_in_runs(self):
        self.hand_over()
        connection = self.connection()
        self.refused(lambda: self.find(connection), "no sign-in is running")
        self.start(connection)
        self.find(connection)
        self.end(connection)
        self.refused(lambda: self.find(connection), "no sign-in is running")
        # A site of another kind has its addresses from a founder.
        self.db.execute("insert into public.site_login_owners (site, user_id, added_by) values ('shop-a', %s, 'test')", (self.user,))
        shop = self.pipeline("select public.connection_open(%s, 'shop-a')", self.user)["connection_id"]
        self.start(shop)
        self.refused(lambda: self.find(shop), "no sign-in is running")

    def test_pages_that_are_not_right_are_refused(self):
        self.hand_over()
        connection = self.connection()
        self.start(connection)
        page = PAGES[0]
        for pages in (
            [], None, {}, [{}], [{"address": page["address"]}], [{**page, "kind": "Orders!"}],
            [{**page, "address": "http://www.hulu.com/history"}], [{**page, "address": "https://www.hulu.com/history?user=1"}],
            [{**page, "address": "https://www.hulu.com.example/history"}], [{**page, "address": "https://nothulu.com/history"}],
            [{**page, "address": "https://www.hulu.com/"}], [{**page, "address": "https://www.hulu.com/a/../b"}],
            [{**page, "address": "https://www.hulu.com/his*"}], [PAGES[1], PAGES[0]], [page, page],
            [page, {**page, "address": "https://www.hulu.com/history"}], [{**page, "address": f"https://www.hulu.com/{n}"} for n in range(21)],
        ):  # fmt: skip
            with self.subTest(pages=pages):
                self.refused(lambda: self.find(connection, pages), "page")
        for hosts in ([], None, ["*"], ["*.com"], ["https://hulu.com"], ["hulu.com:8443"], ["1.2.3.4"], ["com"], [7], [f"a{n}.hulu.com" for n in range(21)]):
            with self.subTest(hosts=hosts):
                self.refused(lambda: self.find(connection, hosts=hosts), "host")
        self.assertEqual(self.one("select read_pages from public.account_connections where id = %s", connection), [])

    def test_a_site_with_no_pages_is_not_read(self):
        self.hand_over()
        self.start(self.connection())
        self.end(self.connection())
        self.app(self.user, "select public.app_start_dream()")
        dream = self.claim()["dream_id"]
        self.refused(lambda: self.pipeline("select public.job_start(%s, 'account_reader', %s, 'test')", dream, SITE), "not approved for a signed-in read")

    # -- the dream -------------------------------------------------------------------

    def test_a_dream_asked_for_right_after_the_import_reads_the_sites_that_signed_in(self):
        self.hand_over()
        self.app(self.user, "select public.app_start_dream()")
        self.assertEqual(self.claim()["kind"], "welcome")  # sign-ins go first
        connection = self.connection()
        self.start(connection)
        self.find(connection)
        self.end(connection)
        dream = self.claim()["dream_id"]
        self.assertEqual(self.one("select sites from public.dreams where id = %s", dream), [SITE])
        self.assertEqual(self.one("select max_jobs from public.dreams where id = %s", dream), 2)

    def test_a_dream_takes_twenty_sites_and_those_not_read_longest_first(self):
        sites = [f"site{n:02}.com" for n in range(23)]
        connections = [self.signed_in(site=site) for site in sites]
        self.assertEqual(self.pipeline("select public.dream_sites(%s)", self.user), sites[:20])
        dream = str(uuid.uuid4())
        self.db.execute("insert into public.dreams (id, user_id, sites, max_jobs, status) values (%s, %s, '{}', 50, 'finished')", (dream, self.user))
        for n in range(5):
            self.db.execute(
                "insert into public.jobs (dream_id, seq, role, site, attempt, state, chosen_by, connection_id, started_at) values (%s, %s, 'account_reader', %s, 1, 'done', 'test', %s, now() - %s * interval '1 day')",
                (dream, n + 1, sites[n], connections[n], n),
            )
        self.assertEqual(self.pipeline("select public.dream_sites(%s)", self.user), sites[3:])
        self.db.execute("insert into public.site_stops (user_id, site, reason_code) values (%s, %s, 'captcha')", (self.user, sites[22]))
        self.assertNotIn(sites[22], self.pipeline("select public.dream_sites(%s)", self.user))

    # -- asking again ----------------------------------------------------------------

    def test_after_a_sign_in_that_did_not_end_signed_in_the_person_may_ask_again(self):
        for outcome, shown in (
            ("user_signin_not_finished", "signin_retry"), ("session_not_kept", "signin_retry"),
            ("process_ended", "signin_retry"), ("no_history_found", "nothing_found"),
        ):  # fmt: skip
            with self.subTest(outcome=outcome):
                self.hand_over()
                self.start(self.connection())
                self.end(self.connection(), outcome)
                self.assertEqual(self.sites_of()[SITE]["status"], shown)
                self.assertIsNone(self.claim())  # code never tries again by itself
        self.assertTrue(self.hand_over()["given"])
        self.assertEqual(self.claim()["site"], SITE)

    def test_a_site_that_refused_stays_stopped(self):
        self.hand_over()
        self.start(self.connection())
        self.assertTrue(self.end(self.connection(), "http_403")["stopped"])
        self.assertTrue(self.sites_of()[SITE]["paused"])
        self.refused(lambda: self.hand_over(), "this site is stopped")
        self.assertIsNone(self.claim())

    # -- a login ---------------------------------------------------------------------

    def test_a_login_goes_from_the_app_to_its_sign_in_once(self):
        reply = self.hand_over()
        self.assertEqual(reply, {"site": SITE, "status": "new", "given": True})
        self.assertEqual(self.held(), (1, 1))
        connection = self.connection()
        self.assertEqual(self.claim()["site"], SITE)
        self.assertIsNone(self.take(connection))  # not before the sign-in has started
        self.start(connection)
        self.assertEqual(self.take(connection), LOGIN)
        self.assertEqual(self.held(), (0, 0))
        self.assertIsNone(self.take(connection))
        self.assertIsNone(self.take(str(uuid.uuid4())))

    def test_a_newer_login_takes_the_place_of_one_that_waits(self):
        self.hand_over(password="an older one")
        self.assertTrue(self.hand_over()["given"])
        self.assertEqual(self.held(), (1, 1))
        self.start(self.connection())
        self.assertEqual(self.take(self.connection()), LOGIN)

    def test_a_running_sign_in_and_a_signed_in_site_take_none(self):
        self.hand_over()
        connection = self.connection()
        self.start(connection)
        self.take(connection)
        self.assertFalse(self.hand_over()["given"])
        self.db.execute("update public.account_connections set status = 'signed_in', signin_outcome = 'signed_in' where id = %s", (connection,))
        self.assertEqual(self.hand_over(), {"site": SITE, "status": "signed_in", "given": False})
        self.assertEqual(self.held(), (0, 0))

    def test_each_person_has_a_login_of_their_own(self):
        other = self.new_user()
        self.hand_over()
        self.hand_over(other, password="the other one's")
        for user, password in ((other, "the other one's"), (self.user, PASSWORD)):
            self.start(self.connection(user))
            self.assertEqual(self.take(self.connection(user))["password"], password)

    def test_a_login_nobody_took_is_wiped(self):
        for change in (
            "update public.signin_logins set put_at = now() - interval '361 minutes'",
            "update public.account_connections set signin_outcome = 'process_ended'",
            "delete from public.account_connections",
        ):
            with self.subTest(change), self.db.transaction(force_rollback=True):
                self.hand_over()
                self.db.execute(change)
                self.pipeline("select public.pickup_claim(%s)", [])
                self.assertEqual(self.held(), (0, 0))
        self.hand_over()
        self.pipeline("select public.pickup_claim(%s)", [])
        self.assertEqual(self.held(), (1, 1))  # one that still waits for its turn stays
        self.app(self.user, "select public.app_delete_everything()")
        self.assertEqual(self.held(), (0, 0))

    def test_only_an_address_of_the_site_goes_along(self):
        for address, kept in (
            (ADDRESS, ADDRESS), ("https://hulu.com", "https://hulu.com"), (None, None), ("https://hulu.com.example/login", None),
            ("https://nothulu.com/login", None), ("http://www.hulu.com/login", None), ("https://www.hulu.com/login?next=/x", None),
            ("https://www.hulu.com/" + "a" * 300, None), ("https://user@www.hulu.com/", None), ("javascript:alert(1)", None),
        ):  # fmt: skip
            with self.subTest(address=address), self.db.transaction(force_rollback=True):
                self.hand_over(address=address)
                self.start(self.connection())
                self.assertEqual(self.take(self.connection())["address"], kept)

    def test_a_login_waits_no_longer_than_its_sign_in(self):
        self.hand_over()
        connection = self.connection()
        self.start(connection)
        self.db.execute("update public.account_connections set signin_started_at = now() - interval '16 minutes' where id = %s", (connection,))
        self.assertIsNone(self.take(connection))

    def test_what_is_refused_is_refused_without_a_word_of_the_login(self):
        self.db.execute("insert into public.site_registry (site, practice) values ('practiceshop', true)")
        for run, words in (
            (lambda: self.hand_over(site="practiceshop"), "not one for a login of your own"),
            (lambda: self.hand_over(password=PASSWORD * 20), "300 characters each at most"),
            (lambda: self.hand_over(password=""), "a username and a password are needed"),
            (lambda: self.hand_over(username=None), "a username and a password are needed"),
            (lambda: self.app(None, "select public.app_signin_login(%s, %s, %s)", SITE, USERNAME, PASSWORD), "sign in first"),
        ):
            error = self.refused(run, words)
            self.assertNotIn("made up", error)
            self.assertNotIn(USERNAME, error)
        self.assertEqual(self.held(), (0, 0))

    def test_only_the_app_hands_a_login_over_and_only_the_pipeline_takes_one(self):
        self.hand_over()
        connection = self.connection()
        for role, query in (
            ("authenticated", f"select public.signin_login_take('{connection}')"),
            ("authenticated", f"select public.connection_pages_put('{connection}', '[]', '[]')"),
            ("authenticated", f"select public.own_logins_are_for('{self.user}')"),
            ("authenticated", f"select public.dream_sites('{self.user}')"),
            ("anon", f"select public.signin_login_take('{connection}')"),
            ("anon", f"select public.app_signin_login('{SITE}', 'a', 'b')"),
            ("service_role", f"select public.app_signin_login('{SITE}', 'a', 'b')"),
            ("authenticated", "select count(*) from public.signin_logins"),
            ("service_role", "insert into public.signin_logins (connection_id, login_secret) select connection_id, gen_random_uuid() from public.signin_logins returning 1"),
        ):
            with self.subTest(role=role, query=query):
                self.refused(lambda: self.as_role(role, self.user, query), "permission denied")
        # Our table says where the login is and since when, and nothing of it.
        self.assertNotIn("made up", str(self.one("select to_jsonb(l) from public.signin_logins l")))


if __name__ == "__main__":
    unittest.main()
