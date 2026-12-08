"""Step 1: prove the cloud browser and the model both connect.

Starts one Kernel browser, reads the title of example.com, asks the model for a
one-sentence description of it, prints the result and the spend, and closes the browser.
"""

from __future__ import annotations

import sys

from kernel import Kernel
from playwright.sync_api import sync_playwright
from tinfoil import TinfoilAI

from persona.config import ConfigError, load_config
from persona.spend import SpendCapReached, SpendFileError, SpendGuard, cost_usd

URL = "https://example.com"
MODEL = "deepseek-v4-1-flash"  # DeepSeek V4.1 Flash on Tinfoil


def read_title(kernel: Kernel) -> str:
    # Headless, stealth off. With stealth off Kernel adds no proxy and no CAPTCHA solver.
    kernel_browser = kernel.browsers.create(headless=True, stealth=False)
    try:
        if kernel_browser.stealth or kernel_browser.proxy_id:
            raise RuntimeError("Kernel started the browser with stealth or a proxy. Stopping.")
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.connect_over_cdp(kernel_browser.cdp_ws_url)
            except Exception:
                # The connection URL carries a credential, so the original error is not shown.
                raise RuntimeError("Could not connect to the Kernel browser.") from None
            try:
                context = browser.contexts[0] if browser.contexts else browser.new_context()
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(URL)
                return page.title()
            finally:
                browser.close()
    finally:
        kernel.browsers.delete_by_id(kernel_browser.session_id)


def main() -> int:
    sys.stdout.reconfigure(errors="replace")
    try:
        config = load_config()
    except ConfigError as error:
        print(f"Config error: {error}", file=sys.stderr)
        return 1

    guard = SpendGuard(cap_usd=config.daily_cap_usd)
    try:
        guard.check()  # do not start a browser when the model call would be refused
    except (SpendCapReached, SpendFileError) as error:
        print(error, file=sys.stderr)
        return 1

    title = read_title(Kernel(api_key=config.kernel_api_key))
    print(f"Page title: {title}")

    def ask_model():
        client = TinfoilAI(api_key=config.tinfoil_api_key)
        return client.chat.completions.create(
            model=MODEL,
            messages=[
                {
                    "role": "user",
                    "content": f"A web page has the title {title!r}. "
                    "Describe the page in one sentence.",
                }
            ],
        )

    try:
        response = guard.call(MODEL, ask_model)
    except (SpendCapReached, SpendFileError) as error:
        print(error, file=sys.stderr)
        return 1

    usage = response.usage
    print(f"Model reply: {response.choices[0].message.content}")
    print(f"Tokens: {usage.prompt_tokens} in, {usage.completion_tokens} out")
    print(f"This call: ${cost_usd(MODEL, usage.prompt_tokens, usage.completion_tokens):.6f}")
    print(f"Spend today: ${guard.total_today():.6f} of ${guard.cap_usd:.2f} cap")
    return 0


if __name__ == "__main__":
    sys.exit(main())
