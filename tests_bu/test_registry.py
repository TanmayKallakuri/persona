"""Runs in the worker environment (.venv-bu): python -m unittest discover -s tests_bu"""

import os

os.environ["ANONYMIZED_TELEMETRY"] = "false"
os.environ["BROWSER_USE_CLOUD_SYNC"] = "false"
os.environ["BROWSER_USE_VERSION_CHECK"] = "false"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"

import sys  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from worker.tools import KEEP_ACTIONS, GuardedTools, RunState  # noqa: E402


class RegistryTest(unittest.TestCase):
    def test_the_action_registry_holds_exactly_the_keep_list(self):
        tools = GuardedTools(RunState(site_host="shop.example.com"), llm=None)
        self.assertEqual(sorted(tools.registry.registry.actions), sorted(KEEP_ACTIONS))
        self.assertEqual(
            sorted(KEEP_ACTIONS),
            ["click", "done", "extract", "find_text", "go_back", "navigate", "scroll", "wait"],
        )


if __name__ == "__main__":
    unittest.main()
