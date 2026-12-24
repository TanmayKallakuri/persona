"""Runs the step J branch's own scripts/traits.py against a made-up endpoint for the new
contract, with a made-up model. Usage: drive_j.py <repo> <case> [n] [payload_out]"""
import contextlib, importlib.util, io, json, os, sys, tempfile, threading, types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, "/tmp/idry")
import fake_backend as fb
repo, case = Path(sys.argv[1]), sys.argv[2]
n = int(sys.argv[3]) if len(sys.argv) > 3 else 165
sys.path.insert(0, str(repo))
searches = fb.make_searches(n)
stored, bodies = {}, []
if case == "resume":  # the first 80 are already labelled from an earlier run
    for s in searches[:80]:
        stored[s["id"]] = {"state": "labelled", "subject": "desk lamps", "brand": None}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, status, body):
        data = json.dumps(body).encode(); self.send_response(status)
        self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        bodies.append(body); op = body.get("op")
        if not self.path.endswith("/persona") or self.headers.get("x-ingest-token") != fb.TOKEN: return self._send(401, {"error": "invalid token"})
        if op == "inputs":
            page = body.get("page", 0); rows = searches[page * 200:(page + 1) * 200]
            return self._send(200, {"searches": [dict(s, label=stored.get(s["id"])) for s in rows], "page": page, "pages": (len(searches) + 199) // 200, "total": len(searches)})
        if op == "labels":
            if case == "labels_refused": return self._send(400, {"error": "a label is not valid"})
            for l in body["labels"]: stored[l["id"]] = {"state": l["state"], "subject": l.get("subject"), "brand": l.get("brand")}
            return self._send(200, {"stored": len(body["labels"])})
        if op == "publish":
            covered = sum(1 for s in searches if stored.get(s["id"], {}).get("state") in ("labelled", "sensitive"))
            if searches and covered * 5 < len(searches) * 4: return self._send(400, {"error": f"labels cover {covered} of {len(searches)} searches"})
            left = {"sensitive": sum(1 for v in stored.values() if v["state"] == "sensitive"), "unknown": sum(1 for v in stored.values() if v["state"] == "unknown"), "unlabelled": len(searches) - len(stored)}
            return self._send(200, {"maker": body["maker"], "counted": 6, "stored": len(body["traits"]), "searches": len(searches) - left["sensitive"] - left["unknown"] - left["unlabelled"], "left_out": left})
        return self._send(400, {"error": "op must be one of inputs, labels, publish, read"})
server = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=server.serve_forever, daemon=True).start()
os.environ.update({"INGEST_URL": f"http://127.0.0.1:{server.server_address[1]}/functions/v1/ingest", "INGEST_TOKEN": fb.TOKEN, "TINFOIL_API_KEY": "dry-run", "KERNEL_API_KEY": "dry-run"})
spec = importlib.util.spec_from_file_location("traits_script", repo / "scripts" / "traits.py"); ts = importlib.util.module_from_spec(spec); spec.loader.exec_module(ts)
from persona.gateway import ModelCallTimeout
import persona.spend as spend
spend_file = Path(tempfile.mkdtemp()) / "spend.json"
ts.SpendGuard = lambda cap_usd: spend.SpendGuard(cap_usd=cap_usd, path=spend_file)
calls = []
KNOWN = ["running shoes", "phone chargers", "desk lamps", "coffee beans", "usb cables", "hiking boots", "notebooks", "yoga mats", "water bottles", "board games", "headphones"]
BRANDS = ["nike", "adidas", "anker", "lavazza", "moleskine", "hydro flask", "sony"]
def fake_caller(model_id, messages, schema, schema_name):
    calls.append(messages)
    if case == "third_call_fails" and len(calls) == 3: raise ModelCallTimeout
    labels = []
    for line in messages[-1]["content"].split("\n"):
        i, _, words = line.partition(": "); i = int(i)
        if case == "weak_model" and i % 4: continue          # the model labels a quarter
        if i % 23 == 5: continue                            # a search the reply skips
        labels.append({"i": i, "subject": next((k for k in KNOWN if k in words), "kitchen tools"), "brand": next((b for b in BRANDS if b in words), None), "sensitive": i % 17 == 3})
    content = json.dumps({"labels": labels})
    usage = types.SimpleNamespace(prompt_tokens=sum(len(m["content"]) for m in messages) // 4, completion_tokens=len(content) // 4)
    return types.SimpleNamespace(usage=usage, choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=content))])
ts.caller_for = lambda provider, config: fake_caller
class Cap(io.TextIOWrapper):
    def __init__(self): super().__init__(io.BytesIO(), encoding="utf-8", write_through=True)
    def getvalue(self): self.flush(); return self.buffer.getvalue().decode("utf-8")
out, err = Cap(), Cap()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
    try: code = ts.main(["--user", fb.USER, "--tz", "America/Los_Angeles"])
    except SystemExit as e: code = f"SystemExit {e.code}"
    except Exception as e: code = f"RAISED {type(e).__name__}: {e}"
printed = out.getvalue() + err.getvalue()
print(f"=== {case}, {n} searches: exit {code}"); print(out.getvalue().rstrip() or "(nothing printed)")
if err.getvalue().strip(): print("stderr:", err.getvalue().strip()[:300])
print("leaks in what was printed:", [w for w in ["running", "shoes", "nike", "lamps", "kitchen", "HACKED", fb.TOKEN] if w.lower() in printed.lower()] or "none")
ops = [b.get("op") for b in bodies]
print("backend calls:", {o: ops.count(o) for o in dict.fromkeys(ops)}, "| body keys:", {b["op"]: sorted(k for k in b if k != "op") for b in bodies})
print("model calls:", len(calls), "| lines per call:", [len(m[-1]["content"].split("\n")) for m in calls], "| messages per call:", [len(m) for m in calls],
      "| subjects line from call 2:", all("Subjects already used" in m[1]["content"] for m in calls[1:]) if len(calls) > 1 else "n/a",
      "| call 1 has none:", (len(calls[0]) == 2) if calls else "n/a")
lab = [l for b in bodies if b.get("op") == "labels" for l in b["labels"]]
print("labels sent:", {s: sum(1 for l in lab if l["state"] == s) for s in ("labelled", "sensitive", "unknown")}, "| sensitive or unknown with text:", sum(1 for l in lab if l["state"] != "labelled" and (l.get("subject") or l.get("brand"))), "| biggest labels call:", max([len(b["labels"]) for b in bodies if b.get("op") == "labels"] or [0]))
pub = [b for b in bodies if b.get("op") == "publish"]
if pub and len(sys.argv) > 4:
    index = {s["id"]: k for k, s in enumerate(searches)}
    groups = {}
    for sid, v in stored.items(): groups.setdefault((v["state"], v["subject"], v["brand"]), []).append(index[sid])
    Path(sys.argv[4]).write_text(json.dumps({"maker": pub[-1]["maker"], "version": pub[-1]["version"], "tz": pub[-1]["tz"],
        "groups": [{"state": k[0], "subject": k[1], "brand": k[2], "i": sorted(v)} for k, v in groups.items()],
        "traits": [dict(t, evidence=[index[e] for e in t["evidence"]]) for t in pub[-1]["traits"]]}, separators=(",", ":")))
    print("publish:", {k: pub[-1][k] for k in ("maker", "version", "tz")}, "traits", len(pub[-1]["traits"]))
