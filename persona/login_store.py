"""Where a site's saved login is kept.

A store has three operations: get a site's login, set it, delete it. KeyringLoginStore
keeps logins in the operating system's credential store. MemoryLoginStore is for tests.
The phone app's own store replaces KeyringLoginStore later behind the same operations.

A password leaves a store only inside a Login, and a Login's repr does not show it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

SERVICE = "persona"
FIELDS = ("username", "password", "signin_url", "check_url")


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
