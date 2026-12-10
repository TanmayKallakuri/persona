"""Step C1: a reply that fails the reply schema gets a trace row, and the agent's system
prompt is our own. Runs in the worker environment (.venv-bu):
python -m unittest discover -s tests_bu

The replies come from a persona.gateway.Gateway given a made-up caller function. No
browser, no model and no network beyond 127.0.0.1.
"""

import os

os.environ["ANONYMIZED_TELEMETRY"] = "false"
os.environ["BROWSER_USE_CLOUD_SYNC"] = "false"
os.environ["BROWSER_USE_VERSION_CHECK"] = "false"
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
os.environ["PERSONA_LLM_TIMEOUT_SECONDS"] = "90"

import asyncio  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import unittest  # noqa: E402
from pathlib import Path  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from unittest import mock  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from browser_use.llm.exceptions import ModelProviderError  # noqa: E402
from browser_use.llm.messages import UserMessage  # noqa: E402
from test_guarded_tools import HOME, HOST, assert_rows_coded  # noqa: E402

from persona.gateway import Gateway  # noqa: E402
from persona.models import build_models  # noqa: E402
from persona.spend import SpendGuard  # noqa: E402
from worker.chat_model import GatewayChat  # noqa: E402
from worker.run import SYSTEM_PROMPT, build_agent  # noqa: E402
from worker.tools import KEEP_ACTIONS, RunState, record_invalid_reply  # noqa: E402

MODELS = {
    "private_only_roles": [],
    "providers": {"tinfoil": {"private": True, "api_key_setting": "tinfoil_api_key"}},
    "models": {
        "model-a": {"provider": "tinfoil", "input_usd_per_million": 1.0, "output_usd_per_million": 2.0},
    },
    "roles": {
        "main": "model-a", "site_mapper": "model-a", "account_reader": "model-a",
        "extractor": "model-a",
    },
}  # fmt: skip
CDP_URL = "ws://127.0.0.1:9/devtools/browser/made-up"


def reply_with(action: dict) -> str:
    return json.dumps(
        {
            "evaluation_previous_goal": "made up",
            "memory": "made up",
            "next_goal": "made up",
            "action": [action],
        }
    )


class WorkerAgentTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        # Whatever Browser Use writes when an agent is built goes to the temporary folder.
        for patch in (
            mock.patch.object(tempfile, "tempdir", str(self.folder)),
            mock.patch.dict(os.environ, {"BROWSER_USE_CONFIG_DIR": str(self.folder / "config")}),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.state = RunState(site_host=HOST, last_url=f"{HOME}account")
        self.addCleanup(lambda: assert_rows_coded(self, self.state.trace))
        self.reply = ""

    def made_up_model(self, model_id, messages, schema, schema_name):
        return SimpleNamespace(
            usage=SimpleNamespace(prompt_tokens=11, completion_tokens=7),
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.reply))],
        )

    def ask(self, reply: str, with_callback: bool = True):
        """Serve one reply through a real gateway and return what ainvoke did with it."""
        self.reply = reply
        guard = SpendGuard(cap_usd=1.0, path=self.folder / "spend.json")
        models = build_models(MODELS, environ={})
        with Gateway(guard, models, "site_mapper", {"tinfoil": self.made_up_model}) as gateway:
            callback = (lambda text: record_invalid_reply(self.state, llm, text)) if with_callback else None
            llm = GatewayChat(gateway.address, gateway.token, on_invalid_reply=callback)
            agent = build_agent(llm, self.state, CDP_URL, "made-up-shop", HOME)
            return asyncio.run(llm.ainvoke([UserMessage(content="made up")], agent.AgentOutput))

    def test_the_agent_has_our_system_prompt_exactly(self):
        llm = GatewayChat("http://127.0.0.1:9", "made-up-token")
        agent = build_agent(llm, self.state, CDP_URL, "made-up-shop", HOME)
        self.assertEqual(agent._message_manager.system_prompt.content, SYSTEM_PROMPT)
        self.assertLess(len(SYSTEM_PROMPT), 3000)
        self.assertNotIn("solved automatically", SYSTEM_PROMPT)
        self.assertEqual(sorted(agent.tools.registry.registry.actions), sorted(KEEP_ACTIONS))
        self.assertEqual(self.state.trace, [])

    def test_a_reply_that_names_a_removed_action_writes_one_refused_row(self):
        with self.assertRaises(ModelProviderError):
            self.ask(reply_with({"find_text": {"text": "made up"}}))
        self.assertEqual(
            self.state.trace,
            [
                {
                    "step": 1,
                    "tool": "find_text",
                    "args_redacted": {},
                    "url": f"{HOME}account",
                    "allowed": False,
                    "reason_code": "action_not_available",
                    "latency_ms": 0,
                    "tokens_in": 11,
                    "tokens_out": 7,
                }
            ],
        )
        # It does not count toward the refusals in a row that end a run.
        self.assertEqual(self.state.refused_in_a_row, 0)
        self.assertEqual(self.state.failed, "")

    def test_a_reply_that_is_not_json_writes_one_row_with_no_tool(self):
        with self.assertRaises(ModelProviderError):
            self.ask("I will open the account page next.")
        self.assertEqual(len(self.state.trace), 1)
        row = self.state.trace[0]
        self.assertEqual((row["tool"], row["reason_code"]), ("none", "reply_not_valid"))
        self.assertEqual((row["allowed"], row["args_redacted"]), (False, {}))
        self.assertEqual((row["tokens_in"], row["tokens_out"]), (11, 7))

    def test_other_replies_that_fail_the_schema(self):
        for reply, tool, code in (
            # A kept action with arguments of the wrong shape.
            (reply_with({"scroll": {"pages": "a long way"}}), "scroll", "reply_not_valid"),
            # A removed action inside a code fence.
            ("```json\n" + reply_with({"go_back": {}}) + "\n```", "go_back", "action_not_available"),
            # A name that is not 1 to 40 lower-case letters or underscores.
            (reply_with({"Find Text!": {}}), "none", "reply_not_valid"),
            (reply_with({"x" * 41: {}}), "none", "reply_not_valid"),
            ('{"action": "navigate"}', "none", "reply_not_valid"),
            ("[1, 2]", "none", "reply_not_valid"),
        ):
            before = len(self.state.trace)
            with self.assertRaises(ModelProviderError, msg=reply):
                self.ask(reply)
            self.assertEqual(len(self.state.trace), before + 1, reply)
            row = self.state.trace[-1]
            self.assertEqual((row["tool"], row["reason_code"]), (tool, code), reply)
            self.assertEqual(row["step"], before + 1)

    def test_a_valid_reply_writes_no_row_and_no_callback_still_raises(self):
        done = self.ask(reply_with({"scroll": {"down": True, "pages": 1}}))
        self.assertEqual(done.completion.action[0].model_dump(exclude_unset=True), {"scroll": {"down": True, "pages": 1.0}})
        self.assertEqual(self.state.trace, [])
        with self.assertRaises(ModelProviderError):
            self.ask(reply_with({"find_text": {"text": "made up"}}), with_callback=False)
        self.assertEqual(self.state.trace, [])


if __name__ == "__main__":
    unittest.main()
