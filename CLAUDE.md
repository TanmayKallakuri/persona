# Persona: rules for coding agents
1. Never commit, print or log API keys, passwords, cookies or verification codes. `.env` and
   `*.csv` stay git-ignored.
2. The browsing agent is read-only: it navigates and reads. It never buys, cancels, edits or submits.
3. No stealth mode, proxies, fingerprint spoofing or CAPTCHA solving. A block is logged and the
   run stops.
4. Every model call goes through the spend guard.
5. The model never sees passwords or verification codes.
6. Implement only the current step's task. No extra features.
7. `supabase/` and `docs/` are maintained from the planning chat. Do not edit them.
8. One branch per step, a pull request, and no direct pushes to main.
9. Commands that run Persona code connect directly. Clear HTTPS_PROXY, https_proxy,
   HTTP_PROXY, http_proxy, ALL_PROXY, all_proxy, NODE_EXTRA_CA_CERTS, SSL_CERT_FILE,
   SSL_CERT_DIR, REQUESTS_CA_BUNDLE and CURL_CA_BUNDLE for that command's process only.
   Never turn off TLS verification and never add a certificate to a trust store. If a
   connection fails with a certificate or proxy error, stop and report it.
10. Sign-in is done by code in the main process, before any worker or model call for that
    browser. A password is typed only on the host of the sign-in address saved with the
    login. It is never printed, logged, stored, put in an error or passed to a model.
    Coding agents never run `scripts/set_login.py`, never pipe input into it, and never
    read a password from the login store.
11. A signed-in browser is created only with Kernel's egress allowlist set to the hosts a
    founder approved for that site, and only after Kernel's reply confirms the list, no
    proxy, no stealth and no CAPTCHA solver. The allowlist only refuses destinations.
    Rule 3 stands.
12. While a signed-in page is read, the page block is on: a second connection from the main
    process fails every request that is not GET, HEAD or OPTIONS. If it cannot be set, or
    is not in place when the read ends, the job fails. It is never switched off, loosened
    or worked around to make a site read.
13. A trait is stored only with the ids of the events behind it. A model may label an
    event; it never writes a trait's numbers. Scripts that make or show a persona print
    counts only, and the page they write stays out of git.
14. A stop on a site is cleared only by a founder running scripts/clear_stop.py.
    Coding agents never run it. A job that ends blocked, with a rejected sign-in or
    with a lost page block is never tried again by code.
