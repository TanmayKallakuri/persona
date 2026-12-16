"""Step AB: what is kept of a Gmail account, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_gmail_index.py
"""

import json
import sys
import unittest
import uuid

import psycopg

from test_app_door import DSN, build_database, test_dsn

FROM, TO = "2026-01-01T00:00:00Z", "2026-12-15T00:00:00Z"
SUB = "1234567890"
MAIL = "https://www.googleapis.com/auth/gmail.readonly"
CALENDAR = "https://www.googleapis.com/auth/calendar.events.readonly"
NOT_THE_CONNECTION = "this is not the connection the mail was read with"
NOT_THE_READ = "this is not the read in progress"


def mail(message_id: str = "m1", **changes) -> dict:
    """A row as the google function sends it: a receipt a shop sent in bulk."""
    row = {
        "message_id": message_id, "thread_id": "t-" + message_id, "sent_at": "2026-06-01T18:30:00Z",
        "from_domain": "shop.example.com", "mine": False, "bulk": True, "category": "updates",
        "inbox": True, "unread": False, "starred": False, "important": False,
        "kind": "mail", "subject": "Your order is on its way",
    }  # fmt: skip
    return {**row, **changes}


class Gmail(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test left open

    # -- helpers ---------------------------------------------------------------------

    def one(self, query: str, *args):
        return self.db.execute(query, args).fetchone()[0]

    def connected(self, sub: str = SUB, status: str = "connected", scopes: tuple = ("openid", MAIL)) -> str:
        """A user with a Google account in the given state, who agreed to the given scopes."""
        user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        self.db.execute(
            "insert into public.google_connections (user_id, status, google_sub, scopes, token_secret)"
            " values (%s, %s, %s, %s::text[], gen_random_uuid())",
            (user, status, sub, list(scopes)),
        )
        return user

    def secret_of(self, user: str | None) -> str:
        row = self.db.execute("select token_secret::text from public.google_connections where user_id = %s", (user,)).fetchone()
        return row[0] if row else str(uuid.uuid4())

    def call(self, function: str, *args, role: str = "service_role"):
        """One of the four functions, as the pipeline's own role."""
        self.db.execute(f"set local role {role}")
        try:
            marks = ", ".join(["%s"] * len(args))
            return self.db.execute(f"select public.{function}({marks})", args).fetchone()[0]
        finally:
            if self.db.info.transaction_status != psycopg.pq.TransactionStatus.INERROR:
                self.db.execute("reset role")

    def begin(self, user: str, start: str | None = FROM, end: str | None = TO, secret: str | None = None) -> str:
        opened = self.call("gmail_read_open", user, secret or self.secret_of(user), None, start, end)
        return opened["read_id"]

    def keep(self, user: str, read: str, rows: object, secret: str | None = None) -> dict:
        return self.call(
            "gmail_read_keep", user, secret or self.secret_of(user), read,
            None if rows is None else psycopg.types.json.Jsonb(rows),
        )  # fmt: skip

    def mark(self, user: str, read: str, flag: str | None, ids: object, secret: str | None = None) -> dict:
        return self.call(
            "gmail_read_mark", user, secret or self.secret_of(user), read, flag,
            None if ids is None else psycopg.types.json.Jsonb(ids),
        )  # fmt: skip

    def finish(self, user: str, read: str, secret: str | None = None) -> dict:
        return self.call("gmail_read_finish", user, secret or self.secret_of(user), read)

    def refused(self, words: str, run, *args, **more) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            run(*args, **more)
        self.assertIn(words, str(caught.exception))

    def kept(self, user: str) -> list[str]:
        rows = self.db.execute("select message_id from public.gmail_messages where user_id = %s order by 1", (user,))
        return [row[0] for row in rows.fetchall()]

    def state(self, user: str) -> tuple | None:
        return self.db.execute(
            "select messages, done, cut_short, read_at is not null from public.gmail_reads where user_id = %s", (user,)
        ).fetchone()

    # -- a read, page by page ----------------------------------------------------------

    def test_a_read_begins_keeps_its_pages_is_marked_and_ends(self):
        user = self.connected()
        opened = self.call("gmail_read_open", user, self.secret_of(user), None, FROM, TO)
        read = opened["read_id"]
        self.assertEqual((opened["messages"], opened["cut_short"]), (0, False))
        self.assertEqual(self.state(user), (0, False, False, False))
        self.assertEqual(self.keep(user, read, [mail("m1"), mail("m2")]), {"messages": 2, "full": False})
        self.assertEqual(self.keep(user, read, [mail("m3", subject=None, bulk=False, category="personal")]), {"messages": 3, "full": False})
        # A later page names the read and is told how far it is.
        again = self.call("gmail_read_open", user, self.secret_of(user), read, None, None)
        self.assertEqual((again["read_id"], again["messages"]), (read, 3))
        self.assertEqual(self.mark(user, read, "purchase", ["m1", "m3", "not-there"]), {"marked": 2})
        self.assertEqual(self.mark(user, read, "reservation", ["m2"]), {"marked": 1})
        ended = self.finish(user, read)
        self.assertEqual((ended["messages"], ended["cut_short"]), (3, False))
        self.assertEqual(self.state(user), (3, True, False, True))
        rows = self.db.execute(
            "select message_id, google_sub, from_domain, purchase, reservation, subject, read_id::text"
            " from public.gmail_messages where user_id = %s order by 1",
            (user,),
        ).fetchall()
        self.assertEqual(rows, [
            ("m1", SUB, "shop.example.com", True, False, "Your order is on its way", read),
            ("m2", SUB, "shop.example.com", False, True, "Your order is on its way", read),
            ("m3", SUB, "shop.example.com", True, False, None, read),
        ])  # fmt: skip

    def test_a_page_sent_twice_is_kept_once_and_its_marks_start_again(self):
        user = self.connected()
        read = self.begin(user)
        self.keep(user, read, [mail("m1"), mail("m2")])
        self.mark(user, read, "purchase", ["m1"])
        self.assertEqual(self.keep(user, read, [mail("m1", subject="Changed"), mail("m2")]), {"messages": 2, "full": False})
        self.assertEqual(
            self.db.execute("select subject, purchase from public.gmail_messages where user_id = %s and message_id = 'm1'", (user,)).fetchone(),
            ("Changed", False),
        )
        self.assertEqual(self.state(user)[0], 2)

    def test_the_rows_of_the_read_before_stay_until_the_new_read_ends(self):
        user = self.connected()
        first = self.begin(user)
        self.keep(user, first, [mail("old-1"), mail("old-2"), mail("both")])
        self.finish(user, first)
        second = self.begin(user)
        self.assertEqual(self.state(user), (0, False, False, False))
        self.assertEqual(self.kept(user), ["both", "old-1", "old-2"])  # never empty in the middle of a read
        self.assertEqual(self.keep(user, second, [mail("both"), mail("new-1")]), {"messages": 2, "full": False})
        self.assertEqual(self.kept(user), ["both", "new-1", "old-1", "old-2"])
        # A mark lands only on rows this read has seen.
        self.assertEqual(self.mark(user, second, "purchase", ["old-1", "new-1"]), {"marked": 1})
        self.assertEqual(self.finish(user, second)["messages"], 2)
        self.assertEqual(self.kept(user), ["both", "new-1"])

    def test_a_new_read_gives_up_the_one_in_progress(self):
        user = self.connected()
        first = self.begin(user)
        self.keep(user, first, [mail("m1")])
        second = self.begin(user)
        self.assertNotEqual(first, second)
        self.refused(NOT_THE_READ, self.keep, user, first, [mail("m2")])
        self.refused(NOT_THE_READ, self.mark, user, first, "purchase", ["m1"])
        self.refused(NOT_THE_READ, self.finish, user, first)
        self.refused(NOT_THE_READ, self.call, "gmail_read_open", user, self.secret_of(user), first, None, None)
        self.assertEqual(self.kept(user), ["m1"])
        # A read that has ended takes no more pages either.
        self.finish(user, second)
        self.refused(NOT_THE_READ, self.keep, user, second, [mail("m3")])
        self.refused(NOT_THE_READ, self.finish, user, second)
        self.refused(NOT_THE_READ, self.call, "gmail_read_open", user, self.secret_of(user), second, None, None)

    def test_a_read_belongs_to_one_user(self):
        user, other = self.connected(), self.connected(sub="999")
        read = self.begin(user)
        theirs = self.begin(other)
        self.keep(other, theirs, [mail("theirs")])
        self.refused(NOT_THE_READ, self.keep, user, theirs, [mail("m1")])
        self.refused(NOT_THE_READ, self.finish, user, theirs)
        # The other user's connection does not open this user's read.
        self.refused(NOT_THE_CONNECTION, self.keep, user, read, [mail("m1")], secret=self.secret_of(other))
        self.keep(user, read, [mail("mine-1")])
        self.finish(user, read)
        self.assertEqual((self.kept(user), self.kept(other)), (["mine-1"], ["theirs"]))

    def test_a_read_needs_a_window(self):
        user = self.connected()
        for start, end in ((None, TO), (FROM, None), (TO, FROM), (FROM, FROM)):
            self.refused("the read has no window", self.begin, user, start, end)
        self.assertIsNone(self.state(user))

    def test_a_mail_from_before_the_window_is_not_kept(self):
        user = self.connected()
        read = self.begin(user)
        kept = self.keep(user, read, [mail("early", sent_at="2025-12-31T23:59:59Z"), mail("first", sent_at=FROM), mail("later")])
        self.assertEqual(kept["messages"], 2)
        self.assertEqual(self.kept(user), ["first", "later"])

    # -- the connection the mail was read with -----------------------------------------

    def test_only_the_connection_the_token_came_from_is_read(self):
        cases = {
            "not connected": self.connected(status="needs_sign_in"),
            "no mail scope": self.connected(scopes=("openid", CALENDAR)),
        }
        for what, user in cases.items():
            with self.subTest(what):
                self.refused(NOT_THE_CONNECTION, self.begin, user)
        user = self.connected()
        read = self.begin(user)
        self.keep(user, read, [mail("m1")])
        another = str(uuid.uuid4())
        self.refused(NOT_THE_CONNECTION, self.begin, user, secret=another)
        self.refused(NOT_THE_CONNECTION, self.keep, user, read, [mail("m2")], secret=another)
        self.refused(NOT_THE_CONNECTION, self.mark, user, read, "purchase", ["m1"], secret=another)
        self.refused(NOT_THE_CONNECTION, self.finish, user, read, secret=another)
        self.refused(NOT_THE_CONNECTION, self.begin, str(uuid.uuid4()))
        self.refused(NOT_THE_CONNECTION, self.call, "gmail_read_open", None, self.secret_of(user), None, FROM, TO)
        self.refused(NOT_THE_CONNECTION, self.call, "gmail_read_open", user, None, None, FROM, TO)
        self.assertEqual(self.kept(user), ["m1"])

    def test_a_connection_that_changed_in_the_middle_takes_no_more_pages(self):
        user = self.connected()
        read = self.begin(user)
        secret = self.secret_of(user)
        self.keep(user, read, [mail("m1")])
        # The user connects again while the read runs: a new token, the same account.
        self.db.execute("update public.google_connections set token_secret = gen_random_uuid() where user_id = %s", (user,))
        self.refused(NOT_THE_CONNECTION, self.keep, user, read, [mail("m2")], secret=secret)
        self.refused(NOT_THE_CONNECTION, self.finish, user, read, secret=secret)
        # The account no longer takes Persona's access.
        self.db.execute("update public.google_connections set status = 'needs_sign_in' where user_id = %s", (user,))
        self.refused(NOT_THE_CONNECTION, self.keep, user, read, [mail("m2")])

    # -- what a row may hold -----------------------------------------------------------

    def test_a_page_that_is_not_understood_keeps_nothing(self):
        user = self.connected()
        read = self.begin(user)
        self.keep(user, read, [mail("m0")])
        for what, rows, words in (
            ("not a list", {"message_id": "m1"}, "messages must be a list"),
            ("nothing", None, "messages must be a list"),
            ("a wrong time", [mail("m1"), mail("m2", sent_at="half past nine")], "invalid input syntax"),
            ("a word Postgres takes for a time", [mail("m1"), mail("m2", sent_at="infinity")], "gmail_messages_time"),
            ("a wrong flag", [mail("m1", bulk="perhaps")], "invalid input syntax"),
            ("no time", [mail("m1", sent_at=None)], "sent_at"),
            ("too many", [mail(f"m{n}") for n in range(501)], "too many messages for one page"),
            ("the same mail twice", [mail("m1"), mail("m1")], "a second time"),
        ):
            with self.subTest(what):
                self.refused(words, self.keep, user, read, rows)
        self.assertEqual(self.kept(user), ["m0"])
        self.assertEqual(self.state(user)[0], 1)

    def test_the_table_refuses_what_is_never_kept(self):
        user = self.connected()
        read = self.begin(user)
        bell = chr(7)
        for what, row, constraint in (
            ("a link in a subject", mail(subject="Track it at https://shop.example/t/1"), "gmail_messages_subject"),
            ("a control character", mail(subject=f"Ding{bell}dong"), "gmail_messages_subject"),
            ("a run of digits", mail(subject="Your code is 482913"), "gmail_messages_subject"),
            ("four digits", mail(subject="Order 1234 shipped"), "gmail_messages_subject"),
            ("an empty subject", mail(subject=""), "gmail_messages_subject"),
            ("a long subject", mail(subject="x" * 201), "gmail_messages_subject"),
            ("a subject on a sign-in mail", mail(kind="auth"), "gmail_messages_auth_has_no_subject"),
            ("a subject on the user's own mail", mail(mine=True), "gmail_messages_mine_has_no_subject"),
            ("a subject on social mail", mail(category="social"), "gmail_messages_social_has_no_subject"),
            ("an address as a domain", mail(from_domain="someone@example.com"), "gmail_messages_domain"),
            ("a domain in capitals", mail(from_domain="Shop.Example.com"), "gmail_messages_domain"),
            ("a domain with no dot", mail(from_domain="localhost"), "gmail_messages_domain"),
            ("a domain with a blank", mail(from_domain="shop example.com"), "gmail_messages_domain"),
            ("another category", mail(category="primary"), "gmail_messages_category"),
            ("another kind", mail(kind="receipt"), "gmail_messages_kind"),
            ("an id with a slash", mail("a/b"), "gmail_messages_id"),
            ("an id with a blank", mail("a b"), "gmail_messages_id"),
            ("a long id", mail("a" * 65), "gmail_messages_id"),
            ("a thread with a slash", mail(thread_id="t/../x"), "gmail_messages_thread"),
        ):
            with self.subTest(what):
                self.refused(constraint, self.keep, user, read, [row])
        self.assertEqual(self.kept(user), [])
        # What is kept: three digits, a sign-in mail without its subject, mail with no sender.
        fine = [
            mail("ok-1", subject="Up to 500 points for you"),
            mail("ok-2", kind="auth", subject=None),
            mail("ok-3", from_domain=None, category=None, subject=None, bulk=False),
            mail("ok-4", mine=True, subject=None, category="personal", bulk=False),
            mail("ok-5", category="social", subject=None),
            mail("ok-6", kind=None),
        ]
        self.assertEqual(self.keep(user, read, fine)["messages"], 6)
        self.assertEqual(self.one("select kind from public.gmail_messages where user_id = %s and message_id = 'ok-6'", user), "mail")

    def test_marks_and_ids_are_checked(self):
        user = self.connected()
        read = self.begin(user)
        self.keep(user, read, [mail("m1")])
        for flag in ("starred", "", None, "purchases"):
            self.refused("there is no such mark", self.mark, user, read, flag, ["m1"])
        self.refused("ids must be a list", self.mark, user, read, "purchase", "m1")
        self.refused("ids must be a list", self.mark, user, read, "purchase", None)
        self.refused("too many ids for one page", self.mark, user, read, "purchase", ["m1"] * 501)
        self.assertEqual(self.mark(user, read, "purchase", []), {"marked": 0})
        self.assertEqual(self.one("select purchase from public.gmail_messages where user_id = %s", user), False)
        # One mark does not take the other away.
        self.mark(user, read, "purchase", ["m1"])
        self.mark(user, read, "reservation", ["m1"])
        self.assertEqual(
            self.db.execute("select purchase, reservation from public.gmail_messages where user_id = %s", (user,)).fetchone(),
            (True, True),
        )

    def test_a_read_is_full_at_fifty_thousand_and_is_marked_cut_short(self):
        user = self.connected()
        read = self.begin(user)
        self.db.execute(
            "insert into public.gmail_messages"
            " (user_id, google_sub, message_id, thread_id, sent_at, mine, bulk, inbox, unread, starred, important, read_id)"
            " select %s, %s, 'bulk-' || n, 'thr', %s::timestamptz, false, true, true, false, false, false, %s"
            " from generate_series(1, 49999) n",
            (user, SUB, "2026-06-01T00:00:00Z", read),
        )
        self.assertEqual(self.keep(user, read, [mail("m1")]), {"messages": 50000, "full": True})
        self.assertEqual(self.state(user)[:3], (50000, False, True))
        self.refused("the read is full", self.keep, user, read, [mail("m2")])
        again = self.call("gmail_read_open", user, self.secret_of(user), read, None, None)
        self.assertEqual((again["messages"], again["cut_short"]), (50000, True))
        self.assertEqual(self.finish(user, read)["cut_short"], True)
        self.assertEqual(self.state(user), (50000, True, True, True))

    # -- the index goes with the connection ---------------------------------------------

    def filled(self, **more) -> str:
        user = self.connected(**more)
        read = self.begin(user)
        self.keep(user, read, [mail("m1"), mail("m2")])
        self.finish(user, read)
        return user

    def test_the_index_goes_when_the_connection_goes_or_names_another_account(self):
        gone = self.filled()
        self.db.execute("delete from public.google_connections where user_id = %s", (gone,))
        other = self.filled()
        self.db.execute("update public.google_connections set google_sub = '555' where user_id = %s", (other,))
        unticked = self.filled(scopes=("openid", MAIL, CALENDAR))
        self.db.execute("update public.google_connections set scopes = %s::text[] where user_id = %s", (["openid", CALENDAR], unticked))
        for user in (gone, other, unticked):
            self.assertEqual((self.kept(user), self.state(user)), ([], None))

    def test_the_index_stays_when_the_connection_only_changes_otherwise(self):
        user = self.filled(scopes=("openid", MAIL, CALENDAR))
        self.db.execute("update public.google_connections set status = 'needs_sign_in', checked_at = now() where user_id = %s", (user,))
        self.db.execute("update public.google_connections set token_secret = gen_random_uuid() where user_id = %s", (user,))
        self.db.execute("update public.google_connections set scopes = %s::text[] where user_id = %s", (["openid", MAIL], user))
        self.assertEqual(self.kept(user), ["m1", "m2"])
        self.assertEqual(self.state(user), (2, True, False, True))

    def test_the_index_goes_with_the_account(self):
        user = self.filled()
        self.db.execute("delete from auth.users where id = %s", (user,))
        self.assertEqual((self.kept(user), self.state(user)), ([], None))

    # -- who may do what ----------------------------------------------------------------

    def test_the_pipeline_reads_the_tables_and_writes_only_through_the_functions(self):
        user = self.filled()
        self.db.execute("set local role service_role")
        self.assertEqual(self.one("select count(*) from public.gmail_messages where user_id = %s", user), 2)
        self.assertEqual(self.one("select count(*) from public.gmail_reads where user_id = %s", user), 1)
        self.db.execute("reset role")
        for statement in (
            "insert into public.gmail_reads (user_id, google_sub, read_id, read_from, read_to) values (gen_random_uuid(), '1', gen_random_uuid(), now() - interval '1 day', now())",
            "update public.gmail_messages set subject = 'x'",
            "delete from public.gmail_messages",
            "update public.gmail_reads set done = false",
            "delete from public.gmail_reads",
            "truncate public.gmail_messages",
            "select public.gmail_connection(gen_random_uuid(), gen_random_uuid())",
            "select public.gmail_forget()",
        ):
            with self.subTest(statement[:40]):
                with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                    self.db.execute("set local role service_role")
                    self.db.execute(statement)
                self.assertIn("permission denied", str(caught.exception))
        self.assertEqual(self.kept(user), ["m1", "m2"])

    def test_nobody_else_runs_the_functions_or_reads_the_tables(self):
        user = self.filled()
        for role in ("anon", "authenticated"):
            for statement in (
                "select count(*) from public.gmail_messages",
                "select count(*) from public.gmail_reads",
                "select count(*) from public.source_reads",
                f"select public.gmail_read_open('{user}', gen_random_uuid(), null, now() - interval '1 day', now())",
                f"select public.gmail_read_keep('{user}', gen_random_uuid(), gen_random_uuid(), '[]')",
                f"select public.gmail_read_mark('{user}', gen_random_uuid(), gen_random_uuid(), 'purchase', '[]')",
                f"select public.gmail_read_finish('{user}', gen_random_uuid(), gen_random_uuid())",
                "select public.gmail_connection(gen_random_uuid(), gen_random_uuid())",
            ):
                with self.subTest(role=role, statement=statement[:45]):
                    with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                        self.db.execute(f"set local role {role}")
                        self.db.execute(statement)
                    self.assertIn("permission denied", str(caught.exception))
        runs = self.db.execute(
            "select p.proname from pg_proc p where p.pronamespace = 'public'::regnamespace"
            " and p.proname like 'gmail%%' and has_function_privilege('service_role', p.oid, 'execute') order by 1"
        ).fetchall()
        self.assertEqual([row[0] for row in runs], ["gmail_read_finish", "gmail_read_keep", "gmail_read_mark", "gmail_read_open"])
        definer = self.db.execute(
            "select p.proname, p.prosecdef, p.proconfig from pg_proc p where p.pronamespace = 'public'::regnamespace"
            " and p.proname like 'gmail%%' order by 1"
        ).fetchall()
        self.assertEqual(len(definer), 6)
        for name, is_definer, config in definer:
            self.assertTrue(is_definer, name)
            self.assertEqual(config, ["search_path=\"\""], name)

    # -- one place that says what was read ----------------------------------------------

    def test_source_reads_lists_every_source_of_a_user(self):
        user = self.connected(scopes=("openid", MAIL, CALENDAR))
        read = self.begin(user)
        self.keep(user, read, [mail("m1"), mail("m2")])
        lines = lambda: self.db.execute(  # noqa: E731
            "select source, provider, kept, done, cut_short, read_at is not null from public.source_reads"
            " where user_id = %s order by source",
            (user,),
        ).fetchall()
        self.assertEqual(lines(), [("gmail", "google", 2, False, False, True)])
        self.finish(user, read)
        self.db.execute("set local role service_role")
        self.db.execute(
            "select public.google_calendar_replace(%s, %s, %s, %s, '[]'::jsonb, false)",
            (user, self.secret_of(user), FROM, TO),
        )
        self.assertEqual(lines(), [("gmail", "google", 2, True, False, True), ("google_calendar", "google", 0, True, False, True)])
        self.db.execute("reset role")
        self.assertEqual(
            self.one("select string_agg(column_name, ',' order by ordinal_position) from information_schema.columns where table_name = 'source_reads'"),
            "user_id,source,provider,kept,read_from,read_to,cut_short,done,read_at",
        )
        # The view shows no more than the tables under it do.
        self.assertEqual(self.one("select reloptions::text from pg_class where relname = 'source_reads'"), "{security_invoker=true}")


if __name__ == "__main__":
    if not DSN:
        sys.exit("Set PERSONA_SQL_TEST_DSN to a throwaway Postgres (see the top of this file).")
    unittest.main()
