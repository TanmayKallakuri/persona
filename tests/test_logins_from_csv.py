"""Step BO: a person's own logins, out of a password export and into the Modal secret.
Every value here is made up. No network, no Modal."""

import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("logins_from_csv", ROOT / "deploy" / "logins_from_csv.py")
script = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(script)

HEAD = "name,url,username,password,note\n"
OWN = "www.bestbuy.com,https://www.bestbuy.com/,me@example.com,made-up-PASS-1,\n"
OTHER = "Best Buy,https://www.bestbuy.com/identity/signin,sister@example.org,made-up-PASS-2,\n"
REST = (
    "A bank,https://bank.example/login,me@example.com,made-up-BANK,\n"
    "An app,android://abc==@com.bestbuy.android/,me@example.com,made-up-APP,\n"
    "Plain,http://www.bestbuy.com/,me@example.com,made-up-HTTP,\n"
    "Lookalike,https://www.bestbuy.com.evil.example/,me@example.com,made-up-EVIL,\n"
    "No password,https://www.bestbuy.com/,nobody@example.com,,\n"
)

# Who may open the file the values travel in. POSIX says it in the file's mode. Windows
# says it in the access list the file takes from its folder, and shows the mode 0o666 for
# every file that is not read-only: there it is the system (SY), the administrators (BA)
# and the file's owner (OW), and nobody else.
ONLY_THIS_USER = 0o600 if os.name == "posix" else {("A", "SY"), ("A", "BA"), ("A", "OW")}


def who_may_open(path: Path):
    """The file's mode, or on Windows the (kind, who) of every entry of its access list."""
    if os.name == "posix":
        return path.stat().st_mode & 0o777
    with tempfile.TemporaryDirectory() as folder:
        saved = Path(folder) / "access-list"
        subprocess.run(["icacls", str(path), "/save", str(saved)], stdout=subprocess.DEVNULL, check=True)
        entries = re.findall(r"\(([^)]*)\)", saved.read_text(encoding="utf-16-le").split("D:", 1)[1])
    return {(entry.split(";")[0], entry.split(";")[5]) for entry in entries}


class LoginsFromCsvTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.modal = self.folder / "modal"
        self.modal.write_text("")
        self.sent: list[tuple] = []  # the command, the entries, who may open their file
        self.printed: list[str] = []
        self.code = 0

    def run_script(self, text, *more, answers=()):
        file = self.folder / "export.csv"
        file.write_text(text, encoding="utf-8")
        answers = list(answers)

        def run(command):
            path = Path(command[command.index("--from-json") + 1])
            self.sent.append((command, json.loads(path.read_text()), who_may_open(path)))
            self.entries_file = path
            return SimpleNamespace(returncode=self.code)

        with unittest.mock.patch.object(script.shutil, "which", return_value=str(self.modal)):
            return script.main([str(file), *more], ask=lambda _: answers.pop(0), out=self.printed.append, run=run)

    def shown(self) -> str:
        return "\n".join(self.printed)

    def test_only_the_known_sites_own_row_goes_to_the_secret_and_no_value_is_shown(self):
        self.assertEqual(self.run_script(HEAD + REST + OWN), 0)
        command, entries, may_open = self.sent[0]
        self.assertEqual(command[1:4], ["secret", "create", "persona-logins-shops"])
        self.assertNotIn("--force", command)
        self.assertEqual(
            entries,
            {"PERSONA_LOGIN_BESTBUY_USERNAME": "me@example.com", "PERSONA_LOGIN_BESTBUY_PASSWORD": "made-up-PASS-1"},
        )
        # Only this user could open the file, and it is gone.
        self.assertEqual(may_open, ONLY_THIS_USER)
        self.assertFalse(self.entries_file.exists())
        self.assertFalse(self.entries_file.parent.exists())
        for value in ("made-up", "me@example.com", "example", "bank"):
            self.assertNotIn(value, self.shown())
        self.assertIn("Rows in the file: 6. Sites Persona knows: bestbuy.", self.shown())
        self.assertIn("PERSONA_LOGIN_BESTBUY_USERNAME, PERSONA_LOGIN_BESTBUY_PASSWORD", self.shown())
        self.assertIn("Rows left alone: 5.", self.shown())

    def test_the_names_are_the_ones_the_pipeline_reads(self):
        from persona.login_store import login_variables
        from persona.mapping import SITES

        self.run_script(HEAD + OWN)
        names = login_variables("bestbuy")
        self.assertEqual(set(self.sent[0][1]), {names["username"], names["password"]})
        for site, hosts in script.SITES.items():
            self.assertIn(site, SITES)
            self.assertIn(SITES[site].split("/")[2], hosts)

    def test_with_two_logins_for_a_site_the_person_picks_and_sees_no_whole_username(self):
        self.assertEqual(self.run_script(HEAD + OWN + OTHER, answers=["2"]), 0)
        self.assertEqual(self.sent[0][1]["PERSONA_LOGIN_BESTBUY_USERNAME"], "sister@example.org")
        self.assertIn("  1. me***@example.com", self.printed)
        self.assertIn("  2. si***@example.org", self.printed)
        self.assertNotIn("sister", self.shown())
        # The same username twice is one login, and nothing is asked.
        self.sent.clear()
        self.assertEqual(self.run_script(HEAD + OWN + OWN), 0)
        self.assertEqual(self.sent[0][1]["PERSONA_LOGIN_BESTBUY_PASSWORD"], "made-up-PASS-1")

    def test_nothing_is_sent_when_nothing_fits_or_nothing_is_picked(self):
        for text, answers, said in (
            (HEAD + REST, (), "No row holds a login for a site Persona knows. Nothing was sent."),
            (HEAD + OWN + OTHER, [""], "No site was picked. Nothing was sent."),
            (HEAD + OWN + OTHER, ["7"], "That is not one of the numbers. Nothing was sent."),
            ("", (), "No row holds a login for a site Persona knows. Nothing was sent."),
        ):
            self.printed.clear()
            self.assertEqual(self.run_script(text, answers=answers), 1)
            self.assertEqual((self.printed[-1], self.sent), (said, []))
        self.assertEqual(script.main([str(self.folder / "none.csv")], out=self.printed.append), 1)

    def test_replace_is_passed_on_and_a_refusal_by_modal_says_what_to_do(self):
        self.code = 1
        self.assertEqual(self.run_script(HEAD + OWN, "--replace"), 1)
        self.assertIn("--force", self.sent[0][0])
        self.assertIn("run this again with --replace", self.printed[-1])
        self.assertFalse(self.entries_file.exists())

    def test_the_script_is_for_a_person_and_prints_through_one_door(self):
        source = (ROOT / "deploy" / "logins_from_csv.py").read_text(encoding="utf-8")
        self.assertIn("Coding agents never run", source)
        self.assertNotIn("print(", source.split('"""', 2)[2].replace("out=print", ""))
        self.assertEqual(script.host_of("android://x@com.bestbuy/"), "")
        self.assertEqual(script.masked("ab"), "ab***")


if __name__ == "__main__":
    unittest.main()
