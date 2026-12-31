"""Planted faults for step J: one fault at a time in the branch's code, then its own tests."""
import shutil, subprocess, os, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
SRC = Path(sys.argv[1])
env = {k: v for k, v in os.environ.items() if k.upper() not in ("HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","NO_PROXY","SSL_CERT_FILE","SSL_CERT_DIR","REQUESTS_CA_BUNDLE","CURL_CA_BUNDLE","DEBUG")}
D, R, RN, B, X, T, S, A = "persona/dream.py", "persona/reading.py", "persona/runner.py", "persona/browser.py", "persona/extract.py", "persona/traits.py", "scripts/traits.py", "persona/collectors/amazon_export.py"
M = [
 (D, "a stopped site is still a candidate", "if role == READER_ROLE and site in stopped_sites:", "if False:"),
 (D, "any failed reader job gets a second try", 'job.get("state") == "failed" and job.get("reason_code") in READER_RETRY_CODES', 'job.get("state") == "failed"'),
 (D, "a rejected sign-in may be tried again", '        "worker_no_result",\n', '        "worker_no_result",\n        "signin_rejected",\n'),
 (D, "events are sent for a job that had no guard", "if result.reason_code in NO_GUARD_CODES:", "if False:"),
 (D, "the stopped sites line is not printed", "        if stopped:\n", "        if False:\n"),
 (R, "pages of a lost-guard read are kept", '    if code == "page_block_lost":\n        collector.drop()', '    if False:\n        collector.drop()'),
 (R, "the guard is not watched during the walk", "            healthy=blocked.healthy,\n", ""),
 (R, "a worker stopped for a lost guard counts as held", "block_held = blocked.healthy() and not worker.guard_lost", "block_held = blocked.healthy()"),
 (RN, "the worker is not stopped when the guard is lost", "                if not healthy():\n                    process.kill()\n                    return True", "                if False:\n                    process.kill()\n                    return True"),
 (RN, "the guard is asked every 30 seconds", "GUARD_CHECK_SECONDS = 0.5", "GUARD_CHECK_SECONDS = 30"),
 (B, "challenge handling on is accepted in the reply", "    if _challenge_handling_on(browser):\n        return False", "    if False:\n        return False"),
 (B, "challenge_handling true is read as off", "    if handling is True:\n        return True", "    if handling is True:\n        return False"),
 (B, "a proxy in the reply is accepted", '    if getattr(browser, "proxy", None) is not None:\n        return False', '    if False:\n        return False'),
 (X, "a second same-name line gets the first key", "        if kept[key] > 1:", "        if kept[key] > 5:"),
 (X, "one page line can back two items of a name", "        if used is not None and (number, name) in used:\n            continue\n", ""),
 (A, "an id is marked seen before its row is checked", "        seen.add(query_id)\n", "        pass\n"),
 (T, "chunks of 400", "CHUNK_SEARCHES = 40", "CHUNK_SEARCHES = 400"),
 (T, "all subjects are shown, not 60", "MAX_SUBJECTS_SHOWN = 60", "MAX_SUBJECTS_SHOWN = 6000"),
 (T, "label version 1", "LABEL_VERSION = 2", "LABEL_VERSION = 1"),
 (S, "the coverage floor is 40%", "if covered * 5 < len(searches) * 4:", "if covered * 5 < len(searches) * 2:"),
 (S, "a sensitive search is stored as unknown", '                    entry["state"] = "sensitive"', '                    entry["state"] = "unknown"'),
 (S, "an unlabelled search is stored as labelled", '"state": "unknown", "subject": None, "brand": None}', '"state": "labelled", "subject": None, "brand": None}'),
 (S, "labels are not stored after a chunk", "            store.labels(args.user, maker, LABEL_VERSION, to_store)\n", "            pass\n"),
 (S, "labelled searches are sent to the model again", '    if state in ("sensitive", "unknown"):', '    if state in ("sensitive", "unknown", "labelled"):'),
]
def run_one(item):
    target_name, label, old, new = item
    work = Path(tempfile.mkdtemp(prefix="mut_j_")) / "w"
    shutil.copytree(SRC, work, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__", ".spend.json"))
    try:
        target = work / target_name; text = target.read_text()
        if text.count(old) != 1: return f"SKIP    |  {label}: pattern found {text.count(old)} times", None
        target.write_text(text.replace(old, new))
        done = subprocess.run(["/tmp/venv-tf/bin/python", "-m", "unittest", "discover", "-s", "tests"], cwd=work, env=env, capture_output=True, text=True)
        hit = done.returncode != 0
        note = " SYNTAX?" if ("SyntaxError" in done.stderr or "IndentationError" in done.stderr) else ""
        return ("caught" + note if hit else "MISSED") + f"  |  {label}", hit
    finally:
        shutil.rmtree(work.parent, ignore_errors=True)
with ThreadPoolExecutor(max_workers=2) as pool: results = list(pool.map(run_one, M))
for line, hit in results:
    if hit is not True: print(line)
print(f"caught {sum(1 for _, h in results if h is True)}, missed {sum(1 for _, h in results if h is False)}, skipped {sum(1 for _, h in results if h is None)} of {len(M)}")
