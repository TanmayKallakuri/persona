#!/usr/bin/env python3
"""Put the pipeline's keys and the practice store's test login into one Modal secret.

    python3 make_modal_secret.py /path/to/.env
    python3 make_modal_secret.py /path/to/.env --replace

Run by a person, in their own terminal. It reads the four keys from the .env file, asks
for the practice store's username and password, and creates the Modal secret "persona".

It prints the names of the entries and never a value. The values reach Modal through a
file that only this user can read, and the file is deleted before the script ends.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SECRET = "persona"
KEYS = ("TINFOIL_API_KEY", "KERNEL_API_KEY", "INGEST_URL", "INGEST_TOKEN")
OPTIONAL = ("DAILY_CAP_USD", "ANTHROPIC_API_KEY")
LOGIN = "PERSONA_LOGIN_PRACTICESOFTWARETESTING_"
SIGNIN_URL = "https://practicesoftwaretesting.com/auth/login"
CHECK_URL = "https://practicesoftwaretesting.com/account"
FIELD_CHARS = 300


def read_env_file(path: Path) -> dict:
    """KEY=VALUE lines, the way the pipeline reads its own .env: a Windows file with a
    byte-order mark or quoted values is read the same."""
    values = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name.strip()] = value
    return values


def ask(label: str, hidden: bool) -> str:
    value = getpass.getpass(label) if hidden else input(label)
    if not value.strip():
        sys.exit("Nothing was typed. Nothing was sent.")
    if len(value) > FIELD_CHARS:
        sys.exit(f"That is over {FIELD_CHARS} characters. Nothing was sent.")
    return value


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("env_file", type=Path, help="the pipeline's .env file")
    parser.add_argument("--replace", action="store_true", help="overwrite the secret if it is already there")
    args = parser.parse_args(argv)

    modal = shutil.which("modal") or str(Path.home() / ".local" / "bin" / "modal")
    if not Path(modal).is_file():
        sys.exit("Modal's tool was not found. Nothing was sent.")
    if not args.env_file.is_file():
        sys.exit("That file was not found. Nothing was sent.")
    try:
        found = read_env_file(args.env_file)
    except (OSError, UnicodeError) as error:
        sys.exit(f"That file could not be read ({type(error).__name__}). Nothing was sent.")
    missing = [name for name in KEYS if not found.get(name)]
    if missing:
        sys.exit(f"The file has no value for {', '.join(missing)}. Nothing was sent.")

    entries = {name: found[name] for name in KEYS}
    entries.update({name: found[name] for name in OPTIONAL if found.get(name)})
    print("Found in the file: " + ", ".join(entries))
    entries[LOGIN + "USERNAME"] = ask("Practice store username: ", hidden=False)
    entries[LOGIN + "PASSWORD"] = ask("Practice store password (not shown as you type): ", hidden=True)
    entries[LOGIN + "SIGNIN_URL"] = SIGNIN_URL
    entries[LOGIN + "CHECK_URL"] = CHECK_URL

    folder = Path(tempfile.mkdtemp(prefix="persona-secret-"))  # only this user can open it
    file = folder / "entries.json"
    try:
        handle = os.open(str(file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(entries, out)
        command = [modal, "secret", "create", SECRET, "--from-json", str(file)]
        if args.replace:
            command.append("--force")
        code = subprocess.run(command).returncode
    finally:
        shutil.rmtree(folder, ignore_errors=True)

    if code == 0:
        print(f"\nDone. The secret {SECRET} holds {len(entries)} entries: " + ", ".join(entries))
    else:
        print("\nModal did not create the secret. If it says the secret is already there, run this again with --replace at the end.")
    return code


if __name__ == "__main__":
    sys.exit(main())
