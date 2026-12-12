"""Step 8a: the Amazon export collector. Every row here is made up."""

import contextlib
import csv
import importlib.util
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from persona.collectors.amazon_export import (
    ALLOWED_COLUMNS,
    SKIP_BAD_FIRST_SEARCH_TIME,
    SKIP_EMPTY_QUERY_ID,
    SKIP_REPEATED_QUERY_ID,
    build_events,
    missing_headers,
)
from persona.config import Config

SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "import_amazon_searches.py"
_spec = importlib.util.spec_from_file_location("import_amazon_searches", SCRIPT_PATH)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

USER = "11111111-2222-4333-8444-555555555555"

# The 64 headers of the real file, from the brief.
ALL_HEADERS = [
    "Added Any Item (Y/N)", "All Department (APS) or Category",
    "Amazon Business Customer (Y/N)", "Amazon Fresh (Y/N)", "Amazon Fresh Customer (Y/N)",
    "App Version", "Application / Browser Name", "Application Name", "Browse Node",
    "Clicked Any Item (Y/N)", "Country Code", "Customer IP", "Department", "Department Count",
    "Device Category", "Device Model", "Device Type ID", "First Added Item",
    "First Browse Node", "First Consumed Item (Subscription)", "First Purchased Item",
    "First Search Domain", "First Search Query String", "First Search Time (GMT)",
    "Free Units Ordered", "Highest Number of Shopping Refinements",
    "Is First Search From External Ad", "Is From External Link (Y/N)", "Item Borrowed (Y/N)",
    "Items Borrowed", "Items Consumed (Subscription)", "Keywords", "Language of Preference",
    "Last Browse Node", "Last Department", "Last search Time (GMT)", "Maximum Purchase Price",
    "Music Subscriber (Y/N)", "Next Query Group via Click", "Number of Clicked Items",
    "Number of Free Items Ordered", "Number of Items Added to Cart", "Number of Items Ordered",
    "Number of Paid Items Ordered", "Number of Shopping Refinements", "Operating System Name",
    "Operating System Version", "Paid Purchase (Y/N)", "Paid Units Ordered",
    "Prime Customer (Y/N)", "Purchased Any Item (Y/N)", "Query Abandoned (Y/N)", "Query ID",
    "Query Reformulated (Y/N)", "Search From External Site (Y/N)", "Search Method",
    "Search Type (Keyword,Visual,Browse)", "Server", "Session ID", "Shopping Refinement",
    "Shopping Refinement Pickers", "Site Variant", "Units Ordered", "User Agent Info Family",
]  # fmt: skip


def made_up_row(number: int = 1, **changes: str) -> dict[str, str]:
    """One made-up row holding the 18 allow-listed columns."""
    row = {
        "Query ID": f"madeup-query-{number}",
        "First Search Time (GMT)": "2026-01-02T03:04:05Z",
        "Department": "Made Up Department",
        "Keywords": f"madeup keyword {number}",
        "Search Type (Keyword,Visual,Browse)": "Keyword",
        "First Search Domain": "www.shop.example",
        "Last search Time (GMT)": "2026-01-02T03:09:00Z",
        "Clicked Any Item (Y/N)": "Yes",
        "Added Any Item (Y/N)": "yes",
        "Purchased Any Item (Y/N)": "NO",
        "Query Reformulated (Y/N)": "No",
        "Query Abandoned (Y/N)": "no",
        "Number of Clicked Items": "3",
        "Number of Items Added to Cart": "1",
        "Number of Items Ordered": "0",
        "Maximum Purchase Price": "19.99",
        "First Added Item": f"MADEUPITEM{number}",
        "First Purchased Item": "Not Applicable",
    }
    row.update(changes)
    return row


def write_csv(folder: str, rows: list[dict[str, str]], headers: list[str] | None = None) -> Path:
    """Write made-up rows the way the export does: UTF-8 with a byte-order mark."""
    path = Path(folder) / "made-up.csv"
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers or list(rows[0]), restval="")
        writer.writeheader()
        writer.writerows(rows)
    return path


def run_script(*arguments: str) -> tuple[int, str]:
    """Run the script's main and return (exit code, everything it printed)."""
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
        code = script.main(list(arguments))
    return code, printed.getvalue()


class BuildEventsTest(unittest.TestCase):
    def test_a_row_becomes_the_event_field_for_field(self):
        events, skipped = build_events([made_up_row()])
        self.assertEqual(
            events,
            [
                {
                    "collector": "export",
                    "type": "searched",
                    "occurred_at": "2026-01-02T03:04:05Z",
                    "item_ref": "query:madeup-query-1",
                    "merchant": "Amazon",
                    "category": "Made Up Department",
                    "amount": None,
                    "currency": None,
                    "raw_ref": None,
                    "payload": {
                        "keywords": "madeup keyword 1",
                        "search_type": "Keyword",
                        "search_domain": "www.shop.example",
                        "last_search_at": "2026-01-02T03:09:00Z",
                        "clicked": True,
                        "added_to_cart": True,
                        "purchased": False,
                        "reformulated": False,
                        "abandoned": False,
                        "clicked_items": 3,
                        "cart_items": 1,
                        "ordered_items": 0,
                        "max_purchase_price": 19.99,
                        "first_added_item": "MADEUPITEM1",
                        "first_purchased_item": None,
                    },
                }
            ],
        )
        self.assertEqual(sum(skipped.values()), 0)

    def test_no_column_outside_the_allow_list_reaches_an_event(self):
        self.assertEqual(len(ALL_HEADERS), 64)
        self.assertEqual(len(set(ALL_HEADERS)), 64)
        self.assertEqual(len(ALLOWED_COLUMNS), 18)
        self.assertEqual(missing_headers(ALL_HEADERS), [])
        others = [name for name in ALL_HEADERS if name not in ALLOWED_COLUMNS]
        self.assertEqual(len(others), 46)

        row = made_up_row()
        row.update({name: f"MARKER-{index}-LEAK" for index, name in enumerate(others)})
        with tempfile.TemporaryDirectory() as folder:
            headers, rows = script.read_export(write_csv(folder, [row], ALL_HEADERS))
        self.assertEqual(headers, ALL_HEADERS)
        self.assertIn("MARKER-0-LEAK", rows[0].values())  # the markers are in the file

        events, _ = build_events(rows)
        self.assertEqual(len(events), 1)
        self.assertNotIn("MARKER", json.dumps(events))
        self.assertEqual(len(events[0]["payload"]), 15)

    def test_not_applicable_empty_and_odd_values_become_null(self):
        row = made_up_row(
            **{
                "Department": "not applicable",
                "First Added Item": "",
                "First Purchased Item": "NOT APPLICABLE",
                "Last search Time (GMT)": "02/01/2026 03:09",
                "Clicked Any Item (Y/N)": "maybe",
                "Added Any Item (Y/N)": "",
                "Number of Clicked Items": "3.5",
                "Number of Items Added to Cart": "-1",
                "Number of Items Ordered": "Not Applicable",
                "Maximum Purchase Price": "$19.99",
            }
        )
        events, _ = build_events([row])
        event = events[0]
        self.assertIsNone(event["category"])
        for key in (
            "first_added_item", "first_purchased_item", "last_search_at", "clicked",
            "added_to_cart", "clicked_items", "cart_items", "ordered_items", "max_purchase_price",
        ):  # fmt: skip
            self.assertIsNone(event["payload"][key], key)
        self.assertEqual(len(event["payload"]), 15)

    def test_the_three_skip_reasons_are_counted_and_build_no_event(self):
        rows = [
            made_up_row(1),
            made_up_row(2, **{"Query ID": ""}),
            made_up_row(3, **{"First Search Time (GMT)": "2026-01-02 03:04:05"}),
            made_up_row(4, **{"First Search Time (GMT)": "2026-13-45T03:04:05Z"}),
            made_up_row(1, **{"Keywords": "madeup repeat"}),
        ]
        events, skipped = build_events(rows)
        self.assertEqual([event["item_ref"] for event in events], ["query:madeup-query-1"])
        self.assertEqual(
            skipped,
            {SKIP_EMPTY_QUERY_ID: 1, SKIP_BAD_FIRST_SEARCH_TIME: 2, SKIP_REPEATED_QUERY_ID: 1},
        )
        self.assertNotIn("madeup repeat", json.dumps(events))

    def test_a_bad_row_does_not_hide_a_later_good_row_with_the_same_query_id(self):
        bad = {"First Search Time (GMT)": "2026-01-02 03:04:05", "Keywords": "madeup bad row"}
        rows = [made_up_row(1, **bad), made_up_row(1, **{"Keywords": "madeup good row"})]
        events, skipped = build_events(rows)
        self.assertEqual([event["item_ref"] for event in events], ["query:madeup-query-1"])
        self.assertEqual(events[0]["payload"]["keywords"], "madeup good row")
        self.assertEqual(
            skipped,
            {SKIP_EMPTY_QUERY_ID: 0, SKIP_BAD_FIRST_SEARCH_TIME: 1, SKIP_REPEATED_QUERY_ID: 0},
        )
        self.assertNotIn("madeup bad row", json.dumps(events))

    def test_a_repeat_of_a_good_row_is_still_skipped_as_repeated(self):
        bad = {"First Search Time (GMT)": "not a time"}
        rows = [
            made_up_row(1, **bad),
            made_up_row(1, **{"Keywords": "madeup first good"}),
            made_up_row(1, **{"Keywords": "madeup repeat"}),
            made_up_row(1, **bad),  # a bad row after the good one is counted as a bad row
            made_up_row(1, **{"Keywords": "madeup repeat"}),
            made_up_row(2, **bad),
            made_up_row(2, **bad),
        ]
        events, skipped = build_events(rows)
        self.assertEqual([event["payload"]["keywords"] for event in events], ["madeup first good"])
        self.assertEqual(
            skipped,
            {SKIP_EMPTY_QUERY_ID: 0, SKIP_BAD_FIRST_SEARCH_TIME: 4, SKIP_REPEATED_QUERY_ID: 2},
        )


class ScriptTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def test_a_missing_allow_listed_header_stops_with_an_error_that_names_it(self):
        row = made_up_row()
        del row["Keywords"]
        del row["Maximum Purchase Price"]
        self.assertEqual(missing_headers(row), ["Keywords", "Maximum Purchase Price"])
        code, printed = run_script("--file", str(write_csv(self.folder, [row])), "--user", USER)
        self.assertEqual(code, 1)
        self.assertIn("Keywords", printed)
        self.assertIn("Maximum Purchase Price", printed)
        self.assertNotIn("rows read", printed)
        self.assertNotIn("madeup", printed.lower())

    def test_the_dry_run_prints_counts_and_no_value_from_a_row(self):
        rows = [
            made_up_row(1),
            made_up_row(2),
            made_up_row(2),
            made_up_row(3, **{"Query ID": ""}),
            made_up_row(4, **{"First Search Time (GMT)": "madeup time"}),
        ]
        path = write_csv(self.folder, rows)
        with mock.patch("persona.ingest.send") as send:
            code, printed = run_script("--file", str(path), "--user", USER)
        send.assert_not_called()
        self.assertEqual(code, 0)
        self.assertIn("rows read: 5", printed)
        self.assertIn("events built: 2", printed)
        self.assertIn("rows skipped: 3", printed)
        for reason in (SKIP_EMPTY_QUERY_ID, SKIP_BAD_FIRST_SEARCH_TIME, SKIP_REPEATED_QUERY_ID):
            self.assertIn(f"{reason}: 1", printed)
        self.assertIn("columns used: 18 of 18", printed)
        lowered = printed.lower()
        for value in ("madeup", "made up department", "shop.example", "2026-01-02", "19.99"):
            self.assertNotIn(value, lowered)

    def test_the_zip_gives_the_same_events_as_the_bare_csv(self):
        csv_path = write_csv(self.folder, [made_up_row(1), made_up_row(2)])
        zip_path = Path(self.folder) / "made-up.zip"
        with zipfile.ZipFile(zip_path, "w") as archive:
            archive.writestr("Your Shopping Search/Search Queries.csv", csv_path.read_bytes())
            archive.writestr("Your Shopping Search/Other.csv", "a,b\n1,2\n")
        before = sorted(p.name for p in Path(self.folder).iterdir())

        from_csv = build_events(script.read_export(csv_path)[1])
        from_zip = build_events(script.read_export(zip_path)[1])
        self.assertEqual(len(from_csv[0]), 2)
        self.assertEqual(from_zip, from_csv)
        # Nothing was extracted beside the zip.
        self.assertEqual(sorted(p.name for p in Path(self.folder).iterdir()), before)

    def test_1001_rows_are_sent_as_three_batches(self):
        path = write_csv(self.folder, [made_up_row(n) for n in range(1001)])
        bodies: list[dict] = []

        def fake_send(url, token, body):
            bodies.append(body)
            count = len(body["events"])
            return 200, json.dumps({"received": count, "inserted": count, "duplicates": 0})

        config = Config(
            tinfoil_api_key="dummy-tinfoil",
            kernel_api_key="dummy-kernel",
            ingest_url="https://ingest.invalid",
            ingest_token="dummy-ingest-token",
        )
        with (
            mock.patch("persona.ingest.send", fake_send),
            mock.patch.object(script, "load_config", lambda: config),
        ):
            code, printed = run_script("--file", str(path), "--user", USER, "--send")

        self.assertEqual(code, 0)
        self.assertEqual([len(body["events"]) for body in bodies], [500, 500, 1])
        self.assertEqual({body["site"] for body in bodies}, {"amazon"})
        self.assertEqual({body["user_id"] for body in bodies}, {USER})
        run_ids = {body["run_id"] for body in bodies}
        self.assertEqual(len(run_ids), 1)
        self.assertIn(f"Run id: {run_ids.pop()}", printed)
        self.assertEqual(printed.count("status 200"), 3)
        self.assertIn("Totals: received 1001, inserted 1001, duplicates 0", printed)
        self.assertNotIn("dummy-ingest-token", printed)
        self.assertNotIn("madeup", printed.lower())

    def test_a_status_other_than_200_stops_the_script(self):
        path = write_csv(self.folder, [made_up_row(n) for n in range(501)])
        send = mock.Mock(return_value=(400, '{"error": "refused"}'))
        config = Config(
            tinfoil_api_key="t", kernel_api_key="k", ingest_url="https://ingest.invalid", ingest_token="i"
        )
        with (
            mock.patch("persona.ingest.send", send),
            mock.patch.object(script, "load_config", lambda: config),
        ):
            code, printed = run_script("--file", str(path), "--user", USER, "--send")
        self.assertEqual(code, 1)
        self.assertEqual(send.call_count, 1)
        self.assertIn("400", printed)
        self.assertIn("refused", printed)
        self.assertNotIn("Totals", printed)


if __name__ == "__main__":
    unittest.main()
