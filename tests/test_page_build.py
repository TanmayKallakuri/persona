"""Step I: the persona page built from the template, and scripts/persona_page.py with fakes."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from persona.config import REPO_ROOT, Config
from persona.page_build import BLOCK_OPEN, build_page, embed
from persona.persona_store import PersonaStoreError

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
TEMPLATE = (REPO_ROOT / "persona" / "templates" / "persona_page.html").read_bytes().decode("utf-8")
USER = "11111111-1111-1111-1111-111111111111"
CONFIG = Config("made-up-key", "made-up-key", "https://backend.example/functions/v1/ingest", "made-up-token")

PERSONA = {
    "user_id": USER,
    "read_at": "2026-12-11T21:00:00+00:00",
    "sources": [
        {"site": "amazon", "type": "searched", "collector": "export", "events": 167,
         "first": "2025-10-17", "last": "2026-12-07"},
        {"site": "amazon", "type": "purchased", "collector": "session", "events": 10,
         "first": "2026-11-01", "last": "2026-12-01"},
    ],
    "traits": [
        {"name": "interest:desk lamps", "kind": "interest", "maker": "model:model-a",
         "value": {"searches": 3}, "confidence": 0.2, "evidence_count": 1,
         "evidence": [{"id": "a", "site": "amazon", "type": "searched", "date": "2026-12-01",
                       "label": "café lamp & <shade>  "}]},
    ],
}  # fmt: skip


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = load_script("persona_page")


def data_block(page: str) -> str:
    start = page.index(BLOCK_OPEN) + len(BLOCK_OPEN)
    return page[start : page.index("</script>", start)]


class BuildPageTest(unittest.TestCase):
    def test_the_data_block_of_the_built_page_parses_back_to_the_same_object(self):
        page = build_page(TEMPLATE, PERSONA)
        self.assertEqual(json.loads(data_block(page)), PERSONA)
        # Everything outside the block is the template's own text.
        start = TEMPLATE.index(BLOCK_OPEN) + len(BLOCK_OPEN)
        end = TEMPLATE.index("</script>", start)
        self.assertTrue(page.startswith(TEMPLATE[:start]))
        self.assertTrue(page.endswith(TEMPLATE[end:]))
        self.assertNotIn("sample search one", page)

    def test_the_embedded_text_is_ascii_with_no_angle_bracket_or_ampersand(self):
        text = embed(PERSONA)
        self.assertTrue(text.isascii())
        for character in "<>&":
            self.assertNotIn(character, text)
        self.assertIn("\\u003cshade\\u003e", text)
        self.assertIn("\\u0026", text)
        self.assertNotIn(", ", text.replace("caf\\u00e9 lamp \\u0026 ", ""))
        self.assertEqual(json.loads(text), PERSONA)

    def test_a_label_that_closes_the_script_adds_no_script_to_the_page(self):
        hostile = json.loads(json.dumps(PERSONA))
        hostile["traits"][0]["evidence"][0]["label"] = "</script><script>alert(1)</script>"
        hostile["traits"][0]["name"] = "<!--<script>"
        page = build_page(TEMPLATE, hostile)
        self.assertEqual(page.lower().count("<script"), TEMPLATE.lower().count("<script"))
        self.assertEqual(page.lower().count("</script"), TEMPLATE.lower().count("</script"))
        self.assertNotIn("<!--", data_block(page))
        self.assertEqual(json.loads(data_block(page)), hostile)

    def test_a_backslash_in_the_data_is_kept_as_it_is(self):
        persona = {"traits": [], "sources": [], "note": "a\\1 \\g<0> \\u003c"}
        self.assertEqual(json.loads(data_block(build_page(TEMPLATE, persona))), persona)

    def test_a_template_with_no_block_or_with_two_raises(self):
        block = BLOCK_OPEN + "{}</script>"
        for template in ("<html></html>", f"<html>{block}{block}</html>", BLOCK_OPEN + "{}"):
            with self.assertRaises(ValueError, msg=template):
                build_page(template, PERSONA)
        self.assertEqual(build_page(f"<html>{block}</html>", {"a": 1}), f'<html>{BLOCK_OPEN}{{"a":1}}</script></html>')


class PersonaPageScriptTest(unittest.TestCase):
    def run_script(self, answer, out_path: Path):
        calls = []

        class Store:
            def __init__(self, url, token):
                calls.append(("made", url, token))

            def read(self, user_id):
                calls.append(("read", user_id))
                if isinstance(answer, BaseException):
                    raise answer
                return answer

        out = io.StringIO()
        out.reconfigure = lambda **_: None
        with (
            mock.patch.object(script, "load_config", lambda: CONFIG),
            mock.patch.object(script, "PersonaStore", Store),
            contextlib.redirect_stdout(out),
        ):
            code = script.main(["--user", USER, "--out", str(out_path)])
        self.assertEqual(calls, [("made", CONFIG.ingest_url, CONFIG.ingest_token), ("read", USER)])
        return code, out.getvalue()

    def test_it_writes_the_file_and_prints_the_one_line(self):
        with tempfile.TemporaryDirectory() as folder:
            out_path = Path(folder) / "new folder" / "persona.html"
            code, printed = self.run_script(PERSONA, out_path)
            self.assertEqual(code, 0)
            self.assertEqual(printed, f"Wrote {out_path}: 1 traits from 177 events\n")
            page = out_path.read_bytes().decode("utf-8")
        self.assertEqual(page, build_page(TEMPLATE, PERSONA))
        self.assertNotIn("\r", page)
        self.assertNotIn("desk lamps", printed)

    def test_a_backend_error_prints_its_status_writes_nothing_and_exits_1(self):
        with tempfile.TemporaryDirectory() as folder:
            out_path = Path(folder) / "persona.html"
            code, printed = self.run_script(PersonaStoreError(401, "made-up-error-text"), out_path)
            self.assertEqual(code, 1)
            self.assertEqual(printed, "The backend refused the call: 401\n")
            self.assertFalse(out_path.exists())

    def test_the_default_path_is_under_out_which_is_git_ignored(self):
        self.assertEqual(script.DEFAULT_OUT, "out/persona.html")
        ignored = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("out/", ignored)


if __name__ == "__main__":
    unittest.main()
