"""Step GH: connecting GitHub and what it gives the persona. Against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_github.py

The Vault here is the stand-in from bootstrap.sql, with no encryption.
"""

import json
import re
import sys
import unittest
import uuid

import psycopg

from test_app_door import DSN, build_database, test_dsn

BACK = "exp://127.0.0.1:8081/--/github"
TOKEN = "gho_" + "x" * 36
HEX64 = re.compile(r"[0-9a-f]{64}")
MAKER, VERSION = "model:kimi-test", 3


def item(ref: str, name: str = "starred robot-arm (Python): moves", at: str = "2026-03-05T18:00:00Z") -> dict:
    return {"ref": ref, "name": name, "at": at}


class GitHub(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test did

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

    def refused(self, words: str, run, *args) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            run(*args)
        self.assertIn(words, str(caught.exception))

    def new_user(self) -> str:
        user = str(uuid.uuid4())
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        return user

    def begin(self, user: str, back: str = BACK) -> str:
        return self.app(user, "select public.app_github_begin(%s)", back)["state"]

    def answer(self, state: str, token: str = TOKEN, github_id: int = 42, login: str | None = "ada-l") -> str:
        return self.pipeline("select public.github_signin_answer(%s, %s, %s, %s)", state, github_id, login, token)["link_code"]

    def finish(self, user: str, code: str | None) -> bool:
        return self.app(user, "select public.app_github_finish(%s)", code)["connected"]

    def connected(self, user: str | None = None, **answer) -> str:
        user = user or self.new_user()
        self.assertTrue(self.finish(user, self.answer(self.begin(user), **answer)))
        return user

    def secrets(self) -> list[str]:
        return sorted(row[0] for row in self.db.execute("select secret from vault.secrets").fetchall())

    def told(self, user: str) -> dict:
        return self.app(user, "select public.app_state()")["github"]

    def keep(self, user: str, *items: dict, stars_from: str | None = None, repos_from: str | None = None, secret: str | None = None) -> int:
        secret = secret or self.one("select token_secret::text from public.github_connections where user_id = %s", user)
        return self.pipeline(
            "select public.github_items_keep(%s, %s, %s::jsonb, %s, %s)", user, secret, json.dumps(items), stars_from, repos_from
        )["new"]

    def held(self, user: str) -> list[str]:
        return [row[0] for row in self.db.execute(
            "select item_ref from public.events where user_id = %s and site = 'github' order by item_ref", (user,)).fetchall()]  # fmt: skip

    def words(self, user: str) -> list[dict]:
        return self.pipeline("select public.trait_inputs_page(%s, 'UTC', %s, %s, 0)", user, MAKER, VERSION)["items"]

    def publish(self, user: str, subjects: dict[str, str | None]) -> dict:
        """Label each item by its words (None: sensitive) and publish one interest from them."""
        items = self.words(user)
        labels = [{"id": i["id"], "subject": subjects[i["words"]], "brand": None,
                   "state": "labelled" if subjects[i["words"]] else "sensitive"} for i in items]  # fmt: skip
        self.pipeline("select public.labels_store(%s, %s, %s, %s::jsonb)", user, MAKER, VERSION, json.dumps(labels))
        evidence = [i["id"] for i in items if subjects[i["words"]]]
        trait = {"kind": "interest", "name": "interest:robotics", "value": {"github": len(evidence)}, "confidence": 0.3, "evidence": evidence}
        return self.pipeline("select public.persona_publish(%s, 'UTC', %s, %s, %s::jsonb)", user, MAKER, VERSION, json.dumps([trait]))

    def interests(self, user: str) -> int:
        return self.one("select count(*) from public.traits where user_id = %s and kind = 'interest'", user)

    # -- connecting ------------------------------------------------------------------

    def test_a_whole_sign_in_connects_the_user_who_began_it(self):
        user = self.new_user()
        self.assertEqual(self.told(user), {"status": "not_connected"})
        begun = self.app(user, "select public.app_github_begin(%s)", BACK)
        self.assertEqual(sorted(begun), ["state"])  # the app gets nothing of the proof key
        waiting = self.pipeline("select public.github_signin_peek(%s)", begun["state"])
        self.assertEqual(sorted(waiting), ["challenge", "return_to", "verifier"])
        self.assertEqual(waiting["return_to"], BACK)
        code = self.answer(begun["state"])
        self.assertRegex(code, HEX64)
        self.assertEqual(self.told(user), {"status": "not_connected"})  # not before the code is handed back
        self.assertTrue(self.finish(user, code))
        self.assertEqual(self.told(user), {"status": "connected", "login": "ada-l"})
        self.assertEqual(self.pipeline("select public.github_token(%s)", user)["token"], TOKEN)
        self.assertEqual(self.secrets(), [TOKEN])
        self.assertFalse(self.finish(user, code))  # a code is used once
        self.assertEqual(self.told(user)["status"], "connected")

    def test_a_link_code_works_for_nobody_else_and_only_once(self):
        user, other = self.new_user(), self.new_user()
        code = self.answer(self.begin(user))
        self.begin(other)
        self.assertFalse(self.finish(other, code))
        self.assertEqual(self.told(other), {"status": "not_connected"})
        # A wrong code ends the sign-in, and its token goes with it.
        self.assertFalse(self.finish(user, "ab" * 32))
        self.assertFalse(self.finish(user, code))
        self.assertEqual(self.secrets(), [])

    def test_a_late_code_and_a_late_answer_connect_nothing(self):
        user = self.new_user()
        code = self.answer(self.begin(user))
        self.db.execute("update public.github_signins set answered_at = now() - interval '11 minutes'")
        self.assertFalse(self.finish(user, code))
        state = self.begin(user)
        self.db.execute("update public.github_signins set created_at = now() - interval '11 minutes'")
        self.refused("not waiting", self.answer, state)
        self.refused("not waiting", self.pipeline, "select public.github_signin_peek(%s)", state)
        self.assertEqual(self.secrets(), [])

    def test_what_cannot_be_kept_is_refused(self):
        user = self.new_user()
        for back in ("https://evil.test/github", "exp://evil.test:8081/--/github", "persona://google", None):
            self.refused("return address", self.begin, user, back)
        self.refused("sign in first", self.begin, None)
        self.refused("sign in first", self.begin, str(uuid.uuid4()))
        state = self.begin(user)
        for answer in ({"token": "short"}, {"token": "has a blank " + "x" * 20}, {"github_id": 0}, {"login": None}, {"login": "a b"}):
            with self.assertRaises(psycopg.Error), self.db.transaction():
                self.answer(state, **answer)
        self.assertEqual(self.secrets(), [])
        self.assertEqual(self.pipeline("select public.github_signin_refused(%s)", state), {"ended": True})
        self.refused("not waiting", self.answer, state)

    def test_the_tables_and_the_pipelines_functions_are_shut_to_a_signed_in_user(self):
        user = self.connected()
        for table in ("github_signins", "github_connections"):
            self.refused("permission denied", self.app, user, f"select count(*) from public.{table}")
        functions = self.db.execute(
            "select oid::regprocedure::text, proname from pg_proc where pronamespace = 'public'::regnamespace and proname like '%github%'"
        ).fetchall()
        self.assertEqual(len(functions), 11)
        for signature, name in functions:
            may = self.one("select has_function_privilege('authenticated', %s, 'execute')", signature)
            self.assertEqual(may, name.startswith("app_"), signature)
            self.assertFalse(self.one("select has_function_privilege('anon', %s, 'execute')", signature), signature)

    def test_a_refused_token_waits_for_the_user_and_an_old_one_marks_nothing(self):
        user = self.connected()
        self.pipeline("select public.github_token_refused(%s, gen_random_uuid())", user)
        self.assertEqual(self.told(user)["status"], "connected")
        secret = self.one("select token_secret from public.github_connections where user_id = %s", user)
        self.pipeline("select public.github_token_refused(%s, %s)", user, secret)
        self.assertEqual(self.told(user), {"status": "needs_sign_in", "login": "ada-l"})
        self.refused("not connected", self.pipeline, "select public.github_token(%s)", user)
        self.refused("not the connection", self.keep, user, item("star:1"))
        self.connected(user, token=TOKEN + "2")
        self.assertEqual((self.told(user)["status"], self.secrets()), ("connected", [TOKEN + "2"]))

    # -- the read --------------------------------------------------------------------

    def test_a_read_adds_what_is_new_and_takes_out_what_is_gone(self):
        user, other = self.connected(), self.connected()
        self.keep(other, item("star:1"))
        self.assertEqual(self.keep(user, item("star:1"), item("star:2"), item("repo:3")), 3)
        self.assertEqual(self.keep(user, item("star:1"), item("star:2"), item("repo:3")), 0)
        self.assertEqual(self.keep(user, item("star:2"), item("star:4")), 1)
        self.assertEqual((self.held(user), self.held(other)), (["star:2", "star:4"], ["star:1"]))

    def test_a_read_that_was_cut_off_takes_out_nothing_it_did_not_reach(self):
        user = self.connected()
        old, new = "2024-01-01T00:00:00Z", "2026-02-01T00:00:00Z"
        self.keep(user, item("star:1", at=old), item("star:2", at=new), item("repo:3", at=old), item("repo:4", at=new))
        self.keep(user, stars_from="2026-01-01T00:00:00Z", repos_from="infinity")
        self.assertEqual(self.held(user), ["repo:3", "repo:4", "star:1"])

    def test_a_read_is_kept_only_for_its_own_connection_and_only_when_it_is_understood(self):
        user = self.connected()
        self.refused("not the connection", lambda: self.keep(user, item("star:1"), secret=str(uuid.uuid4())))
        for odd in ({}, item("other:1"), item("star:x"), item("star:1", name=" "), item("star:1", name="n" * 501), {"ref": "star:1", "name": "n"}):
            self.refused("not valid", self.keep, user, odd)
        self.assertEqual(self.held(user), [])

    # -- the persona -----------------------------------------------------------------

    def test_a_project_is_an_item_from_github_and_can_stand_behind_a_trait(self):
        user = self.connected()
        self.keep(user, item("star:1", "starred one"), item("star:2", "starred two"), item("repo:3", "made three"))
        self.assertEqual({(i["kind"], i["words"], i["month"], i["slot"]) for i in self.words(user)},
                         {("github", words, "2026-03", None) for words in ("starred one", "starred two", "made three")})  # fmt: skip
        self.assertEqual(self.publish(user, {"starred one": "robotics", "starred two": "robotics", "made three": None})["stored"], 1)
        read = self.pipeline("select public.persona_read(%s)", user)
        (trait,) = [t for t in read["traits"] if t["kind"] == "interest"]
        self.assertEqual({(e["site"], e["label"]) for e in trait["evidence"]}, {("github", "starred one"), ("github", "starred two")})
        self.assertNotIn("made three", json.dumps(read))  # sensitive: in no trait and not shown

    def test_a_saved_item_of_a_shop_is_still_a_saved_one(self):
        user = self.new_user()
        self.db.execute(
            "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload)"
            " values (%s, 'shop-a', 'session', 'saved', now(), 'x', '{\"name\": \"a lamp\"}')", (user,))  # fmt: skip
        self.assertEqual([i["kind"] for i in self.words(user)], ["saved"])

    def test_what_was_read_goes_with_the_account_it_was_read_from(self):
        user = self.connected()
        names = {"starred one": "robotics", "starred two": "robotics", "starred three": "robotics"}
        items = [item(f"star:{n}", name) for n, name in enumerate(names)]
        self.keep(user, *items)
        self.publish(user, names)
        self.connected(user)  # the same account, connected again: nothing is lost
        self.assertEqual((len(self.held(user)), self.interests(user)), (3, 1))
        self.connected(user, github_id=43)
        self.assertEqual((self.held(user), self.interests(user)), ([], 0))
        self.keep(user, *items)
        self.publish(user, names)
        self.db.execute("delete from public.github_connections where user_id = %s", (user,))
        self.assertEqual((self.held(user), self.interests(user), self.secrets()), ([], 0, []))

    def test_deleting_the_account_leaves_nothing(self):
        user = self.connected()
        self.keep(user, item("star:1"))
        self.begin(user)
        self.app(user, "select public.app_delete_everything()")
        self.assertEqual(self.secrets(), [])
        for table in ("github_signins", "github_connections", "events"):
            self.assertEqual(self.one(f"select count(*) from public.{table}"), 0, table)

    # -- a dream ---------------------------------------------------------------------

    def dream(self, user: str) -> str:
        return self.one(
            "insert into public.dreams (id, user_id, sites, max_jobs, status, runner_asked_at) values (gen_random_uuid(), %s, '{}', 1, 'open', now()) returning id::text", user)

    def test_a_dream_has_the_read_before_the_traits_and_counts_it_apart(self):
        user = self.connected()
        dream = self.dream(user)
        self.assertEqual(self.pipeline("select public.pickup_claim('{}')")["work"]["dream_id"], dream)
        reads = self.app(user, "select public.app_state()")["dream"]["reads"]
        self.assertEqual([r["name"] for r in reads], ["calendar", "mail", "bank", "github", "traits"])
        self.assertEqual(self.pipeline("select public.dream_read_start(%s, 'github')", dream), {"start": True})
        self.keep(user, item("star:1"), item("repo:2"))
        self.assertEqual(self.pipeline("select public.dream_read_end(%s, 'github', true)", dream), {"state": "done"})
        kept = self.app(user, "select public.app_state()")["dream"]["kept"]
        self.assertEqual((kept["github_items"], kept["site_items"]), (2, 0))
        known = self.pipeline("select public.chat_context(%s)", user)
        self.assertEqual((known["connected"]["github"], known["held"]["github_items"], known["held"]["items_from_sites"]), (True, 2, 0))
        self.assertNotIn("ada-l", json.dumps(known))
        self.assertNotIn("robot-arm", json.dumps(known))


if __name__ == "__main__":
    if not DSN:
        sys.exit("Set PERSONA_SQL_TEST_DSN to a Postgres this test may create a database on.")
    unittest.main()
