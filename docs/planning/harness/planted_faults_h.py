import shutil, subprocess, os, sys
from pathlib import Path
SRC = Path(sys.argv[1])
env = {k: v for k, v in os.environ.items() if k.upper() not in (
    "HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","NO_PROXY","SSL_CERT_FILE","SSL_CERT_DIR","REQUESTS_CA_BUNDLE","CURL_CA_BUNDLE","DEBUG")}
RD, D, PG, C = "persona/reading.py", "persona/dream.py", "persona/page_guard.py", "scripts/page_block_check.py"
M = [
 (RD, "the block is set on another address", "stack.enter_context(block(cdp_url))", 'stack.enter_context(block(""))'),
 (RD, "a block that cannot be set is not caught", "        except PageGuardError:\n            return failed_reading(\"page_block_not_set\", trace)", "        except KeyError:\n            return failed_reading(\"page_block_not_set\", trace)"),
 (RD, "a block that cannot be set gives another code", 'return failed_reading("page_block_not_set", trace)', 'return failed_reading("signin_error", trace)'),
 (RD, "the sign-in rows are dropped when the block cannot be set", 'return failed_reading("page_block_not_set", trace)', 'return failed_reading("page_block_not_set")'),
 (RD, "a lost block still ends done", '    if not block_held and state != "blocked":', "    if False:"),
 (RD, "a lost block overrides a blocked walk", '    if not block_held and state != "blocked":', "    if not block_held:"),
 (RD, "a lost block only fails a walk that ended done", '    if not block_held and state != "blocked":', '    if not block_held and state == "done":'),
 (RD, "the guard's health is not asked", "        block_held = blocked.healthy()", "        block_held = True"),
 (RD, "a lost block gives another code", 'state, code = "failed", "page_block_lost"', 'state, code = "failed", "reader_not_finished"'),
 (RD, "refused requests get no rows", "in enumerate(refused, start=len(trace) + 1):", "in enumerate([], start=len(trace) + 1):"),
 (RD, "writes_blocked counts only the kept rows", 'counts["writes_blocked"] = writes_blocked', 'counts["writes_blocked"] = len(refused)'),
 (RD, "writes_blocked is never set", '    counts["writes_blocked"] = writes_blocked\n', ""),
 (RD, "a blocked write counts as a refused step", ' and row.get("tool") != PAGE_REQUEST', ""),
 (RD, "a blocked write's row is marked allowed", '                "allowed": False,\n                "reason_code": "write_blocked",', '                "allowed": True,\n                "reason_code": "write_blocked",'),
 (RD, "a blocked write's row carries another code", '                "reason_code": "write_blocked",', '                "reason_code": "page_blocked",'),
 (RD, "the method is not recorded", '"args_redacted": {"method": method},', '"args_redacted": {},'),
 (RD, "the address is not recorded", '                "url": address,', '                "url": None,'),
 (RD, "a blocked write's row carries the reader's model", '                "reason_code": "write_blocked",\n                "model": None,', '                "reason_code": "write_blocked",\n                "model": model.id,'),
 (RD, "a blocked write's row has another tool name", 'PAGE_REQUEST = "page_request"', 'PAGE_REQUEST = "request"'),
 (RD, "writes_blocked is missing where the block was never set", '        "writes_blocked": 0,\n', ""),
 (D, "the count is not sent when a job finishes", '"items_dropped", "writes_blocked",', '"items_dropped",'),
 (D, "the job line leaves the count out", '    if "writes_blocked" in counts:', "    if False:"),
 (D, "the job line always prints the count", '    if "writes_blocked" in counts:', "    if True:"),
 (PG, "POST is passed on", 'frozenset({"GET", "HEAD", "OPTIONS"})', 'frozenset({"GET", "HEAD", "OPTIONS", "POST"})'),
 (PG, "DELETE is passed on", 'frozenset({"GET", "HEAD", "OPTIONS"})', 'frozenset({"GET", "HEAD", "OPTIONS", "DELETE"})'),
 (PG, "OPTIONS is refused", 'frozenset({"GET", "HEAD", "OPTIONS"})', 'frozenset({"GET", "HEAD"})'),
 (PG, "HEAD is refused", 'frozenset({"GET", "HEAD", "OPTIONS"})', 'frozenset({"GET", "OPTIONS"})'),
 (PG, "a write is passed on and only counted", '            await route.abort("blockedbyclient")', "            await route.continue_()"),
 (PG, "a write is failed with another reason", 'route.abort("blockedbyclient")', 'route.abort("failed")'),
 (PG, "a write is failed and not counted", "            self._note(method, route.request.url)\n", ""),
 (PG, "the query is kept in the address", "self.refused.append((method, address_for_trace(url)))", "self.refused.append((method, url))"),
 (PG, "more than 50 are kept", "REFUSED_KEPT = 50", "REFUSED_KEPT = 500"),
 (PG, "the count stops at 50", "        self.refused_count += 1\n        if len(self.refused) < REFUSED_KEPT:\n            self.refused.append", "        if len(self.refused) < REFUSED_KEPT:\n            self.refused_count += 1\n            self.refused.append"),
 (PG, "a write that could not be failed is not noticed", "            self._lost = True  # a write that may not have been failed", "            pass"),
 (PG, "a read that could not be passed on marks the block lost", "                pass  # the page went away before the read was passed on", "                self._lost = True"),
 (PG, "a method that cannot be read is passed on", 'method = ""  # a request that cannot be judged is treated as a write', 'method = "GET"'),
 (PG, "the method is not put in uppercase", "str(route.request.method).upper()", "str(route.request.method)"),
 (PG, "healthy ignores a lost block", "return not self._lost and self._thread is not None and self._thread.is_alive()", "return self._thread is not None and self._thread.is_alive()"),
 (PG, "a dropped connection is not noticed", "        if not self._stopping:\n            self._lost = True", "        pass"),
 (PG, "user info is kept in the address", 'host = parts.hostname or ""', 'host = parts.netloc.rsplit(":", 1)[0] if parts.port else parts.netloc'),
 (PG, "the address is not cut", "{parts.path}\"[:300]", "{parts.path}\"[:3000]"),
 (PG, "no route is set", '                await context.route("**/*", guard._handle)', "                pass"),
 (PG, "a block that was not set is yielded", "        if not box.get(\"set\") or not guard.healthy():\n            raise PageGuardError()", "        if False:\n            raise PageGuardError()"),
 (PG, "the error text shows the address", 'super().__init__("The page block could not be set on the browser.")', 'super().__init__("The page block could not be set on the browser.")\n        import traceback; self.args = (self.args[0] + traceback.format_exc(),)'),
 (C, "a block that was not set exits 0", "    if not block_set:\n        return lines, 1", "    if not block_set:\n        return lines, 0"),
 (C, "a listed page of 403 exits 0", "        and 200 <= listed_status <= 399\n", ""),
 (C, "a GET that failed exits 0", "        and get_status is not None\n", ""),
 (C, "a POST that reached exits 0", '        and write_refused("POST", post_status, refused, address)\n', ""),
 (C, "a DELETE that reached exits 0", '        and write_refused("DELETE", delete_status, refused, address)\n', ""),
 (C, "a write missing from the guard's list counts as refused", "    return status is None and (method, address) in [tuple(entry) for entry in refused]", "    return status is None"),
 (C, "a write that reached but is on the list counts as refused", "    return status is None and (method, address) in [tuple(entry) for entry in refused]", "    return (method, address) in [tuple(entry) for entry in refused]"),
 (C, "a block not in place at the end exits 0", "        and in_place is True\n", ""),
 (C, "an --open host off the list is accepted", "    if open_host is None or not covered(open_host, args.allow):", "    if open_host is None:"),
 (C, "a bad --allow list is accepted", "    if not allowed_hosts_ok(args.allow):", "    if False:"),
]
only = sys.argv[2] if len(sys.argv) > 2 else None
caught = missed = 0
for target_name, label, old, new in M:
    if only and target_name != only: continue
    work = Path("/tmp/mut/work_h")
    if work.exists(): shutil.rmtree(work)
    shutil.copytree(SRC, work, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    target = work / target_name
    text = target.read_text()
    if text.count(old) != 1:
        print(f"SKIP    {label}: pattern found {text.count(old)} times", flush=True); continue
    target.write_text(text.replace(old, new))
    done = subprocess.run(["/tmp/venv-tf/bin/python", "-m", "unittest", "discover", "-s", "tests"], cwd=work, env=env, capture_output=True, text=True)
    hit, where = done.returncode != 0, "tests"
    if not hit and target_name == PG:
        done = subprocess.run(["/tmp/venv-tf/bin/python", "-m", "unittest", "discover", "-s", "tests_browser", "-p", "test_page_guard*"], cwd=work, env=env, capture_output=True, text=True)
        hit, where = done.returncode != 0, "tests_browser"
    note = " SYNTAX?" if ("SyntaxError" in done.stderr or "IndentationError" in done.stderr) else ""
    caught += hit; missed += not hit
    print((f"caught ({where})" + note if hit else "MISSED") + f"  |  {label}", flush=True)
print(f"\ncaught {caught}, missed {missed}", flush=True)
