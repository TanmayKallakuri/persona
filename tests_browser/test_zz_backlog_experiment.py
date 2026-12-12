"""TEMPORARY, removed before merge: how often does a write go missing, by listen backlog?

Runs the control scenario of test_page_guard_browser several times with Python's default
backlog of 5 and with 128, on the same machine, and prints one line for each.
"""

import sys
import threading
import time
import unittest

from playwright.sync_api import sync_playwright

import test_page_guard_browser as base

RUNS = 15


def one_run(playwright, backlog: int):
    recorder = type("Sized", (base.Recorder,), {"request_queue_size": backlog})()
    threading.Thread(target=recorder.serve_forever, daemon=True).start()
    port = recorder.server_address[1]
    debug_port = base.free_port()
    chrome = playwright.chromium.launch(headless=True, channel="chrome", args=[f"--remote-debugging-port={debug_port}"])
    failed = []
    try:
        browser = playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{debug_port}")
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else context.new_page()
        page.on("requestfailed", lambda r: failed.append((r.method, r.url.split(str(port), 1)[-1], r.failure)))
        page.goto(f"http://127.0.0.1:{port}/page")
        deadline = time.monotonic() + 6
        while recorder.writes() != base.WRITES and time.monotonic() < deadline:
            time.sleep(0.1)
        browser.close()
        missing = sorted(set(base.WRITES) - set(recorder.writes()))
    finally:
        chrome.close()
        recorder.shutdown()
        recorder.server_close()
    return missing, failed


class BacklogExperiment(unittest.TestCase):
    def test_measure(self):
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        try:
            playwright.chromium.launch(headless=True, channel="chrome").close()
        except Exception:
            raise unittest.SkipTest("no local Chrome was found") from None
        for backlog in (5, 128, 5, 128):
            bad, reasons = [], []
            for _ in range(RUNS):
                missing, failed = one_run(playwright, backlog)
                if missing:
                    bad.append(missing)
                    reasons.extend(failed)
            print(f"EXPERIMENT backlog={backlog} runs={RUNS} runs_with_a_missing_write={len(bad)} missing={bad} reasons={sorted(set(map(str, reasons)))}", file=sys.stderr, flush=True)
