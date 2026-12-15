import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from persona.models import Model
from persona.spend import SPEND_FILE, SPEND_PATH, SpendCapReached, SpendFileError, SpendGuard, spend_path

FLASH = Model("deepseek-v4-1-flash", "tinfoil", 0.60, 1.45)


class SpendGuardTest(unittest.TestCase):
    def test_blocks_a_call_once_the_cap_is_reached(self):
        with tempfile.TemporaryDirectory() as folder:
            guard = SpendGuard(cap_usd=1.00, path=Path(folder) / "spend.json")
            # 1,000,000 input tokens at $0.60 per million cost $0.60: under the cap.
            guard.record(FLASH, 1_000_000, 0)
            guard.check()
            # Another 1,000,000 brings the day to $1.20: over the cap.
            guard.record(FLASH, 1_000_000, 0)

            calls = []
            with self.assertRaises(SpendCapReached):
                guard.call(FLASH, lambda: calls.append("called"))
            self.assertEqual(calls, [])

    def test_the_file_is_the_repo_folders_unless_the_host_names_another(self):
        self.assertEqual(spend_path({}), SPEND_PATH)
        self.assertEqual(spend_path({SPEND_FILE: "   "}), SPEND_PATH)
        self.assertEqual(spend_path({SPEND_FILE: " /state/spend.json "}), Path("/state/spend.json"))
        with mock.patch.dict(os.environ, {SPEND_FILE: ""}):
            self.assertEqual(SpendGuard().path, SPEND_PATH)

    def test_a_guard_made_with_no_path_keeps_its_total_in_the_named_file(self):
        with tempfile.TemporaryDirectory() as folder:
            named = Path(folder) / "kept" / "spend.json"
            named.parent.mkdir()
            with mock.patch.dict(os.environ, {SPEND_FILE: str(named)}):
                first = SpendGuard(cap_usd=1.00)  # as every script makes it
                first.record(FLASH, 1_000_000, 0)
                # Another process, later the same day: it starts from what the first kept.
                second = SpendGuard(cap_usd=1.00)
                self.assertEqual(second.path, named)
                self.assertAlmostEqual(second.total_today(), 0.60)
                second.record(FLASH, 1_000_000, 0)
                with self.assertRaises(SpendCapReached):
                    SpendGuard(cap_usd=1.00).check()
            # A path given in code still wins over the name.
            with mock.patch.dict(os.environ, {SPEND_FILE: str(named)}):
                other = SpendGuard(cap_usd=1.00, path=Path(folder) / "other.json")
                self.assertEqual(other.total_today(), 0.0)

    def test_a_missing_folder_stops_the_call_before_it_is_made(self):
        with tempfile.TemporaryDirectory() as folder:
            guard = SpendGuard(cap_usd=1.00, path=Path(folder) / "not-mounted" / "spend.json")
            calls = []
            with self.assertRaises(SpendFileError) as caught:
                guard.call(FLASH, lambda: calls.append("called"))
            self.assertEqual(calls, [])
            self.assertIn("is missing", str(caught.exception))
            # A folder that is there and holds no file yet is a day with nothing spent.
            self.assertEqual(SpendGuard(cap_usd=1.00, path=Path(folder) / "spend.json").total_today(), 0.0)


if __name__ == "__main__":
    unittest.main()
