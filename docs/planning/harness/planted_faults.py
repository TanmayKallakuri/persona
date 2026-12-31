import shutil, subprocess, os
from pathlib import Path
SRC = Path("/tmp/g1")
env = {k: v for k, v in os.environ.items() if k.upper() not in (
    "HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","NO_PROXY","SSL_CERT_FILE","SSL_CERT_DIR","REQUESTS_CA_BUNDLE","CURL_CA_BUNDLE","DEBUG")}
B, G, RD, D, E = "persona/browser.py", "persona/guards.py", "persona/reading.py", "persona/dream.py", "scripts/egress_check.py"
M = [
 (B, "a reply with stealth on passes", '    if getattr(browser, "stealth", None) is not False:\n        return False\n', ""),
 (B, "a reply with a proxy passes", '    if getattr(browser, "proxy_id", None) is not None:\n        return False\n', ""),
 (B, "a reply with the solver on passes", 'if solver is None or getattr(solver, "enabled", None) is not False:', "if solver is None:"),
 (B, "a reply with no solver field passes", 'if solver is None or getattr(solver, "enabled", None) is not False:', 'if solver is not None and getattr(solver, "enabled", None) is not False:'),
 (B, "a reply with no network passes", "    if network is None:\n        return False\n", "    if network is None:\n        return True\n"),
 (B, "an extra host in the reply passes", "    if set(hosts) != set(allowed_hosts):", "    if not set(allowed_hosts) <= set(hosts):"),
 (B, "a missing host in the reply passes", "    if set(hosts) != set(allowed_hosts):", "    if not set(hosts) <= set(allowed_hosts):"),
 (B, "private hosts in the reply pass", "    return private is None or (isinstance(private, (list, tuple)) and len(private) == 0)", "    return True"),
 (B, "the reply is not checked at all", "        if not _restricted(browser, allowed_hosts):\n            raise BrowserNotRestricted()\n", ""),
 (B, "a bad list reaches Kernel", "    if not allowed_hosts_ok(allowed_hosts):\n        raise BrowserNotRestricted()\n", ""),
 (B, "the solver setting is not sent", '            captcha_solver={"enabled": False},\n', ""),
 (B, "private hosts are not emptied", '"private_hosts": []}', "}"),
 (B, "the host list is not sent", 'network={"allowed_hosts": list(allowed_hosts), "private_hosts": []},', 'network={"private_hosts": []},'),
 (B, "stealth is sent on the restricted path", "            headless=True,\n            captcha_solver=", "            headless=True, stealth=False,\n            captcha_solver="),
 (B, "a refused browser is not deleted", "    try:\n        if not _restricted(browser, allowed_hosts):\n            raise BrowserNotRestricted()\n        yield browser.cdp_ws_url\n    finally:\n        kernel.browsers.delete_by_id(browser.session_id)", "    if not _restricted(browser, allowed_hosts):\n        raise BrowserNotRestricted()\n    try:\n        yield browser.cdp_ws_url\n    finally:\n        kernel.browsers.delete_by_id(browser.session_id)"),
 (B, "Kernel's error text is shown", "        raise BrowserNotRestricted(status) from None", "        raise RuntimeError(str(error)) from None"),
 (B, "the unrestricted path changed", "        browser = kernel.browsers.create(headless=True, stealth=False)", "        browser = kernel.browsers.create(headless=True)"),
 (G, "21 hosts pass", "MAX_ALLOWED_HOSTS = 20", "MAX_ALLOWED_HOSTS = 21"),
 (G, "a host given twice passes", " or host in seen:", ":"),
 (G, "*.com passes", '        if host.startswith("*.") and host.count(".") < 2:\n            return False\n', ""),
 (G, "a host inside a longer text passes", "        if not _ALLOWED_HOST.fullmatch(host):", "        if not _ALLOWED_HOST.search(host):"),
 (G, "a name of 254 characters passes", "len(host) > 253", "len(host) > 2530"),
 (RD, "a reading job runs with no usable hosts", '    if not allowed_hosts_ok(allowed_hosts):\n        return failed_reading("hosts_not_approved")\n', ""),
 (RD, "the hosts are not given to the browser", "browser(config.kernel_api_key, allowed_hosts)", "browser(config.kernel_api_key)"),
 (RD, "the login is read before the hosts are checked", None, None),
 (D, "the loop starts a read with bad hosts", '        if not allowed_hosts_ok(hosts):\n            return failed_reading("hosts_not_approved")\n', ""),
 (D, "the loop drops the hosts", "        return read_site(candidate[\"site\"], addresses, hosts)", "        return read_site(candidate[\"site\"], addresses, [])"),
 (E, "a reached request still exits 0", '        and request[0] == "refused"\n', ""),
 (E, "a reached navigation still exits 0", '        and navigation[0] == "refused"\n', ""),
 (E, "a listed page of 403 still exits 0", "        and 200 <= listed_status <= 399\n", ""),
 (E, "any 403 counts as Kernel's refusal", "    if status == 403 and proxy_error == DENIED:", "    if status == 403:"),
 (E, "any host name is printed", "printed = [name for name in names if _PRINTED_HOST.fullmatch(name)][:MAX_HOSTS_PRINTED]", "printed = names[:MAX_HOSTS_PRINTED]"),
]
caught = missed = 0
for target_name, label, old, new in M:
    if old is None: continue
    work = Path("/tmp/mut/work")
    if work.exists(): shutil.rmtree(work)
    shutil.copytree(SRC, work, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    target = work / target_name
    text = target.read_text()
    if text.count(old) != 1:
        print(f"SKIP    {label}: pattern found {text.count(old)} times", flush=True); continue
    target.write_text(text.replace(old, new))
    done = subprocess.run(["/tmp/venv-tf/bin/python", "-m", "unittest", "discover", "-s", "tests"], cwd=work, env=env, capture_output=True, text=True)
    hit = done.returncode != 0
    note = " SYNTAX?" if ("SyntaxError" in done.stderr or "IndentationError" in done.stderr) else ""
    caught += hit; missed += not hit
    print(("caught" + note if hit else "MISSED") + f"  |  {label}", flush=True)
print(f"\ncaught {caught}, missed {missed}", flush=True)
