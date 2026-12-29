"""Step H: the page block in a real browser, offline.

Run in the main environment: python -m unittest discover -s tests_browser

A local headless Chrome with a remote debugging port, and a small HTTP server on 127.0.0.1
that serves the pages below and records every request it receives. The test connects to
the browser the way the job does and sets no route of its own: only the page block stands
between the page and the server. The whole file is skipped when no local Chrome is found.
"""

import socket
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright

from persona.browser import name_itself, open_page
from persona.page_guard import PageGuardError, page_guard

# Every write the test page makes: the path it asks for and its method.
WRITES = {
    "/w/fetch-post": "POST",
    "/w/fetch-put": "PUT",
    "/w/fetch-patch": "PATCH",
    "/w/fetch-delete": "DELETE",
    "/w/xhr": "POST",
    "/w/beacon": "POST",
    "/w/form": "POST",
    "/w/other-origin": "POST",
    "/w/worker": "POST",
    "/w/late": "POST",
}
OTHER_ORIGIN = "/w/other-origin"  # asked from a frame on localhost, beside 127.0.0.1

PAGE = """<h1>Account</h1>
<iframe src="/frame"></iframe>
<iframe src="http://localhost:{port}/other-frame"></iframe>
<script>
const quiet = () => {{}};
fetch('/w/fetch-post', {{method: 'POST', body: 'x'}}).catch(quiet);
fetch('/w/fetch-put', {{method: 'PUT', body: 'x'}}).catch(quiet);
fetch('/w/fetch-patch', {{method: 'PATCH', body: 'x'}}).catch(quiet);
fetch('/w/fetch-delete', {{method: 'DELETE'}}).catch(quiet);
const request = new XMLHttpRequest();
request.open('POST', '/w/xhr');
request.send('x');
navigator.sendBeacon('/w/beacon', 'x');
new Worker('/worker.js');
setTimeout(() => fetch('/w/late', {{method: 'POST', body: 'x'}}).catch(quiet), 1000);
</script>"""
FRAME = """<form id="f" method="post" action="/w/form"><input name="a" value="b"></form>
<script>document.getElementById('f').submit();</script>"""
OTHER_FRAME = "<script>fetch('/w/other-origin', {method: 'POST', body: 'x'}).catch(() => {});</script>"
# Made-up names under Prime Video's and Amazon's own: they lead to the test's server.
NAMED_HOSTS = "*.primevideo.com"
NAMED = """<h1>Watch history</h1>
<iframe src="http://localhost:{port}/n/other-frame"></iframe>
<iframe src="http://frame.primevideo.com:{port}/n/frame"></iframe>
<script>
fetch('http://api.primevideo.com:{port}/n/other-origin').then((r) => r.text()).then((t) => document.title = t);
fetch('/n/moved');
new Worker('/n/worker.js');
</script>"""
WORKER = "fetch('/w/worker', {method: 'POST', body: 'x'}).catch(() => {});"


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


class Recorder(ThreadingHTTPServer):
    """Serves the test pages and records (method, path) of every request it receives."""

    # The page opens many connections at once. Python's default is to hold five that are
    # waiting to be accepted, and Windows refuses the next one outright, so now and then a
    # write never arrived on GitHub's Windows runner.
    request_queue_size = 128

    def __init__(self):
        self.received: list[tuple[str, str]] = []
        self.asked: dict[str, tuple] = {}  # path to the user agent and the cookie it came with
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), Handler)

    def paths(self, method: str | None = None) -> set[str]:
        with self.lock:
            return {path for seen, path in self.received if method is None or seen == method}

    def writes(self) -> dict[str, str]:
        with self.lock:
            return {path: method for method, path in self.received if method != "GET"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *arguments):
        pass

    def answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        path = self.path.split("?")[0]
        with self.server.lock:
            self.server.received.append((self.command, path))
            self.server.asked[path] = (self.headers.get("User-Agent", ""), self.headers.get("Cookie"))
        port = self.server.server_address[1]
        pages = {
            "/page": ("text/html", PAGE.format(port=port)),
            "/frame": ("text/html", FRAME),
            "/other-frame": ("text/html", OTHER_FRAME),
            "/worker.js": ("text/javascript", WORKER),
            "/n/page": ("text/html", NAMED.format(port=port)),
            "/n/worker.js": ("text/javascript", "fetch('/n/from-worker');"),
        }
        kind, body = pages.get(path, ("text/html", "<p>ok</p>")) if self.command == "GET" else ("text/html", "<p>ok</p>")
        data = body.encode("utf-8")
        moves = {"/n/moved": "/n/landed", "/n/start": f"http://www.primevideo.com:{port}/n/page"}
        self.send_response(302 if path in moves else 200)
        if path in moves:
            self.send_header("Location", moves[path])
        self.send_header("Access-Control-Allow-Origin", "*")
        if path == "/n/page":
            self.send_header("Set-Cookie", "s=made-up")
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = answer


class PageGuardBrowserTest(unittest.TestCase):
    def setUp(self):
        self.playwright = sync_playwright().start()
        self.addCleanup(self.playwright.stop)
        debug_port = free_port()
        try:
            self.chrome = self.playwright.chromium.launch(
                headless=True,
                channel="chrome",
                args=[f"--remote-debugging-port={debug_port}", f"--host-resolver-rules=MAP {NAMED_HOSTS} 127.0.0.1"],
            )
        except Exception:
            raise unittest.SkipTest("no local Chrome was found") from None
        self.addCleanup(self.close_chrome)
        self.cdp_url = f"http://127.0.0.1:{debug_port}"

        self.server = Recorder()
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def close_chrome(self):
        try:
            self.chrome.close()
        except Exception:
            pass

    def load_page(self):
        """Open the test page on a connection of the test's own, which sets no route, and
        wait for the write it makes one second after it loaded."""
        browser = self.playwright.chromium.connect_over_cdp(self.cdp_url)
        try:
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            self.failed_requests = []  # (method, path, the browser's reason), to explain a failure
            page.on(
                "requestfailed",
                lambda request: self.failed_requests.append(
                    (request.method, request.url.split(str(self.port), 1)[-1], request.failure)
                ),
            )
            page.goto(f"http://127.0.0.1:{self.port}/page")
            page.wait_for_timeout(2500)
        finally:
            browser.close()  # disconnects; Chrome stays open

    def address(self, path: str) -> str:
        host = "localhost" if path == OTHER_ORIGIN else "127.0.0.1"
        return f"http://{host}:{self.port}{path}"

    def a_tab(self):
        """A tab of the browser's own context, from a connection beside the page block's."""
        return self.playwright.chromium.connect_over_cdp(self.cdp_url).contexts[0].new_page()

    def named_visit(self, page) -> None:
        """Open an address on Prime Video's made-up host that moves on to the page on another,
        and wait for all the page asks for."""
        page.goto(f"http://start.primevideo.com:{self.port}/n/start")
        asked = {"/n/start", "/n/page", "/n/other-frame", "/n/frame", "/n/other-origin", "/n/landed", "/n/from-worker"}
        until = time.monotonic() + 10
        while not asked <= self.server.paths() and time.monotonic() < until:
            page.wait_for_timeout(50)
        self.assertLessEqual(asked, self.server.paths())
        page.wait_for_function("document.title === '<p>ok</p>'")  # the other origin's answer was readable
        for path in asked - {"/n/other-frame"}:
            self.assertRegex(self.server.asked[path][0], r"^Mozilla/5\.0 .* Agent/Persona$", path)
        self.assertEqual(self.server.asked["/n/landed"][1], "s=made-up")  # the session still goes along

    def test_a_read_of_an_amazon_host_carries_personas_name(self):
        with page_guard(self.cdp_url) as guard:
            self.named_visit(self.a_tab())
            self.assertNotIn("Persona", self.server.asked["/n/other-frame"][0])  # not one of Amazon's hosts
            self.assertTrue(guard.healthy())

    def test_the_browser_a_person_signs_in_with_carries_it_too(self):
        page = self.a_tab()
        name_itself(page, ["www.example.com"])
        page.goto(f"http://127.0.0.1:{self.port}/plain")
        self.assertNotIn("Persona", self.server.asked["/plain"][0])
        name_itself(page, ["www.primevideo.com", "www.amazon.com"])
        self.named_visit(page)

    def test_1_without_the_guard_the_pages_writes_arrive(self):
        self.load_page()
        self.assertIn("/page", self.server.paths("GET"))
        # Chrome stays open after the test's connection closes, so give a slow machine a
        # moment for the last write. If one is still missing, say what the browser reported.
        deadline = time.monotonic() + 15
        while self.server.writes() != WRITES and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.server.writes(), WRITES, f"requests the browser reported as failed: {self.failed_requests}")

    def test_2_with_the_guard_the_read_arrives_and_no_write_does(self):
        with page_guard(self.cdp_url) as guard:
            self.load_page()
            healthy, refused, count = guard.healthy(), list(guard.refused), guard.refused_count
        self.assertLessEqual({"/page", "/frame", "/other-frame", "/worker.js"}, self.server.paths("GET"))
        self.assertEqual(self.server.writes(), {})
        for path, method in WRITES.items():
            self.assertIn((method, self.address(path)), refused, path)
        self.assertEqual(count, len(refused))
        self.assertGreaterEqual(count, len(WRITES))
        self.assertTrue(healthy)

    def test_5_the_jobs_own_page_helper_opens_a_page_while_the_guard_is_on(self):
        """Step L: the page block is set before the kept session is checked, so the check's
        connection opens its page with the block already in place."""

        def read() -> tuple[int, str]:
            with open_page(self.cdp_url) as page:
                response = page.goto(f"http://127.0.0.1:{self.port}/page")
                page.wait_for_timeout(2500)
                return response.status, page.locator("h1").inner_text()

        with page_guard(self.cdp_url) as guard:
            # The job's main thread runs no Playwright of its own when it opens the page.
            # This test's thread does (it launched Chrome), so the helper runs on another.
            with ThreadPoolExecutor(max_workers=1) as pool:
                status, heading = pool.submit(read).result(timeout=120)
            healthy, count = guard.healthy(), guard.refused_count
        self.assertEqual((status, heading), (200, "Account"))  # the read went through
        self.assertEqual(self.server.writes(), {})  # and no write did
        self.assertGreaterEqual(count, len(WRITES))
        self.assertTrue(healthy)

    def test_3_closing_the_browser_while_the_guard_is_on_makes_it_not_healthy(self):
        with page_guard(self.cdp_url) as guard:
            self.assertTrue(guard.healthy())
            self.chrome.close()
            deadline = time.monotonic() + 10
            while guard.healthy() and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertFalse(guard.healthy())

    def test_4_an_address_where_nothing_listens_raises_without_the_address(self):
        port = free_port()
        with self.assertRaises(PageGuardError) as raised:
            with page_guard(f"http://127.0.0.1:{port}/devtools/browser/made-up-token"):
                self.fail("the page block was set")
        text = str(raised.exception)
        for hidden in ("127.0.0.1", str(port), "devtools", "made-up-token"):
            self.assertNotIn(hidden, text)
        self.assertIsNone(raised.exception.__cause__)


if __name__ == "__main__":
    unittest.main()
