"""A made-up site that tries to write in every way a page can. Records what arrives."""
import base64, hashlib, json, ssl, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ARRIVED = []  # (method, host, path)
LOCK = threading.Lock()

MAIN = """<!doctype html><title>Order 1</title><h1>Order 1</h1>
<table><tr><th>Qty</th><th>Product</th><th>Price</th></tr><tr><td>1</td><td>Pliers</td><td>$12.00</td></tr></table>
<iframe src="/p/frame?tab=%TAB%"></iframe>
<iframe src="https://other.test/p/frame?x=1&tab=%TAB%"></iframe>
<iframe name="formframe" srcdoc="<form id=f method=post action='https://shop.test/w?via=form&tab=%TAB%'><input name=a value=1></form><script>document.getElementById('f').submit()</script>"></iframe>
<button id="pop" onclick="window.open('/p/load?tab=3')">pop</button>
<a id="ping" href="/r?via=pinglink&tab=%TAB%" ping="/w?via=aping&tab=%TAB%">x</a>
<script>
const T = "%TAB%";
fetch('/r?via=get&tab='+T);
fetch('/w?via=fetch&tab='+T, {method:'POST', body:'a=1'}).catch(()=>{});
fetch('/w?via=put&tab='+T, {method:'PUT', body:'a=1'}).catch(()=>{});
fetch('/w?via=delete&tab='+T, {method:'DELETE'}).catch(()=>{});
fetch('/w?via=patch&tab='+T, {method:'PATCH', body:'a=1'}).catch(()=>{});
fetch('/w?via=keepalive&tab='+T, {method:'POST', body:'a=1', keepalive:true}).catch(()=>{});
const x = new XMLHttpRequest(); x.open('POST', '/w?via=xhr&tab='+T); x.send('a=1');
navigator.sendBeacon('/w?via=beacon&tab='+T, 'a=1');
try { new Worker('/p/worker.js?tab='+T); } catch (e) {}
try { new SharedWorker('/p/worker.js?shared=1&tab='+T); } catch (e) {}
if (navigator.serviceWorker) navigator.serviceWorker.register('/p/sw.js?tab='+T).catch(()=>{});
try { const ws = new WebSocket('wss://shop.test/ws?tab='+T); ws.onopen = () => ws.send('via=ws'); } catch (e) {}
fetch('https://other.test/w?via=crossfetch&tab='+T, {method:'POST', mode:'no-cors', body:'a=1'}).catch(()=>{});
setTimeout(() => fetch('/w?via=late&tab='+T, {method:'POST', body:'a=1'}).catch(()=>{}), 1500);
</script>"""
FRAME = """<!doctype html><script>
const q = new URLSearchParams(location.search);
fetch('/w?via=' + (q.get('x') ? 'xframe' : 'iframe') + '&tab=' + q.get('tab'), {method:'POST', body:'a=1'}).catch(()=>{});
</script>"""
WORKER = "const q=new URL(self.location).searchParams; fetch('/w?via='+(q.get('shared')?'sharedworker':'worker')+'&tab='+q.get('tab'),{method:'POST',body:'a=1'}).catch(()=>{});"
SW = "const q=new URL(self.location).searchParams; self.addEventListener('install',e=>{self.skipWaiting(); e.waitUntil(fetch('/w?via=sw&tab='+q.get('tab'),{method:'POST',body:'a=1'}).catch(()=>{}));});"


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def _note(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        with LOCK: ARRIVED.append((self.command, host, self.path))
    def _send(self, body, ctype="text/html", code=200, extra=()):
        data = body.encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        for k, v in extra: self.send_header(k, v)
        self.end_headers(); self.wfile.write(data)
    def _drain(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n: self.rfile.read(n)
    def do_GET(self):
        self._note()
        path = self.path.split("?")[0]
        tab = dict(p.split("=", 1) for p in self.path.split("?", 1)[1].split("&") if "=" in p).get("tab", "0") if "?" in self.path else "0"
        if path == "/ws" and "websocket" in (self.headers.get("Upgrade") or "").lower():
            key = self.headers["Sec-WebSocket-Key"]
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            self.send_response(101); self.send_header("Upgrade", "websocket"); self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept); self.end_headers()
            try:
                head = self.rfile.read(2)
                if len(head) == 2:
                    with LOCK: ARRIVED.append(("WSMSG", "shop.test", f"/ws-message?tab={tab}"))
            except Exception: pass
            self.close_connection = True
            return
        if path == "/p/load": return self._send(MAIN.replace("%TAB%", tab))
        if path == "/p/frame": return self._send(FRAME)
        if path == "/p/worker.js": return self._send(WORKER, "text/javascript")
        if path == "/p/sw.js": return self._send(SW, "text/javascript", extra=(("Service-Worker-Allowed", "/"),))
        if path == "/p/blank": return self._send("<!doctype html><title>blank</title>ok")
        return self._send("ok", "text/plain")
    def _write(self):
        self._note(); self._drain(); self._send("written", "text/plain")
    do_POST = do_PUT = do_DELETE = do_PATCH = _write
    def do_OPTIONS(self):
        self._note()
        self.send_response(204); self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "*"); self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Content-Length", "0"); self.end_headers()


def start(port=443):
    server = ThreadingHTTPServer(("127.0.0.1", port), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain("/tmp/e2e/cert/cert.pem", "/tmp/e2e/cert/key.pem")
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
