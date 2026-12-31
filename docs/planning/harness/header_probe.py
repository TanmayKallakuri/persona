"""Does Playwright show a refusal header on a cross-origin no-cors fetch that Chrome blocks
as an opaque response? A local stand-in for Kernel's branded 403."""
import ssl, threading, http.server
from playwright.sync_api import sync_playwright

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host == "shop.test-probe.example":
            body = b"<!doctype html><title>shop</title><p>listed page</p>"
            self.send_response(200); self.send_header("Content-Type", "text/html")
        else:
            body = b"<!doctype html><html><body><h1>Blocked by network policy</h1></body></html>"
            self.send_response(403); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Kernel-Proxy-Error", "network_policy_denied")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 443), H)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain("/tmp/e2e/cert/cert.pem", "/tmp/e2e/cert/key.pem")
srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
threading.Thread(target=srv.serve_forever, daemon=True).start()

with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", headless=True,
        args=["--no-proxy-server", "--host-resolver-rules=MAP * 127.0.0.1", "--ignore-certificate-errors"])
    page = b.new_page()
    seen, failed = [], []
    page.on("response", lambda r: seen.append(r))
    page.on("requestfailed", lambda r: failed.append((r.url, r.failure)))
    page.goto("https://shop.test-probe.example/")
    for mode in ("no-cors", "cors"):
        n, f = len(seen), len(failed)
        page.evaluate("([u, m]) => fetch(u, {mode: m}).then(r => r.type + ' ' + r.status, e => 'js error')", ["https://blocked.test-probe.example/x?" + mode, mode])
        page.wait_for_timeout(700)
        for r in seen[n:]:
            print(f"{mode:8} response status {r.status} | headers.get -> {r.headers.get('x-kernel-proxy-error')!r} | header_value -> {r.header_value('x-kernel-proxy-error')!r} | all_headers has it: {'x-kernel-proxy-error' in r.all_headers()} | headers count {len(r.headers)}")
        for u, why in failed[f:]:
            print(f"{mode:8} request failed: {why}")
    r = page.goto("https://blocked.test-probe.example/nav")
    print(f"navigate response status {r.status} | headers.get -> {r.headers.get('x-kernel-proxy-error')!r} | header_value -> {r.header_value('x-kernel-proxy-error')!r}")
    b.close()
srv.shutdown()
