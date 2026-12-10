"""Step E: save a site's login in the login store. Run by a person, in their own terminal.

    python scripts/set_login.py --site practicesoftwaretesting
    python scripts/set_login.py --site practicesoftwaretesting --delete

It asks for the username, the sign-in address, the check address and the password. The
check address is an account page that only a signed-in visitor can stay on. It prints the
site key and the two hosts, never a value that was typed in.

Coding agents never run this script and never pipe input into it.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from urllib.parse import urlsplit

from persona.guards import host_of
from persona.login_store import KeyringLoginStore, Login
from persona.mapping import SITES

FIELD_CHARS = 300


def https_host(address: str) -> str:
    """The host of an https address, or "" when the address is not https."""
    try:
        parts = urlsplit(address)
    except ValueError:
        return ""
    return (parts.hostname or "").lower() if parts.scheme == "https" else ""


def field_problem(name: str, value: str) -> str:
    if not value.strip():
        return f"The {name} is empty."
    if len(value) > FIELD_CHARS:
        return f"The {name} is over {FIELD_CHARS} characters."
    return ""


def refuse(problem: str) -> int:
    print(f"Not saved. {problem}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None, store=None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--site", required=True, choices=sorted(SITES))
    parser.add_argument("--delete", action="store_true", help="remove the site's login")
    arguments = parser.parse_args(argv)
    site = arguments.site
    site_host = host_of(SITES[site])
    store = store if store is not None else KeyringLoginStore()

    if arguments.delete:
        if store.delete(site):
            print(f"Deleted the login for {site}.")
        else:
            print(f"No login is stored for {site}.")
        return 0

    username = input("Username: ")
    problem = field_problem("username", username)
    if problem:
        return refuse(problem)

    signin_url = input("Sign-in address: ")
    problem = field_problem("sign-in address", signin_url)
    if problem:
        return refuse(problem)
    signin_host = https_host(signin_url)
    if not signin_host:
        return refuse("The sign-in address must be an https address.")

    check_url = input("Check address (an account page only a signed-in visitor can stay on): ")
    problem = field_problem("check address", check_url)
    if problem:
        return refuse(problem)
    check_host = https_host(check_url)
    if not check_host:
        return refuse("The check address must be an https address.")
    if check_host != site_host:
        return refuse(f"The check address must be on {site_host}.")

    password = getpass.getpass("Password: ")
    problem = field_problem("password", password)
    if problem:
        return refuse(problem)

    try:
        store.set(site, Login(username, password, signin_url, check_url))
    except Exception as error:
        # Only the class name: the error's text can quote what was being stored.
        return refuse(f"The login store raised {type(error).__name__}.")
    print(f"Saved the login for {site}. Sign-in host: {signin_host}. Check host: {check_host}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
