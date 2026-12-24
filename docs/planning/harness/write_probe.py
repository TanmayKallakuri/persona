"""Which writes reach a made-up site, with and without a branch's page guard.\n   python write_probe.py none            (no guard: the control)\n   REPO=/tmp/<worktree> python write_probe.py guard"""
import json, subprocess, sys, tempfile, time, urllib.request
from contextlib import contextmanager, nullcontext
from playwright.sync_api import sync_playwright
import write_probe_site as probe_server
mode = sys.argv[1]
PORT = 9444; CDP = f"http://127.0.0.1:{PORT}"

@contextmanager
def chrome():
    profile = tempfile.mkdtemp(prefix="chrome-h-")
    proc = subprocess.Popen(["/opt/google/chrome/chrome", "--headless=new", "--no-sandbox", f"--remote-debugging-port={PORT}",
        f"--user-data-dir={profile}", "--host-resolver-rules=MAP * 127.0.0.1", "--ignore-certificate-errors", "--no-proxy-server", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try: urllib.request.urlopen(CDP + "/json/version", timeout=1).read(); break
            except Exception: time.sleep(0.2)
        yield
    finally:
        proc.terminate(); proc.wait(timeout=10)

server = probe_server.start()
import os
from contextlib import contextmanager as _cm
@_cm
def branch_guard(cdp):
    sys.path.insert(0, os.environ["REPO"])
    from persona.page_guard import page_guard
    with page_guard(cdp) as g:
        state = {"error": None}
        yield g.refused, state
        state["error"] = None if g.healthy() else "not healthy at the end"
with chrome():
    guard = nullcontext(([], {"error": None})) if mode == "none" else branch_guard(CDP)
    with guard as (refused, state):
        with sync_playwright() as p:           # the actor: a different connection, as the worker is
            browser = p.chromium.connect_over_cdp(CDP)
            context = browser.contexts[0]; page = context.pages[0]
            page.goto("https://shop.test/p/load?tab=1"); page.wait_for_timeout(3500)
            session = context.new_cdp_session(page)
            session.send("Target.createTarget", {"url": "https://shop.test/p/load?tab=2"})   # a new tab, opened by the actor
            page.wait_for_timeout(3500)
            if page.url.endswith('tab=1'):
                try: page.click('#pop', timeout=3000); page.wait_for_timeout(3500)
                except Exception as e: print('pop click failed', type(e).__name__)
            try: page.click("#ping", timeout=3000)
            except Exception as e: print("ping click failed", type(e).__name__)
            page.wait_for_timeout(1500)
            title = page.title()
            browser.close()
        time.sleep(0.5)
        refused = list(refused); err = state["error"]
server.shutdown()
arrived = list(probe_server.ARRIVED)
def via(path):
    q = dict(x.split("=", 1) for x in path.split("?", 1)[1].split("&") if "=" in x) if "?" in path else {}
    return q.get("via", path.split("?")[0]), q.get("tab", "-")
writes = sorted({(m, *via(p)) for m, h, p in arrived if m not in ("GET", "HEAD", "OPTIONS")})
reads = sorted({via(p)[0] for m, h, p in arrived if m == "GET"})
print(f"[{mode}] guard error: {err}")
print(f"[{mode}] writes that reached the server ({len(writes)}):")
for w in writes: print("   ", w)
print(f"[{mode}] refused by the guard: {len(refused)} ->", sorted({(m, via(u)[0], via(u)[1]) for m, u in refused}))
print(f"[{mode}] GET control arrived: {'get' in reads}; pages served: {sorted(r for r in reads if r.startswith('/p'))}")
