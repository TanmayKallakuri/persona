"""Steps CI and CK: a person's password file is stored first, and every site in it works from
the import alone. Against a throwaway Postgres.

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

    def put(self, *logins: dict, user=None):
        return self.app(user or self.user, "select public.app_logins_put(%s::jsonb)", json.dumps(logins))

    def login(self, user=None, site=SITE, username=USERNAME) -> str:
        return str(self.one(
            "select l.id from public.saved_logins l join vault.decrypted_secrets d on d.id = l.login_secret"
            " where l.user_id = %s and l.site = %s and d.decrypted_secret::jsonb->>'username' = %s order by l.saved_at desc limit 1",
            user or self.user, site, username,
        ))  # fmt: skip

    def ask(self, user=None, site=SITE, username=USERNAME):
        return self.app(user or self.user, "select public.app_signin_saved(%s)", self.login(user, site, username))

    def hand_over(self, user=None, site=SITE, username=USERNAME, password=PASSWORD, address=ADDRESS):
        """The way of one login from the file to a sign-in: stored, sorted, asked for."""
        self.put({"site": site, "username": username, "password": password, "address": address}, user=user)
        self.sort(user, read=[site])
        return self.ask(user, site, username)

    def sort(self, user=None, shown=None, read=(), other=()) -> list[str]:
        given = [json.dumps(list(sites)) for sites in (shown if shown is not None else [*read, *other], read, other)]
        return self.pipeline("select public.saved_sites_sort(%s, %s::jsonb, %s::jsonb, %s::jsonb)", user or self.user, *given)["next"]

    def logins(self, user=None) -> dict:
        return self.app(user or self.user, "select public.app_logins()")

    def claim(self):
        return self.pipeline("select public.pickup_claim(%s)", [])["work"]

    def connection(self, user=None, site=SITE) -> str:
        return str(self.one("select id from public.account_connections where user_id = %s and site = %s", user or self.user, site))

    def start(self, connection: str) -> None:
        self.pipeline("select public.connection_signin_started(%s)", connection)

    def take(self, connection: str):
        return self.pipeline("select public.signin_login_take(%s)", connection)["login"]

    def held(self) -> tuple[int, int]:
        """How many logins are stored, by our table and by the Vault."""
        return (
            self.one("select count(*) from public.saved_logins"),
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
        self.assertEqual(self.hand_over(), {"site": SITE, "status": "new"})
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
        self.refused(lambda: self.put({"site": SITE, "username": "a", "password": "b"}, user=stranger), "google is not connected")
        self.assertEqual(self.one("select count(*) from public.site_registry where own_login"), 0)
        self.hand_over()
        self.refused(lambda: self.app(stranger, "select public.app_connect(%s)", SITE), "not approved")
        # One who takes Google away again is signed in nowhere new.
        self.db.execute("delete from public.google_connections where user_id = %s", (self.user,))
        self.assertIsNone(self.claim())
        self.assertNotIn(SITE, self.sites_of())
        self.refused(self.ask, "google is not connected")
        self.db.execute("update public.saved_sites set pick = null, place = null, picked_at = null, tries = 0, asked_at = null")
        self.assertEqual((self.claim(), self.sort()), (None, []))

    def test_some_names_are_no_site_for_a_login_of_ones_own(self):
        for site in (
            "google.com", "accounts.google.com", "google.co.uk", "youtube.com", "gmail.com", "github.com", "gist.github.com",
            "co.uk", "com.au", "ne.jp", "go.jp", "com", "localhost", "shop-a", "Hulu.com", "hulu.com/", "hulu.com ", "*.hulu.com", "-a.com",
            "1.2.3.4", "a" * 60 + ".com", "", None, 7, {},
        ):  # fmt: skip
            with self.subTest(site=site):
                self.assertEqual(self.put({**LOGIN, "site": site}), {"stored": 0, "left_out": 1})
        self.assertEqual(self.held(), (0, 0))
        for site in ("notgoogle.com", "t-mobile.com", "bbc.co.uk", "x.com", "gold.co"):
            with self.subTest(site=site):
                self.assertEqual(self.put({**LOGIN, "site": site}), {"stored": 1, "left_out": 0})
        # A name a founder uses for a site set up by hand is not taken over.
        self.db.execute("insert into public.site_registry (site, summary) values ('taken.example', 'made up')")
        self.refused(lambda: self.hand_over(site="taken.example"), "not one to sign in with")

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
        # "Sign in again" needs no login handed over: the one tied to the site is used.
        self.app(self.user, "select public.app_connect(%s)", SITE)
        self.assertEqual(self.claim()["site"], SITE)
        self.db.execute("update public.account_connections set signin_started_at = now() - interval '1 second'")
        self.assertEqual(self.take(self.connection()), LOGIN)

    def test_a_site_that_refused_stays_stopped(self):
        self.hand_over()
        self.start(self.connection())
        self.assertTrue(self.end(self.connection(), "http_403")["stopped"])
        self.assertTrue(self.sites_of()[SITE]["paused"])
        self.refused(lambda: self.hand_over(), "this site is stopped")
        self.assertIsNone(self.claim())

    # -- the file --------------------------------------------------------------------

    def test_the_file_is_stored_with_no_model_and_the_vault_alone_holds_the_logins(self):
        other = {"site": "etsy.com", "username": "ada", "password": "another", "address": None}
        self.assertEqual(self.put({**LOGIN, "site": SITE}, other), {"stored": 2, "left_out": 0})
        self.assertEqual(self.held(), (2, 2))
        self.assertEqual(self.app(self.user, "select public.app_state()")["logins"], {"saved": 2, "sites": 2, "waiting": 2, "given_up": False})
        self.assertEqual(self.logins(), {"sites": [], "waiting": 2, "put_aside": 0})  # nothing can be picked yet
        held = str(self.db.execute("select to_jsonb(l), to_jsonb(s) from public.saved_logins l join public.saved_sites s using (user_id, site)").fetchall())
        for word in ("made up", USERNAME, "another", "'ada'"):
            self.assertNotIn(word, held)

    def test_the_same_file_again_changes_the_password_and_adds_no_second_row(self):
        self.hand_over(password="an older one")
        self.put({**LOGIN, "site": SITE}, {**LOGIN, "site": SITE, "username": "grace"})
        self.assertEqual(self.held(), (2, 2))
        self.assertEqual(self.app(self.user, "select public.app_state()")["logins"]["waiting"], 0)  # the site is sorted already
        self.start(self.connection())
        self.assertEqual(self.take(self.connection()), LOGIN)

    def test_two_passwords_for_one_username_on_two_hosts_of_a_site_both_stay(self):
        one, two = f"https://www.{SITE}/", f"https://auth.{SITE}/login"
        for _ in range(2):  # the same file again changes nothing
            self.put({**LOGIN, "site": SITE, "address": one}, {**LOGIN, "site": SITE, "address": two, "password": "another made up"})
        self.sort(read=[SITE])
        shown = self.logins()["sites"][0]["logins"]
        self.assertEqual([(login["username"], login["host"]) for login in shown], [(USERNAME, f"www.{SITE}"), (USERNAME, f"auth.{SITE}")])
        self.app(self.user, "select public.app_signin_saved(%s)", shown[1]["id"])
        self.start(self.connection())
        self.assertEqual(self.take(self.connection()), {**LOGIN, "address": two, "password": "another made up"})

    def test_what_is_no_login_is_left_out_and_what_is_no_list_is_refused(self):
        good = {**LOGIN, "site": SITE}
        given = [good, {**good, "password": ""}, {**good, "username": None}, {**good, "password": PASSWORD * 20}, "x", None, [], 5]
        self.assertEqual(self.put(*given), {"stored": 1, "left_out": 7})
        for value in ({}, [], "x", [good] * 201, None):
            error = self.refused(lambda: self.app(self.user, "select public.app_logins_put(%s::jsonb)", json.dumps(value)), "a list of 1 to 200")
            self.assertNotIn("made up", error)
        self.refused(lambda: self.app(self.user, "select public.app_logins_put(null)"), "a list of 1 to 200")
        self.assertIn("left_out", self.put(*[{**good, "username": f"user{n}"} for n in range(200)]))
        self.assertEqual(self.held(), (201, 201))

    def test_nobody_sees_or_uses_a_login_of_another(self):
        self.hand_over()
        mine, other = self.login(), self.new_user()
        self.assertEqual(self.logins(other), {"sites": [], "waiting": 0, "put_aside": 0})
        self.refused(lambda: self.app(other, "select public.app_signin_saved(%s)", mine), "not one to sign in with")
        self.assertEqual(self.app(other, "select public.app_logins_forget()"), {"forgotten": 0})
        self.put({**LOGIN, "site": SITE, "password": "the other one's"}, user=other)
        self.sort(other, read=[SITE])
        self.ask(other)
        for user, password in ((other, "the other one's"), (self.user, PASSWORD)):
            self.start(self.connection(user))
            self.assertEqual(self.take(self.connection(user))["password"], password)
        # Not even by a founder's slip: the row itself cannot be tied to another's connection.
        with self.assertRaises(psycopg.errors.ForeignKeyViolation), self.db.transaction():
            self.db.execute("update public.saved_logins set connection_id = null where user_id = %s", (other,))
            self.db.execute("update public.saved_logins set connection_id = %s where id = %s", (self.connection(other), mine))
            self.db.execute("set constraints all immediate")

    def test_a_login_is_taken_out_with_a_tap_and_leaves_the_vault_with_its_row(self):
        for site in (SITE, "etsy.com", "ebay.com"):
            self.hand_over(site=site)
        self.assertEqual(self.app(self.user, "select public.app_logins_forget(%s)", SITE), {"forgotten": 1})
        self.assertEqual(self.held(), (2, 2))
        self.assertFalse(self.sites_of()[SITE]["login_saved"])
        self.assertTrue(self.sites_of()["etsy.com"]["login_saved"])
        self.start(self.connection())
        self.assertIsNone(self.take(self.connection()))
        self.assertEqual(self.app(self.user, "select public.app_logins_forget()"), {"forgotten": 2})
        self.assertEqual(self.held(), (0, 0))
        for gone in ("select public.app_delete_everything()", None):
            self.hand_over(user := self.new_user())
            if gone:
                self.app(user, gone)
            else:
                self.db.execute("delete from auth.users where id = %s", (user,))
            self.assertEqual(self.held(), (0, 0))

    # -- the model's sorting ---------------------------------------------------------

    def test_a_pickup_has_the_model_sort_the_stored_sites_before_any_sign_in(self):
        sites = [f"site{n:02}.com" for n in range(30)]
        self.hand_over()  # a sign-in that waits
        self.put(*[{**LOGIN, "site": site} for site in sites])
        self.assertEqual(self.claim(), {"kind": "sort", "user_id": self.user})
        first = self.sort()
        self.assertEqual(first, sites[:25])  # in the order of the file, and names only
        self.assertEqual(self.claim()["kind"], "welcome")  # it is with the model: no second pickup asks
        second = self.sort(shown=first, read=[sites[3], sites[1]], other=[sites[2]])
        self.assertEqual(second, sites[25:])
        self.assertEqual(self.app(self.user, "select public.app_state()")["logins"], {"saved": 31, "sites": 31, "waiting": 5, "given_up": False})
        self.assertEqual(self.sort(shown=second, read=[sites[25], "elsewhere.com"]), [])
        shown = self.logins()
        self.assertEqual(
            [(entry["site"], entry["pick"]) for entry in shown["sites"]],
            [(SITE, "read"), (sites[3], "read"), (sites[25], "read"), (sites[1], "read"), (sites[2], "other")],
        )
        self.assertEqual((shown["waiting"], shown["put_aside"]), (0, 26))
        self.assertNotIn("made up", json.dumps(shown))
        self.assertEqual(shown["sites"][1]["logins"], [{"id": self.login(site=sites[3]), "username": USERNAME, "host": None}])

    def test_a_site_that_was_put_aside_is_never_signed_in_to(self):
        """A bank's login is stored with the rest of the file, and never handed out."""
        self.put({**LOGIN, "site": "mybank.example"}, {**LOGIN, "site": SITE})
        self.refused(lambda: self.ask(site="mybank.example"), "not one to sign in with")  # not looked at yet
        self.sort(shown=["mybank.example", SITE], read=[SITE])
        self.refused(lambda: self.ask(site="mybank.example"), "not one to sign in with")
        self.ask()
        self.start(self.connection())
        self.db.execute("update public.saved_sites set pick = 'never' where site = %s", (SITE,))
        self.assertIsNone(self.take(self.connection()))

    def test_sites_with_no_answer_come_three_times_and_then_wait_for_the_person(self):
        self.put({**LOGIN, "site": SITE})
        later = "update public.saved_sites set asked_at = now() - interval '11 minutes'"
        for _ in range(3):
            self.assertEqual(self.claim()["kind"], "sort")
            self.assertEqual(self.sort(), [SITE])
            self.assertIsNone(self.claim())
            self.db.execute(later)
        self.assertEqual((self.claim(), self.sort()), (None, []))
        self.assertTrue(self.app(self.user, "select public.app_state()")["logins"]["given_up"])
        self.app(self.new_user(), "select public.app_logins_sort()")
        self.assertIsNone(self.claim())
        self.app(self.user, "select public.app_logins_sort()")
        self.assertEqual(self.claim()["kind"], "sort")

    def test_a_sorting_that_ended_at_once_does_not_hold_up_a_sign_in(self):
        """The day's spend cap: the sorting asks for no site and ends."""
        self.hand_over()
        self.put({**LOGIN, "site": "site01.com"})
        self.assertEqual(self.claim()["kind"], "sort")
        self.assertEqual(self.claim()["kind"], "welcome")
        self.assertEqual(self.app(self.user, "select public.app_state()")["logins"]["waiting"], 1)
        self.db.execute("update public.saved_sites set asked_at = now() - interval '11 minutes'")
        self.assertEqual(self.claim()["kind"], "sort")

    # -- a login ---------------------------------------------------------------------

    def test_a_login_is_handed_out_once_for_a_sign_in_and_stays_for_the_next(self):
        self.hand_over()
        connection = self.connection()
        self.assertEqual(self.claim()["site"], SITE)
        self.assertIsNone(self.take(connection))  # not before the sign-in has started
        self.start(connection)
        self.assertEqual(self.take(connection), LOGIN)
        self.assertIsNone(self.take(connection))
        self.assertIsNone(self.take(str(uuid.uuid4())))
        self.assertEqual(self.held(), (1, 1))
        self.find(connection)
        self.end(connection)
        self.assertIsNone(self.take(connection))  # signed in: nothing asks for it
        self.assertEqual(self.ask(), {"site": SITE, "status": "signed_in"})
        # The kept session is found signed out one day, and the person taps "Sign in again".
        self.db.execute("update public.account_connections set status = 'needs_sign_in', signin_started_at = now() - interval '1 day' where id = %s", (connection,))
        self.app(self.user, "select public.app_connect(%s)", SITE)
        self.assertIsNone(self.take(connection))
        self.db.execute("update public.account_connections set signin_started_at = now() - interval '1 second' where id = %s", (connection,))
        self.assertEqual(self.take(connection), LOGIN)

    def test_another_login_for_the_site_is_picked_and_never_in_the_middle_of_a_sign_in(self):
        self.hand_over()
        self.put({**LOGIN, "site": SITE, "username": "grace", "password": "hers"})
        self.ask(username="grace")
        self.start(self.connection())
        self.ask()  # while it runs
        self.assertEqual(self.take(self.connection())["username"], "grace")
        self.end(self.connection(), "user_signin_not_finished")
        self.ask()
        self.db.execute("update public.account_connections set signin_started_at = now() - interval '1 second'")
        self.assertEqual(self.take(self.connection())["username"], USERNAME)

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

    def test_a_sign_in_has_an_hour(self):
        self.hand_over()
        connection = self.connection()
        self.start(connection)
        for minutes, given in ((61, None), (59, LOGIN)):
            self.db.execute("update public.account_connections set signin_started_at = now() - %s * interval '1 minute' where id = %s", (minutes, connection))
            self.assertEqual(self.take(connection), given)

    def test_only_the_app_stores_and_asks_and_only_the_pipeline_takes(self):
        self.hand_over()
        connection, login = self.connection(), self.login()
        for role, query in (
            ("authenticated", f"select public.signin_login_take('{connection}')"),
            ("authenticated", f"select public.connection_pages_put('{connection}', '[]', '[]')"),
            ("authenticated", f"select public.own_logins_are_for('{self.user}')"),
            ("authenticated", f"select public.dream_sites('{self.user}')"),
            ("authenticated", f"select public.saved_sites_sort('{self.user}', '[]', '[]', '[]')"),
            ("authenticated", "select public.saved_sites_claim()"),
            ("anon", f"select public.signin_login_take('{connection}')"),
            *(
                (role, f"select public.{call}")
                for role in ("anon", "service_role")
                for call in ("app_logins_put('[]')", "app_logins()", "app_logins_forget()", "app_logins_sort()", f"app_signin_saved('{login}')")
            ),
            *(
                (role, f"select count(*) from public.{table}")
                for role in ("anon", "authenticated", "service_role")
                for table in ("saved_logins", "saved_sites")
            ),
            ("authenticated", "select count(*) from vault.decrypted_secrets"),
        ):
            with self.subTest(role=role, query=query):
                self.refused(lambda: self.as_role(role, self.user, query), "permission denied")
        for call in ("app_logins_put('[]')", "app_logins()", "app_logins_forget()", "app_logins_sort()", f"app_signin_saved('{login}')"):
            self.refused(lambda: self.app(None, f"select public.{call}"), "sign in first")
        self.assertEqual(self.one("select bool_and(relrowsecurity) from pg_class where relname in ('saved_logins', 'saved_sites')"), True)


if __name__ == "__main__":
    unittest.main()
