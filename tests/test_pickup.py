"""Step V: the pickup, the claim it sends, and the login store of a host with no
credential store. No network, no process and no database: all of them are made up."""

import importlib.util
import json
import subprocess
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from persona import pickup as pickup_module
from persona.config import Config
from persona.dream_store import DreamStore, DreamStoreError
from persona.login_store import (
    LOGINS_FROM,
    EnvLoginStore,
    Login,
    LoginStoreError,
    login_variables,
)
from persona.pickup import (
    DIRECT_VARIABLES,
    DREAM_SECONDS,
    WELCOME_SECONDS,
    child_environment,
    command_for,
    run_pickup,
)

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
TOKEN = "made-up-ingest-token"
USER = "11111111-2222-4333-8444-555555555555"
DREAM = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
URL = "https://backend.invalid/functions/v1/dream"
SITE = "practicesoftwaretesting"
SITE_HOSTS = {SITE: "practicesoftwaretesting.com", "other-shop": "other-shop.invalid"}
PASSWORD = "made-up pass word 9"

WELCOME = {"kind": "welcome", "user_id": USER, "site": SITE}
A_DREAM = {"kind": "dream", "dream_id": DREAM, "user_id": USER}


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"{name}_script", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def store_answering(*replies):
    """A store whose endpoint gives these replies in order, and the bodies it was sent."""
    sent: list[dict] = []
    left = list(replies)

    def post(url, token, body):
        sent.append(body)
        return left.pop(0)

    return DreamStore(URL, TOKEN, post=post, sleep=lambda seconds: None), sent


def login_environment(site: str = SITE, **changes) -> dict[str, str]:
    values = {
        "username": "someone@example.invalid",
        "password": PASSWORD,
        "signin_url": "https://practicesoftwaretesting.com/auth/login",
        "check_url": "https://practicesoftwaretesting.com/account",
    }
    values.update(changes)
    names = login_variables(site)
    return {names[field]: value for field, value in values.items() if value is not None}


class ClaimTest(unittest.TestCase):
    def test_a_claim_is_one_op_with_nothing_else_in_it(self):
        store, sent = store_answering((200, json.dumps({"work": None})))
        self.assertIsNone(store.claim())
        self.assertEqual(sent, [{"op": "claim"}])

    def test_a_welcome_and_a_dream_come_back_with_their_own_fields_only(self):
        extra = {"profile_name": "persona-" + "0" * 32, "note": "x"}
        store, _ = store_answering(
            (200, json.dumps({"work": {**WELCOME, **extra}})),
            (200, json.dumps({"work": {**A_DREAM, **extra}})),
        )
        self.assertEqual(store.claim(), WELCOME)
        self.assertEqual(store.claim(), A_DREAM)

    def test_a_reply_that_is_not_work_is_refused(self):
        bad = (
            {},
            {"work": "welcome"},
            {"work": {"kind": "sign_in", "user_id": USER, "site": SITE}},
            {"work": {"kind": "welcome", "user_id": USER}},
            {"work": {"kind": "welcome", "user_id": USER, "site": ""}},
            {"work": {"kind": "dream", "user_id": USER, "dream_id": 7}},
            {"work": {"kind": "dream", "dream_id": DREAM}},
            [],
        )
        for reply in bad:
            with self.subTest(reply=reply):
                store, _ = store_answering((200, json.dumps(reply)))
                with self.assertRaises(DreamStoreError):
                    store.claim()

    def test_a_claim_that_failed_is_not_sent_again(self):
        for status in (0, 500, 503, 400, 401):
            with self.subTest(status=status):
                store, sent = store_answering(
                    (status, json.dumps({"error": f"made-up refusal with {TOKEN}"})),
                    (200, json.dumps({"work": WELCOME})),
                )
                with self.assertRaises(DreamStoreError) as caught:
                    store.claim()
                self.assertEqual(len(sent), 1)
                self.assertNotIn(TOKEN, str(caught.exception))


class CommandTest(unittest.TestCase):
    def test_a_welcome_runs_the_welcome_script_for_the_user_and_the_site(self):
        self.assertEqual(
            command_for(WELCOME, "py"),
            ["py", str(SCRIPTS / "welcome.py"), "--user", USER, "--site", SITE],
        )

    def test_a_dream_runs_the_dream_script_and_picks_the_dream_up(self):
        self.assertEqual(
            command_for(A_DREAM, "py"),
            ["py", str(SCRIPTS / "dream.py"), "--user", USER, "--dream", DREAM],
        )

    def test_both_scripts_exist_and_take_these_arguments(self):
        for work in (WELCOME, A_DREAM):
            command = command_for(work, "py")
            self.assertTrue(Path(command[1]).is_file())
            source = Path(command[1]).read_text(encoding="utf-8")
            for flag in command[2::2]:
                self.assertIn(f'"{flag}"', source)

    def test_a_value_no_script_takes_gives_no_command(self):
        bad = (
            {**WELCOME, "user_id": "not-a-uuid"},
            {**WELCOME, "user_id": "--site"},
            {**WELCOME, "site": "--user"},
            {**WELCOME, "site": "Shop A"},
            {**WELCOME, "site": "shop/../a"},
            {**WELCOME, "site": "a" * 61},
            {**A_DREAM, "dream_id": "--stop-after"},
            {**A_DREAM, "user_id": ""},
        )
        for work in bad:
            with self.subTest(work=work):
                self.assertIsNone(command_for(work, "py"))

    def test_a_uuid_is_passed_in_its_plain_form(self):
        loud = {**A_DREAM, "user_id": USER.upper(), "dream_id": "{" + DREAM + "}"}
        self.assertEqual(command_for(loud, "py")[2:], ["--user", USER, "--dream", DREAM])


class ChildEnvironmentTest(unittest.TestCase):
    def setUp(self):
        self.environ = {
            "PATH": "/usr/bin",
            "TINFOIL_API_KEY": "made-up-tinfoil",
            "KERNEL_API_KEY": "made-up-kernel",
            "INGEST_URL": "https://backend.invalid/functions/v1/ingest",
            "INGEST_TOKEN": TOKEN,
            LOGINS_FROM: "environment",
            **login_environment(),
            **login_environment("other-shop"),
        }

    def test_a_dream_is_given_no_part_of_any_login(self):
        env = child_environment(self.environ, A_DREAM)
        self.assertEqual([name for name in env if name.startswith("PERSONA_LOGIN_")], [])
        self.assertNotIn(PASSWORD, env.values())
        for name in ("PATH", "TINFOIL_API_KEY", "KERNEL_API_KEY", "INGEST_URL", "INGEST_TOKEN", LOGINS_FROM):
            self.assertEqual(env[name], self.environ[name])

    def test_a_welcome_is_given_the_login_of_its_own_site_and_no_other(self):
        env = child_environment(self.environ, WELCOME)
        self.assertEqual(
            sorted(name for name in env if name.startswith("PERSONA_LOGIN_")),
            sorted(login_variables(SITE).values()),
        )
        self.assertEqual(env[LOGINS_FROM], "environment")
        other = child_environment(self.environ, {**WELCOME, "site": "other-shop"})
        self.assertEqual(
            sorted(name for name in other if name.startswith("PERSONA_LOGIN_")),
            sorted(login_variables("other-shop").values()),
        )

    def test_the_proxy_and_certificate_variables_of_rule_9_are_left_out(self):
        rule_9 = (
            "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy",
            "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
        )  # fmt: skip
        self.assertEqual({name.upper() for name in rule_9}, set(DIRECT_VARIABLES))
        claude_md = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
        for name in rule_9:
            self.assertIn(name, claude_md)
        for work in (WELCOME, A_DREAM):
            env = child_environment({**self.environ, **{name: "http://proxy.invalid:1" for name in rule_9}}, work)
            self.assertEqual([name for name in rule_9 if name in env], [])
            self.assertEqual(env["PATH"], "/usr/bin")


class Endpoint:
    """A made-up dream endpoint that hands out the queued work once each."""

    def __init__(self, *queue):
        self.queue = list(queue)
        self.claims = 0
        self.fail_at: int | None = None

    def claim(self):
        self.claims += 1
        if self.fail_at == self.claims:
            raise DreamStoreError(503, "made-up refusal")
        return self.queue.pop(0) if self.queue else None


class PickupTest(unittest.TestCase):
    def setUp(self):
        self.runs: list[dict] = []
        self.codes: dict[str, object] = {}
        self.lines: list[str] = []
        self.environ = {"PATH": "/usr/bin", "HTTPS_PROXY": "http://proxy.invalid:1", **login_environment()}

    def run_script(self, command, **keywords):
        self.runs.append({"command": command, **keywords})
        result = self.codes.get(Path(command[1]).name, 0)
        if isinstance(result, BaseException):
            raise result
        return SimpleNamespace(returncode=result)

    def pickup(self, endpoint, **keywords) -> int:
        return run_pickup(endpoint, run=self.run_script, environ=self.environ, out=self.lines.append, **keywords)

    def test_nothing_waits(self):
        endpoint = Endpoint()
        self.assertEqual(self.pickup(endpoint), 0)
        self.assertEqual((endpoint.claims, self.runs), (1, []))
        self.assertEqual(self.lines, ["Nothing waits."])

    def test_each_piece_is_run_once_in_the_order_it_was_handed_out(self):
        endpoint = Endpoint(WELCOME, A_DREAM)
        self.assertEqual(self.pickup(endpoint), 0)
        self.assertEqual(endpoint.claims, 3)  # two pieces, then the answer that nothing waits
        self.assertEqual(
            [run["command"][1:] for run in self.runs],
            [
                [str(SCRIPTS / "welcome.py"), "--user", USER, "--site", SITE],
                [str(SCRIPTS / "dream.py"), "--user", USER, "--dream", DREAM],
            ],
        )
        self.assertEqual(self.lines[-1], "Pieces of work taken: 2. Not ended well: 0.")

    def test_a_script_gets_its_deadline_its_own_environment_the_repo_folder_and_no_input(self):
        self.pickup(Endpoint(WELCOME, A_DREAM))
        welcome, dream = self.runs
        self.assertEqual((welcome["timeout"], dream["timeout"]), (WELCOME_SECONDS, DREAM_SECONDS))
        self.assertLess(WELCOME_SECONDS, 15 * 60)  # the database closes a claimed sign-in after 15 minutes
        for run in self.runs:
            self.assertEqual(run["cwd"], str(ROOT))
            self.assertIs(run["stdin"], subprocess.DEVNULL)
            self.assertNotIn("HTTPS_PROXY", run["env"])
            self.assertNotIn("shell", run)
            self.assertNotIn("capture_output", run)  # the script's own lines go to the host's log
        self.assertIn(PASSWORD, welcome["env"].values())
        self.assertNotIn(PASSWORD, dream["env"].values())

    def test_a_script_that_fails_is_not_run_again_and_the_next_piece_still_runs(self):
        self.codes["welcome.py"] = 1
        endpoint = Endpoint(WELCOME, A_DREAM)
        self.assertEqual(self.pickup(endpoint), 1)
        self.assertEqual([Path(run["command"][1]).name for run in self.runs], ["welcome.py", "dream.py"])
        self.assertIn("The welcome ended with exit code 1.", self.lines)
        self.assertEqual(self.lines[-1], "Pieces of work taken: 2. Not ended well: 1.")

    def test_a_script_stopped_at_its_deadline_is_not_run_again(self):
        self.codes["dream.py"] = subprocess.TimeoutExpired(["py"], DREAM_SECONDS)
        endpoint = Endpoint(A_DREAM, WELCOME)
        self.assertEqual(self.pickup(endpoint), 1)
        self.assertEqual([Path(run["command"][1]).name for run in self.runs], ["dream.py", "welcome.py"])
        self.assertIn("The dream was stopped at its deadline of 180 minutes. It is not run again.", self.lines)

    def test_a_script_that_cannot_be_started_is_named_by_the_error_class_only(self):
        self.codes["welcome.py"] = FileNotFoundError(2, "No such file", "/made/up/python")
        self.assertEqual(self.pickup(Endpoint(WELCOME)), 1)
        self.assertEqual(len(self.runs), 1)
        self.assertIn("The welcome could not be started (FileNotFoundError). It is not run again.", self.lines)
        self.assertNotIn("/made/up/python", "\n".join(self.lines))

    def test_a_piece_with_a_value_no_script_takes_is_not_run(self):
        endpoint = Endpoint({**WELCOME, "site": "--user"}, A_DREAM)
        self.assertEqual(self.pickup(endpoint), 1)
        self.assertEqual([Path(run["command"][1]).name for run in self.runs], ["dream.py"])
        self.assertIn("Took a welcome that holds a value no script takes. It is not run.", self.lines)

    def test_a_claim_the_endpoint_refuses_ends_the_run_and_is_not_sent_again(self):
        endpoint = Endpoint(WELCOME, A_DREAM)
        endpoint.fail_at = 2
        self.assertEqual(self.pickup(endpoint), 1)
        self.assertEqual((endpoint.claims, len(self.runs)), (2, 1))
        self.assertEqual(self.lines[-2:], ["The dream endpoint replied 503: made-up refusal", "Stopped. The claim is not sent again."])

    def test_a_run_takes_no_more_than_its_limit(self):
        endpoint = Endpoint(*[A_DREAM] * 5)
        self.assertEqual(self.pickup(endpoint, max_pieces=3), 0)
        self.assertEqual((endpoint.claims, len(self.runs), len(endpoint.queue)), (3, 3, 2))

    def test_no_line_names_a_user_a_dream_or_a_login_value(self):
        self.codes["welcome.py"] = 1
        self.pickup(Endpoint(WELCOME, A_DREAM, {**A_DREAM, "user_id": "x"}))
        text = "\n".join(self.lines)
        for secret in (USER, DREAM, PASSWORD, "someone@example.invalid", TOKEN):
            self.assertNotIn(secret, text)

    def test_the_pickup_starts_scripts_and_does_nothing_of_theirs_itself(self):
        source = (ROOT / "persona" / "pickup.py").read_text(encoding="utf-8")
        for name in ("run_welcome", "run_dream", "sign_in", "KeyringLoginStore", "EnvLoginStore", "shell=True", "connection_signin", "clear_stop"):
            self.assertNotIn(name, source)
        self.assertEqual(pickup_module.SCRIPTS, SCRIPTS)


class EnvLoginStoreTest(unittest.TestCase):
    def store(self, environ) -> EnvLoginStore:
        return EnvLoginStore(environ, SITE_HOSTS)

    def test_the_four_variables_are_named_for_the_site(self):
        self.assertEqual(
            login_variables("lambdatest-playground"),
            {
                "username": "PERSONA_LOGIN_LAMBDATEST_PLAYGROUND_USERNAME",
                "password": "PERSONA_LOGIN_LAMBDATEST_PLAYGROUND_PASSWORD",
                "signin_url": "PERSONA_LOGIN_LAMBDATEST_PLAYGROUND_SIGNIN_URL",
                "check_url": "PERSONA_LOGIN_LAMBDATEST_PLAYGROUND_CHECK_URL",
            },
        )
        self.assertFalse(LOGINS_FROM.startswith("PERSONA_LOGIN_"))

    def test_a_site_with_no_variable_has_no_login(self):
        self.assertIsNone(self.store({}).get(SITE))
        self.assertIsNone(self.store(login_environment("other-shop")).get(SITE))

    def test_a_full_login_is_read_and_its_repr_hides_the_password(self):
        login = self.store(login_environment()).get(SITE)
        self.assertEqual(
            login,
            Login(
                "someone@example.invalid",
                PASSWORD,
                "https://practicesoftwaretesting.com/auth/login",
                "https://practicesoftwaretesting.com/account",
            ),
        )
        self.assertNotIn(PASSWORD, repr(login))

    def test_a_login_that_set_login_would_refuse_is_refused_and_never_quoted(self):
        cases = {
            "no usable username": {"username": None},
            "no usable password": {"password": "   "},
            "no usable signin_url": {"signin_url": None},
            "no usable check_url": {"check_url": "h" * 301},
            "sign-in address": {"signin_url": "http://practicesoftwaretesting.com/auth/login"},
            "check address": {"check_url": "https://elsewhere.invalid/account"},
            "check address ": {"check_url": "http://practicesoftwaretesting.com/account"},
            "check address  ": {"check_url": "https://practicesoftwaretesting.com.elsewhere.invalid/account"},
        }
        for words, change in cases.items():
            with self.subTest(change=change):
                environ = login_environment(**change)
                with self.assertRaises(LoginStoreError) as caught:
                    self.store(environ).get(SITE)
                message = str(caught.exception)
                self.assertIn(words.strip(), message)
                for value in environ.values():
                    self.assertNotIn(value, message)

    def test_a_site_whose_host_is_not_known_has_no_usable_login(self):
        with self.assertRaises(LoginStoreError):
            EnvLoginStore(login_environment(), {}).get(SITE)
        # Also when its check address has no https host to compare with.
        for address in ("http://practicesoftwaretesting.com/account", "practicesoftwaretesting.com/account"):
            with self.assertRaises(LoginStoreError):
                EnvLoginStore(login_environment(check_url=address), {}).get(SITE)

    def test_the_store_only_reads(self):
        environ = login_environment()
        before = dict(environ)
        store = self.store(environ)
        with self.assertRaises(LoginStoreError):
            store.set(SITE, Login("a", "b", "https://a.invalid/", "https://a.invalid/"))
        with self.assertRaises(LoginStoreError):
            store.delete(SITE)
        self.assertEqual(environ, before)


class ScriptsTest(unittest.TestCase):
    def test_the_welcome_reads_the_keyring_unless_the_host_says_environment(self):
        welcome = load_script("welcome")
        keyring = object()
        with mock.patch.object(welcome, "KeyringLoginStore", lambda: keyring):
            self.assertIs(welcome.login_store({}), keyring)
            self.assertIs(welcome.login_store({LOGINS_FROM: "keyring"}), keyring)
            self.assertIs(welcome.login_store(login_environment()), keyring)  # variables alone do not switch
        with mock.patch.object(welcome, "KeyringLoginStore", lambda: self.fail("the keyring was asked")):
            store = welcome.login_store({LOGINS_FROM: "environment", **login_environment()})
        self.assertIsInstance(store, EnvLoginStore)
        self.assertEqual(store.get(SITE).password, PASSWORD)

    def test_every_site_the_welcome_takes_has_a_host_for_its_check_address(self):
        welcome = load_script("welcome")
        store = welcome.login_store({LOGINS_FROM: "environment"})
        for site in welcome.SITES:
            self.assertIsNone(store.get(site))  # no variable, and no error about the host
            names = login_variables(site)
            host = welcome.host_of(welcome.SITES[site])
            full = {names["username"]: "u", names["password"]: "p", names["signin_url"]: f"https://{host}/in", names["check_url"]: f"https://{host}/me"}
            self.assertEqual(welcome.login_store({LOGINS_FROM: "environment", **full}).get(site).check_url, f"https://{host}/me")

    def test_the_welcome_script_takes_the_login_from_the_environment_when_the_host_says_so(self):
        welcome = load_script("welcome")
        seen: list = []
        environ = {LOGINS_FROM: "environment", **login_environment()}
        with (
            mock.patch.object(welcome, "load_config", self.config),
            mock.patch.object(welcome, "KeyringLoginStore", lambda: self.fail("the keyring was asked")),
            # The store reads the live environment, so the login is taken while it is set.
            mock.patch.object(
                welcome, "run_welcome",
                lambda config, store, logins, user, site: seen.append((logins, logins.get(site), user, site)) or 0,
            ),
            mock.patch.dict(welcome.os.environ, environ),
        ):
            self.assertEqual(welcome.main(["--user", USER, "--site", SITE]), 0)
        logins, login, user, site = seen[0]
        self.assertIsInstance(logins, EnvLoginStore)
        self.assertEqual((login.password, user, site), (PASSWORD, USER, SITE))

    def config(self) -> Config:
        return Config("made-up-tinfoil", "made-up-kernel", "https://backend.invalid/functions/v1/ingest", TOKEN)

    def test_the_pickup_script_runs_once_by_default_and_gives_the_pickups_exit_code(self):
        script = load_script("pickup")
        calls: list = []

        def pickup(store, max_pieces):
            calls.append((store, max_pieces))
            return 1

        with mock.patch.object(script, "load_config", self.config):
            self.assertEqual(script.main([], pickup=pickup, sleep=self.fail), 1)
        self.assertEqual(len(calls), 1)
        self.assertIsInstance(calls[0][0], DreamStore)
        self.assertEqual(calls[0][1], pickup_module.MAX_PIECES)

    def test_max_limits_what_one_look_takes(self):
        script = load_script("pickup")
        limits: list[int] = []

        def pickup(store, max_pieces):
            limits.append(max_pieces)
            if len(limits) == 3:
                raise KeyboardInterrupt
            return 0

        with mock.patch.object(script, "load_config", self.config), mock.patch("builtins.print"):
            self.assertEqual(script.main(["--max", "1"], pickup=pickup, sleep=self.fail), 0)
            self.assertEqual(script.main(["--max", "3", "--every", "30"], pickup=pickup, sleep=lambda seconds: None), 0)
        self.assertEqual(limits, [1, 3, 3])
        for value in ("0", "-1", "many", "1.5", str(pickup_module.MAX_PIECES + 1)):
            with self.subTest(value=value), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                script.main(["--max", value], pickup=self.fail, sleep=self.fail)

    def test_every_keeps_looking_until_it_is_stopped_by_hand(self):
        script = load_script("pickup")
        looks: list[int] = []
        waits: list[float] = []

        def pickup(store, max_pieces):
            looks.append(1)
            return 1  # a look that went badly does not end the watch

        def sleep(seconds):
            waits.append(seconds)
            if len(waits) == 3:
                raise KeyboardInterrupt

        with mock.patch.object(script, "load_config", self.config), mock.patch("builtins.print"):
            self.assertEqual(script.main(["--every", "45"], pickup=pickup, sleep=sleep), 0)
        self.assertEqual((len(looks), waits), (3, [45, 45, 45]))

    def test_every_takes_ten_seconds_or_more(self):
        script = load_script("pickup")
        for value in ("9", "0", "-5", "soon", "1.5"):
            with self.subTest(value=value), mock.patch("sys.stderr"), self.assertRaises(SystemExit):
                script.main(["--every", value], pickup=self.fail, sleep=self.fail)


if __name__ == "__main__":
    unittest.main()
