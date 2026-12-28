"""Step O: the persona from purchases, tested against a throwaway Postgres.

Run by hand, like test_app_door.py and with the same setting:

    PERSONA_SQL_TEST_DSN="host=/tmp/pgsock port=54329 user=postgres dbname=postgres" \
        python supabase/tests/test_persona_from_purchases.py
"""

import json
import sys
import unittest
import uuid

import psycopg

from test_app_door import DSN, build_database, test_dsn

MAKER = "model:test-model"
VERSION = 3
LA = "America/Los_Angeles"


class PersonaFromPurchases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build_database()
        with psycopg.connect(test_dsn(), autocommit=True) as db:
            db.execute("insert into public.site_registry (site, practice) values ('practice-shop', true)")

    def setUp(self):
        self.db = psycopg.connect(test_dsn())
        self.addCleanup(self.db.close)  # closing rolls back whatever a test did
        self.db.execute("set local role service_role")  # the pipeline's own role

    # -- helpers ---------------------------------------------------------------------

    def one(self, query: str, *args):
        return self.db.execute(query, args).fetchone()[0]

    def refused(self, message: str, query: str, *args) -> None:
        with self.assertRaises(psycopg.Error) as caught, self.db.transaction():
            self.db.execute(query, args)
        self.assertIn(message, str(caught.exception))

    def new_user(self) -> str:
        user = str(uuid.uuid4())
        self.db.execute("reset role")
        self.db.execute("insert into auth.users (id) values (%s)", (user,))
        self.db.execute("set local role service_role")
        return user

    def search(self, user: str, words: str | None, at: str, site: str = "shop-a") -> str:
        return str(
            self.one(
                "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload, raw_ref)"
                " values (%s, %s, 'export', 'searched', %s, %s, %s, 'searches.csv') returning id",
                user, site, at, uuid.uuid4().hex, json.dumps({"keywords": words} if words is not None else {}),
            )
        )  # fmt: skip

    def purchase(
        self, user: str, name: object, day: str, order: str = "1", site: str = "shop-a",
        collector: str = "session", quantity: object = 1,
    ) -> str:  # fmt: skip
        """One item of an order. The session reader stores the order's date at midnight
        UTC and the address of the order's page."""
        at = f"{day}T00:00:00Z" if collector == "session" else day
        payload = {"quantity": quantity, "price": "$4.20"}
        if name is not None:
            payload["name"] = name
        return str(
            self.one(
                "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload, raw_ref)"
                " values (%s, %s, %s, 'purchased', %s, %s, %s, %s) returning id",
                user, site, collector, at, uuid.uuid4().hex, json.dumps(payload),
                f"https://{site}.invalid/orders/{order}",
            )
        )  # fmt: skip

    def label(
        self, user: str, ids: list[str], state: str = "labelled", subject: str | None = "hand tools", maker: str = MAKER
    ) -> None:
        labels = [
            {"id": i, "state": state, "subject": subject if state == "labelled" else None, "brand": None} for i in ids
        ]
        self.one("select public.labels_store(%s, %s, %s, %s)", user, maker, VERSION, json.dumps(labels))

    def publish(self, user: str, traits: list | None = None, tz: str = "UTC") -> dict:
        return self.one(
            "select public.persona_publish(%s, %s, %s, %s, %s)", user, tz, MAKER, VERSION, json.dumps(traits or [])
        )

    def traits(self, user: str) -> dict[str, dict]:
        rows = self.db.execute(
            "select name, kind, maker, value, confidence, cardinality(evidence) from public.traits where user_id = %s",
            (user,),
        ).fetchall()
        return {
            row[0]: {"kind": row[1], "maker": row[2], "value": row[3], "confidence": float(row[4]), "evidence": row[5]}
            for row in rows
        }

    def inputs(self, user: str, tz: str = "UTC", page: int = 0) -> dict:
        return self.one("select public.trait_inputs_page(%s, %s, %s, %s, %s)", user, tz, MAKER, VERSION, page)

    def four_orders(self, user: str) -> list[str]:
        """Monday 2 March (two items, one of them three units), Saturday 7 March (one
        item), and two orders on Sunday 12 April (three items, and one)."""
        return [
            self.purchase(user, "Combination pliers", "2026-03-02", "1"),
            self.purchase(user, "Wood screws", "2026-03-02", "1", quantity=3),
            self.purchase(user, "Claw hammer", "2026-03-07", "2"),
            self.purchase(user, "Tape measure", "2026-04-12", "3"),
            self.purchase(user, "Spirit level", "2026-04-12", "3"),
            self.purchase(user, "Hand saw", "2026-04-12", "3"),
            self.purchase(user, "Work gloves", "2026-04-12", "4"),
        ]

    # -- what a model may label ----------------------------------------------------------

    def test_a_purchase_with_a_name_can_be_labelled_and_no_other(self):
        user, other = self.new_user(), self.new_user()
        search = self.search(user, "cordless drill", "2026-03-01T18:00:00Z")
        bought = self.purchase(user, "  Claw hammer ", "2026-03-02")
        self.purchase(user, None, "2026-03-02")
        self.purchase(user, "   ", "2026-03-02")
        self.purchase(user, 7, "2026-03-02")
        practice = self.purchase(user, "Practice pliers", "2026-03-02", site="practice-shop")
        theirs = self.purchase(other, "Their hammer", "2026-03-02")
        words = self.db.execute(
            "select id::text, kind, words, has_time from public.persona_words(%s) order by kind", (user,)
        ).fetchall()
        self.assertEqual(words, [(bought, "purchased", "Claw hammer", False), (search, "searched", "cordless drill", True)])
        self.label(user, [bought, search])
        for unknown in (practice, theirs, str(uuid.uuid4())):
            self.refused(
                "a label names an event that is not a search or a purchase of this user",
                "select public.labels_store(%s, %s, %s, %s)",
                user, MAKER, VERSION, json.dumps([{"id": unknown, "state": "unknown", "subject": None, "brand": None}]),
            )  # fmt: skip

    def test_the_inputs_hold_purchases_with_the_searches(self):
        user = self.new_user()
        search = self.search(user, "cordless drill", "2026-03-01T18:00:00Z")
        # The page said 1 March. In Los Angeles midnight UTC is still 28 February.
        read = self.purchase(user, "Claw hammer", "2026-03-01")
        timed = self.purchase(user, "Tape measure", "2026-03-02T03:00:00Z", collector="api")
        self.label(user, [read])
        reply = self.inputs(user, LA)
        self.assertEqual((reply["total"], reply["pages"], reply["page"]), (3, 1, 0))
        self.assertNotIn("searches", reply)
        rows = {row["id"]: row for row in reply["items"]}
        self.assertEqual(
            rows[read],
            {"id": read, "kind": "purchased", "words": "Claw hammer", "month": "2026-03", "slot": None,
             "sitting": None, "label": {"state": "labelled", "subject": "hand tools", "brand": None}},
        )  # fmt: skip
        self.assertEqual(
            (rows[timed]["kind"], rows[timed]["month"], rows[timed]["slot"], rows[timed]["sitting"], rows[timed]["label"]),
            ("purchased", "2026-03", "weekend_day", None, None),  # Sunday evening in Los Angeles
        )
        self.assertEqual(
            (rows[search]["kind"], rows[search]["words"], rows[search]["month"], rows[search]["slot"]),
            ("searched", "cordless drill", "2026-03", "weekend_day"),
        )
        self.assertIsInstance(rows[search]["sitting"], int)
        self.assertEqual([row["id"] for row in reply["items"]], [read, search, timed])  # oldest first

    def test_the_inputs_page_over_searches_and_purchases_together(self):
        user = self.new_user()
        for n in range(120):
            self.search(user, f"search {n}", f"2026-03-01T10:{n % 60:02d}:00Z")
        for n in range(85):
            self.purchase(user, f"Item {n}", "2026-03-05", str(n))
        first, second = self.inputs(user), self.inputs(user, page=1)
        self.assertEqual((first["total"], first["pages"], len(first["items"]), len(second["items"])), (205, 2, 200, 5))
        self.assertEqual({row["kind"] for row in second["items"]}, {"purchased"})

    # -- the label scope -----------------------------------------------------------------

    def test_only_a_purchase_labelled_as_such_is_counted(self):
        user = self.new_user()
        ids = self.four_orders(user)
        self.label(user, ids[:5])
        self.label(user, ids[5:6], state="sensitive")
        self.label(user, ids[6:7], state="unknown")  # the only item of the fourth order
        reply = self.publish(user)
        # Two orders are whole and the third lost an item, so no order size is counted.
        self.assertEqual((reply["purchases"], reply["orders"], reply["counted"]), (5, 3, 2))
        self.assertEqual(reply["left_out"], {"sensitive": 1, "unknown": 1, "unlabelled": 0})
        self.assertEqual(set(self.traits(user)), {"buying_cadence", "buying_days"})
        self.assertEqual(self.traits(user)["buying_cadence"]["value"]["items"], 5)
        for name in ("buying_cadence", "buying_days"):
            evidence = self.one("select evidence::text[] from public.traits where user_id = %s and name = %s", user, name)
            self.assertEqual(sorted(evidence), sorted(ids[:5]))

    def test_what_is_read_back_holds_nothing_of_a_purchase_that_is_left_out(self):
        user = self.new_user()
        kept = self.four_orders(user)
        secret = [
            self.purchase(user, "Sensitive thing", "2026-05-01", "5"),
            self.purchase(user, "Unknown thing", "2026-05-02", "6"),
            self.purchase(user, "Unlabelled thing", "2026-05-03", "7"),
            self.purchase(user, None, "2026-05-04", "8"),
        ]
        self.label(user, kept)
        self.label(user, secret[:1], state="sensitive")
        self.label(user, secret[1:2], state="unknown")
        trait = {"kind": "interest", "name": "interest:hand tools", "value": {"purchases": 7},
                 "confidence": 0.7, "evidence": kept}  # fmt: skip
        self.publish(user, [trait])
        read = self.one("select public.persona_read_scoped(%s)", user)
        text = json.dumps(read)
        for hidden in ("Sensitive thing", "Unknown thing", "Unlabelled thing", *secret):
            self.assertNotIn(hidden, text)
        self.assertEqual(
            read["sources"],
            [{"site": "shop-a", "type": "purchased", "collector": "session", "events": 7,
              "first": "2026-03-02", "last": "2026-04-12"}],
        )  # fmt: skip
        self.assertEqual(read["left_out"], {"sensitive": 1, "unknown": 1, "unlabelled": 1})
        cadence = next(t for t in read["traits"] if t["name"] == "buying_cadence")
        self.assertEqual((cadence["value"]["orders"], cadence["value"]["last"], cadence["evidence_count"]), (4, "2026-04-12", 7))
        # The days shown are the days the pages showed, whatever this session's time zone.
        self.assertEqual((cadence["from"], cadence["to"]), ("2026-03-02", "2026-04-12"))
        self.assertEqual(
            sorted({e["date"] for e in cadence["evidence"]}), ["2026-03-02", "2026-03-07", "2026-04-12"]
        )
        self.assertNotEqual(self.one("show timezone"), "UTC")  # or the three lines above prove nothing
        # A sensitive purchase cannot be handed in as evidence either.
        trait["evidence"] = kept + secret[:1]
        self.refused(
            "a trait holds evidence that its labels do not support",
            "select public.persona_publish(%s, 'UTC', %s, %s, %s)", user, MAKER, VERSION, json.dumps([trait]),
        )  # fmt: skip

    def saved(self, user: str, name: object, ref: str, day: str = "2026-03-05", site: str = "shop-a") -> str | None:
        """One item of a saved-items page, as the reader stores it: the day of the read."""
        payload = {} if name is None else {"name": name}
        event = {"collector": "session", "type": "saved", "occurred_at": f"{day}T00:00:00Z", "item_ref": ref,
                 "payload": payload, "raw_ref": f"https://{site}.invalid/account/favorites"}  # fmt: skip
        self.db.execute("select inserted from public.ingest_events(%s, %s, null, %s::jsonb)", (user, site, json.dumps([event])))
        row = self.db.execute(
            "select id::text from public.events where user_id = %s and site = %s and type = 'saved' and item_ref = %s",
            (user, site, ref),
        ).fetchone()
        return row[0] if row else None

    def test_a_saved_item_is_stored_once_labelled_and_kept_out_when_sensitive(self):
        user = self.new_user()
        drill = self.saved(user, " Cordless drill ", "favorites:1")
        private = self.saved(user, "Something private", "favorites:2")
        self.saved(user, None, "favorites:3")  # no name: nothing to label
        self.saved(user, "Practice saw", "favorites:4", site="practice-shop")
        # The same list read on a later day adds nothing.
        self.assertEqual(self.saved(user, "Cordless drill", "favorites:1", day="2026-03-09"), drill)
        self.assertEqual(self.one("select count(*) from public.events where user_id = %s and type = 'saved' and site = 'shop-a'", user), 3)
        words = self.db.execute(
            "select id::text, kind, words, has_time from public.persona_words(%s) order by words", (user,)
        ).fetchall()
        self.assertEqual(words, [(drill, "saved", "Cordless drill", False), (private, "saved", "Something private", False)])
        self.label(user, [drill])
        self.label(user, [private], state="sensitive")
        # A saved item counts toward an interest, with its id as evidence.
        self.publish(user, [{"name": "interest:hand tools", "kind": "interest", "value": {"items": 1}, "confidence": 0.5, "evidence": [drill]}])
        self.assertEqual(self.traits(user)["interest:hand tools"]["evidence"], 1)
        # With the label scope set, the one labelled sensitive is not among the events.
        self.db.execute("select set_config('persona.label_scope', %s, true)", (f"{MAKER}|{VERSION}",))
        kept = self.db.execute("select id::text from public.persona_events(%s) where type = 'saved'", (user,)).fetchall()
        self.assertEqual(kept, [(drill,)])

    # -- what one model marked sensitive stays so for every model ------------------------

    def test_a_purchase_marked_sensitive_stays_out_when_another_model_calls_it_ordinary(self):
        user = self.new_user()
        kept = self.four_orders(user)
        private = [
            self.purchase(user, "Private thing", "2026-05-01", "5"),
            self.saved(user, "Private wish", "favorites:1"),
            self.search(user, "private words", "2026-05-02T09:00:00Z"),
        ]
        self.label(user, kept, maker="model:earlier-model")
        self.label(user, private, state="sensitive", maker="model:earlier-model")
        self.label(user, kept + private)  # the model of today finds all of them ordinary
        rows = "select event_id, maker, version, state, subject, brand, labelled_at from public.event_labels where user_id = %s order by 1, 2"
        before = self.db.execute(rows, (user,)).fetchall()
        reply = self.publish(user)
        self.assertEqual((reply["purchases"], reply["orders"], reply["searches"]), (7, 4, 0))
        self.assertEqual(reply["left_out"], {"sensitive": 3, "unknown": 0, "unlabelled": 0})
        self.assertEqual(set(self.traits(user)), {"buying_cadence", "buying_days", "order_size"})
        for name in self.traits(user):
            evidence = self.one("select evidence::text[] from public.traits where user_id = %s and name = %s", user, name)
            self.assertEqual(sorted(evidence), sorted(kept))
        # The trait maker is told so, and is handed no subject it could count.
        states = {item["id"]: item["label"] for item in self.inputs(user)["items"]}
        self.assertEqual([states[i] for i in private], [{"state": "sensitive", "subject": None, "brand": None}] * 3)
        self.assertEqual({states[i]["state"] for i in kept}, {"labelled"})
        # None of them can be handed in as evidence of an interest or a brand.
        for one in private:
            trait = {"kind": "interest", "name": "interest:hand tools", "value": {}, "confidence": 0.7, "evidence": [*kept, one]}
            self.refused(
                "an evidence id is not one of this user's events",
                "select public.persona_publish(%s, 'UTC', %s, %s, %s)", user, MAKER, VERSION, json.dumps([trait]),
            )  # fmt: skip
        self.assertNotIn("rivate", json.dumps(self.one("select public.persona_read_scoped(%s)", user)))
        # No label was changed: what each model said is still there.
        self.assertEqual(self.db.execute(rows, (user,)).fetchall(), before)

    def test_a_new_model_is_not_asked_about_it_and_the_rest_is_still_published(self):
        user = self.new_user()
        ids = self.four_orders(user)
        self.label(user, ids[4:], state="sensitive", maker="model:earlier-model")
        self.label(user, ids[:4])  # the new model has a label for the others only
        handed = {item["id"]: (item["label"] or {}).get("state") for item in self.inputs(user)["items"]}
        self.assertEqual([handed[i] for i in ids], ["labelled"] * 4 + ["sensitive"] * 3)
        reply = self.publish(user)  # 4 of 7 have a label of this model: the others are known, not missing
        self.assertEqual(reply["left_out"], {"sensitive": 3, "unknown": 0, "unlabelled": 0})
        self.assertEqual(reply["purchases"], 4)

    def test_a_purchase_that_cannot_be_labelled_is_in_no_trait(self):
        user = self.new_user()
        ids = self.four_orders(user)
        for name in (None, "   ", 7, {"text": "Claw hammer"}):
            self.purchase(user, name, "2026-04-20", "5")
        self.label(user, ids)
        reply = self.publish(user)
        self.assertEqual((reply["purchases"], reply["orders"], reply["counted"]), (7, 4, 3))
        self.assertEqual(self.traits(user)["buying_cadence"]["value"]["last"], "2026-04-12")
        self.assertEqual(reply["left_out"], {"sensitive": 0, "unknown": 0, "unlabelled": 0})

    def test_labels_have_to_cover_four_fifths_of_searches_and_purchases_together(self):
        user = self.new_user()
        searches = [self.search(user, f"search {n}", f"2026-03-01T10:0{n}:00Z") for n in range(3)]
        ids = self.four_orders(user)  # ten in all
        self.label(user, searches + ids[:4])
        self.refused("labels cover 7 of 10 searches and purchases", "select public.persona_publish(%s, 'UTC', %s, %s, '[]')", user, MAKER, VERSION)
        self.label(user, ids[4:5], state="sensitive")
        reply = self.publish(user)
        self.assertEqual(reply["left_out"], {"sensitive": 1, "unknown": 0, "unlabelled": 2})
        # The two purchases with no label are counted nowhere.
        self.assertEqual((reply["purchases"], reply["orders"], reply["searches"]), (4, 3, 3))

    # -- the buying traits ---------------------------------------------------------------

    def test_the_three_buying_traits_of_four_orders(self):
        user = self.new_user()
        self.label(user, self.four_orders(user))
        reply = self.publish(user)
        self.assertEqual(
            reply,
            {"maker": MAKER, "counted": 3, "stored": 0, "searches": 0, "purchases": 7, "orders": 4,
             "calendar_events": 0, "left_out": {"sensitive": 0, "unknown": 0, "unlabelled": 0}},
        )  # fmt: skip
        traits = self.traits(user)
        self.assertEqual(set(traits), {"buying_cadence", "order_size", "buying_days"})
        for trait in traits.values():
            self.assertEqual(
                (trait["kind"], trait["maker"], trait["confidence"], trait["evidence"]),
                ("behaviour", "sql:buying_v1", 0.2, 7),
            )
        self.assertEqual(
            traits["buying_cadence"]["value"],
            {"orders": 4, "items": 7, "first": "2026-03-02", "last": "2026-04-12", "days_with_an_order": 3,
             "span_days": 42, "longest_gap_days": 36, "median_gap_days": 20.5,
             "by_month": {"2026-03": 2, "2026-04": 2}},
        )  # fmt: skip
        self.assertEqual(
            traits["order_size"]["value"],
            {"orders": 4, "orders_with_an_item_left_out": 0, "items_median": 1.5, "items_most": 3,
             "units_median": 2.0, "units_most": 4, "single_item_orders": 2, "single_item_share": 0.5},
        )  # fmt: skip
        self.assertEqual(
            traits["buying_days"]["value"],
            {"orders": 4, "by_weekday": [1, 0, 0, 0, 0, 1, 2], "busiest_weekday": 7, "weekend_share": 0.75},
        )

    def test_fewer_than_three_orders_make_no_buying_trait_and_remove_the_old_ones(self):
        user = self.new_user()
        ids = self.four_orders(user)
        self.label(user, ids)
        self.assertEqual(self.publish(user)["counted"], 3)
        self.label(user, ids[2:], state="unknown")  # the first order is left, and 2 of 7 labels
        self.assertEqual(
            self.one("select public.traits_compute_buying(%s)", user),
            {"maker": "sql:buying_v1", "purchases": 7, "orders": 4, "traits": 3},  # no scope: all counted
        )
        self.db.execute("select set_config('persona.label_scope', %s, true)", (f"{MAKER}|{VERSION}",))
        self.assertEqual(
            self.one("select public.traits_compute_buying(%s)", user),
            {"maker": "sql:buying_v1", "purchases": 2, "orders": 1, "traits": 0},
        )
        self.assertEqual(self.traits(user), {})

    def test_two_orders_are_too_few_and_three_are_enough(self):
        user = self.new_user()
        ids = [self.purchase(user, "Item", "2026-03-02", "1"), self.purchase(user, "Item", "2026-03-09", "2")]
        self.label(user, ids)
        reply = self.publish(user)
        self.assertEqual((reply["purchases"], reply["orders"], reply["counted"]), (2, 2, 0))
        self.assertEqual(self.traits(user), {})
        self.label(user, [self.purchase(user, "Item", "2026-03-16", "3")])
        reply = self.publish(user)
        self.assertEqual((reply["orders"], reply["counted"]), (3, 3))
        self.assertEqual(self.traits(user)["buying_cadence"]["confidence"], 0.15)
        self.assertEqual(self.traits(user)["buying_cadence"]["value"]["median_gap_days"], 7.0)

    def test_a_date_the_reader_read_is_not_moved_by_the_time_zone(self):
        user = self.new_user()
        ids = [self.purchase(user, f"Item {n}", "2026-03-01", str(n)) for n in range(3)]  # a Sunday
        self.label(user, ids)
        self.publish(user, tz=LA)
        traits = self.traits(user)
        self.assertEqual(traits["buying_days"]["value"]["by_weekday"], [0, 0, 0, 0, 0, 0, 3])
        self.assertEqual(traits["buying_cadence"]["value"]["by_month"], {"2026-03": 3})
        self.assertEqual(traits["buying_cadence"]["value"]["median_gap_days"], None)  # one day only

    def test_a_purchase_with_its_time_is_placed_in_the_users_own_day(self):
        user = self.new_user()
        # Monday 03:00 UTC is Sunday evening in Los Angeles.
        ids = [self.purchase(user, f"Item {n}", "2026-03-02T03:00:00Z", str(n), collector="api") for n in range(3)]
        self.label(user, ids)
        self.publish(user, tz=LA)
        self.assertEqual(self.traits(user)["buying_days"]["value"]["busiest_weekday"], 7)
        self.publish(user, tz="UTC")
        self.assertEqual(self.traits(user)["buying_days"]["value"]["busiest_weekday"], 1)

    def test_units_come_from_a_quantity_that_is_a_number_from_1_to_1000(self):
        user = self.new_user()
        ids = [
            self.purchase(user, "Wood screws", "2026-03-02", "1", quantity=quantity)
            for quantity in (3, "12", 0, -4, 2000, None, 2.9, True)
        ]
        ids += [self.purchase(user, "Nails", "2026-03-03", "2"), self.purchase(user, "Glue", "2026-03-04", "3")]
        self.label(user, ids)
        self.publish(user)
        size = self.traits(user)["order_size"]["value"]
        self.assertEqual((size["items_most"], size["units_most"]), (8, 3 + 1 + 1 + 1 + 1 + 1 + 2 + 1))

    def test_practice_purchases_are_in_no_trait(self):
        user = self.new_user()
        for n in range(4):
            self.purchase(user, f"Practice item {n}", "2026-03-02", str(n), site="practice-shop")
        reply = self.publish(user)
        self.assertEqual((reply["purchases"], reply["orders"], reply["counted"]), (0, 0, 0))
        self.assertEqual(self.inputs(user)["total"], 0)

    def test_the_size_of_an_order_is_taken_only_from_orders_with_no_item_left_out(self):
        user = self.new_user()
        ids = self.four_orders(user)
        big = [self.purchase(user, f"Item {n}", "2026-04-20", "5") for n in range(6)]
        self.label(user, ids + big[:5])
        self.label(user, big[5:], state="sensitive")
        self.publish(user)
        traits = self.traits(user)
        self.assertEqual(traits["buying_cadence"]["value"]["orders"], 5)
        size = traits["order_size"]
        self.assertEqual(
            (size["value"]["orders"], size["value"]["orders_with_an_item_left_out"], size["value"]["items_most"]),
            (4, 1, 3),  # not the 5 items that are left of the order of 6
        )
        self.assertEqual(size["confidence"], 0.2)
        # The events behind it and its span are those of the four orders it measured.
        evidence = self.one("select evidence::text[] from public.traits where user_id = %s and name = 'order_size'", user)
        self.assertEqual(sorted(evidence), sorted(ids))
        read = self.one("select public.persona_read_scoped(%s)", user)
        stored = {t["name"]: t for t in read["traits"]}
        self.assertEqual((stored["order_size"]["from"], stored["order_size"]["to"]), ("2026-03-02", "2026-04-12"))
        self.assertEqual(stored["buying_cadence"]["to"], "2026-04-20")

    def test_a_purchase_stored_with_no_page_address_is_in_no_buying_trait(self):
        """Nothing says which such purchases belong to one order. The eBay reader stores
        none: each line of an order would otherwise count as an order."""
        user = self.new_user()
        ids = [
            str(
                self.one(
                    "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload, raw_ref)"
                    " values (%s, 'shop-a', 'api', 'purchased', '2026-03-02T10:00:00Z', %s, %s, %s) returning id",
                    user, f"line:{n}", json.dumps({"name": "Item"}), raw_ref,
                )
            )
            for n, raw_ref in enumerate([None, None, None, "", "  "])
        ]  # fmt: skip
        self.label(user, ids)
        reply = self.publish(user)
        # Five purchases are in the persona, and none of them in an order that is known.
        self.assertEqual((reply["purchases"], reply["orders"], reply["counted"]), (5, 0, 0))
        self.assertEqual(self.one("select public.traits_compute_buying(%s)", user)["purchases"], 0)
        # They still stand behind a subject.
        trait = {"kind": "interest", "name": "interest:hand tools", "value": {"purchases": 5},
                 "confidence": 0.5, "evidence": ids}  # fmt: skip
        self.assertEqual(self.publish(user, [trait])["stored"], 1)

    def test_the_same_page_address_on_two_sites_is_two_orders(self):
        user = self.new_user()
        ids = [
            str(
                self.one(
                    "insert into public.events (user_id, site, collector, type, occurred_at, item_ref, payload, raw_ref)"
                    " values (%s, %s, 'session', 'purchased', '2026-03-02T00:00:00Z', 'a', %s, '/orders/1') returning id",
                    user, site, json.dumps({"name": "Item"}),
                )
            )
            for site in ("shop-a", "shop-b")
        ]  # fmt: skip
        ids.append(self.purchase(user, "Item", "2026-03-03", "2"))
        self.label(user, ids)
        self.assertEqual(self.publish(user)["orders"], 3)

    def test_a_label_of_another_version_or_maker_keeps_no_purchase(self):
        user = self.new_user()
        ids = self.four_orders(user)
        for maker, version in ((MAKER, VERSION - 1), ("model:another-model", VERSION)):
            labels = [{"id": i, "state": "labelled", "subject": "hand tools", "brand": None} for i in ids]
            self.one("select public.labels_store(%s, %s, %s, %s)", user, maker, version, json.dumps(labels))
        self.label(user, ids, state="sensitive")
        reply = self.publish(user)
        self.assertEqual((reply["purchases"], reply["orders"], reply["counted"]), (0, 0, 0))
        self.assertEqual(reply["left_out"], {"sensitive": 7, "unknown": 0, "unlabelled": 0})

    def test_one_users_publish_leaves_another_users_buying_traits(self):
        first, second = self.new_user(), self.new_user()
        for user in (first, second):
            self.label(user, self.four_orders(user))
            self.publish(user)
        before = self.traits(second)
        self.assertEqual(len(before), 3)
        self.publish(first)
        self.one("select public.traits_compute_buying(%s)", first)
        self.assertEqual(self.traits(second), before)

    # -- subjects and brands from purchases ------------------------------------------------

    def test_a_subject_trait_may_rest_on_purchases_its_labels_support(self):
        user = self.new_user()
        ids = self.four_orders(user)
        self.label(user, ids[:4])
        self.label(user, ids[4:], subject="workwear")
        trait = {"kind": "interest", "name": "interest:hand tools", "value": {"purchases": 4},
                 "confidence": 0.4, "evidence": ids[:4]}  # fmt: skip
        self.assertEqual(self.publish(user, [trait])["stored"], 1)
        read = self.one("select public.persona_read_scoped(%s)", user)
        stored = next(t for t in read["traits"] if t["name"] == "interest:hand tools")
        self.assertEqual(
            sorted(e["label"] for e in stored["evidence"]),
            ["Claw hammer", "Combination pliers", "Tape measure", "Wood screws"],
        )
        self.assertEqual({e["type"] for e in stored["evidence"]}, {"purchased"})
        trait["evidence"] = ids[:5]  # the fifth is labelled workwear
        self.refused(
            "a trait holds evidence that its labels do not support",
            "select public.persona_publish(%s, 'UTC', %s, %s, %s)", user, MAKER, VERSION, json.dumps([trait]),
        )  # fmt: skip

    # -- what did not change ---------------------------------------------------------------

    def test_a_search_with_no_words_is_kept_or_left_out_exactly_as_before(self):
        """Blank words: kept, it cannot be labelled. No keywords at all: left out. Neither
        changed in this step, and the stored searches all have words."""
        user = self.new_user()
        worded = self.search(user, "cordless drill", "2026-03-01T18:00:00Z")
        self.search(user, "  ", "2026-03-02T18:00:00Z")
        self.search(user, None, "2026-03-03T18:00:00Z")
        self.label(user, [worded])
        self.publish(user)
        read = self.one("select public.persona_read_scoped(%s)", user)
        self.assertEqual([(s["type"], s["events"], s["last"]) for s in read["sources"]], [("searched", 2, "2026-03-02")])

    def test_the_new_functions_run_for_the_pipeline_and_for_no_signed_in_user_or_visitor(self):
        self.db.execute("reset role")
        for function in ("persona_purchases(uuid)", "persona_words(uuid)", "persona_bought(uuid, text)",
                         "traits_compute_buying(uuid, text)"):  # fmt: skip
            may = [
                self.one("select has_function_privilege(%s, %s, 'execute')", role, f"public.{function}")
                for role in ("service_role", "authenticated", "anon")
            ]
            self.assertEqual(may, [True, False, False], function)

    def test_a_persona_made_from_searches_alone_still_gets_its_behaviour_traits(self):
        user = self.new_user()
        ids = [self.search(user, f"search {n}", f"2026-03-{1 + n % 20:02d}T10:00:00Z") for n in range(25)]
        self.label(user, ids)
        reply = self.publish(user)
        self.assertEqual((reply["searches"], reply["purchases"], reply["orders"]), (25, 0, 0))
        made = {name for name, trait in self.traits(user).items() if trait["maker"] == "sql:behaviour_v1"}
        self.assertEqual(reply["counted"], len(made))
        self.assertIn("search_cadence", made)
        self.assertEqual({t["maker"] for t in self.traits(user).values()}, {"sql:behaviour_v1"})


if __name__ == "__main__":
    if not DSN:
        sys.exit("Set PERSONA_SQL_TEST_DSN to a throwaway Postgres server. See the top of test_app_door.py.")
    unittest.main()
