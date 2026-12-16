"""Step AI: the DoorDash and Uber parsers. Every reply here is made up: no account's data."""

import json
import unittest
from pathlib import Path

from persona.extract import item_key
from persona.sites import doordash, line_key, uber, utc_iso

SCHEMAS = Path(doordash.__file__).parent / "schemas"

# What the events table and ingest_events take (supabase/migrations).
EVENT_TYPES = {"viewed", "searched", "saved", "purchased", "returned", "reviewed", "booked"}
EVENT_COLUMNS = {
    "collector", "type", "occurred_at", "item_ref", "merchant", "category", "amount", "currency",
    "payload", "raw_ref",
}  # fmt: skip
EXTRACTOR_KEYS = {"collector", "type", "occurred_at", "item_ref", "payload", "raw_ref"}


def money(unit, shown):
    return {"unitAmount": unit, "displayString": shown}


def order(order_id="order-1", **changes):
    node = {
        "orderUuid": order_id,
        "createdAt": "2026-03-04T19:30:15.000Z",
        "store": {"name": "Made Up Noodles"},
        "totalCharged": money(2350, "$23.50"),
        "orderItems": [
            {"name": "Pad Thai", "quantity": 2, "price": money(900, "$9.00")},
            {"name": "Spring Rolls", "quantity": 1, "price": "$5.50"},
        ],
    }
    node.update(changes)
    return node


def orders_reply(*nodes):
    return {"data": {"getConsumerOrdersWithDetails": list(nodes)}}


def trip_reply(**changes):
    trip = {
        "uuid": "trip-1",
        "status": "COMPLETED",
        "beginTripTime": "Tue Sep 08 2026 02:09:32 GMT+0000 (Coordinated Universal Time)",
        "dropoffTime": "Tue Sep 08 2026 02:44:32 GMT+0000 (Coordinated Universal Time)",
        "waypoints": ["1 Made Up Street", "2 Invented Avenue"],
        "driver": "Nobody Real",
        "fare": "$18.42",
        "vehicleDisplayName": "UberX",
        "isSurgeTrip": False,
    }
    trip.update(changes)
    receipt = {"distance": "10.5", "distanceLabel": "miles", "duration": "35 minutes", "vehicleType": "UberX"}
    return {"data": {"getTrip": {"trip": trip, "receipt": receipt}}}


def receipt_reply(*lines):
    html = "".join(
        f'<span data-testid="fare_line_item_label_{slug}" class="n">{label}</span>'
        f'<td><span data-testid="fare_line_item_amount_{slug}" class="a">{amount}</span></td>'
        for slug, label, amount in lines
    )
    return {"data": {"getReceipt": {"receiptData": f"<html><body>{html}</body></html>"}}}


class SharedTest(unittest.TestCase):
    def test_a_time_is_read_as_utc_or_not_at_all(self):
        self.assertEqual(utc_iso("2026-03-04T19:30:15.000Z"), "2026-03-04T19:30:15Z")
        self.assertEqual(utc_iso("2026-03-04T19:30:15-08:00"), "2026-03-05T03:30:15Z")
        self.assertEqual(utc_iso("2026-03-04T19:30:15"), "2026-03-04T19:30:15Z")  # no zone: UTC
        self.assertEqual(
            utc_iso("Tue Sep 08 2026 02:09:32 GMT+0200 (Central European Summer Time)"),
            "2026-09-08T00:09:32Z",
        )
        for bad in (None, "", "yesterday", "2026-13-40T00:00:00Z", "Tue Foo 08 2026 02:09:32 GMT+0000", 7):
            self.assertIsNone(utc_iso(bad), bad)

    def test_a_line_key_follows_the_extractors_rule(self):
        self.assertEqual(line_key("order-1", "Pad Thai"), item_key("order-1", "Pad Thai"))
        self.assertEqual(line_key("order-1", "PAD THAI"), line_key("order-1", "pad thai"))

    def test_the_schema_files_are_the_three_streams(self):
        scopes = {json.loads(path.read_text(encoding="utf-8"))["scope"] for path in SCHEMAS.glob("*.json")}
        self.assertEqual(scopes, {"doordash.orders", "uber.trips", "uber.receipts"})


class DoorDashTest(unittest.TestCase):
    def test_an_order_with_lines_gives_one_event_a_line(self):
        events = doordash.events(orders_reply(order()))
        self.assertEqual(len(events), 2)
        first, second = events
        self.assertEqual(
            first,
            {
                "collector": "session",
                "type": "purchased",
                "occurred_at": "2026-03-04T19:30:15Z",
                "item_ref": line_key("order-1", "Pad Thai"),
                "merchant": "Made Up Noodles",
                "amount": 18.0,  # two at $9.00
                "payload": {"name": "Pad Thai", "quantity": 2, "price": "$9.00"},
                "raw_ref": "order-1",
            },
        )
        self.assertEqual(second["payload"], {"name": "Spring Rolls", "quantity": 1, "price": "$5.50"})
        self.assertEqual(second["amount"], 5.5)

    def test_events_have_the_extractors_shape_and_fit_the_table(self):
        events = doordash.events(orders_reply(order())) + [uber.event("trip-1", trip_reply())]
        for event in events:
            self.assertLessEqual(EXTRACTOR_KEYS, set(event))
            self.assertLessEqual(set(event), EVENT_COLUMNS)
            self.assertIn(event["type"], EVENT_TYPES)
            self.assertEqual(event["collector"], "session")
            self.assertRegex(event["occurred_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
            json.dumps(event)  # it can be sent

    def test_an_order_without_lines_is_one_event_named_after_the_restaurant(self):
        node = order()
        del node["orderItems"]
        (event,) = doordash.events(orders_reply(node))
        self.assertEqual(event["item_ref"], "order-1")
        self.assertEqual(event["payload"], {"name": "Made Up Noodles", "quantity": 1, "price": "$23.50"})
        self.assertEqual(event["amount"], 23.5)

    def test_what_cannot_be_read_or_was_not_bought_is_left_out(self):
        reply = orders_reply(
            order("no-time", createdAt="soon"),
            order("cancelled", deliveryStatus="Cancelled"),
            order("", store={"name": "No Id"}),
            order("kept", orderItems=[{"name": "Tea"}, {"name": ""}, "junk", {"name": "Tea", "quantity": 0}]),
            order("kept"),  # the same order a second time, as a scrolled page repeats it
        )
        events = doordash.events(reply)
        self.assertEqual([event["raw_ref"] for event in events], ["kept", "kept"])
        self.assertEqual(
            [event["item_ref"] for event in events],
            [line_key("kept", "Tea"), line_key("kept", "Tea") + ":2"],
        )
        self.assertEqual([event["payload"]["quantity"] for event in events], [1, 1])
        self.assertEqual([event["payload"]["price"] for event in events], [None, None])

    def test_the_order_list_is_found_wherever_the_reply_keeps_it(self):
        moved = {"data": {"consumer": {"history": {"orders": [None, order("deep")]}}}}
        self.assertEqual([node["orderUuid"] for node in doordash.find_orders(moved)], ["deep"])
        self.assertEqual([node["orderUuid"] for node in doordash.find_orders([order("bare")])], ["bare"])
        for nothing in (None, "text", 7, {}, [], {"data": None}, {"data": {"orders": []}}, {"errors": [{}]}):
            self.assertEqual(doordash.events(nothing), [], nothing)

    def test_money_is_whole_cents_or_nothing(self):
        self.assertEqual(doordash.cents(money(1234, "$12.34")), 1234)
        self.assertEqual(doordash.cents({"displayString": "$1,234.50"}), 123450)
        self.assertEqual(doordash.cents("$12.34"), 1234)
        self.assertEqual(doordash.cents(999), 999)
        for bad in (None, "", "about $12", "12", True, {}, float("nan")):
            self.assertIsNone(doordash.cents(bad), bad)


class UberTest(unittest.TestCase):
    def test_trip_ids_come_from_the_list_in_its_order(self):
        reply = {
            "data": {
                "activities": {
                    "past": {
                        "activities": [
                            {"uuid": "aaa-111", "title": "Somewhere"},
                            {"buttons": [{"url": "https://riders.uber.com/trips/bbb-222?x=1"}]},
                            {"title": "no id"},
                            {"uuid": "aaa-111"},
                        ],
                        "nextPageToken": "next",
                    }
                }
            }
        }
        self.assertEqual(uber.trip_ids(reply), (["aaa-111", "bbb-222"], "next"))
        self.assertEqual(uber.trip_ids({"data": None}), ([], None))

    def test_a_trip_is_one_booked_event_with_no_address_and_no_driver(self):
        event = uber.event("trip-1", trip_reply())
        self.assertEqual(
            event,
            {
                "collector": "session",
                "type": "booked",
                "occurred_at": "2026-09-08T02:09:32Z",
                "item_ref": "trip-1",
                "merchant": "Uber",
                "amount": 18.42,
                "currency": "USD",
                "payload": {"name": "UberX", "quantity": 1, "price": "$18.42", "status": "COMPLETED"},
                "raw_ref": "trip-1",
            },
        )
        written = json.dumps(event)
        for private in ("Made Up Street", "Invented Avenue", "Nobody Real"):
            self.assertNotIn(private, written)
        # The stream record keeps them, for a caller that is allowed them.
        record = uber.trip_record("trip-1", trip_reply())
        self.assertEqual(record["pickup_address"], "1 Made Up Street")
        self.assertEqual(record["dropoff_address"], "2 Invented Avenue")
        self.assertEqual(record["duration_seconds"], 35 * 60)
        self.assertAlmostEqual(record["distance_meters"], 10.5 * 1609.344)

    def test_the_receipts_total_is_the_fare_when_there_is_one(self):
        receipt = receipt_reply(
            ("trip_fare", "Trip fare", "CHF21.31"),
            ("promotion", "Promotion", "-CHF2.00"),
            ("fare_total", "Total", "€20.10"),
        )
        record = uber.receipt_record("trip-1", receipt)
        self.assertEqual(record["fare_total_cents"], 2010)
        self.assertEqual(record["currency"], "EUR")
        self.assertEqual(
            record["fare_breakdown"],
            [{"label": "Trip fare", "amount_cents": 2131}, {"label": "Promotion", "amount_cents": -200}],
        )
        event = uber.event("trip-1", trip_reply(), receipt)
        self.assertEqual((event["amount"], event["currency"]), (20.1, "EUR"))
        self.assertEqual(event["payload"]["price"], "€20.10")
        self.assertIsNone(uber.receipt_record("trip-1", receipt_reply()))

    def test_no_event_without_a_trip_an_id_or_a_readable_start(self):
        self.assertIsNone(uber.event("trip-1", {"data": {"getTrip": None}}))
        self.assertIsNone(uber.event("trip-1", trip_reply(beginTripTime="earlier today")))
        self.assertIsNone(uber.event(" ", trip_reply()))
        for nothing in (None, "text", 7, [], {}):
            self.assertIsNone(uber.event("trip-1", nothing), nothing)
        unnamed = trip_reply(vehicleDisplayName=None)
        unnamed["data"]["getTrip"]["receipt"] = None
        self.assertEqual(uber.event("trip-1", unnamed)["payload"]["name"], "Uber trip")


if __name__ == "__main__":
    unittest.main()
