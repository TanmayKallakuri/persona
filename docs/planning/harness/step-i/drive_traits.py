"""Runs the branch's own scripts/traits.py and scripts/persona_page.py against the made-up
endpoint, with a made-up model. Usage: drive_traits.py <repo> <case> [n]"""
import contextlib, importlib.util, io, json, os, re, sys, tempfile, types
from pathlib import Path
sys.path.insert(0, "/tmp/idry")
import fake_backend as fb
repo, case = Path(sys.argv[1]), sys.argv[2]
n = int(sys.argv[3]) if len(sys.argv) > 3 else 180
sys.path.insert(0, str(repo))
state = fb.State(n); server = fb.serve(state)
os.environ.update({"INGEST_URL": f"http://127.0.0.1:{server.server_address[1]}/functions/v1/ingest", "INGEST_TOKEN": fb.TOKEN,
                   "TINFOIL_API_KEY": "dry-run", "KERNEL_API_KEY": "dry-run"})
if case == "wrong_token": os.environ["INGEST_TOKEN"] = "another-token"

def load(name):
    spec = importlib.util.spec_from_file_location(name, repo / "scripts" / f"{name}.py"); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
traits_script, page_script = load("traits"), load("persona_page")
from persona.gateway import ModelCallTimeout
import persona.spend as spend
spend_file = Path(tempfile.mkdtemp()) / "spend.json"
traits_script.SpendGuard = lambda cap_usd: spend.SpendGuard(cap_usd=cap_usd, path=spend_file)
seen = {}
def fake_caller(model_id, messages, schema, schema_name):
    seen["messages"], seen["model"], seen["schema_name"] = messages, model_id, schema_name
    if case == "timeout": raise ModelCallTimeout
    if case == "call_fails": raise RuntimeError("made-up-provider-text")
    lines = messages[1]["content"].split("\n")
    labels = []
    known = ["running shoes", "phone chargers", "desk lamps", "coffee beans", "usb cables", "hiking boots", "notebooks", "yoga mats", "water bottles", "board games", "headphones"]
    brands = ["nike", "adidas", "anker", "lavazza", "moleskine", "hydro flask", "sony"]
    for line in lines:
        i, _, words = line.partition(": ")
        subject = next((k for k in known if k in words), "kitchen tools")
        brand = next((b for b in brands if b in words), None)
        labels.append({"i": int(i), "subject": subject.upper() if int(i) % 13 == 0 else subject, "brand": brand, "sensitive": int(i) % 17 == 3})
    if case == "hostile_model":
        labels[1]["subject"] = "<script>alert(1)</script>"; labels[2]["subject"] = "a b c d"; labels[4]["brand"] = "rolex"
        labels[8]["sensitive"] = "yes"; labels.append({"i": 0, "subject": "second copy", "brand": None, "sensitive": False})
        labels.append({"i": 99999, "subject": "out of range", "brand": None, "sensitive": False}); labels.append("not an object")
        labels[7]["brand"] = "on"
    content = json.dumps({"labels": labels})
    if case == "cut_off": content = content[: len(content) // 2]
    if case == "not_object": content = json.dumps(labels)
    usage = types.SimpleNamespace(prompt_tokens=sum(len(m["content"]) for m in messages) // 4, completion_tokens=len(content) // 4)
    return types.SimpleNamespace(usage=usage, choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=content))])
traits_script.caller_for = lambda provider, config: fake_caller

class Cap(io.TextIOWrapper):
    def __init__(self): super().__init__(io.BytesIO(), encoding="utf-8", write_through=True)
    def getvalue(self): self.flush(); return self.buffer.getvalue().decode("utf-8")
out = Cap(); err = Cap()
tz = "Mars/Olympus" if case == "bad_tz" else "America/Los_Angeles"
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
    try: code = traits_script.main(["--user", fb.USER, "--tz", tz])
    except SystemExit as e: code = f"SystemExit {e.code}"
    except Exception as e: code = f"RAISED {type(e).__name__}: {e}"
printed = out.getvalue() + err.getvalue()
print(f"=== case {case}, {n} searches: exit {code}")
print(out.getvalue().rstrip() or "(nothing on stdout)")
if err.getvalue().strip(): print("stderr:", err.getvalue().strip()[:300])
leaks = [w for w in ["running", "shoes", "nike", "anker", "lamps", "kitchen", "HACKED", "onion", fb.TOKEN, "made-up-provider-text"] if w.lower() in printed.lower()]
print("words from searches, labels or secrets in what was printed:", leaks or "none")
print("calls:", [(p.rsplit('/', 1)[-1], op, keys) for p, op, keys in state.calls], "| refusals:", state.refusals or "none")
if "messages" in seen:
    user = seen["messages"][1]["content"]
    print("model saw: lines", len(user.split("\n")), "| longest line", max(len(l) for l in user.split("\n")), "| control chars", sum(1 for ch in user if not ch.isprintable() and ch != "\n"),
          "| slot names", sum(user.count(s) for s in fb.SLOTS), "| ids", sum(1 for s in state.searches if s["id"] in user), "| schema", seen["schema_name"], "| model", seen["model"])
if state.stored:
    kinds = {}
    for t in state.stored: kinds[t["kind"]] = kinds.get(t["kind"], 0) + 1
    t0 = state.stored[0]
    print("stored:", kinds, "| first:", {k: t0[k] for k in ("kind", "confidence")}, "value keys", sorted(t0["value"]), "evidence", len(t0["evidence"]),
          "| slots sum equals searches:", all(sum(t["value"]["slots"].values()) == t["value"]["searches"] for t in state.stored),
          "| busiest ok:", all(t["value"]["busiest_slot"] == min(t["value"]["slots"], key=lambda s: (-t["value"]["slots"][s], s)) for t in state.stored),
          "| order ok:", [t["value"]["searches"] for t in state.stored if t["kind"] == "interest"] == sorted((t["value"]["searches"] for t in state.stored if t["kind"] == "interest"), reverse=True))
    if len(sys.argv) > 4:
        Path(sys.argv[4]).write_text(json.dumps({"traits": state.stored, "ids": [s["id"] for s in state.searches]}))
    page_path = Path(tempfile.mkdtemp()) / "out" / "persona.html"
    out2 = Cap()
    with contextlib.redirect_stdout(out2):
        code2 = page_script.main(["--user", fb.USER, "--out", str(page_path)])
    print(f"page script: exit {code2}: {out2.getvalue().strip().replace(str(page_path), '<path>')}")
    html = page_path.read_text(encoding="utf-8")
    print("page: script tags", html.count("<script"), "| HACKED literal as markup", "<script>window.HACKED" in html, "| bytes", len(html))
    Path("/tmp/idry/last_page.txt").write_text(str(page_path))
