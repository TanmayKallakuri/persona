import tempfile
import unittest
from pathlib import Path

from persona.spend import SpendCapReached, SpendGuard


class SpendGuardTest(unittest.TestCase):
    def test_blocks_a_call_once_the_cap_is_reached(self):
        with tempfile.TemporaryDirectory() as folder:
            guard = SpendGuard(cap_usd=1.00, path=Path(folder) / "spend.json")
            # 1,000,000 input tokens of DeepSeek V4.1 Flash cost $0.60: under the cap.
            guard.record("deepseek-v4-1-flash", 1_000_000, 0)
            guard.check()
            # Another 1,000,000 brings the day to $1.20: over the cap.
            guard.record("deepseek-v4-1-flash", 1_000_000, 0)

            calls = []
            with self.assertRaises(SpendCapReached):
                guard.call("deepseek-v4-1-flash", lambda: calls.append("called"))
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
