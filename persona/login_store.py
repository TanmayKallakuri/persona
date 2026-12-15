"""Where a site's saved login is kept.

A store has three operations: get a site's login, set it, delete it. KeyringLoginStore
keeps logins in the operating system's credential store. EnvLoginStore reads them from the
process environment, for a host that has a secret store and no credential store.
MemoryLoginStore is for tests. The phone app's own store replaces these later behind the
same operations.

A password leaves a store only inside a Login, and a Login's repr does not show it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Mapping
from urllib.parse import urlsplit

SERVICE = "persona"
FIELDS = ("username", "password", "signin_url", "check_url")
FIELD_CHARS = 300

# Set to "environment" on a host whose logins are in its secret store.
LOGINS_FROM = "PERSONA_LOGINS_FROM"
# Every variable that holds a part of a login starts with this, and no other variable does.
LOGIN_PREFIX = "PERSONA_LOGIN_"


def login_variables(site: str) -> dict[str, str]:
    """The names of the four variables that hold a site's login, by field."""
    key = re.sub(r"[^A-Z0-9]", "_", site.upper())
    return {name: f"{LOGIN_PREFIX}{key}_{name.upper()}" for name in FIELDS}


def _https_host(address: str) -> str:
    try:
        parts = urlsplit(address)
    except ValueError:
        return ""
    return (parts.hostname or "").lower() if parts.scheme == "https" else ""


class LoginStoreError(Exception):
    """A stored login cannot be read. The message never holds a stored value."""


@dataclass(frozen=True)
class Login:
    username: str
    password: str = field(repr=False)
    signin_url: str
    check_url: str


class MemoryLoginStore:
    """Holds logins in memory, for tests."""

    def __init__(self) -> None:
        self._logins: dict[str, Login] = {}

    def get(self, site: str) -> Login | None:
        return self._logins.get(site)

    def set(self, site: str, login: Login) -> None:
        self._logins[site] = login

    def delete(self, site: str) -> bool:
        """Remove the site's login. False when there was none."""
        return self._logins.pop(site, None) is not None


class EnvLoginStore:
    """Reads each login from four environment variables (see login_variables). A person
    puts them in the host's secret store: this store only reads. It applies the checks
    scripts/set_login.py applies before it saves, because nothing else has checked these
    values. site_hosts gives each site's own host.
    """

    def __init__(self, environ: Mapping[str, str], site_hosts: Mapping[str, str]) -> None:
        self._environ = environ
        self._site_hosts = site_hosts

    def get(self, site: str) -> Login | None:
        values = {name: self._environ.get(variable, "") for name, variable in login_variables(site).items()}
        if not any(values.values()):
            return None
        # A message names a field and never quotes what it holds.
        for name, value in values.items():
            if not value.strip() or len(value) > FIELD_CHARS:
                raise LoginStoreError(f"The login for {site} in the environment has no usable {name}.")
        if not _https_host(values["signin_url"]):
            raise LoginStoreError(f"The sign-in address for {site} in the environment is not an https address.")
        site_host = self._site_hosts.get(site, "")
        if not site_host or _https_host(values["check_url"]) != site_host:
            raise LoginStoreError(f"The check address for {site} in the environment is not an https address on the site.")
        return Login(**values)

    def set(self, site: str, login: Login) -> None:
        raise LoginStoreError("A login in the environment is set in the host's secret store, by a person.")

    def delete(self, site: str) -> bool:
        raise LoginStoreError("A login in the environment is removed in the host's secret store, by a person.")


class KeyringLoginStore:
    """Keeps each login in the operating system's credential store through `keyring`:
    service `persona`, entry name the site key, value the four fields as JSON.
    On Windows that is Credential Manager.
    """

    def __init__(self, keyring_module=None) -> None:
        if keyring_module is None:
            import keyring as keyring_module  # main environment only
        self._keyring = keyring_module

    def get(self, site: str) -> Login | None:
        value = self._keyring.get_password(SERVICE, site)
        if value is None:
            return None
        try:
            fields = json.loads(value)
            return Login(**{name: fields[name] for name in FIELDS})
        except (ValueError, TypeError, KeyError):
            # The original error can quote the stored value, so it is not shown.
            raise LoginStoreError(f"The stored login for {site} cannot be read.") from None

    def set(self, site: str, login: Login) -> None:
        fields = {name: getattr(login, name) for name in FIELDS}
        value = json.dumps(fields, ensure_ascii=False, separators=(",", ":"))
        self._keyring.set_password(SERVICE, site, value)

    def delete(self, site: str) -> bool:
        """Remove the site's login. False when there was none."""
        if self._keyring.get_password(SERVICE, site) is None:
            return False
        self._keyring.delete_password(SERVICE, site)
        return True
