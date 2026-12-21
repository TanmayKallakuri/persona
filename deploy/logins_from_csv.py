#!/usr/bin/env python3
"""Take the logins of the real sites Persona knows out of a browser's password export,
and put them into the Modal secret the pickup reads them from.

    python3 deploy/logins_from_csv.py "/path/to/Chrome Passwords.csv"
    python3 deploy/logins_from_csv.py "/path/to/Chrome Passwords.csv" --replace

Run by a person, in their own terminal, with their own export. Coding agents never run
this script, never pipe input into it and never open the file it is given.

Only the rows of the sites in SITES are taken: a row whose address is https and on one of
a site's hosts, with a username and a password. Every other row of the file is left
alone and nothing of it is kept, sent or shown. When a site has more than one login in
the file, the person picks one by its number.

It prints counts and the names of the entries, never a username, a password or an
address. The values reach Modal through a file that only this user can open, and the
file is deleted before the script ends.

A login in the secret opens nothing by itself. A site is signed in to only once a
founder has approved its read addresses and hosts and named its owner (rule 10): the
login has to be that person's own account.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

SECRET = "persona-logins-shops"
LOGIN = "PERSONA_LOGIN_"
# The real sites Persona knows, and the hosts whose saved login is that site's.
SITES = {
    "bestbuy": ("www.bestbuy.com", "bestbuy.com"),
}
FIELD_CHARS = 300
MAX_ROWS = 20_000


def host_of(address: str) -> str:
    """The host of an https address, or "" for anything else (an app's entry, http)."""
    try:
        parts = urlsplit(address.strip())
    except ValueError:
        return ""
    return (parts.hostname or "").lower() if parts.scheme == "https" else ""


def logins_in(rows) -> tuple[dict[str, list[tuple[str, str]]], int]:
    """The logins of the known sites, each as (username, password), and the number of
    rows read. The same username twice for a site is taken once, the first time."""
    found: dict[str, list[tuple[str, str]]] = {}
    count = 0
    for row in rows:
        count += 1
        if count > MAX_ROWS:
            raise ValueError("too many rows")
        host = host_of(row.get("url") or "")
        username, password = (row.get("username") or "").strip(), row.get("password") or ""
        if not host or not username or not password:
            continue
        if len(username) > FIELD_CHARS or len(password) > FIELD_CHARS:
            continue
        for site, hosts in SITES.items():
            if host in hosts and username not in [held for held, _ in found.get(site, [])]:
                found.setdefault(site, []).append((username, password))
    return found, count


def masked(username: str) -> str:
    """Enough of a username for its owner to tell two apart: its first two characters,
    and for a mail address what follows the @."""
    name, at, domain = username.partition("@")
    return f"{name[:2]}***{at}{domain}"


def main(argv=None, ask=input, out=print, run=subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("csv_file", type=Path, help="the password export, a .csv file")
    parser.add_argument("--replace", action="store_true", help="overwrite the secret if it is already there")
    args = parser.parse_args(argv)

    modal = shutil.which("modal") or str(Path.home() / ".local" / "bin" / "modal")
    if not Path(modal).is_file():
        out("Modal's tool was not found. Nothing was sent.")
        return 1
    if not args.csv_file.is_file():
        out("That file was not found. Nothing was sent.")
        return 1
    try:
        with args.csv_file.open(encoding="utf-8-sig", newline="") as handle:
            found, count = logins_in(csv.DictReader(handle))
    except (OSError, UnicodeError, csv.Error, ValueError) as error:
        out(f"That file could not be read ({type(error).__name__}). Nothing was sent.")
        return 1

    out(f"Rows in the file: {count}. Sites Persona knows: {', '.join(SITES)}.")
    if not found:
        out("No row holds a login for a site Persona knows. Nothing was sent.")
        return 1

    entries: dict[str, str] = {}
    for site in SITES:
        logins = found.get(site, [])
        if not logins:
            continue
        pick = 0
        if len(logins) > 1:
            out(f"{site} has {len(logins)} logins in the file:")
            for number, (username, _) in enumerate(logins, start=1):
                out(f"  {number}. {masked(username)}")
            typed = ask(f"Which one is your own? Type its number, or nothing to leave {site} out: ").strip()
            if not typed:
                continue
            if not typed.isdigit() or not 1 <= int(typed) <= len(logins):
                out("That is not one of the numbers. Nothing was sent.")
                return 1
            pick = int(typed) - 1
        key = "".join(letter if letter.isalnum() else "_" for letter in site.upper())
        entries[f"{LOGIN}{key}_USERNAME"], entries[f"{LOGIN}{key}_PASSWORD"] = logins[pick]
    if not entries:
        out("No site was picked. Nothing was sent.")
        return 1

    folder = Path(tempfile.mkdtemp(prefix="persona-logins-"))  # only this user can open it
    file = folder / "entries.json"
    try:
        handle = os.open(str(file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as written:
            json.dump(entries, written)
        command = [modal, "secret", "create", SECRET, "--from-json", str(file)]
        if args.replace:
            command.append("--force")
        code = run(command).returncode
    finally:
        shutil.rmtree(folder, ignore_errors=True)

    if code == 0:
        out(f"Done. The secret {SECRET} holds {len(entries)} entries: " + ", ".join(entries))
        out(f"Rows left alone: {count - len(entries) // 2}. Now delete the export file: it holds every password you saved.")
    else:
        out("Modal did not create the secret. If it says the secret is already there, run this again with --replace at the end.")
    return code


if __name__ == "__main__":
    sys.exit(main())
