"""F2 dry run: the branch's own run_reading with a local Chrome in place of the Kernel
browser, a made-up store, and a scripted stand-in for the extractor model."""
import json, os, re, subprocess, sys, tempfile, time, urllib.request
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
import fakestore2 as store
from fakestore2 import HOST, USER, PASSWORD

REPO = Path(os.environ["REPO"]); sys.path.insert(0, str(REPO))
import persona.mapping
from persona.config import Config
from persona.gateway import ModelCallTimeout
from persona.login_store import Login, MemoryLoginStore
from persona.models import load_models
from persona.reading import run_reading
from persona.spend import SpendGuard

CDP = "http://127.0.0.1:9333"
BASE = f"https://{HOST}"
READ = [f"{BASE}/account/invoices", f"{BASE}/account/invoices/*"]
persona.mapping.SITES["practicesoftwaretesting"] = BASE + "/"
case = sys.argv[1]
store.STATE.update(delay=600, invoices=int(os.environ.get("INVOICES", "3")), hostile=case == "hostile", captcha=case == "captcha", token_dies=case == "session_dies", blank=case == "blank")

HOSTS_SEEN = []
@contextmanager
def local_browser(_key, hosts=None):
    HOSTS_SEEN.append(hosts)
    profile = tempfile.mkdtemp(prefix="chrome-prof-")
    chrome = subprocess.Popen(["/opt/google/chrome/chrome", "--headless=new", "--no-sandbox", "--remote-debugging-port=9333",
        f"--user-data-dir={profile}", "--host-resolver-rules=MAP * 127.0.0.1", "--ignore-certificate-errors",
        "--no-proxy-server", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try: urllib.request.urlopen(CDP + "/json/version", timeout=1).read(); break
            except Exception: time.sleep(0.2)
        yield CDP
    finally:
        chrome.terminate(); chrome.wait(timeout=10)

seen_texts = []
def scripted(model_id, messages, schema, schema_name):
    """Stands in for the model. It sees exactly what the model would be sent."""
    text = messages[1]["content"]
    seen_texts.append(text)
    n = len(seen_texts)
    rows = list(dict.fromkeys(re.findall(r"^(\d+)\t([^\t\n]+?)\t(\$[\d.]+)\t", text, re.MULTILINE)))
    when = re.search(r"Invoice Date: (\S+ \S+)", text)
    items = [{"name": name, "quantity": int(q), "price": price} for q, name, price in rows]
    if case == "timeout" and n == 2:
        raise ModelCallTimeout
    if case == "sloppy":
        items = ([{"name": rows[0][1].split()[0], "quantity": 1, "price": rows[0][2]},      # shortened name
                  {"name": "Gift Card 500", "quantity": 1, "price": "$ 500.00"},            # made up
                  {"name": "Product", "quantity": 1, "price": "Price"},                # the heading row
                  {"name": rows[0][2], "quantity": 1, "price": rows[0][2]},                 # a price as a name
                  {"name": "Street Test street 98", "quantity": 1, "price": "98"}]          # an address line
                 + items[1:])
    reply = json.dumps({"order_date": when.group(1) if when else None, "items": items})
    if case == "notjson" and n == 1: reply = "Here are the items you asked for."
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))],
                           usage=SimpleNamespace(prompt_tokens=len(text) // 4, completion_tokens=len(reply) // 4))

server = store.start()
logins = MemoryLoginStore(); logins.set("practicesoftwaretesting", Login(USER, PASSWORD, f"{BASE}/auth/login", f"{BASE}/account"))
config = Config(tinfoil_api_key="not-a-key", kernel_api_key="not-a-key", ingest_url="https://example.invalid/functions/v1/ingest", ingest_token="not-a-token")
guard = SpendGuard(path=Path(tempfile.mkdtemp()) / "spend.json")
models = load_models(environ={})
try:
    ALLOWED = [HOST, "api." + HOST] if case != "nohosts" else []
    result = run_reading(config, guard, models, "practicesoftwaretesting", READ, ALLOWED, logins, browser=local_browser,
                         make_caller=lambda provider, config: scripted, today=date(2026, 12, 10))
finally:
    server.shutdown()
keep = ("steps", "refused_steps", "page_loads", "model_calls", "model_timeouts", "pages_read", "items_kept", "items_dropped")
print(f"[{case}] state={result.state} reason={result.reason_code} counts={ {k: result.counts.get(k) for k in keep} }")
for row in result.trace_steps:
    if row["tool"].startswith("signin_"): continue
    print(f"  {row['step']:>2} {row['tool']:<14} allowed={str(row['allowed']):<5} code={str(row.get('reason_code')):<24} model={str(row.get('model')):<20} page=...{str(row.get('url'))[-28:]} args={json.dumps(row.get('args_redacted'))[:70]}")
for row in result.trace_steps:
    if row["tool"] == "extract": print("  extract row args:", json.dumps(row.get("args_redacted")), "allowed", row["allowed"], row.get("reason_code"))
print("  events:")
for e in result.events:
    print(f"    {e['occurred_at'][:10]}  {e['item_ref']}  {e['payload']}")
rows_text = json.dumps(result.trace_steps)
names = ["Pliers", "Hammer", "Cutters", "Goggles", "Jane Doe", "Test street", "INV-2026", "0987654321", "1122AB"]
print("  item names, address lines or invoice numbers in any trace row:", [n for n in names if n in rows_text] or "none")
print("  password or username in result:", PASSWORD in repr(result) + rows_text, USER in repr(result) + rows_text)
print("  texts the stand-in was sent:", len(seen_texts), "| first one starts:", repr(seen_texts[0][:60]) if seen_texts else "-", "| longest:", max(map(len, seen_texts), default=0))
print("  pages the store was asked for:", [r[2] for r in store.STATE["requests"] if r[0] == "GET" and not r[2].startswith(("/api", "/edgedl")) and r[2] != "/favicon.ico"])

print("  account number or postal code in any text the stand-in was sent:", any("0987654321" in s or "1122AB" in s for s in seen_texts))

print("  hosts the browser was created with:", HOSTS_SEEN)
