# Persona: rules for coding agents
1. Never commit, print or log API keys, passwords, cookies or verification codes. `.env` and
   `*.csv` stay git-ignored. One code is stored: a sign-in code a user's phone forwards is
   kept in `signin_codes`, the code alone and never its message, until the welcome takes
   it. It is never handed out more than five minutes after it came.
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
10. Sign-in is done only by the welcome (`scripts/welcome.py`), by code in the main
    process, with no worker, no gateway and no model. A dream never signs in. A password
    is typed only on the host of the sign-in address saved with the login. It is never
    printed, logged, stored, put in an error or passed to a model. Coding agents never run
    `scripts/set_login.py`, never pipe input into it, and never read a password from the
    login store.
    When the site answers the password with one field for a one-time code, the welcome
    types the code the user's phone forwarded, once, by code, on that same host. A code
    is never printed, logged, put in an error or passed to a model. Any other code form
    ends the sign-in.
    After a sign-in the site confirmed, the welcome may read the name the site shows for
    the account, by code, from a page on the site's own host, with no request sent. It is
    the one read made without rule 12's page block. The name is never printed, logged,
    put in an error or passed to a model, and a value of the login is never kept as one.
    On a site that is not a practice site the saved login is one person's own account. A
    welcome starts there, and a dream reads there, only for the user `site_login_owners`
    names for the site. Only a founder writes that table and says which sites are
    practice sites. Coding agents never do either.
11. A signed-in browser is created only with Kernel's egress allowlist set to the hosts a
    founder approved for that site, and only after Kernel's reply confirms the list, no
    proxy, no stealth and no CAPTCHA solver. The allowlist only refuses destinations.
    Rule 3 stands.
12. While a signed-in page is read, the page block is on: a second connection from the main
    process fails every request that is not GET, HEAD or OPTIONS. In a reading job it is
    set before any page is opened. If it cannot be set, or is not in place when the read
    ends, the job fails. It is never switched off, loosened or worked around to make a
    site read.
13. A trait is stored only with the ids of the events behind it. A model may label an
    event; it never writes a trait's numbers. Scripts that make or show a persona print
    counts only, and the page they write stays out of git.
14. A stop on a site is cleared only by a founder running scripts/clear_stop.py.
    Coding agents never run it. A job that ends blocked, with a rejected sign-in or
    with a lost page block is never tried again by code.
15. A kept session lives only in the Kernel profile named for its connection. It is loaded
    only into a browser restricted to the site's approved hosts, and Kernel's reply has to
    confirm the profile. It is written only by the welcome, after a sign-in the site
    confirmed and with no page of the site left open. It is never downloaded, printed,
    logged or copied anywhere else. It is deleted at Kernel only by
    `scripts/forget_kept_sessions.py`, for a connection whose row is gone. When a
    kept session is no longer signed in, the job fails and the site waits for the user:
    code never signs in again in its place. A welcome sign-in is one pass and is never
    repeated by code. The code step of rule 10 is part of that one pass: a code the site
    does not take is not followed by a second.
16. The phone app reaches the backend only as the signed-in user, through the seven `app_`
    functions. It never holds the ingest token, and no `app_` function takes a user id
    from its caller. A signed-in user is given no direct read of any table.
17. In `app/`, the backend is called in one place, through `src/door.ts`, and only the
    seven `app_` functions and Supabase Auth are used. No key, token, password, user id or
    Kernel profile name is written into the app's code: the address and the publishable
    key come from `app/.env`, which stays git-ignored. A backend message is never shown
    to the user. New libraries have to be ones Expo Go includes. The two backend addresses
    the app opens outside the door are the start of Google sign-in (`src/google.ts`) and
    the start of a bank connection (`src/bank.ts`), in the system browser and never in a
    view of its own.
18. Google is connected only on Google's own sign-in page. Persona never sees or types a
    Google password, and no browser of the pipeline signs in to Google. The code is
    traded for tokens in the `google` function. The refresh token is kept only in the
    Vault: in no table of ours, no log, no reply to the app or the browser, and never
    passed to a model. The pipeline gets a short-lived access token from the `google`
    function and never the refresh token, and it never prints, logs or stores one. Every
    scope asked for is read only. An account is connected only when the app, signed in
    as the user who began the sign-in, hands back the link code. A Google account is read
    inside the `google` function: the access token of a read does not leave it, and the
    pipeline is told counts and never an event. Of a calendar event Persona asks Google
    for, and keeps, the time, the title, the place and a few flags and counts. Never a
    description, a guest's name or address, a link or an attachment: a link is taken
    out of a title and a place, and a birthday is not kept. A read is kept only for the
    connection it was made with, and only through `google_calendar_replace`. The receipts
    in the mail are the one thing the pipeline reads itself (`persona/mail.py`): with a
    short-lived access token, only with GET requests to Gmail, only mail Gmail marks as
    a purchase, and never a mail about signing in. The text goes to the extractor on the
    private provider and nowhere else, and nothing of a mail is printed or logged.
19. A bank is connected only on Plaid's own page. Persona never sees, asks for or types
    a bank password. A connection is begun only by the app, signed in as the user
    (`app_plaid_begin`). Plaid's access token is kept only in the Vault: in no table of
    ours, no log, no reply to the app or the pipeline, and never passed to a model. It
    is used only inside the `plaid` function, which asks Plaid for the transactions and
    writes what was bought as events. The pipeline is told counts. What Plaid's own call
    to the function says is never taken on its word: Plaid is asked. Nothing of an
    account is kept: no number, no balance, no holder's name. Plaid's test bank writes
    to the line `plaid_sandbox` and never to `plaid`.
