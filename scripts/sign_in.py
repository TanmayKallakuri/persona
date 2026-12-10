"""Step E: sign a Kernel browser in to a site with its saved login, by code.

    python scripts/sign_in.py --site practicesoftwaretesting

No gateway, no worker and no model call. It stores the trace of the sign-in steps and
prints the outcome. It never prints the login. The browser is deleted whatever happens.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from contextlib import contextmanager
from typing import Iterator

from playwright.sync_api import sync_playwright

from persona import ingest
from persona.browser import kernel_browser
from persona.config import ConfigError, load_config
from persona.guards import host_of
from persona.login_store import KeyringLoginStore, LoginStoreError
from persona.mapping import SITES
from persona.signin import SIGNED_IN, sign_in


@contextmanager
def open_page(cdp_url: str) -> Iterator:
    """Connect Playwright to the Kernel browser the way scripts/hello.py does."""
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.connect_over_cdp(cdp_url)
        except Exception:
            # The connection URL carries a credential, so the original error is not shown.
            raise RuntimeError("Could not connect to the Kernel browser.") from None
        try:
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            yield context.pages[0] if context.pages else context.new_page()
        finally:
            browser.close()


def main(argv: list[str] | None = None, store=None) -> int:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--site", required=True, choices=sorted(SITES))
    site = parser.parse_args(argv).site
    store = store if store is not None else KeyringLoginStore()

    try:
        login = store.get(site)
    except LoginStoreError as error:
        print(error, file=sys.stderr)
        return 1
    if login is None:
        print(
            f"No login is stored for {site}. "
            f"Run scripts/set_login.py --site {site} first, in your own terminal.",
            file=sys.stderr,
        )
        return 1

    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1

    # Playwright's driver logs each call, with what is typed, when DEBUG is set.
    os.environ.pop("DEBUG", None)

    run_id = str(uuid.uuid4())
    print(f"Site: {site}")
    print(f"Run id: {run_id}")
    print("Starting the browser and signing in...")
    with kernel_browser(config.kernel_api_key) as cdp_url:
        with open_page(cdp_url) as page:
            result = sign_in(page, login, host_of(SITES[site]))

    print(f"Outcome: {result.outcome}" + (f" ({result.error_class})" if result.error_class else ""))
    if result.outcome != SIGNED_IN:
        print(f"Reason code: {result.outcome}")
    print(f"Steps: {len(result.steps)}")

    body: dict = {"site": site, "run_id": run_id, "trace_steps": result.steps}
    if result.danger_kind:
        body["danger"] = [{"kind": result.danger_kind, "detail": {}}]
    status_code, text = ingest.send(config.ingest_url, config.ingest_token, body)
    print(f"Ingest replied {status_code}: {text}")
    return 0 if result.outcome == SIGNED_IN and status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
