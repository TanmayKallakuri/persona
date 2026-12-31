import sys, pathlib
from playwright.sync_api import sync_playwright
path = pathlib.Path("/tmp/idry/last_page.txt").read_text().strip()
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, channel="chrome", args=["--no-proxy-server"])
    page = b.new_page(viewport={"width": 1180, "height": 1400}); errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto("file://" + path); page.wait_for_timeout(300)
    for s in page.locator("summary").all(): s.click()
    page.wait_for_timeout(200)
    body = page.inner_text("body")
    print("errors:", errors or "none", "| HACKED:", page.evaluate("window.HACKED"), "| title:", page.title(),
          "| counted cards:", page.locator("#behaviour .card").count(), "| subject cards:", page.locator("#interests .card").count(),
          "| brand cards:", page.locator("#brands .card").count(), "| script elements:", page.locator("script").count(),
          "| hostile text shown as text:", "</script><script>window.HACKED=1</script>" in body,
          "| 'Mostly' lines:", sum(1 for x in page.locator(".card p.more").all() if x.inner_text().startswith("Mostly")),
          "| footer says founders:", "Users are never shown it" in body)
    page.screenshot(path="/tmp/idry/built_page.png")
    b.close()
