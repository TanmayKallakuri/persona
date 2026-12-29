"""Step AQ: the chat's notes, and step AV: a note becomes an event and can stand behind a
trait. Tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_chat.py
"""

import json
import unittest
import uuid

import psycopg

from test_app_door import build_database, test_dsn

MODEL = "claude-opus-5-6"
MAKER = "model:test-model"
VERSION = 3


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

    # -- step AV: the notes feed the dream ---------------------------------------------

    def note(self, text: str, sensitive: bool, at: str, user: str | None = None) -> str:
        """One kept note with its time, made into an event. Returns the event's id."""
        note = self.one(
            "insert into public.chat_notes (user_id, text, sensitive, model, created_at) values (%s, %s, %s, %s, %s) returning id",
            user or self.user, text, sensitive, MODEL, at,
        )  # fmt: skip
        self.one("select public.chat_notes_to_events(%s)", user or self.user)
        return str(self.one("select id from public.events where payload->>'note_id' = %s", str(note)))

    def event(self, kind: str, payload: dict, at: str, site: str = "shop-a") -> str:
        return str(
            self.one(
                "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload)"
                " values (%s, %s, 'session', %s, %s, %s, %s) returning id",
                self.user, site, kind, at, uuid.uuid4().hex, json.dumps(payload),
            )
        )  # fmt: skip

    def label(self, ids: list[str], state: str = "labelled") -> None:
        labels = [{"id": i, "state": state, "subject": "running" if state == "labelled" else None, "brand": None} for i in ids]
        self.one("select public.labels_store(%s, %s, %s, %s)", self.user, MAKER, VERSION, json.dumps(labels))

    def inputs(self, page: int = 0) -> dict:
        return self.one("select public.trait_inputs_page(%s, 'UTC', %s, %s, %s)", self.user, MAKER, VERSION, page)

    def test_a_note_becomes_one_event_and_only_once(self):
        other = self.new_user(dream=True)
        self.assertEqual(self.one("select public.chat_notes_to_events(%s)", self.user), {"notes": 0, "made": 0})
        self.put([{"text": "The person has asthma.", "sensitive": True}, {"text": "The person likes tea.", "sensitive": False}])
        self.put([{"text": "Their note.", "sensitive": False}], other)
        self.assertEqual(self.one("select public.chat_notes_to_events(%s)", self.user), {"notes": 2, "made": 2})
        self.assertEqual(self.one("select public.chat_notes_to_events(%s)", self.user), {"notes": 2, "made": 0})
        rows = self.db.execute(
            "select e.site, e.collector, e.type, e.occurred_at = c.created_at, e.item_ref = c.id::text,"
            "       e.payload = jsonb_build_object('text', c.text, 'sensitive', c.sensitive, 'note_id', c.id)"
            " from public.events e join public.chat_notes c on c.id::text = e.payload->>'note_id'"
            " where e.user_id = %s",
            (self.user,),
        ).fetchall()
        self.assertEqual(rows, [("chat", "chat", "said", True, True, True)] * 2)
        # A note kept later is the only one made an event by the next call.
        self.put([{"text": "The person runs every morning.", "sensitive": False}])
        self.assertEqual(self.one("select public.chat_notes_to_events(%s)", self.user), {"notes": 3, "made": 1})
        self.assertEqual(self.one("select count(*) from public.events where user_id = %s", self.user), 3)
        # Another user's notes are left alone.
        self.assertEqual(self.one("select count(*) from public.events where user_id = %s", other), 0)
        # The line chat is no site a person connects or a dream reads.
        approved = self.one("select approved_at is not null or practice from public.site_registry where site = 'chat'")
        self.assertIs(approved, False)

    def test_a_second_event_for_one_note_is_refused(self):
        event = self.note("The person likes tea.", False, "2026-12-01T10:00:00Z")
        with self.assertRaises(psycopg.errors.UniqueViolation), self.db.transaction():
            self.db.execute(
                "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload)"
                " select user_id, site, collector, type, now(), 'again', payload from public.events where id = %s",
                (event,),
            )

    def test_the_words_hold_what_was_said_and_what_was_viewed(self):
        self.db.execute("reset role")
        self.db.execute("insert into public.site_registry (site, practice) values ('practice-shop', true)")
        self.db.execute("set local role service_role")
        said = self.note("  The person likes tea. ", False, "2026-12-01T10:00:00Z")
        viewed = self.event("viewed", {"name": " Desk lamp "}, "2026-12-02T00:00:00Z")
        saved = self.event("saved", {"name": "Tea kettle"}, "2026-12-02T00:00:00Z")
        self.event("viewed", {}, "2026-12-02T00:00:00Z")  # no name: nothing to label
        self.event("viewed", {"name": "   "}, "2026-12-02T00:00:00Z")
        self.event("viewed", {"name": "Practice lamp"}, "2026-12-02T00:00:00Z", site="practice-shop")
        # A said event that is not a kept note's is not among the words.
        self.event("said", {"text": "Not from the chat."}, "2026-12-02T00:00:00Z")
        words = self.db.execute(
            "select id::text, kind, words, has_time from public.persona_words(%s) order by kind", (self.user,)
        ).fetchall()
        self.assertEqual(
            words,
            [(said, "said", "The person likes tea.", False), (saved, "saved", "Tea kettle", False), (viewed, "viewed", "Desk lamp", False)],
        )  # fmt: skip
        # Another user is given none of them.
        self.assertEqual(self.one("select count(*) from public.persona_words(%s)", self.new_user(dream=True)), 0)

    def test_a_said_event_with_no_note_of_the_same_user_behind_it_is_not_handed_out(self):
        """The ingest path can store a said event. Without a note of this user it is no note."""
        other = self.new_user(dream=True)
        theirs = self.one(
            "insert into public.chat_notes (user_id, text, model) values (%s, 'Their note.', %s) returning id", other, MODEL
        )

        def stored(payload: dict) -> str:
            return str(
                self.one(
                    "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload)"
                    " values (%s, 'chat', 'chat', 'said', now(), %s, %s) returning id",
                    self.user, uuid.uuid4().hex, json.dumps(payload),
                )
            )  # fmt: skip

        made_up = [
            stored({"text": "No note id.", "sensitive": True}),
            stored({"text": "A null note id.", "sensitive": True, "note_id": None}),
            stored({"text": "Not an id.", "sensitive": True, "note_id": "x"}),
            stored({"text": "No such note.", "sensitive": True, "note_id": str(uuid.uuid4())}),
            stored({"text": "Another user's note.", "sensitive": True, "note_id": str(theirs)}),
        ]
        real = self.note("The person likes tea.", False, "2026-12-01T10:00:00Z")
        self.assertEqual(self.db.execute("select id::text from public.persona_words(%s)", (self.user,)).fetchall(), [(real,)])
        self.assertEqual([item["id"] for item in self.inputs()["items"]], [real])
        self.assertEqual(self.db.execute("select id::text from public.persona_events(%s)", (self.user,)).fetchall(), [(real,)])
        # None of them can be given a label, so none can stand behind a trait.
        for event in made_up:
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                self.label([event])
            self.assertIn("a label names an event that is not", str(caught.exception))
        # The other user is handed nothing of it either: their note is no event yet.
        self.assertEqual(self.one("select count(*) from public.persona_words(%s)", other), 0)

    def test_the_trait_maker_is_handed_the_notes_first_the_sensitive_ones_before_the_others(self):
        search = self.event("searched", {"keywords": "desk lamp"}, "2026-11-01T10:00:00Z")
        viewed = self.event("viewed", {"name": "Desk lamp"}, "2026-12-09T00:00:00Z")
        old_plain = self.note("The person likes tea.", False, "2026-12-01T10:00:00Z")
        old_sensitive = self.note("The person has asthma.", True, "2026-12-02T10:00:00Z")
        new_plain = self.note("The person runs every morning.", False, "2026-12-03T10:00:00Z")
        new_sensitive = self.note("The person is saving for a house.", True, "2026-12-04T10:00:00Z")
        items = self.inputs()["items"]
        self.assertEqual(
            [(item["id"], item["kind"]) for item in items],
            [(new_sensitive, "said"), (old_sensitive, "said"), (new_plain, "said"), (old_plain, "said"),
             (search, "searched"), (viewed, "viewed")],
        )  # fmt: skip
        # A note is in a month and in no part of the week, and its mark is not handed out.
        self.assertEqual(
            items[0],
            {"id": new_sensitive, "kind": "said", "words": "The person is saving for a house.", "month": "2026-12",
             "slot": None, "sitting": None, "label": None},
        )  # fmt: skip

    def test_the_notes_stay_first_from_page_to_page(self):
        self.db.execute(
            "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload)"
            " select %s, 'shop-a', 'export', 'searched', timestamptz '2026-01-01' + n * interval '1 hour', 'search-' || n,"
            "        jsonb_build_object('keywords', 'search ' || n) from generate_series(1, 201) n",
            (self.user,),
        )
        notes = [self.note(f"Note {n}.", n == 0, f"2026-12-0{n + 1}T10:00:00Z") for n in range(2)]
        first, second = self.inputs(0), self.inputs(1)
        self.assertEqual((first["total"], first["pages"]), (203, 2))
        self.assertEqual([item["id"] for item in first["items"][:2]], notes)
        self.assertEqual([item["kind"] for item in first["items"][2:]], ["searched"] * 198)
        self.assertEqual([item["words"] for item in second["items"]], ["search 199", "search 200", "search 201"])
        self.assertEqual(len({item["id"] for item in first["items"] + second["items"]}), 203)

    def test_a_note_stands_behind_a_trait_only_when_it_is_labelled(self):
        kept = self.note("The person runs every morning.", False, "2026-12-01T10:00:00Z")
        private = self.note("The person has asthma.", True, "2026-12-02T10:00:00Z")
        viewed = self.event("viewed", {"name": "Running shoes"}, "2026-12-03T00:00:00Z")
        search = self.event("searched", {"keywords": "running shoes"}, "2026-12-03T09:00:00Z")
        self.event("viewed", {"name": "Desk lamp"}, "2026-12-03T00:00:00Z")  # not labelled yet
        self.label([kept, viewed, search])
        self.label([private], state="sensitive")

        def publish(evidence: list[str]) -> dict:
            trait = {"name": "interest:running", "kind": "interest", "value": {"items": len(evidence)},
                     "confidence": 0.5, "evidence": evidence}  # fmt: skip
            return self.one("select public.persona_publish(%s, 'UTC', %s, %s, %s)", self.user, MAKER, VERSION, json.dumps([trait]))

        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            publish([kept, private])
        self.assertIn("a trait holds evidence that its labels do not support", str(caught.exception))
        self.assertEqual(publish([kept, viewed])["left_out"], {"sensitive": 1, "unknown": 0, "unlabelled": 1})
        evidence = self.one("select evidence::text[] from public.traits where user_id = %s and name = 'interest:running'", self.user)
        self.assertEqual(sorted(evidence), sorted([kept, viewed]))
        # With the label scope set, only the labelled ones are among the events.
        self.db.execute("select set_config('persona.label_scope', %s, true)", (f"{MAKER}|{VERSION}",))
        scoped = self.db.execute("select id::text from public.persona_events(%s)", (self.user,)).fetchall()
        self.assertEqual(sorted(row[0] for row in scoped), sorted([kept, viewed, search]))
        self.db.execute("select set_config('persona.label_scope', '', true)")
        self.assertEqual(self.one("select count(*) from public.persona_events(%s)", self.user), 5)
        # The persona that is read back shows no word of a note.
        read = json.dumps(self.one("select public.persona_read_scoped(%s)", self.user))
        self.assertIn("interest:running", read)
        self.assertNotIn("runs every morning", read)
        self.assertNotIn("asthma", read)

    def test_a_note_another_model_marked_sensitive_can_still_stand_behind_a_trait(self):
        # A founder's word of 18 December 2026: only a search or a purchase is left out for that.
        note = self.note("The person has asthma.", True, "2026-12-02T10:00:00Z")
        self.one("select public.labels_store(%s, 'model:earlier-model', 3, %s)", self.user,
                 json.dumps([{"id": note, "state": "sensitive", "subject": None, "brand": None}]))  # fmt: skip
        self.assertIsNone(self.inputs()["items"][0]["label"])
        self.label([note])
        trait = {"name": "interest:running", "kind": "interest", "value": {}, "confidence": 0.5, "evidence": [note]}
        reply = self.one("select public.persona_publish(%s, 'UTC', %s, %s, %s)", self.user, MAKER, VERSION, json.dumps([trait]))
        self.assertEqual((reply["stored"], reply["left_out"]["sensitive"]), (1, 0))

    def test_the_same_model_and_version_cannot_take_a_sensitive_mark_off_an_item_only_off_a_note(self):
        kept = self.note("The person runs every morning.", False, "2026-12-01T10:00:00Z")
        note = self.note("The person has asthma.", True, "2026-12-02T10:00:00Z")
        private = [
            self.event("purchased", {"name": "Private thing"}, "2026-12-03T00:00:00Z"),
            self.event("searched", {"keywords": "private words"}, "2026-12-03T09:00:00Z"),
            self.event("saved", {"name": "Private wish"}, "2026-12-03T00:00:00Z"),
            self.event("viewed", {"name": "Private look"}, "2026-12-03T00:00:00Z"),
        ]
        shoes = self.event("viewed", {"name": "Running shoes"}, "2026-12-04T00:00:00Z")
        lamp = self.event("viewed", {"name": "Desk lamp"}, "2026-12-04T00:00:00Z")
        self.label([kept, shoes, lamp])
        self.label([*private, note], state="sensitive")

        def stored(ids: list[str]) -> list[tuple]:
            rows = self.db.execute(
                "select event_id::text, state, subject from public.event_labels"
                " where maker = %s and version = %s and event_id::text = any(%s)", (MAKER, VERSION, ids),
            ).fetchall()  # fmt: skip
            return sorted(rows)

        marked = stored(private)
        self.assertEqual({row[1:] for row in marked}, {("sensitive", None)})
        # The same model and label version stores them again, as unknown and then as ordinary.
        for later in ("unknown", "labelled"):
            labels = [{"id": i, "state": later, "subject": "running" if later == "labelled" else None, "brand": None} for i in [*private, note]]
            reply = self.one("select public.labels_store(%s, %s, %s, %s)", self.user, MAKER, VERSION, json.dumps(labels))
            self.assertEqual(reply, {"stored": 5})  # the reply is as it was: what was handed in
            self.assertEqual(stored(private), marked)
        # A note is no such item: its row was replaced, as before.
        self.assertEqual(stored([note]), [(note, "labelled", "running")])
        handed = {item["id"]: item["label"] for item in self.inputs()["items"]}
        self.assertEqual([handed[i] for i in private], [{"state": "sensitive", "subject": None, "brand": None}] * 4)
        self.assertEqual(handed[note], {"state": "labelled", "subject": "running", "brand": None})

        def publish(evidence: list[str]) -> dict:
            trait = {"name": "interest:running", "kind": "interest", "value": {}, "confidence": 0.5, "evidence": evidence}
            return self.one("select public.persona_publish(%s, 'UTC', %s, %s, %s)", self.user, MAKER, VERSION, json.dumps([trait]))

        for one in private:
            with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
                publish([kept, note, one])
            self.assertIn("a trait holds evidence that its labels do not support", str(caught.exception))
        reply = publish([kept, note, shoes])
        self.assertEqual((reply["stored"], reply["left_out"]), (1, {"sensitive": 4, "unknown": 0, "unlabelled": 0}))
        self.db.execute("select set_config('persona.label_scope', %s, true)", (f"{MAKER}|{VERSION}",))
        scoped = self.db.execute("select id::text from public.persona_events(%s)", (self.user,)).fetchall()
        self.assertEqual(sorted(row[0] for row in scoped), sorted([kept, note, shoes, lamp]))
        self.db.execute("select set_config('persona.label_scope', '', true)")
        # Any other label is still replaced, and can still become sensitive. Then it stays so.
        self.label([lamp], state="unknown")
        self.assertEqual(stored([lamp]), [(lamp, "unknown", None)])
        self.label([lamp])
        self.assertEqual(stored([lamp]), [(lamp, "labelled", "running")])
        self.label([lamp], state="sensitive")
        self.label([lamp])
        self.assertEqual(stored([lamp]), [(lamp, "sensitive", None)])

    def test_a_deleted_account_takes_the_events_of_its_notes_with_it(self):
        self.note("The person likes tea.", True, "2026-12-01T10:00:00Z")
        self.db.execute("reset role")
        self.db.execute("delete from auth.users where id = %s", (self.user,))
        self.assertEqual(self.one("select count(*) from public.events where type = 'said' and user_id = %s", self.user), 0)

    # -- step BI: what the chat is handed about the person --------------------------------

    def context(self, user: str | None = None) -> dict:
        return self.one("select public.chat_context(%s)", user or self.user)

    def test_a_user_with_nothing_yet_gets_an_empty_picture(self):
        nobody = self.new_user()
        held = self.context(nobody)
        self.assertEqual(sorted(held), ["connected", "dream", "dream_before", "held", "now", "traits"])
        self.assertIsNone(held["dream"])
        self.assertIsNone(held["dream_before"])
        self.assertEqual(held["connected"], {"google": False, "bank": False, "github": False, "sites": 0})
        self.assertEqual(set(held["held"].values()), {0})
        self.assertEqual(held["traits"], [])

    def test_the_picture_says_how_far_the_newest_dream_is(self):
        self.db.execute("reset role")
        dream = str(uuid.uuid4())
        self.db.execute(
            "insert into public.dreams (id, user_id, sites, max_jobs, status, created_at) values (%s, %s, array['shop-a', 'shop-b'], 9, 'open', now() + interval '1 minute')",
            (dream, self.user),
        )
        self.db.execute("set local role service_role")
        held = self.context()["dream"]
        self.assertEqual(
            {key: held[key] for key in ("status", "picked_up", "skipped", "sites_to_read", "sites_read", "reads")},
            {"status": "open", "picked_up": False, "skipped": False, "sites_to_read": 2, "sites_read": 0, "reads": []},
        )
        self.assertNotIn("sites", held)  # one name for the number of sites, and it says what it counts
        self.assertEqual(
            held["kept"], {"calendar_events": None, "mail_purchases": 0, "bank_purchases": 0, "github_items": 0, "site_items": 0, "traits": None}
        )
        self.assertIsNone(held["ended_at"])

        self.db.execute("reset role")
        self.db.execute("update public.dreams set runner_claimed_at = created_at where id = %s", (dream,))
        self.db.execute(
            "insert into public.jobs (dream_id, seq, role, site, attempt, state, chosen_by) values (%s, 1, 'account_reader', 'shop-a', 1, 'done', 'test')",
            (dream,),
        )
        # One thing kept before the dream began and two after it.
        for ref, when in (("old", "now() - interval '1 day'"), ("new-1", "now() + interval '2 minutes'"), ("new-2", "now() + interval '2 minutes'")):
            self.db.execute(
                f"insert into public.events (user_id, site, collector, type, occurred_at, item_ref, captured_at) values (%s, 'shop-a', 'session', 'purchased', now(), %s, {when})",
                (self.user, ref),
            )
        self.db.execute(
            "insert into public.traits (user_id, name, kind, maker, value, confidence, computed_at) values (%s, 'interest:running', 'interest', 'model:test', '{\"purchases\": 2}', 0.8, now() + interval '3 minutes')",
            (self.user,),
        )
        self.db.execute("set local role service_role")
        held = self.context()["dream"]
        self.assertEqual({key: held[key] for key in ("picked_up", "sites_read")}, {"picked_up": True, "sites_read": 1})
        self.assertEqual((held["kept"]["site_items"], held["kept"]["traits"]), (2, 1))

        # The pickup takes the dream: its reads are told, and it stays open while they run.
        self.db.execute("reset role")
        self.db.execute("update public.dreams set runner_claimed_at = null, runner_asked_at = now() where id = %s", (dream,))
        self.db.execute("set local role service_role")
        self.one("select public.pickup_claim(array[]::text[])")
        self.one("select public.dream_finish(%s, 'finished')", dream)
        self.one("select public.dream_read_start(%s, 'calendar')", dream)
        held = self.context()["dream"]
        self.assertEqual(held["status"], "open")
        self.assertEqual(
            held["reads"],
            [{"name": "calendar", "state": "running"}, {"name": "mail", "state": "waiting"},
             {"name": "bank", "state": "waiting"}, {"name": "github", "state": "waiting"}, {"name": "traits", "state": "waiting"}],
        )

    def test_the_picture_tells_the_dream_before_the_newest_one_too(self):
        # setUp gave the user one dream. With no other, there is none before it.
        only = self.context()
        self.assertIsNotNone(only["dream"])
        self.assertIsNone(only["dream_before"])
        self.db.execute("reset role")
        earlier, newest = str(uuid.uuid4()), str(uuid.uuid4())
        self.db.execute("update public.dreams set created_at = now() - interval '3 days' where user_id = %s", (self.user,))
        self.db.execute(
            "insert into public.dreams (id, user_id, sites, max_jobs, status, created_at, finished_at, runner_claimed_at, skipped_at)"
            " values (%s, %s, '{}', 9, 'stopped', now() - interval '1 day', now() - interval '1 day' + interval '2 minutes',"
            " now() - interval '1 day', now() - interval '1 day' + interval '2 minutes')",
            (earlier, self.user),
        )
        self.db.execute(
            "insert into public.dream_reads (dream_id, name, state) values (%s, 'calendar', 'done'), (%s, 'mail', 'skipped')",
            (earlier, earlier),
        )
        self.db.execute(
            "insert into public.dreams (id, user_id, sites, max_jobs, status, created_at) values (%s, %s, '{}', 9, 'open', now())",
            (newest, self.user),
        )
        self.db.execute("set local role service_role")
        held = self.context()
        self.assertEqual((held["dream"]["status"], held["dream"]["sites_to_read"]), ("open", 0))
        before = held["dream_before"]
        self.assertEqual(
            {key: before[key] for key in ("status", "skipped", "picked_up", "sites_to_read", "reads")},
            {"status": "stopped", "skipped": True, "picked_up": True, "sites_to_read": 0,
             "reads": [{"name": "calendar", "state": "done"}, {"name": "mail", "state": "skipped"}]},
        )
        self.assertIsNotNone(before["ended_at"])
        self.assertEqual(sorted(before), sorted(held["dream"]))  # both are told the same way
        # Only the one right before it: the dream of three days ago is not told.
        self.assertLess(before["started_at"], held["dream"]["started_at"])

    def test_the_picture_counts_what_is_held_by_where_it_came_from(self):
        self.db.execute("reset role")
        self.db.execute("insert into public.site_registry (site) values ('gmail'), ('chat') on conflict do nothing")
        for site, n in (("gmail", 3), ("plaid", 2), ("plaid_sandbox", 1), ("shop-a", 4), ("chat", 2)):
            for i in range(n):
                self.db.execute(
                    "insert into public.events (user_id, site, collector, type, occurred_at, item_ref) values (%s, %s, 'session', 'purchased', now(), %s)",
                    (self.user, site, f"{site}-{i}"),
                )
        self.db.execute("set local role service_role")
        held = self.context()["held"]
        self.assertEqual(
            held,
            {"calendar_events": 0, "mail_purchases": 3, "bank_purchases": 3, "github_items": 0, "items_from_sites": 4, "things_said_in_chat": 2, "traits": 0},
        )

    def test_the_traits_come_the_surest_first_sixty_at_most_and_only_the_users_own(self):
        other = self.new_user(dream=True)
        self.db.execute("reset role")
        for i in range(62):
            self.db.execute(
                "insert into public.traits (user_id, name, kind, maker, value, confidence) values (%s, %s, 'interest', 'model:test', %s::jsonb, %s)",
                (self.user, f"interest:thing-{i:02d}", json.dumps({"purchases": i}), round(i / 100, 2)),
            )
        self.db.execute(
            "insert into public.traits (user_id, name, kind, maker, value, confidence) values (%s, 'brand:theirs', 'brand', 'model:test', '{}', 1)",
            (other,),
        )
        self.db.execute("set local role service_role")
        held = self.context()
        self.assertEqual(held["held"]["traits"], 62)
        traits = held["traits"]
        self.assertEqual(len(traits), 60)
        self.assertEqual(traits[0], {"kind": "interest", "name": "interest:thing-61", "confidence": 0.61, "value": {"purchases": 61}})
        self.assertEqual([t["confidence"] for t in traits], sorted((t["confidence"] for t in traits), reverse=True))
        self.assertNotIn("brand:theirs", [t["name"] for t in traits])
        # Nothing but these four of a trait: no id, no evidence, no maker.
        self.assertEqual({key for t in traits for key in t}, {"kind", "name", "confidence", "value"})
        self.assertEqual([t["name"] for t in self.context(other)["traits"]], ["brand:theirs"])

    def test_nobody_but_the_backend_reaches_any_of_it(self):
        self.db.execute("reset role")
        for role in ("anon", "authenticated"):
            for query in (
                "select count(*) from public.chat_notes",
                f"select public.chat_begin('{self.user}')",
                f"select public.chat_notes_put('{self.user}', 'm', '[]')",
                f"select * from public.chat_notes_for_dream('{self.user}')",
                f"select public.chat_notes_to_events('{self.user}')",
                f"select public.chat_context('{self.user}')",
                f"select public.chat_dream_of('{uuid.uuid4()}')",
            ):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=f"{role}: {query}"), self.db.transaction():
                    self.db.execute(f"set local role {role}")
                    self.db.execute(query)


if __name__ == "__main__":
    unittest.main()
