"""Starts one Kernel cloud browser the way scripts/hello.py does, and always deletes it."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from kernel import Kernel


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
