"""Which login store this machine has, and which sites it can sign in to."""

from __future__ import annotations

from typing import Iterable, MutableMapping

from persona.guards import host_of
from persona.login_store import LOGIN_PREFIX, LOGINS_FROM, EnvLoginStore, KeyringLoginStore, LoginStoreError
from persona.mapping import SITES


def machine_logins(environ: MutableMapping[str, str], take: bool = False):
    """The store this machine's logins are in.

    take=True removes every login variable from the environment, whichever store is used,
    so that no process started after that inherits a login. The welcome asks for that. A
    pickup does not: it passes them on to the welcome it starts.
    """
    held = {name: value for name, value in environ.items() if name.upper().startswith(LOGIN_PREFIX)}
    if take:
        for name in held:
            del environ[name]
    if environ.get(LOGINS_FROM, "") != "environment":
        return KeyringLoginStore()
    return EnvLoginStore(held, {site: host_of(address) for site, address in SITES.items()})


def ready_sites(logins, sites: Iterable[str] | None = None) -> tuple[list[str], list[str]]:
    """The sites this machine can sign in to: those with a saved login that passes the
    store's checks. Also one line for each login that is there and cannot be used. A line
    names the site and what is wrong, and never a value."""
    ready: list[str] = []
    problems: list[str] = []
    for site in sorted(SITES if sites is None else sites):
        try:
            if logins.get(site) is not None:
                ready.append(site)
        except LoginStoreError as error:
            problems.append(str(error))
        except Exception as error:  # a credential store that cannot be opened at all
            problems.append(f"The login store could not be read for {site} ({type(error).__name__}).")
    return ready, problems
