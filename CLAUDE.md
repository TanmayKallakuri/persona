# Persona: rules for coding agents
1. Never commit, print or log API keys, passwords, cookies or verification codes. `.env` and
   `*.csv` stay git-ignored. One code is stored: the sign-in code a user types into the app
   for a site that asked for one is kept in `signin_codes`, the code alone, until the
   welcome takes it. It is wiped as it is handed out, and is never handed out more than
   five minutes after the site asked. One login is held the same way: the one a user hands
   over from their password file for a sign-in they asked for is kept in the Vault until the
   welcome takes it, once (rule 10).
2. The browsing agent is read-only: it navigates and reads. It never buys, cancels, edits or submits.
3. No stealth mode, proxies, fingerprint spoofing or CAPTCHA solving. A block is logged and the
   run stops. Persona does not pass itself off as a person: a dream waits 7 seconds between
   the pages it opens, always the same (a founder's word of 29 December 2026 asks for 5 to
   10), and on Amazon's hosts, Prime Video's among them, each request of a signed-in browser
   carries `Agent/Persona` in its user agent (`NAMED_TO` in `persona/guards.py`).
4. Every model call goes through the spend guard. The chat's calls go through a guard
   and a daily cap of their own.
5. The model never sees a password, and of verification codes only the sign-in code a site
   sent the user by mail, during that sign-in (rule 10; a founder's word of 29 December
   2026). It never sees a code that was sent to a phone number.
6. Implement only the current step's task. No extra features.
7. `supabase/` and `docs/` are maintained from the planning chat. Do not edit them.
8. One branch per step, a pull request, and no direct pushes to main.
9. Commands that run Persona code connect directly. Clear HTTPS_PROXY, https_proxy,
   HTTP_PROXY, http_proxy, ALL_PROXY, all_proxy, NODE_EXTRA_CA_CERTS, SSL_CERT_FILE,
   SSL_CERT_DIR, REQUESTS_CA_BUNDLE and CURL_CA_BUNDLE for that command's process only.
   Never turn off TLS verification and never add a certificate to a trust store. If a
   connection fails with a certificate or proxy error, stop and report it.
10. Sign-in is done only by the welcome (`scripts/welcome.py`), by code in the main
    process, with no worker and no gateway, and no model but for the mailed code below. A
    dream never signs in. A password is typed only on the host of the sign-in address saved
    with the login. It is never printed, logged, stored, put in an error or passed to a
    model. Coding agents never run
    `scripts/set_login.py` or `deploy/logins_from_csv.py`, never pipe input into them, never
    open a file of saved passwords, and never read a password from the login store.
    When the site answers the password with one field for a one-time code, the welcome
    tells the backend, the app asks the user for the code they were sent, and the welcome
    types that code, once, by code, on that same host. The user gives it by their own
    hand, for that one sign-in, or the site mailed it. A code is never printed, logged or
    put in an error. Any other code form ends the sign-in.
    A code the site sent by mail may be read by the model in the user's connected mail
    (`persona/code_mail.py`; a founder's word of 29 December 2026), only by the welcome and
    only while the site's page waits for a code. Only a mail that came after that sign-in
    began, from the site itself, and with that sender confirmed by Gmail (DMARC) is opened
    for it. The digits count only when the mail shows them, are typed once, are stored
    nowhere, and are passed to no other model. A code sent to a phone number is the user's
    to type: no phone, no message and no mail that forwards one is read for it.
    On a site the person signs in to themselves (`SIGNIN_PAGES` in `persona/mapping.py`: a
    real site belongs there) no login is saved on any machine of ours, and none a machine
    still holds is read. The welcome opens the site's own sign-in page in its browser. When
    the person handed over their own login for this sign-in (`app_signin_login`), code types
    it there: once, only on a host under a domain the site's entry in `persona/sites.toml`
    names for its logins, and never where the page leaves a doubt about its form. When the
    site then asks for a code and mails it, code types and sends that too, once. It then
    opens the check address in a tab of its own. When the site shows them signed in, that is
    all. In every other case, and with no login handed over, it is the person's turn: Kernel
    gives an address at which that browser can be used for a few minutes, and the app opens
    that address for the signed-in user whose connection it is. The person signs in there by
    their own hand, and what the site asks of them, a code or a puzzle among it, is theirs
    to answer. The welcome waits, and then opens the check address. Meanwhile it looks only
    for one plain, empty field for a code, on an approved host. It puts a mailed code into
    it, once, and presses nothing: the person sends it. The address is a key to that browser
    while it lasts: it is never printed, logged or put in an error, it goes to that one
    user, and the backend wipes it when the wait ends.
    After a sign-in the site confirmed, the welcome may read the name the site shows for
    the account, by code, from a page on the site's own host, with no request sent. It is
    the one read made without rule 12's page block. The name is never printed, logged,
    put in an error or passed to a model, and a value of the login is never kept as one.
    The password file is read on the person's phone, by the app's code. Only a login the
    person ticked leaves the phone, over the signed-in connection, for one sign-in of their
    own. The backend keeps it in the Vault, hands it to the welcome of that sign-in once,
    wipes it as it does, and wipes one that was not taken when the sign-in has ended or two
    hours have gone by. The ticked logins are also kept on the phone, encrypted with a key
    in its keychain, for the next sign-in the person asks for, and go with "Delete
    everything". The rest of the file is counted and forgotten.
    The sites a person signs in to with their own login are the ones in
    `persona/sites.toml`, for every user. A founder's merge of an entry is the approval of
    its addresses and hosts, and the pickup hands the list to the backend (`sites_put`).
    On any other site that is not a practice site a login a machine holds is one person's
    own account: a welcome starts there, and a dream reads there, only for the user
    `site_login_owners` names for the site. Only a founder writes that table and says which
    sites are practice sites. Coding agents never do either.
11. A signed-in browser is created only with Kernel's egress allowlist set to the hosts a
    founder approved for that site, and only after Kernel's reply confirms the list, no
    proxy, no stealth and no CAPTCHA solver. The allowlist only refuses destinations.
    Rule 3 stands. The one browser without a list is the one a person is let into to sign
    in themselves (rule 10): a sign-in page loads parts of itself, its own bot check among
    them, from hosts nobody can list beforehand. Kernel's reply has to confirm everything
    else for it, and that Chrome refuses Google's sign-in page there (rule 18). It has a
    screen, because Kernel shows no other. No kept session is loaded into it and no dream
    reads in it. Before its session is kept, the cookies of every host that is not approved
    are deleted.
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
    does not take is not followed by a second. The user asks for a new sign-in from the
    app, with a tap on that site: that is one new pass, by the welcome, into the same
    profile. A sign-in the person was to do themselves and that did not end signed in may
    be asked for again by that person from the app. A login they handed over is typed once
    for each time they ask, and never again by itself.
16. The phone app reaches the backend only as the signed-in user, through the fifteen `app_`
    functions and the `chat` function. The tenth, `app_signin_code`, takes the code a site
    sent the user, for a sign-in of their own that is waiting for it, and tells the app
    only whether it was taken. The eleventh, `app_signin_view`, hands the user the
    address of a site's sign-in page that waits for them, and the twelfth,
    `app_signin_done`, takes their word that they are back from it. The fifteenth,
    `app_signin_login`, takes the user's own login for one sign-in (rule 10), and no function
    gives one back to the app. It never holds the ingest token, and neither an
    `app_` function nor the chat takes a user id from its caller. A signed-in user is
    given no direct read of any table. A test account is one a founder named in
    `test_users`: only it starts a dream more than once a day, and only it may end its
    own open dream (`app_skip_dream`). A row is added there only on a founder's word.
17. In `app/`, the backend is called in one place, through `src/door.ts`, and only the
    fifteen `app_` functions, the `chat` function and Supabase Auth are used. No key, token, password, user id or
    Kernel profile name is written into the app's code: the address and the publishable
    key come from `app/.env`, which stays git-ignored. A backend message is never shown
    to the user. A password from the person's file is never shown on the screen, printed or
    put in an error. New libraries have to be ones Expo Go includes. The three backend addresses
    the app opens outside the door are the start of Google sign-in (`src/google.ts`), of
    GitHub sign-in (`src/github.ts`) and of a bank connection (`src/bank.ts`), in the
    system browser and never in a view of its own. The one other address it opens is a
    site's own sign-in page that the backend's browser shows (`src/site.ts`): handed out by
    `app_signin_view`, opened in the system browser, and never kept or written into the app.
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
    out of a title and a place, and a birthday is not kept. The titles of what has begun
    and was not declined go to the trait maker (rule 21) and to no other model, as one
    event for a title and a month, and go with the connection. A place goes to no model.
    A read is kept only for the connection it was made with, and only through
    `google_calendar_replace`. The receipts and the job mails are the one thing the pipeline
    reads itself (`persona/mail.py`): with a short-lived access token, only with GET
    requests to Gmail, only mail Gmail marks as a purchase or that comes from one of the
    addresses in `JOB_SENDERS`, and never a mail about signing in. Those addresses are the
    ones LinkedIn and Indeed confirm an application and send job alerts from: never one
    that carries messages, invitations or other people's news. Of a job mail are kept the
    site, whether it was an application or an alert, and the job's title or the words of
    the search. Never the employer, a place, a pay or a person. The text goes to the
    extractor (rule 21) and nowhere else, and nothing of a mail is printed or logged. The
    one other read of the mail is for a sign-in code, by the welcome, as rule 10 says: with
    the same token, only with GET requests, and nothing of it is kept.
    A mail is shown to the extractor once: the ids of the mails it has dealt with are
    kept (`mail_reads`), an id and nothing else of a mail.
19. A bank is connected only on Plaid's own page. Persona never sees, asks for or types
    a bank password. A connection is begun only by the app, signed in as the user
    (`app_plaid_begin`), and a bank is attached only when the app, signed in as the user
    who began, hands back the link code (`app_plaid_finish`).
    Plaid's access token is kept only in the Vault: in no table of
    ours, no log, no reply to the app or the pipeline, and never passed to a model. It
    is used only inside the `plaid` function, which asks Plaid for the transactions and
    writes what was bought as events. The pipeline is told counts. What Plaid's own call
    to the function says is never taken on its word: Plaid is asked. The call is checked
    against Plaid's signature before anything of it is read, and one that fails the check
    changes nothing. Nothing of an account is kept: no number, no balance, no holder's
    name. Plaid's test bank writes to the line `plaid_sandbox` and never to `plaid`. When
    a bank goes from Persona, or a try ends with a bank nobody attached, its token waits
    in the Vault until the `plaid` function has told Plaid to remove the Item, and is
    deleted then.
20. The chat answers a signed-in user who has started a dream. The `chat` function asks
    Supabase Auth whose token it was handed, and only then passes the message on. The
    model is called on the pipeline's host, with the one model `models.toml` names
    (rule 21). The app names no model. The conversation is stored nowhere: the
    app holds it while it is open and sends it with each message. Nothing of a message,
    an answer or a note is printed, logged or put in an error. What is stored is a note
    the model chose as worth keeping about the person, in `chat_notes`: three a message
    at most, each one line, with a mark when it is sensitive. A sensitive note is kept,
    and comes first when a dream reads the notes (a founder's word of 16 December 2026).
    After a dream a kept note becomes an event of the line `chat` and can stand behind a
    trait, a sensitive one too (a founder's word of 18 December 2026): only a search or
    a purchase marked sensitive is left out of every trait. Its text goes to no model
    but the trait maker, and nothing of a note is printed or logged. A brand label has to be a word of the note,
    so the persona can show that one word as a brand. The note's text is then stored
    twice: in `chat_notes` and in the payload of its event.
    The app is told how many notes were kept and never their words. The chat signs in
    nowhere, opens no page and reads no account.
    With each message the `chat` function hands the model what Persona holds on the
    person: how far the newest dream is, as times and counts, and the person's traits (a
    founder's word of 18 December 2026). It is read by `chat_context`, for the user
    Supabase Auth named and nobody the app names. It goes to no model but the chat's.
    It is never sent to the app, stored again, printed, logged
    or put in an error, and nothing of it becomes a note. The person hears of a trait
    only in an answer of the chat.
21. One model does every model job: the one `model` names in `models.toml`, Kimi K3.1 Pro on
    Tinfoil (a founder's word of 26 December 2026). It is the site mapper, the extractor,
    the trait maker and the chat's model. There is no router and no fallback to another
    model. It has to be on a private provider. Rule 5 stands: no password is among what it
    is given, and no verification code but a mailed sign-in code. It picks among eligible
    Dream jobs and directs the signed-in Kernel reader using page signals and approved
    action IDs. The navigation prompt never includes raw browser state. Code enforces the
    read-only limits. The key is `TINFOIL_API_KEY`, kept like every other key (rule 1).
22. GitHub is connected only on GitHub's own sign-in page. Persona never sees or types a
    GitHub password, and no browser of the pipeline signs in to GitHub. No scope is asked
    for, which lets a token read what is public and nothing else, and a token that comes
    with a scope is given back and not used. The code is traded for the token in the
    `github` function. The token is kept only in the Vault: in no table of ours, no log, no
    reply to the app, the browser or the pipeline, and never passed to a model. It is used
    only inside the `github` function, and only with GET requests, besides giving it back.
    An account is connected only when the app, signed in as the user who began the sign-in,
    hands back the link code. Persona reads the public projects the person made or starred:
    the name, the language, the topics and the description. No code, commit, issue or
    message is read. They go to the trait maker (rule 21) and to no other model, and go
    with the connection. The pipeline is told counts and never a project.
