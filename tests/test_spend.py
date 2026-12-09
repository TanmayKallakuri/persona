import tempfile
import unittest
from pathlib import Path

from persona.models import Model
from persona.spend import SpendCapReached, SpendGuard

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


if __name__ == "__main__":
    unittest.main()
