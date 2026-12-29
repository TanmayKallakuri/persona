"""Step W: the files that put the pickup on Modal. Modal's client is not installed in
this environment, so the app file is read as text and the secret script is run with a
made-up tool."""

import ast
import importlib.util
import json
import os
import stat
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "deploy" / "modal_app.py"
SOURCE = APP.read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)

PASSWORD = "p@ss 'word\" $HOME \\ 9"
WINDOWS_ENV = (
    "﻿TINFOIL_API_KEY=tf-made-up\r\n"
    'KERNEL_API_KEY="k made up"\r\n'
    "# a comment\r\n"
    "INGEST_URL=https://backend.invalid/functions/v1/ingest\r\n"
    "INGEST_TOKEN=tok=with=equals\r\n"
    "DAILY_CAP_USD=5\r\n"
    "OTHER=left-out\r\n"
)


def constant(name: str):
    """A value set at the top of the file from literals, such as a tuple or 4 * 60 * 60."""
    for node in TREE.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            if any(isinstance(part, (ast.Name, ast.Call, ast.Attribute)) for part in ast.walk(node.value)):
                raise AssertionError(f"{name} is not made of literals only")
            return eval(compile(ast.Expression(node.value), str(APP), "eval"), {"__builtins__": {}})
    raise AssertionError(f"{name} is not set at the top of the file")


def function_keywords(name: str = "pickup") -> dict[str, ast.expr]:
    """The keyword arguments of the decorator on the function of that name."""
    for node in TREE.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            (decorator,) = node.decorator_list
            return {keyword.arg: keyword.value for keyword in decorator.keywords}
    raise AssertionError(f"no function named {name}")


class ModalAppTest(unittest.TestCase):
    def test_only_the_pipelines_own_code_goes_into_the_image(self):
        self.assertEqual(constant("FOLDERS"), ("persona", "scripts", "worker"))
        self.assertEqual(
            constant("FILES"),
            ("pyproject.toml", "README.md", "models.toml", "requirements-bu.txt", "requirements-bu.lock"),
        )
        for name in (*constant("FOLDERS"), *constant("FILES")):
            self.assertTrue((ROOT / name).exists(), name)
        # Every file or folder that is sent comes from those two lists: no path is written out.
        adds = [n for n in ast.walk(TREE) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") in ("add_local_dir", "add_local_file", "add_local_python_source")]
        self.assertEqual(len(adds), 2)
        for call in adds:
            self.assertEqual(ast.unparse(call.args[0]), "REPO / name")
            self.assertEqual({k.arg: ast.unparse(k.value) for k in call.keywords}.get("copy"), "True")
        for never in (".env", "app/", "supabase", "docs", "tests", "from_dotenv", "from_dict", "from_local_environ"):
            self.assertNotIn(never, SOURCE.split('"""', 2)[2], never)

    def test_no_secret_value_and_no_pipeline_import_is_in_the_file(self):
        imported = {
            (node.module if isinstance(node, ast.ImportFrom) else alias.name)
            for node in ast.walk(TREE)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        # persona.chat is imported inside the chat function, in the container only.
        self.assertEqual(imported, {"__future__", "subprocess", "sys", "pathlib", "modal", "persona.chat"})
        top = {
            (node.module if isinstance(node, ast.ImportFrom) else alias.name)
            for node in TREE.body
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        self.assertEqual(top, {"__future__", "subprocess", "sys", "pathlib", "modal"})
        self.assertNotIn("os.environ", SOURCE)
        self.assertNotIn("print(", SOURCE)
        keywords = function_keywords()
        # The pickup alone is given the real sites' logins, in a secret of their own.
        self.assertEqual(
            ast.unparse(keywords["secrets"]),
            "[modal.Secret.from_name(SECRET), modal.Secret.from_name(SITE_LOGINS)]",
        )
        self.assertEqual((constant("SECRET"), constant("SITE_LOGINS")), ("persona", "persona-logins-shops"))
        self.assertEqual(SOURCE.count("from_name(SITE_LOGINS)"), 1)

    def test_the_function_runs_alone_on_a_schedule_and_is_never_run_twice(self):
        keywords = function_keywords()
        self.assertEqual(ast.unparse(keywords["max_containers"]), "1")
        self.assertEqual(ast.unparse(keywords["retries"]), "0")
        # On its schedule only where the file is deployed: a run started by hand makes an
        # app of its own, and a second pickup there would take a dream and end with the run.
        self.assertEqual(
            ast.unparse(keywords["schedule"]), "modal.Period(minutes=EVERY_MINUTES) if DEPLOYING else None"
        )
        self.assertIn('DEPLOYING = not modal.is_local() or sys.argv[1:2] == ["deploy"]', SOURCE)
        schedules = [node for node in ast.walk(TREE) if isinstance(node, ast.keyword) and node.arg == "schedule"]
        self.assertEqual(len(schedules), 1)
        self.assertEqual(constant("EVERY_MINUTES"), 2)
        self.assertEqual(ast.unparse(keywords["timeout"]), "TIMEOUT_SECONDS")

    def test_a_calendar_read_is_started_by_hand_once_and_holds_only_the_keys(self):
        keywords = function_keywords("read_google_calendar")
        # No schedule, no second try, and nothing of the pickup's that it does not need.
        self.assertEqual(sorted(keywords), ["image", "retries", "secrets", "timeout"])
        self.assertEqual(ast.unparse(keywords["retries"]), "0")
        self.assertEqual(ast.unparse(keywords["secrets"]), "[modal.Secret.from_name(SECRET)]")
        self.assertEqual((ast.unparse(keywords["timeout"]), constant("READ_SECONDS")), ("READ_SECONDS", 600))
        # The user's id is one argument of the script, which checks it. No shell.
        self.assertIn('[sys.executable, f"{HOME}/scripts/read_google_calendar.py", "--user", user_id]', SOURCE)
        self.assertNotIn("shell=True", SOURCE)
        self.assertTrue((APP.parent.parent / "scripts" / "read_google_calendar.py").is_file())
        # Eight functions, one that runs where it is started, and no other: the pickup on its schedule, this
        # one, the mail, the banks, the import of a history with its start, the traits, the test ground and the chat.
        decorated = [node.name for node in TREE.body if isinstance(node, ast.FunctionDef) and node.decorator_list]
        self.assertEqual(
            decorated,
            ["pickup", "read_google_calendar", "read_mail", "sync_plaid", "store_history", "import_history",
             "make_traits", "compare_models", "chat"],
        )  # fmt: skip

    def test_a_history_file_goes_to_the_script_alone_and_is_stored_only_when_asked(self):
        keywords = function_keywords("store_history")
        self.assertEqual(sorted(keywords), ["image", "retries", "secrets", "timeout"])
        self.assertEqual(ast.unparse(keywords["retries"]), "0")
        self.assertEqual(ast.unparse(keywords["secrets"]), "[modal.Secret.from_name(SECRET)]")
        self.assertIn('"--source", source, "--user", user_id, "--file", "-"]', SOURCE)
        self.assertIn('asked + (["--send"] if send else []), cwd=HOME, input=data)', SOURCE)
        self.assertIn('source: str = "netflix", send: bool = False) -> None:', SOURCE)
        self.assertTrue((APP.parent.parent / "scripts" / "import_history.py").is_file())

    def test_a_real_sites_addresses_are_on_its_own_host_and_its_login_is_in_no_line(self):
        from persona.guards import host_of
        from persona.login_store import EnvLoginStore, login_variables
        from persona.mapping import SITES

        addresses = constant("SITE_ADDRESSES")
        real = ("bestbuy",)
        wanted = {login_variables(site)[field] for site in real for field in ("signin_url", "check_url")}
        self.assertEqual(set(addresses), wanted)
        hosts = {site: host_of(address) for site, address in SITES.items()}
        for site in real:
            names = login_variables(site)
            # No username and no password is in the file: a person puts them into the secret.
            self.assertNotIn(names["username"], SOURCE)
            self.assertNotIn(names["password"], SOURCE)
            # The sign-in address is on the site's own host, so the password is typed
            # there and the check address is opened in the same browser.
            self.assertEqual(host_of(addresses[names["signin_url"]]), hosts[site])
            self.assertEqual(host_of(addresses[names["check_url"]]), hosts[site])
            # With a made-up username and password the store takes the login as it stands.
            environ = {**addresses, names["username"]: "someone@example.com", names["password"]: "made-up"}
            login = EnvLoginStore(environ, hosts).get(site)
            self.assertEqual(login.check_url, addresses[names["check_url"]])
            # With neither, the addresses alone are no login.
            with self.assertRaises(Exception):
                EnvLoginStore(dict(addresses), hosts).get(site)

    def test_the_test_ground_runs_once_under_the_days_cap_and_takes_no_user(self):
        keywords = function_keywords("compare_models")
        self.assertEqual(sorted(keywords), ["env", "image", "max_containers", "retries", "secrets", "timeout", "volumes"])
        self.assertEqual(ast.unparse(keywords["retries"]), "0")
        self.assertEqual(ast.unparse(keywords["env"]), "{'PERSONA_SPEND_FILE': f'{STATE}/spend.json'}")
        self.assertEqual((ast.unparse(keywords["timeout"]), constant("COMPARE_SECONDS")), ("COMPARE_SECONDS", 7200))
        function = next(node for node in TREE.body if isinstance(node, ast.FunctionDef) and node.name == "compare_models")
        # No user id: it reads nobody's data. Each value is one argument of the script. No shell.
        self.assertEqual([argument.arg for argument in function.args.args], ["jobs", "models", "screen_sites", "ways"])
        self.assertIn('[sys.executable, "-u", f"{HOME}/scripts/compare_models.py", "--jobs", jobs]', SOURCE)
        self.assertTrue((APP.parent.parent / "scripts" / "compare_models.py").is_file())

    def test_the_chat_is_a_web_app_with_the_keys_and_a_spend_file_of_its_own(self):
        (function,) = [node for node in TREE.body if isinstance(node, ast.FunctionDef) and node.name == "chat"]
        placed, web = function.decorator_list
        self.assertEqual(ast.unparse(web), "modal.asgi_app()")  # no proxy, no label, no custom domain
        keywords = {keyword.arg: ast.unparse(keyword.value) for keyword in placed.keywords}
        self.assertEqual(keywords, {
            "image": "image", "secrets": "[modal.Secret.from_name(SECRET)]", "volumes": "{STATE: state}",
            "env": "{'PERSONA_CHAT_SPEND_FILE': f'{STATE}/chat-spend.json'}",
            "max_containers": "1", "scaledown_window": "CHAT_IDLE_SECONDS", "timeout": "CHAT_SECONDS",
        })  # fmt: skip
        self.assertEqual((constant("CHAT_IDLE_SECONDS"), constant("CHAT_SECONDS")), (300, 150))
        # It has no schedule and is given no site login: it signs in nowhere.
        self.assertNotIn("schedule", keywords)
        from persona.chat import CHAT_SPEND_FILE

        self.assertEqual(CHAT_SPEND_FILE, "PERSONA_CHAT_SPEND_FILE")
        self.assertEqual(ast.unparse(function.body[-1]), "return asgi_app(after=state.commit)")

    def test_one_start_has_time_for_the_one_piece_it_takes(self):
        from persona.pickup import DREAM_SECONDS, WELCOME_SECONDS

        self.assertGreater(constant("TIMEOUT_SECONDS"), max(DREAM_SECONDS, WELCOME_SECONDS) + 10 * 60)
        self.assertIn('"--max", "1"', SOURCE)

    def test_the_welcome_reads_its_login_from_the_secret_and_the_spend_total_is_on_the_volume(self):
        from persona.login_store import LOGINS_FROM
        from persona.spend import SPEND_FILE

        pairs = list(zip(function_keywords()["env"].keys, function_keywords()["env"].values))
        env = {ast.literal_eval(key): ast.unparse(value) for key, value in pairs if key is not None}
        self.assertEqual(env, {LOGINS_FROM: "'environment'", SPEND_FILE: "f'{STATE}/spend.json'"})
        # The one thing spread into it is the real sites' addresses.
        self.assertEqual([ast.unparse(value) for key, value in pairs if key is None], ["SITE_ADDRESSES"])
        self.assertEqual(ast.unparse(function_keywords()["volumes"]), "{STATE: state}")
        # The total is kept even when the pickup fails or raises.
        body = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "pickup").body
        attempt = body[0]
        self.assertIsInstance(attempt, ast.Try)
        self.assertEqual([ast.unparse(line) for line in attempt.finalbody], ["state.commit()"])

    def test_the_worker_environment_is_pinned_by_the_lock(self):
        self.assertIn("-r {HOME}/requirements-bu.txt -c {HOME}/requirements-bu.lock", SOURCE)
        self.assertIn("python -m venv {HOME}/.venv-bu", SOURCE)
        self.assertIn('python_version="3.13"', SOURCE)
        lock = (ROOT / "requirements-bu.lock").read_text(encoding="utf-8-sig")
        self.assertIn("browser-use==0.13.14", lock.lower().replace("_", "-"))


def load_secret_script():
    spec = importlib.util.spec_from_file_location("make_modal_secret", ROOT / "deploy" / "make_modal_secret.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SecretScriptTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.script = load_secret_script()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.env_file = self.folder / "persona.env"
        self.env_file.write_bytes(WINDOWS_ENV.encode("utf-8"))
        self.tool = self.folder / "modal"
        self.tool.write_text("", encoding="utf-8")
        self.seen: dict = {}
        self.printed: list[str] = []
        self.exit_code = 0

    def run_tool(self, command, **keywords):
        file = Path(command[command.index("--from-json") + 1])
        self.seen = {
            "command": [part if part != str(file) else "<file>" for part in command],
            "entries": json.loads(file.read_text(encoding="utf-8")),
            "file": file,
            "mode": stat.S_IMODE(file.stat().st_mode),
        }
        return mock.Mock(returncode=self.exit_code)

    def main(self, *arguments, username="someone@example.invalid", password=PASSWORD):
        with (
            mock.patch.object(self.script.shutil, "which", lambda name: str(self.tool)),
            mock.patch.object(self.script.subprocess, "run", self.run_tool),
            mock.patch("builtins.input", lambda label: username),
            mock.patch.object(self.script.getpass, "getpass", lambda label: password),
            mock.patch("builtins.print", lambda *parts, **keywords: self.printed.append(" ".join(map(str, parts)))),
        ):
            try:
                return self.script.main([str(self.env_file), *arguments])
            except SystemExit as stop:
                self.printed.append(str(stop.code))
                return 1

    def test_a_windows_env_file_and_the_typed_login_become_the_secret(self):
        self.assertEqual(self.main(), 0)
        self.assertEqual(self.seen["command"], [str(self.tool), "secret", "create", "persona", "--from-json", "<file>"])
        self.assertEqual(
            self.seen["entries"],
            {
                "TINFOIL_API_KEY": "tf-made-up",
                "KERNEL_API_KEY": "k made up",
                "INGEST_URL": "https://backend.invalid/functions/v1/ingest",
                "INGEST_TOKEN": "tok=with=equals",
                "DAILY_CAP_USD": "5",
                "PERSONA_LOGIN_PRACTICESOFTWARETESTING_USERNAME": "someone@example.invalid",
                "PERSONA_LOGIN_PRACTICESOFTWARETESTING_PASSWORD": PASSWORD,
                "PERSONA_LOGIN_PRACTICESOFTWARETESTING_SIGNIN_URL": "https://practicesoftwaretesting.com/auth/login",
                "PERSONA_LOGIN_PRACTICESOFTWARETESTING_CHECK_URL": "https://practicesoftwaretesting.com/account",
            },
        )

    def test_the_entries_are_the_ones_the_pipeline_reads(self):
        from persona.config import REQUIRED_KEYS
        from persona.guards import host_of
        from persona.login_store import EnvLoginStore, login_variables
        from persona.mapping import SITES

        self.main()
        entries = self.seen["entries"]
        self.assertEqual(self.script.KEYS, REQUIRED_KEYS)
        site = "practicesoftwaretesting"
        self.assertEqual({name for name in entries if name.startswith("PERSONA_LOGIN_")}, set(login_variables(site).values()))
        login = EnvLoginStore(entries, {site: host_of(SITES[site])}).get(site)  # passes the store's own checks
        self.assertEqual((login.username, login.password), ("someone@example.invalid", PASSWORD))

    def test_the_values_travel_in_a_file_only_this_user_can_read_and_it_is_gone_after(self):
        self.main()
        self.assertFalse(self.seen["file"].exists())
        self.assertFalse(self.seen["file"].parent.exists())
        if os.name == "posix":
            self.assertEqual(self.seen["mode"], 0o600)
        self.exit_code = 3
        self.assertEqual(self.main(), 3)  # also when the tool fails
        self.assertFalse(self.seen["file"].parent.exists())

    def test_names_are_printed_and_never_a_value(self):
        self.main()
        text = "\n".join(self.printed)
        self.assertIn("TINFOIL_API_KEY", text)
        self.assertIn("PERSONA_LOGIN_PRACTICESOFTWARETESTING_PASSWORD", text)
        for value in ("tf-made-up", "k made up", "tok=with=equals", PASSWORD, "someone@example.invalid"):
            self.assertNotIn(value, text)

    def test_replace_overwrites_and_nothing_else_does(self):
        self.main()
        self.assertNotIn("--force", self.seen["command"])
        self.main("--replace")
        self.assertEqual(self.seen["command"][-1], "--force")

    def test_nothing_is_sent_when_a_key_or_a_typed_value_is_missing(self):
        cases = [
            ("no value for INGEST_TOKEN", {"env": WINDOWS_ENV.replace("INGEST_TOKEN=tok=with=equals", "INGEST_TOKEN=")}),
            ("no value for KERNEL_API_KEY, INGEST_URL", {"env": "TINFOIL_API_KEY=x\nINGEST_TOKEN=y\n"}),
            ("Nothing was typed", {"username": "   "}),
            ("Nothing was typed", {"password": ""}),
            ("over 300 characters", {"password": "p" * 301}),
        ]
        for words, change in cases:
            with self.subTest(words=words):
                self.seen = {}
                self.printed = []
                self.env_file.write_bytes(change.pop("env", WINDOWS_ENV).encode("utf-8"))
                self.assertEqual(self.main(**change), 1)
                self.assertEqual(self.seen, {})
                self.assertIn(words, "\n".join(self.printed))
                self.assertIn("Nothing was sent.", "\n".join(self.printed))

    def test_a_missing_file_or_a_missing_tool_sends_nothing(self):
        self.env_file.unlink()
        self.assertEqual(self.main(), 1)
        self.assertEqual(self.seen, {})
        self.env_file.write_bytes(WINDOWS_ENV.encode("utf-8"))
        self.tool.unlink()
        with mock.patch.object(self.script.Path, "home", lambda: self.folder):
            self.assertEqual(self.main(), 1)
        self.assertEqual(self.seen, {})

    def test_the_script_runs_on_the_python_a_mac_comes_with(self):
        source = (ROOT / "deploy" / "make_modal_secret.py").read_text(encoding="utf-8")
        self.assertIn("from __future__ import annotations", source)
        tree = ast.parse(source, feature_version=(3, 9))  # no syntax newer than 3.9
        imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        self.assertTrue(imported <= set(sys.stdlib_module_names), imported)


if __name__ == "__main__":
    unittest.main()
