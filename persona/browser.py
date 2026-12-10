"""Starts one Kernel cloud browser the way scripts/hello.py does, and always deletes it.
Also the one place that connects Playwright to that browser for the sign-in by code."""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator

from kernel import Kernel
from playwright.sync_api import sync_playwright


class BrowserConnectError(RuntimeError):
    """Playwright could not connect to the Kernel browser."""


@contextmanager
def kernel_browser(api_key: str) -> Iterator[str]:
    """Yield the browser's CDP URL. The URL carries a credential: never print or log it."""
    kernel = Kernel(api_key=api_key)
    # Headless, stealth off. With stealth off Kernel adds no proxy and no CAPTCHA solver.
    browser = kernel.browsers.create(headless=True, stealth=False)
    try:
        if browser.stealth or browser.proxy_id:
            raise RuntimeError("Kernel started the browser with stealth or a proxy. Stopping.")
        yield browser.cdp_ws_url
    finally:
        kernel.browsers.delete_by_id(browser.session_id)


@contextmanager
def open_page(cdp_url: str) -> Iterator:
    """Connect Playwright to the Kernel browser the way scripts/hello.py does and yield its
    page. Leaving the block disconnects Playwright; the browser and its tab stay open."""
    # Playwright's driver logs each call, with what is typed, when DEBUG is set.
    os.environ.pop("DEBUG", None)
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.connect_over_cdp(cdp_url)
        except Exception:
            # The connection URL carries a credential, so the original error is not shown.
            raise BrowserConnectError("Could not connect to the Kernel browser.") from None
        try:
            context = browser.contexts[0] if browser.contexts else browser.new_context()
            yield context.pages[0] if context.pages else context.new_page()
        finally:
            browser.close()
