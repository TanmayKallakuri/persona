# Persona: rules for coding agents
1. Never commit, print or log API keys, passwords, cookies or verification codes. `.env` and
   `*.csv` stay git-ignored. One code is stored: the sign-in code a user types into the app
   for a site that asked for one is kept in `signin_codes`, the code alone, until the
   welcome takes it. It is wiped as it is handed out, and is never handed out more than
   five minutes after the site asked. The logins of a user's password file are stored in the
   Vault and nowhere else, until the user takes them out (rule 10).
2. The browsing agent is read-only: it navigates and reads. It never buys, cancels, edits or submits.
3. No stealth mode, proxies, fingerprint spoofing or CAPTCHA solving. A block is logged and the
   run stops. Persona does not pass itself off as a person: a dream waits 7 seconds between
   the pages it opens, always the same (a founder's word of 29 December 2026 asks for 5 to
   10), and on Amazon's hosts, Prime Video's among them, each request of a signed-in browser
   carries `Agent/Persona` in its user agent (`NAMED_TO` in `persona/guards.py`).
   The one exception is Browser Use's cloud browsers (`persona/cloud_browser.py`; a founder's
   word of 30 December 2026). They hide that they are automated, which cannot be turned
   off there, and reach a site from an address in the person's country. They are used only
   while `SIGNIN_BROWSER` names them, only for a site out of a password file, to sign in
   there and to read there with the kept session, and only for the founder's own accounts.
   The solver stays off, and a 403 or a 429 ends the visit there too.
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
10. Sign-in is done only by the welcome (`scripts/welcome.py`). On a site out of a person's
    password file the person's agent does it (below). On every other site code in the main
    process does it, with no worker and no gateway, and no model but for the mailed code. A
    dream never signs in. A password is typed only on the host of the sign-in address saved
    with the login, and one from a person's password file only on the domain it was saved
    for. It is never printed, logged, stored, put in an error or passed to a model. Coding
    agents never run `scripts/set_login.py`, never pipe input into it, never open a file of
    saved passwords, and never read a password from the login store.
    When the site answers the password with one field for a one-time code, the welcome
    tells the backend, the app asks the user for the code they were sent, and the welcome
    types that code, once, by code, on that same host. The user gives it by their own
    hand, for that one sign-in, or the site mailed it. A code is never printed, logged or
    put in an error. Any other code form ends the sign-in.
    A code the site sent by mail may be read by the model in the user's connected mail
    (`persona/code_mail.py`; a founder's word of 29 December 2026), only by the welcome and
    only while the site's page waits for a code. Only a mail that came after that sign-in
    began, and with its sender confirmed by Gmail (DMARC), is opened for it, and only when the
    sender is the site itself or calls itself by the site's name: many shops mail through a
    service with a domain of its own. Of any other mail that came meanwhile code looks at the
    sender and nothing else. The code, of digits or of capitals and digits, counts only when the mail shows
    it just so. It is typed once, stored nowhere, and passed to no other model. A code sent
    to a phone number is the user's to type: no phone, no message and no mail that forwards
    one is read for it.
    A real site is there because a person imported a login for it, and for no other reason.
    Its key is the domain the login was saved for (`hulu.com`). No list of sites, no
    address and no host of one is written into the code or the database by hand, and no
    founder approves one beforehand. No login for it is saved on any machine of ours, and
    none a machine still holds is read. What stands in the place of an approval is made by
    code: the browser stays on that domain for everything it types, a page is only opened
    on that domain, the page block (rule 12) holds while Persona looks and reads, and a
    dream begins with the pages found for that one connection, stays on that domain, and
    reaches the hosts those pages needed and no others (rule 11).
    On such a site the person's agent signs them in: Browser Use's open-source agent with the
    one model (`worker/agent.py`; a founder's word of 30 December 2026: "Browser Use agent,
    Kernel for now"). It runs in the worker, with no login and no key. The model sees each page
    as it stands, its text included, and decides the next step. Code looks at that one step
    and does it or refuses it (`persona/agent_rules.py`). It types nothing itself: it names the
    fields, and the main process types the login of the person's password file that is tied to
    this sign-in (`app_signin_saved`), or a mailed code, over the model gateway
    (`persona/agent.py`). The password is typed once in a sign-in, only into a password field
    whose own document is on that domain, and not before the site was given the username. A
    code is typed once. The gateway takes the username, the password and the code out of
    everything the model is sent: rule 5 stands. Refused are, whatever the model says: an
    address or an element that is not on the site's own domain, a puzzle that asks for proof of
    being human, and a control that buys, pays, cancels, deletes, signs out, opens an account
    or resets a password. A press that leads to another site is taken back. A 403 or a 429 ends
    the visit. Browser Use's screenshots, its own extraction and its usage data are off, and
    nothing goes to its cloud outside the exception of rule 3. The agent works on any browser with a CDP address: which one is
    the welcome's affair (`signin_browser`), and Kernel's is the only one approved, besides
    the exception of rule 3.
    Where only the person can go on, at a puzzle, a code sent to their phone or a question to
    them, and with no login tied to the sign-in, it is their turn: Kernel gives an address at which that
    browser can be used for a few minutes (Browser Use's works until the browser ends), and the app opens that address for the signed-in
    user whose connection it is. The person signs in there by their own hand, and what the
    site asks of them, a code or a puzzle among it, is theirs to answer. The welcome waits,
    and then the agent goes on, with nothing left to type. Meanwhile the welcome looks only for one plain,
    empty field for a code, on that domain. It puts a mailed code into it, once, and
    presses nothing: the person sends it. The address of the browser is a key to it while it
    lasts: it is never printed, logged or put in an error, it goes to that one user, and the
    backend wipes it when the wait ends.
    Once the site has the person signed in, the agent looks for the pages of their own
    history (rules 12 and 21). When it finds none, the session is not kept.
    After a sign-in the site confirmed, the welcome may read the name the site shows for
    the account, by code, from a page on the site's own host, with no request sent. It is
    the one read made without rule 12's page block. The name is never printed, logged,
    put in an error or passed to a model, and a value of the login is never kept as one.
    The password file is read on the person's phone, by the app's code, and stored first,
    before a model is asked anything (`app_logins_put`; a founder's word of 30 December 2026).
    All its logins for a website are stored, those of banks among them. The username, the
    password and the address are in the Vault alone. Our tables (`saved_sites`,
    `saved_logins`) hold the site, a digest and the Vault's id, and no role is given a right
    to read them. No password is kept on the phone. Then a pickup shows the model the names
    of the stored sites (`scripts/sort_sites.py`, rule 21), and never a username, a password
    or an address. The model says which of them can hold a history worth reading.
    The person says once which usernames of the file are theirs (`app_logins_own`): a file can
    hold the logins of other people. Starting a dream then asks for the sign-ins of the sites
    the model found worth reading (`dream_new_sites`): only with a login the person called
    theirs, only where no sign-in was ever asked for, never on a stopped site, and no more than
    one dream reads. With the start the person may also ask for the sites again whose sign-in
    did not end signed in (`dream_again_sites`): for that one dream, and never for a site that
    refused the login, is stopped or needs the person. Up to four sign-ins run at the same time,
    each on a site of its own. The dream is handed out when they have ended. The person can also see the
    sites, with the usernames, and pick by hand. A login is handed out only for a site the
    model did not put aside, only to the welcome of a sign-in the person asked for in one of
    these two ways, and once for each. It stays for the next one, until the person takes it out with a tap
    (`app_logins_forget`) or deletes everything: the Vault's entry goes with its row.
    A sign-in a dream waits for does not stop for the person, unless they chose that at the
    start: at a puzzle, a code sent to a phone or a question it ends `person_needed`, nobody is
    shown the page, and the app lists the site. A tap there is a sign-in with the person present.
    Google, YouTube and GitHub are never among them: the app leaves them out and the backend
    refuses them (rules 18 and 22). Only a user who has connected Google may store a login:
    an account of the app is made without a name, and nobody may use Persona to try logins
    that are not theirs. Banks, mail, health and the like are put aside by the model and by
    nothing else. What stands behind it is the person's own tick, or, at the start of a dream,
    their word on whose logins they are and that the model named the site worth reading (rule 19).
    On a site a founder set up by hand that is not a practice site, a login a machine holds
    is one person's own account: a welcome starts there, and a dream reads there, only for
    the user `site_login_owners` names for the site. Only a founder writes that table and
    says which sites are practice sites. Coding agents never do either.
11. A signed-in browser is created only with Kernel's egress allowlist set to the hosts of
    that site, and only after Kernel's reply confirms the list, no proxy, no stealth and no
    CAPTCHA solver. At Browser Use (rule 3) the list is a network policy that blocks every
    other domain, a name on it stands for the hosts under it too, and the replies have to
    confirm the list, the solver off and the profile. On a practice site a founder approved those hosts. On a site out of a
    person's password file they are the site's own domain and the hosts its history pages
    asked for when the welcome found them, 20 at most, kept with that one connection. The
    allowlist only refuses destinations. Rule 3 stands. The one browser without a list is
    the one a person is let into to sign in themselves (rule 10), where the welcome also
    types a login from the person's file and then looks for the history pages: a sign-in
    page loads parts of itself, its own bot check among them, from hosts nobody can list
    beforehand. Kernel's reply has to confirm everything else for it, and that Chrome
    refuses Google's sign-in page there (rule 18). It has a screen, because Kernel shows no
    other. No kept session is loaded into it and no dream reads in it. Before its session is
    kept, the cookies of every host that is not one of the site's are deleted.
12. While a signed-in page is read, the page block is on: a second connection from the main
    process fails every request that is not GET, HEAD or OPTIONS. In a reading job it is
    set before any page is opened. If it cannot be set, or is not in place when the read
    ends, the job fails. It is never switched off, loosened or worked around to make a
    site read. The person's agent looks for the history pages in the browser it signed in
    with. It has to say first that the person is signed in: the page block is set then, and from
    there on nothing is typed. If the block cannot be set or is lost, nothing is kept.
13. A trait is stored only with the ids of the events behind it. A model may label an
    event; it never writes a trait's numbers. Scripts that make or show a persona print
    counts only, and the page they write stays out of git.
14. A stop on a site is cleared only by a founder running scripts/clear_stop.py.
    Coding agents never run it. A job that ends blocked, with a rejected sign-in or
    with a lost page block is never tried again by code.
15. A kept session lives only in the Kernel profile named for its connection, or, when the
    sign-in was made at Browser Use (rule 3), in the profile of that name there. It is loaded
    only into a browser restricted to the site's hosts (rule 11), and Kernel's reply has to
    confirm the profile. It is written only by the welcome, after a sign-in the site
    confirmed and with no page of the site left open. It is never downloaded, printed,
    logged or copied anywhere else. It is deleted only by
    `scripts/forget_kept_sessions.py`, for a connection whose row is gone, at both places,
    and at Browser Use by the welcome that puts a newer one in its place. A browser there
    writes what a site changes in the session back into it while a dream reads, which cannot
    be turned off. A sign-in that ends before that leaves no profile there. When a
    kept session is no longer signed in, the job fails and the site waits for the user:
    code never signs in again in its place. A welcome sign-in is one pass and is never
    repeated by code. The code step of rule 10 is part of that one pass: a code the site
    does not take is not followed by a second. The user asks for a new sign-in from the
    app, with a tap on that site: that is one new pass, by the welcome, into the same
    profile. On a site out of the person's password file, a sign-in that did not end signed
    in may be asked for again by that person from the app, unless the site is stopped. A stored
    login is typed once for each time they ask, and never again by itself. The start of a dream
    asks for a site once and only when nobody ever asked for it, or when the person asks with that start for the
    sites that failed to be tried once more (rule 10).
16. The phone app reaches the backend only as the signed-in user, through the twenty `app_`
    functions and the `chat` function. The tenth, `app_signin_code`, takes the code a site
    sent the user, for a sign-in of their own that is waiting for it, and tells the app
    only whether it was taken. The eleventh, `app_signin_view`, hands the user the
    address of a site's sign-in page that waits for them, and the twelfth,
    `app_signin_done`, takes their word that they are back from it. Six are for the user's
    password file (rule 10): `app_logins_put` stores its logins, `app_logins` tells the sites
    and the usernames, `app_logins_forget` takes logins out, `app_logins_sort` has the model
    look again at the sites it gave no answer for, `app_logins_own` takes the person's word on
    which usernames are theirs, and `app_signin_saved` asks for a sign-in
    with a stored login and makes the site known when nobody had. No function gives a password
    back to the app. It never holds the ingest token, and neither an
    `app_` function nor the chat takes a user id from its caller. A signed-in user is
    given no direct read of any table. A test account is one a founder named in
    `test_users`: only it starts a dream more than once a day, and only it may end its
    own open dream (`app_skip_dream`). A row is added there only on a founder's word.
    When a dream the app started has ended, the person gets one mail that says so (a founder's
    word of 30 December 2026). The `dream` function sends it through Resend to the address of
    their connected Google account, and to no other. It holds how many sites were read and how
    many need them, and names no site and nothing of a persona. The address is never printed,
    logged or given to the pipeline. The key, `RESEND_API_KEY`, is kept like every other key.
17. In `app/`, the backend is called in one place, through `src/door.ts`, and only the
    twenty `app_` functions, the `chat` function and Supabase Auth are used. No key, token, password, user id or
    Kernel profile name is written into the app's code: the address and the publishable
    key come from `app/.env`, which stays git-ignored. A backend message is never shown
    to the user. A password from the person's file is never shown on the screen, printed or
    put in an error. No site is named in the app's code to make it work: what the app offers
    comes from the person's file. New libraries have to be ones Expo Go includes. The three backend addresses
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
    the trait maker and the chat's model. It has the time and the tokens it needs (a founder's
    word of 30 December 2026): a call ends after ten minutes, only so that a connection that
    hangs does. Two are shorter: the chat's answer, because the host and the backend end a
    request after 150 seconds, and the read of a mailed code, because the code lapses. The
    daily caps of rule 4 stand. There is no router and no fallback to another
    model. It has to be on a private provider. Rule 5 stands: no password is among what it
    is given, and no verification code but a mailed sign-in code. It picks among eligible
    Dream jobs. On a site out of a person's password file it is the
    person's agent (rule 10): it signs them in and finds the history pages, and sees the text of
    the pages it is on, with the login blanked out. In a dream it is the same agent
    (`persona/agent_reading.py`; a founder's word of 30 December 2026: "nor any prewritten
    script"): it begins with the pages found at the sign-in, decides each step from the page
    it sees, and has the person's own lists read. It stays on the site's domain, code
    looks at each step (`persona/agent_rules.py`), and it has no action that types. A dream holds
    no login, so a username that a page shows is not blanked out there. A site that is not out
    of a password file is not read in a dream, and no browser is started for it. It sorts the sites of a stored password file by
    their domains (`persona/site_sort.py`): the domains are not printed or logged. No founder approves those addresses or hosts
    beforehand. The key is `TINFOIL_API_KEY`, kept like every other key (rule 1).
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
