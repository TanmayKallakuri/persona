"""Feasibility of the browser test: Chrome launched by Playwright with a debugging port, a
plain local server, the guard on a second connection, and no route on the test's own side."""
import socket, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from playwright.sync_api import sync_playwright
import os
sys.path.insert(0, os.environ["REPO"])
from persona.page_guard import page_guard

SEEN = []
PAGE = """<!doctype html><title>t</title><iframe src="http://localhost:%PORT%/frame"></iframe><script>
fetch('/r'); fetch('/w?via=fetch', {method: 'POST', body: 'a'}).catch(() => {});
fetch('/w?via=put', {method: 'PUT', body: 'a'}).catch(() => {});
fetch('/w?via=delete', {method: 'DELETE'}).catch(() => {});
navigator.sendBeacon('/w?via=beacon', 'a'); new Worker('/worker.js');
const f = document.createElement('iframe'); f.srcdoc = "<form id=f method=post action='http://127.0.0.1:%PORT%/w?via=form'></form><script>document.getElementById('f').submit()<\\/script>"; document.body.appendChild(f);
</script>"""
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _go(self):
        SEEN.append((self.command, self.path))
        n = int(self.headers.get("content-length") or 0)
        if n: self.rfile.read(n)
        path = self.path.split("?")[0]
        body = {"/": PAGE.replace("%PORT%", str(PORT)), "/frame": "<script>fetch('/w?via=xframe',{method:'POST',body:'a'}).catch(()=>{})</script>",
                "/worker.js": "fetch('/w?via=worker',{method:'POST',body:'a'}).catch(()=>{})"}.get(path, "ok").encode()
        self.send_response(200); self.send_header("content-type", "text/javascript" if path.endswith(".js") else "text/html")
        self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body)
    do_GET = do_POST = do_PUT = do_DELETE = _go
server = ThreadingHTTPServer(("127.0.0.1", 0), H); PORT = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()
s = socket.socket(); s.bind(("127.0.0.1", 0)); debug_port = s.getsockname()[1]; s.close()
for guarded in (False, True):
    SEEN.clear()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel="chrome", args=[f"--remote-debugging-port={debug_port}", "--no-proxy-server"])
        page = browser.new_page()
        if guarded:
            with page_guard(f"http://127.0.0.1:{debug_port}") as g:
                page.goto(f"http://127.0.0.1:{PORT}/"); page.wait_for_timeout(1500)
                held, n, kept = g.healthy(), g.refused_count, sorted(set(g.refused))
        else:
            page.goto(f"http://127.0.0.1:{PORT}/"); page.wait_for_timeout(1500)
        browser.close()
    writes = sorted({(m, p.split("via=")[-1]) for m, p in SEEN if m != "GET"})
    print(f"guard {'on ' if guarded else 'off'}: GET /r arrived {('GET', '/r') in SEEN}; writes that arrived: {writes or 'none'}")
    if guarded: print(f"   healthy {held}, refused {n}:", [(m, u.split('/', 3)[-1]) for m, u in kept])
