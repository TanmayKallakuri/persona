"""A made-up persona endpoint for dry runs. It keeps the database's rules for store, as
read from the applied migration, so a payload the real function would refuse is refused
here too. Nothing here is real data."""
import json, re, sys, threading, uuid, random
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

TOKEN = "dry-run-token-not-a-secret"
USER = "11111111-2222-4333-8444-555555555555"
SLOTS = ["weekday_early", "weekday_daytime", "weekday_evening", "weekend_day", "night"]
NAME = {k: re.compile(rf"^{k}:[a-z0-9][a-z0-9 &+./'-]{{0,58}}$") for k in ("interest", "brand")}
MAKER = re.compile(r"^model:[a-z0-9_.-]{1,60}$")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

def make_searches(n, seed=7):
    rnd = random.Random(seed)
    things = [("running shoes", "nike"), ("running shoes", "adidas"), ("phone chargers", "anker"), ("desk lamps", None),
              ("coffee beans", "lavazza"), ("usb cables", "anker"), ("hiking boots", None), ("notebooks", "moleskine"),
              ("yoga mats", None), ("water bottles", "hydro flask"), ("board games", None), ("headphones", "sony")]
    out = []
    for i in range(n):
        subject, brand = things[rnd.randrange(len(things))] if i % 9 else things[0]
        words = f"{brand + ' ' if brand and rnd.random() < 0.6 else ''}{subject} {rnd.choice(['cheap', 'best', 'for men', 'pack of 2', ''])}".strip()
        if i == 5: words = "</script><script>window.HACKED=1</script> desk lamps"
        if i == 6: words = "desk lamps line\x00break " + "x" * 300
        if i == 7: words = "onion rings maker"
        out.append({"id": str(uuid.UUID(int=rnd.getrandbits(128), version=4)), "keywords": words,
                    "month": f"2026-{1 + (i * 12) // n:02d}", "slot": SLOTS[rnd.randrange(5)] if i % 11 else SLOTS[2]})
    return out

class State:
    def __init__(self, n):
        self.searches = make_searches(n); self.stored = []; self.calls = []; self.refusals = []

def check_store(state, body):
    maker, traits = body.get("maker"), body.get("traits")
    if not isinstance(maker, str) or not MAKER.match(maker): return "maker must be model: and a model id"
    if not isinstance(traits, list): return "traits must be a list"
    if len(traits) > 100: return "at most 100 traits"
    ids = {s["id"] for s in state.searches}; names = set()
    for t in traits:
        if not isinstance(t, dict): return "a trait must be an object"
        kind, name, value, conf, ev = t.get("kind"), t.get("name"), t.get("value"), t.get("confidence"), t.get("evidence")
        if kind not in NAME: return "kind must be interest or brand"
        if not isinstance(name, str) or not NAME[kind].match(name): return f"bad name"
        if name in names: return "a name is given twice"
        names.add(name)
        if not isinstance(value, dict) or len(json.dumps(value)) > 4000: return "value must be an object of at most 4000 characters"
        if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 1: return "confidence must be 0 to 1"
        if not isinstance(ev, list) or not 1 <= len(ev) <= 200: return "evidence must hold 1 to 200 ids"
        if not all(isinstance(e, str) and UUID.match(e) for e in ev): return "evidence must be uuids"
        if len(set(ev)) != len(ev) or not set(ev) <= ids: return "evidence must be events of that user"
    return None

def serve(state, port=0):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, status, body):
            data = json.dumps(body).encode(); self.send_response(status)
            self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            state.calls.append((self.path, body.get("op"), sorted(body)))
            if not self.path.endswith("/persona"): return self._send(404, {"error": "wrong path"})
            if self.headers.get("x-ingest-token") != TOKEN: return self._send(401, {"error": "invalid token"})
            if body.get("user_id") != USER: return self._send(400, {"error": "user not found"})
            op = body.get("op")
            if op in ("compute", "inputs"):
                try: ZoneInfo(body.get("tz") or "UTC")
                except Exception: return self._send(400, {"error": "unknown time zone"})
            if op == "compute": return self._send(200, {"maker": "sql:behaviour_v1", "searches": len(state.searches), "traits": 6 if len(state.searches) >= 20 else 0})
            if op == "inputs": return self._send(200, {"searches": state.searches[-400:]})
            if op == "store":
                problem = check_store(state, body)
                if problem: state.refusals.append(problem); return self._send(400, {"error": problem})
                state.stored = body["traits"]; state.maker = body["maker"]
                return self._send(200, {"maker": body["maker"], "stored": len(body["traits"])})
            if op == "read":
                by_id = {s["id"]: s for s in state.searches}
                traits = [{"name": t["name"], "kind": t["kind"], "maker": state.maker, "value": t["value"], "confidence": t["confidence"],
                           "computed_at": "2026-12-11T23:00:00+00:00", "from": "2026-01-01", "to": "2026-12-01", "evidence_count": len(t["evidence"]),
                           "evidence": [{"id": e, "site": "amazon", "type": "searched", "date": by_id[e]["month"] + "-01", "label": by_id[e]["keywords"]} for e in t["evidence"][:12]]}
                          for t in state.stored]
                n = len(state.searches)
                traits.append({"name": "activity_by_time", "kind": "behaviour", "maker": "sql:behaviour_v1",
                               "value": {"timezone": "America/Los_Angeles", "searches": n, "by_slot": {"night": n}, "share_by_slot": {"night": 1.0}, "busiest_slot": "night"},
                               "confidence": 1, "computed_at": "2026-12-11T23:00:00+00:00", "from": "2026-01-01", "to": "2026-12-01", "evidence_count": n, "evidence": []})
                return self._send(200, {"user_id": USER, "read_at": "2026-12-11T23:00:00+00:00",
                                        "sources": [{"site": "amazon", "type": "searched", "collector": "export", "events": n, "first": "2026-01-01", "last": "2026-12-01"}], "traits": traits})
            return self._send(400, {"error": "op must be one of compute, inputs, store, read"})
    server = ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
