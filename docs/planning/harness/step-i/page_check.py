import json, re, pathlib, sys
from playwright.sync_api import sync_playwright
src = pathlib.Path("/home/claude/persona/docs/steps/step-ib-persona-page.html").read_text()
m = re.search(r'(<script id="persona-data" type="application/json">)(.*?)(</script>)', src, re.S)
sample = json.loads(m.group(2))
def build(persona, name):
    body = json.dumps(persona, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    p = pathlib.Path(f"/tmp/ibpage/{name}.html"); p.write_text(src[:m.start(2)] + body + src[m.end(2):]); return "file://" + str(p)
hostile = json.loads(json.dumps(sample))
for t in hostile["traits"]:
    if t["name"] == "activity_by_time":
        t["value"]["timezone"] = "<img src=x onerror=window.HACKED=1>"
        t["value"]["busiest_slot"] = {"a": 1}
        t["value"]["by_slot"] = "nope"
        t["value"]["share_by_slot"] = None
    if t["kind"] == "interest":
        t["value"]["busiest_slot"] = "<script>window.HACKED=1</script>"
        t["name"] = "interest:<b>bold</b>"
        t["evidence"][0]["label"] = "</script><script>window.HACKED=1</script>"
weekend = json.loads(json.dumps(sample))
for t in weekend["traits"]:
    if t["kind"] == "brand": t["value"]["busiest_slot"] = "weekend_day"
    if t["kind"] == "interest": t["value"].pop("busiest_slot", None)
empty = {"user_id": "x", "read_at": "2026-12-11T00:00:00+00:00", "sources": [], "traits": []}
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, channel="chrome", args=["--no-proxy-server"])
    for name, persona in (("sample", sample), ("hostile", hostile), ("weekend", weekend), ("empty", empty)):
        page = b.new_page(); errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(build(persona, name)); page.wait_for_timeout(250)
        for s in page.locator("summary").all()[:3]: s.click()
        print(f"{name:8s} errors={errors or 'none'} hacked={page.evaluate('window.HACKED')} title={page.title()!r} "
              f"counted={page.locator('#behaviour .card').count()} subjects={page.locator('#interests .card').count()} brands={page.locator('#brands .card').count()} "
              f"b_in_cards={page.locator('.card b').count()} img={page.locator('img').count()} "
              f"mostly={[x.inner_text() for x in page.locator('.card p.more').all() if x.inner_text().startswith('Mostly')]} "
              f"empty_notes={page.locator('.empty').count()}")
        page.close()
    b.close()
