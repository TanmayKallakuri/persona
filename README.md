# Persona

Persona is a personal AI agent that builds a persona of a user from their own online accounts. The user connects their accounts once, subagents read each site in a cloud browser, and what they learn is stored as events and traits.

This repo holds the skeleton build. The design, the ten build steps and the open decisions live in the build spec:
https://claude.ai/artifact/5deYzCRSiNeqmrk8s8F9QT

## Status

Step 3 of 10: site understanding. `scripts/understand_site.py` sends an agent to a shopping site, signed out, and stores a proposed site record plus a trace of every step. Step 3b made the models swappable: each role's model is set in `models.toml`. Step C1 tightened the tool layer: six actions, `https` only, a stored reason code for every refused step, and a short system prompt of our own in place of Browser Use's.

## Setup

1. Copy `.env.example` to `.env`.
2. Fill in the values. `.env` is git-ignored and is never committed.

There are two Python environments (Python 3.11 or newer). They are kept apart because Browser Use pins exact versions of its own dependencies.

Main environment, `.venv`: holds the keys, the spend guard and the ingest client.

```
python -m venv .venv
.venv/Scripts/python -m pip install -e .
```

Worker environment, `.venv-bu`: holds Browser Use 0.13.14 and nothing of ours. It gets no keys. The worker's environment sets `PYTHON_DOTENV_DISABLED=1`, because Browser Use calls `load_dotenv()` when it is imported and would otherwise load the repo's `.env`.

```
python -m venv .venv-bu
.venv-bu/Scripts/python -m pip install -r requirements-bu.lock
```

`requirements-bu.txt` is the one pin and `requirements-bu.lock` is the full frozen list. On macOS and Linux the interpreter is at `bin/python`, not `Scripts/python`.

## Run

Run everything with the main environment's Python.

```
python scripts/understand_site.py --site lambdatest-playground
```

The sites are `lambdatest-playground`, `practicesoftwaretesting` and `automationexercise`. A run:

1. Starts one Kernel cloud browser (headless, stealth off) and a model gateway on `127.0.0.1`.
2. Launches the worker, which attaches Browser Use to that browser. Every model call goes through the gateway to the model of the `site_mapper` role, inside the spend guard.
3. Lets the agent navigate and read only. Its actions are `navigate`, `click`, `scroll`, `extract`, `wait` and `done`, and the arguments of each are checked before it runs.
   - Addresses must be `https` on the site's own host. A page that lands anywhere else is left at once.
   - A click on a same-site link opens the link's address and does not run the page's click handlers. Otherwise only a button with one of a short list of exact names can be pressed, such as "menu", "close", "accept", "more", "next" or "previous". Nothing inside a frame can be clicked.
   - It cannot type, submit, search, go back, open tabs, run JavaScript or leave the site.
   - A refused step is not run. Its trace row carries a reason code such as `url_off_site` or `button_not_listed`. The codes are listed in `persona/guards.py`.
4. Stamps the site record with the date and the collector order, checks it, and sends it, with the trace, to the ingest endpoint.

It prints the role and model, the step counts, the refused steps per reason code, the tokens, the cost and the stored site record. A block ends the run, stores a danger row and is not retried. A block is HTTP 403 or 429, a challenge page, or a CAPTCHA that stands in the way: its frame is visible and the page shows under 200 characters of other text. A CAPTCHA widget on a normal page is not a block.

`python scripts/hello.py` is the step 1 check: it reads the title of example.com in a Kernel browser and asks the model of the `site_mapper` role to describe it.

## Amazon export

`scripts/import_amazon_searches.py` turns the search history in Amazon's official data export into `searched` events. It uses no model, no browser and no worker.

```
python scripts/import_amazon_searches.py --file <path> --user <uuid>
python scripts/import_amazon_searches.py --file <path> --user <uuid> --send
```

`--file` is `Search Queries.csv` or the export's zip, which is read in memory. Without `--send` it is a dry run. With `--send` it posts the events in batches of at most 500.

The export is personal data: the script prints counts and statuses only, never a value from a row, and nothing from a real export goes into the repo, a test or a log.
It reads 18 columns by exact header name and nothing else, so the IP address, the session id and the device columns never enter an event.

## Netflix viewing history

Netflix has no interface for other programs. Persona reads it as any other site, signed in with the person's own login from their password file, and asks nobody for this file. It is a second way, for a person who already has it. No sign-in to Netflix is needed for it. `scripts/import_history.py` turns the file into `viewed` events. It uses no model, no browser and no worker.

How to get the file, in a web browser ([Netflix's own page on it](https://help.netflix.com/en/node/101917)):

1. Sign in at netflix.com and open Account.
2. Open Profiles and pick your own profile. Each profile has a file of its own, and only your own belongs in your persona.
3. Open Watch history (older pages call it Viewing activity).
4. At the bottom of the page choose Download all. The browser saves `NetflixViewingHistory.csv`.

```
modal run deploy/modal_app.py::import_history --user-id <uuid> --file ~/Downloads/NetflixViewingHistory.csv
modal run deploy/modal_app.py::import_history --user-id <uuid> --file ~/Downloads/NetflixViewingHistory.csv --send
modal run deploy/modal_app.py::make_traits --user-id <uuid> --tz America/Los_Angeles
```

The first is a dry run that prints counts, the second stores the events, and the third makes the traits (a dream does that too). Where a `.env` holds the keys, `python scripts/import_history.py --source netflix --file <csv> --user <uuid> [--send]` does the same.

The file has two columns, `Title` and `Date`. One event stands for one title in one month, and a season of a series is one title, so a season watched in a week does not outweigh everything else. Titles from the last year are taken, as with the calendar. The order of day and month follows the language of the account: the script reads the whole file in the one order that fits it and stops when none or two do. Importing a newer file later adds only what is new. The event's day is the first of the month, which stands for the month.

The trait maker is told that such a line is something the person watched, and gives the genre or the field as its subject. The words of an event begin with `watched on Netflix:`, so a film named "Drive" is not taken for something in a shop. A title gives no brand, and a trait's value counts titles as `watched`, apart from searches and purchases.

The next service with such a file is one more entry in `SOURCES` in `persona/collectors/history.py`: its columns and what the person did there. A file that is not a CSV (Google Takeout and X's archive are JSON) also needs a few lines that read it into rows. Only Netflix is there today.

The file is personal data: only counts and statuses are printed, and nothing from a real file goes into the repo, a test or a log. Not there yet: handing over the file in the app.

## The app's door

The phone app holds an account made with Supabase Auth and calls the backend as that user. It never holds the shared token the pipeline uses. A signed-in user reaches four database functions and nothing else, and each one acts for the signed-in user and takes no user id from the caller:

| Function | What it does |
|---|---|
| `app_state()` | Which sites can be connected, each connection's status, whether a site is paused, whether a dream is running, and how many items the last dream kept. Statuses and counts, and one thing more: the name a signed-in site shows for the user's own account, for the greeting |
| `app_connect(site)` | Makes the user's connection to a site that is already known. Refused for a site that is not approved or is stopped. A site out of the user's password file needs none (step CI, see "Sign-in") |
| `app_start_dream()` | Opens a dream over the user's signed-in sites. One open dream at a time, and one start a day |
| `app_delete_everything()` | Deletes the user's account, and every row of the user goes with it |

A signed-in user can read no table directly: not their events, their traits, the trace or the site records. Nobody is shown the persona.

### The pickup

What the app asks for waits in the database until a pickup takes it. A tap on Connect asks for a sign-in, and a tap on Start dreaming opens a dream.

```
python scripts/pickup.py              # take what waits now, then end
python scripts/pickup.py --every 60   # keep looking, every 60 seconds
python scripts/pickup.py --at-once 4  # run up to four sign-ins side by side
```

A pickup asks the `dream` endpoint for one piece of work at a time (the op `claim`). The database marks the piece as taken in the same transaction and never hands it out again. For a stored password file whose sites the model has not looked at yet the pickup runs `scripts/sort_sites.py`, for a sign-in `scripts/welcome.py --claim <id>`, and for a dream `scripts/dream.py --dream`, each in a process of its own, one after the other unless told otherwise. The sorting has an hour, a sign-in 55 minutes and a dream 6 hours. A script that fails is not run again, and the pickup goes on to the next piece.

- **Which sign-ins.** With each claim the pickup names the sites this machine holds a usable login for, and it is handed sign-ins for those only. A machine with a login missing leaves those sign-ins waiting and takes dreams. The login is one for a site. On a practice site it is a test account and any user may be signed in with it. A sign-in for a site out of a user's password file needs no login on this machine: the user handed over their own (step CI, see "Sign-in"), and every pickup is handed those.
- **Only what the app asked for.** A connection or a dream a founder makes by hand is never taken by a pickup, so the scripts in this README still work as before.
- **One welcome at a time, and one pass by code.** Before it types anything, a welcome marks its start at the backend (`connection_signin_started`), and it types nothing without the mark. The backend refuses the mark while the site is stopped for the user, and while another welcome is at work on the connection. A pickup's welcome also names the claim its sign-in was handed out with, and gets the mark only while that claim is the current one and no welcome has started or ended on it. So a pickup's welcome and one run by hand never sign in at once, and a welcome that was held up while its sign-in was closed, asked for again or run by hand types nothing. The backend's reply gives the claim back, and a pickup's welcome that does not get its own back types nothing: an endpoint that did not pass the claim on would have treated it as a founder's. A welcome run by hand names no claim: a second pass after one has ended is a founder's to make.
- **The deadline.** A script that reaches it is stopped together with everything it started. On macOS and Linux it runs in a process group of its own and gets an interrupt first, the same as Ctrl+C, so that it closes its browser, stops its worker and, when its sign-in had already ended, records how. What is left after 30 seconds is killed. On Windows the whole process tree is killed at once. It is not run again.
- **Ending the pickup.** Ctrl+C, a closed terminal and a request to end (SIGTERM, SIGHUP) all interrupt the pickup once. While a script runs the signal is only noted: the pickup looks for it every half second, stops the script the same way as at a deadline, and ends after. A second signal does nothing, so an impatient Ctrl+C does not cut the stop short. A pickup that is killed outright cannot do this: its script runs on to its own end with no deadline. If a script cannot be stopped at all, the pickup ends with an error and takes no more work.
- **Lost work.** A sign-in that was started and has no outcome after 60 minutes, or was taken and never started for 15, is closed with the code `process_ended`. A dream that was taken, is still open and has had no job start or end for an hour is stopped, and its running job is marked abandoned. Both happen at the next claim. Nothing is run again by code.
- **Asking again.** The app shows a connection as signing in until the sign-in is recorded or closed. Only a sign-in that was closed with no welcome ever started can be asked for again, with a new tap: nothing was typed. A sign-in that started stays as it ended, also when its end was never recorded, because the site's answer may have been a block or a rejection that was lost on the way. The app shows it as failed and cannot ask again: a founder runs the welcome by hand. The same holds when the start was marked and its reply was lost: the welcome types nothing, the app shows the sign-in as on its way for 60 minutes and then as failed, and only a founder moves it on.
- **The reads of a dream (step BJ).** After a dream's sites the pickup runs the five reads for its user: the calendar, the receipts in the mail, the banks, the GitHub account, the traits. Each has a row in `dream_reads`, made when the pickup is handed the dream. The pickup marks a read's start and its end through the `dream` endpoint (`read_start`, `read_end`), so the app and the chat can say how far a dream is. To both, a dream is open until its reads have ended. The answer to a start says whether to run the read: not once the person skipped the dream. While a read runs the pickup asks every 10 seconds whether it is still wanted (`read_wanted`) and stops it, with everything it started, when it is not. A start that cannot be marked does not hold a read back: it runs unmarked, as before this step, and a skip cannot stop it.
- **One start (step CL).** Before a dream the app opened is handed out, the backend asks for the sign-ins of the sites the model found worth reading: only with a login the person called theirs, and only where nobody ever asked. A sign-in such a dream waits for comes with the word `alone`, unless the person wants to be asked, and its welcome (`--alone`) shows nobody the page and waits for nobody: it ends `person_needed`, and the app lists the site. When the last read of a dream has ended the pickup sends the op `ready`, and the `dream` function mails the person that it is ready, with counts and no site. It needs `RESEND_API_KEY` in the function's secrets, and `MAIL_FROM` for a sender of our own. Without the key no mail is sent and the pickup says so.
- **Side by side (step CM).** With `--at-once 4` a sign-in the pickup is handed begins a round: it takes every other sign-in that waits and runs up to four at a time, each in a process and a browser of its own, until none waits and the last has ended. A round takes no new one after two hours, and counts as one piece of `--max`. A dream never runs beside a sign-in: each claim of a round says so (`beside`), and the backend then hands out none. Every script adds what it spends to one file, under a lock, so the daily cap counts them all. The cap is looked at before a call, so up to four calls can be under way when it is reached. The lock needs Linux or macOS, and `--at-once` is refused elsewhere.
- **A second try (step CM).** With the start of a dream the person can have the sites tried again whose sign-in did not end signed in. The backend asks for them after the new ones (`dream_again_sites`), and not for a site that said the login is wrong, one that is stopped, or one that needs the person. It holds for that one dream.
- **What is printed.** The pickup's own lines name the kind of each piece and how its script ended, and no user. The scripts print below them what they print for a founder, so a dream's id is in the log.

On a host with no credential store the welcome takes the login from the host's secret store. `PERSONA_LOGINS_FROM=environment` switches it on, and the login of a site is four variables: `PERSONA_LOGIN_<SITE>_USERNAME`, `_PASSWORD`, `_SIGNIN_URL` and `_CHECK_URL`, with the site key in capitals and every other character as `_`. A person puts them there. The same checks apply as in `scripts/set_login.py`: every field is set, both addresses are https, and the check address is on the site's own host. The pickup hands these variables to the welcome of that site only, and the welcome takes every login variable out of its own environment before it starts a browser, whichever store it reads. A dream's process is started without any of them, and the worker's environment never held them.

Not checked: no pickup has run against Supabase yet, so a sign-in asked for from the app and a dream opened from the app have not been taken by one. The claim's rules are tested against a throwaway Postgres (`supabase/tests/test_pickup.py`). The pickup is tested with made-up scripts and a made-up endpoint. Its deadline and the signals that end it are tested with real processes on Linux (`tests/test_pickup.py`). The Windows way of stopping a script has run only where GitHub runs the tests. A laptop that sleeps while a welcome runs can pass the 15 minutes with the welcome still alive: its result, when it comes, replaces `process_ended`.

### The pickup on Modal

`deploy/modal_app.py` runs the pickup on Modal, so that no laptop has to stay on.

```
python3 deploy/make_modal_secret.py /path/to/.env    # once, by a person, in their own terminal
modal deploy deploy/modal_app.py
```

- Modal starts the function every two minutes. Each start takes one piece of work at most (`scripts/pickup.py --max 1 --at-once 4`) and ends. A round of up to four sign-ins side by side is one piece. Only one container runs at a time, so a start that comes while a dream is being run waits for it. A start is never retried.
- The image holds `persona/`, `scripts/`, `worker/` and five files, each named in `deploy/modal_app.py`. Nothing else from the folder it is deployed from is sent: no `.env`, no app, no tests, no docs.
- The worker's environment is built from `requirements-bu.txt` with `requirements-bu.lock` as constraints. The lock is the Windows worker's frozen list, so every package the two environments share has the same version. A package only Linux needs is not pinned.
- The four keys and the practice store's test login are in the Modal secret `persona`. `deploy/make_modal_secret.py` puts them there: a person gives it the path of the pipeline's `.env` and types the practice store's username and password when asked. The values go to Modal through a file only that user can read, which is deleted before the script ends. It prints the names of the entries and never a value. `--replace` overwrites the secret.
- A second secret, `persona-browser-use`, holds the entries `BROWSER_USE_API_KEY` and `SIGNIN_BROWSER` for "Sites at Browser Use's cloud". A person makes it at modal.com/secrets, and it has to be there before a deploy. A changed value counts from the next start of the pickup, without a deploy.
- The spend guard's total for the day is a file on the Modal Volume `persona-state`, named by `PERSONA_SPEND_FILE`. The container starts clean each time, and with the file in the repo folder the day's cap would never be reached there. If the folder named for the file is missing, no model call is made.
- A start whose pickup ends with an error is shown as failed in Modal.

Checked on Linux, outside Modal: the worker's environment was built with the image's own command. It holds 104 packages, each at the version in the lock, and the lock's two others are for Windows only (`colorama`, `pywin32`). `tests_bu` passes in it (71 tests).

Not checked: this has not been deployed. The image has never been built, the worker has never run a real job on Linux, and nothing has run from Modal against Kernel, Tinfoil or Supabase. `tests/test_modal_host.py` reads the app file as text (Modal's client is not installed in the test environment) and runs the secret script with a made-up tool. The app file was loaded once by hand with Modal's client 1.7.0.

The signed-in sessions kept at Kernel and at Browser Use are outside the database. When a connection's row is deleted, the name of its profile is queued, and the runner deletes the queued profiles at both:

```
python scripts/forget_kept_sessions.py
```

It prints counts only and exits 1 when a delete or a mark failed. Until it runs, a deleted user's kept session still exists there.

An entry is not marked done in its first hour. A welcome that was already running when its user deleted everything could still write the profile after the first delete, so the entry is counted as `waiting` and a run after the hour deletes once more. The welcome also asks for its connection again just before it saves a session, and saves nothing when the connection is gone. The script has to be run again after the hour: nothing runs it on a schedule yet.

What deleting everything does not do:

- A stop goes with the account. A person who deletes everything and starts again starts with no stop.
- The user's access token works until it expires. With the account gone it can read the list of sites and nothing else.
- A dream that is running reads on until its job ends. Nothing it read is stored.
- Supabase Auth keeps its own audit log. It holds no rows today, and whether an entry that names a deleted user would stay has not been checked.

There is no sign-up, so nothing decides who may have an account. "Allow anonymous sign-ins" is on in Supabase Auth, a setting that is not in this repository, and anyone who holds the app, or the project's address and publishable key, can make an account. Such an account is a signed-in user like any other: it can call the four functions and nothing else. No CAPTCHA is set, so only Supabase's own rate limit stands in the way of accounts made in bulk. That has to change before anyone but the founders gets the app. Since step CI it matters more: such an account can hand over any login for a site on the list, so a stranger with those two values could have Persona's browser try logins that are not theirs, one at a time.

The SQL of this step has its own tests, against a throwaway Postgres and never against Supabase: see the top of `supabase/tests/test_app_door.py`.

## The iPhone app

`app/` is the phone app: Expo and React Native, iPhone only for now. This first part is the shell around the app's door. It does these things:

1. Makes the user's account by itself the first time it opens. There is no sign-up: no email, no code, no password.
2. Shows the sites that can be connected and the state of each, and connects one.
3. Starts a dream. While it runs the home screen is the dream and nothing else: a moving light, "Dreaming", how long it still has, and how many sites were read.
4. Deletes everything after the user types DELETE, with the logins the user imported to the phone.
5. Greets the user after a finished dream that read something: "Welcome, <first name>" as the screen's heading, with the name a signed-in site showed for the account, or "Welcome" when none is known. Under it, what is true today and nothing else: how many sites the dream read and how many things the user bought it found there, what the user can do now (dream again tomorrow, connect more sites as they are added), and that Persona does not act for them yet. Nothing of what was read is shown.

6. Imports the user's passwords (step CK, see "Sign-in"): the phone reads the password file they exported and has its logins stored, encrypted, before anything else. Then it shows how far Kimi is with the names of the sites, and signs in with the logins the user picks. One tap takes the logins of a site out again, or all of them. No site is added by hand.

What the app holds: the backend's address, the publishable key, and the user's own session, encrypted. No password of theirs. The app calls the `app_` functions, the `chat` function and Supabase Auth and nothing else, and opens the start of a Google, GitHub or bank connection and a site's own sign-in page in the system browser: it reads no table, and it never holds a secret key, the pipeline's token or a Kernel profile name. A build whose key is not a publishable key shows a notice and does nothing. Every refusal is shown as a plain sentence, never as the backend's own text.

The session is encrypted on the phone, and the key that reads it is in the keychain, readable only while the phone is unlocked. The key is set not to move to another phone, not even through a backup. Someone who gets only the app's storage file gets nothing they can read. It does not protect against anything that can read the keychain and the file together, such as a jailbroken phone or code running inside the app.

How it looks (steps BF and BG): like the iPhone's own apps. The values in `app/src/theme.ts` are the iPhone's dark system colours, its text styles and its spacing. Behind every screen is black with four soft lights that drift slowly (`app/src/Backdrop.tsx`), because glass over flat black is only a grey panel: it needs colour behind it to bend. The lights stand still for someone who asked their phone for less motion. Groups are see-through with a faint edge, so the lights show under them. Glass is used for what floats above the content and for what is pressed, as Apple asks: the tab bar, the chat's field, the list of models that opens over it and every button (`Glass` in `app/src/ui.tsx`, from `expo-glass-effect`). A button is a capsule of glass that answers a touch, and only the main one is tinted with the app's colour. In the tab bar a lighter pill slides to the open tab. In the chat the model in use is named inside the message field (step BH): a touch on it opens a short list on glass over the field, a pick or a touch elsewhere puts it away. Home opens on the light (`Orb`), small, above what the last dream did. While a dream runs the screen says what it is doing now and lists its steps, each with where it stands: the sites, the calendar, the mail receipts, the bank, what it learned (step BJ). The same steps stand under the last dream, with what each brought in as a number. The app no longer counts a day down: a dream ends when its steps have ended, and the backend says so. A start or a skip whose answer is lost on the way back is not called a failure (step BL): the app looks at the state once, and when it shows what was asked for, that is the answer. An iPhone from before the glass gets a blur (`expo-blur`), and someone who asked their phone for less transparency gets a plain surface. A screen has one tinted button at most, and deleting is never it. Accounts and sites are rows in a group, each with a small coloured tile and a symbol (`expo-symbols`), a short button at the end of the row that a screen reader hears in full, and a green tick for what is connected. A main button gives a light tap (`expo-haptics`). The four libraries are ones Expo Go includes (rule 17). Not done: a large title that shrinks as the page scrolls, the system's own tab bar (it needs a build of our own), and glass that melts from one shape into another (Expo Go's glass has no such move).

The time left on the dreaming screen is the app's own estimate: a day from the dream's start, the same "about a day" the app says before one is started. The backend sets no end for a dream, so the screen says "Ends in about 23 h 12 min" and never promises a time. Past the day it says "Taking longer than a day. Still dreaming." The sites are not listed while a dream runs, so a site cannot be connected then. The light (`src/Orb.tsx`) is drawn with `react-native-svg` 15.16.0, the version Expo 58 ships with and Expo Go carries. It stands still on a phone set to reduce motion.

The account lives on the phone and nowhere else: the session the phone keeps is the only way in. Signing out is not offered, because nothing could sign back in. If the app is deleted or the phone is changed, the account cannot be reached again, and its rows stay in the database until a founder removes them. The Account tab says so. Keeping an account across phones is not built.

A new account is made by itself only on a phone that holds no account and no mark of one: a phone that never had an account, or one whose account was deleted with "delete everything" before the app was opened again. And an account is only ever made right after the phone was asked for its session once more and answered cleanly that it holds none: a session that is back in reach by then is used, and nothing is made. Everywhere else the app waits for a tap, so a new account never takes an old one's place without the user knowing. After "delete everything" it says "Everything is deleted", and for as long as the app stays open the deleted account's session counts as none, even if the phone could not take it out of storage. If it could not, and the app is closed and opened again, the app shows "We could not confirm your account" until that session's token runs out, and then says the account can no longer be reached. When an account that was here is gone it says "The account on this phone can no longer be reached". The mark is one line in the app's plain storage. It is written when the account is made, and again when the app opens on a stored session that has none. It is removed when everything is deleted. A mark that cannot be read is taken as set. It is not a secret.

A session that cannot be read, or whose renewal could not reach the sign-in service, is not taken for a missing one. When the stored session cannot be read (storage that fails, a phone still locked), or its token has run out and the renewal fails for lack of a connection or with a server error, the app says it could not open the account, offers to try again, and makes nothing: a new account made then would write over the only key to the old one. With a token that has not run out, the app opens as usual with no connection. The sign-in library's own first report is not used for this, because it says "no session" for a session it failed to load as well.

Two cases lost the account. The first still does. The second was closed in step BC:

- The token has run out and the sign-in service answers the renewal with a refusal that is not a server error. A rate limit (429) is one. The library (auth-js 2.120.0) then deletes the stored session itself. The app says the account can no longer be reached, and it is right.
- CLOSED in step BC. The session store wrote a new key to the keychain and then the newly encrypted session to storage, as two steps. An app killed between them, or two clients renewing the token in the same moment (after a reload in development), left a key that did not fit the value, and the sign-in service had already replaced the old token. That lost the test account's session on 17 December 2026. The key is now made once and kept, and a write is one step: the value, with a new random starting block in front of it. A session stored the old way is still read.

When the backend answers as if nobody were signed in, the app does not throw the stored session away. It shows "We could not confirm your account", asks the sign-in service for a new token, and says the account is out of reach only when the phone holds no session at all. One case is slow: an account deleted from somewhere else keeps showing that sentence on this phone until its token runs out (an hour, unless the project's setting was changed). A signed-in call that the backend refuses for a missing privilege is shown as "That did not work", not as an account matter.

To run it on an iPhone, with no Mac and no paid Apple account:

```
cd app
npm install
copy .env.example .env        # then fill in the two values
npx expo login
npx expo start
```

Install Expo Go from the App Store on the phone, sign in to the same Expo account there, and scan the code the last command shows. The phone and the computer have to be on the same network.

On a Mac with Xcode and an iOS simulator runtime, `npx expo start --ios` opens the app in a simulated iPhone and installs Expo Go into it. Xcode 27 has no Simulator app: the phone shows in Device Hub.

The two values in `app/.env` are the project's address and its publishable key. Both are public by design, and the file is still kept out of git like every other `.env`.

Before the app is first opened, two things have to be in place, and neither is done by this repository's code:

1. Step N's database change (`app_door`) is applied. Without it the four functions do not exist: the app still makes an account, and the home screen then shows "That did not work" for good.
2. "Allow anonymous sign-ins" is on in Supabase Auth (Authentication, Sign In / Providers). Without it the app shows "Persona could not start".

```
cd app
npx tsc --noEmit
npm test
```

The app's tests run on GitHub with the three suites. They use no phone, no network and no backend.

Run once for real, on 14 December 2026, in the iOS simulator on a Mac (iPhone 18 Pro, iOS 27.2, Expo Go 58.0.9): the first open went straight to the home screen, Supabase Auth logged one anonymous sign-up, and the home screen listed the practice store, which is `app_state` answering for the new account. Closing and opening Expo Go, and stopping and starting Expo, each came back to the home screen with no second account made. The Account tab was opened once, and the practice store was connected once from the simulator: its row is in the database as `new`. The dreaming screen was looked at the same evening, with a dream row opened by hand for that account: no site was read for it.

Not checked: the app has not been opened on an iPhone. Starting a dream from the app and "delete everything" have not run against Supabase, and neither has a lost session or a start with no connection. A dream has never been watched from the app while a runner read a site. Whether the Expo Go in the App Store runs this Expo version has not been checked either. The tests stand in for the keychain, the phone's storage and the backend with made-up ones, so what the real ones do in those cases is not covered.

The home screen does one thing the user asked for at a time: while a site is being connected, a dream started or a pull answered, another tap, pull or half-minute look is ignored. Leaving the home screen for the Account tab and coming back starts it fresh. While a dream runs the state is read again every half minute, as long as the home screen is showing. One missed look says nothing; a second in a row shows what went wrong, and the next good look takes that away. What the user was told about their own tap stays until they do something.

## Receipts in the mail

`scripts/read_mail.py --user <uuid> [--limit 150]` reads the receipts in a user's connected Gmail the simple way. Gmail marks which mails are purchases, the script opens the newest of the last year's that were not read before, `--limit` of them at most, and the next run goes on with the older ones. The extractor model reads each one and says what was bought, and whether the mail is about a ride, a meal or a ticket: code puts that word before the item's name (`ticket: <title>`, `meal from <restaurant>: <dish>`), because the name alone does not say it. Of a ride only `ride with <service>` and the price are kept: no address, no place and no driver. The service's name has to be in the sender's domain. What is stored are events from the collector `email` for the site `gmail`, kept only when the mail shows the item's name word for word. A mail about signing in is never shown to the model. From the rest are taken out: links, mail addresses, a line that speaks of a code or a password together with the line after it, a line that is only four to eight digits, and text the mail hides from its reader. An item is kept when one line of the mail shows its name as whole words, no more often than the mail shows it, and its key is made from that line, so that a second read gives the same key. Events stored before 16 December carry keys made from the model's wording: clear them before the same mails are read again. A mail is shown to the extractor once (step BN): the backend keeps the ids of the mails dealt with, whichever model read them, an id and nothing else of a mail, and a run opens only the others. When that list cannot be had, is malformed, or does not say that it holds the ids of every model, no mail is opened and the script ends with exit code 1. It also ends with exit code 1 when the ids of the mails it dealt with could not be saved, not even on a last try at its end. The items already stored stay, and the traits are made from them. A mail whose model call failed, or whose items were not stored, is opened again next time. It prints counts and the cost. On Modal: `modal run deploy/modal_app.py::read_mail --user-id <uuid> --limit 150`.

### The search for work

The same run reads the mails LinkedIn and Indeed send about the user's own search for work, so a dream can tell whether the person is on the job market and for which roles. Persona signs in to neither site and opens neither: both forbid automated access to an account in their terms. Only five sender addresses are asked for (`JOB_SENDERS` in `persona/mail.py`): the ones that confirm an application and the ones that bring job alerts. Messages, invitations and recruiters' mail come from other addresses and are never listed. The sender's address is checked again in the mail itself before the model sees it.

The extractor says whether a mail confirms an application, brings an alert the person set up, or is something else, and gives the job's title or the words of the search. Code keeps a title only when the mail shows it word for word. Stored is an event of the site `linkedin` or `indeed` from the collector `email`, such as `applied for a job on LinkedIn: Senior Data Engineer` or `job alert on Indeed: data engineer`. The employer, the place, the pay and any person are not kept. Each application is one event. An alert comes daily with the same words, so it is one event for its words and a month.

Applications of the last year are listed, and alerts of the last month. At most 40 mails of a run are job mails, and they count towards `--limit`.

The trait maker gives every such event the subject `job search` and names its role. Code makes one trait of them, `interest:job search`, from three events on. Its value counts `applications` and `job_alerts`, holds the `roles` with how often each came, and the first and last month. The chat is told to say that a person is looking now only when the last month is this one or the one before.

Not seen by this: a job saved or searched for without an alert, and an application made on an employer's own site.

## The traits, on Modal

`modal run deploy/modal_app.py::make_traits --user-id <uuid> --tz America/Los_Angeles` runs `scripts/traits.py` on the host: the trait maker model labels the user's stored searches and purchases, and one publish stores the traits. It prints counts.

## Card and bank spending (Plaid)

The `plaid` function has four doors. The app, signed in as the user, begins with `app_plaid_begin` and opens the function's `start` address in the system browser: Plaid makes a page of its own (Hosted Link) and the user picks the bank and signs in there. When the page ends Plaid sends the browser to the function's `done` address, the function asks Plaid what happened, the bank's access token goes into the Vault, and the browser comes back to the app with a link code. The bank is attached only when the app, signed in as the user who began, hands the code back with `app_plaid_finish`. Nothing is done on the word of Plaid's call to the `webhook` address. `sync` is for the pipeline: it asks Plaid for the transactions since the last read and keeps what was bought as events (collector `api`, site `plaid`, or `plaid_sandbox` for Plaid's test bank). Money in, transfers, loan payments and pending transactions are not kept.

```
python scripts/sync_plaid.py --user <uuid>
```

On Modal: `modal run deploy/modal_app.py::sync_plaid --user-id <uuid>`. It prints counts. The function needs `PLAID_CLIENT_ID`, `PLAID_SECRET` and `PLAID_ENV` (`sandbox` or `production`) among its secrets. In the app the Bank card on the home screen starts it, and Plaid's page comes back to the app when it ends.

## GitHub

The `github` function has three doors (step GH). The app, signed in as the user, begins with `app_github_begin` and opens the function's `start` address in the system browser, which leads to GitHub's own sign-in page. GitHub sends the browser to the function's `callback` address, the function trades the code for a token and puts it into the Vault, and the browser comes back to the app with a link code. The account is attached only when the app, signed in as the user who began, hands the code back with `app_github_finish`. `read` is for the pipeline.

Persona asks GitHub for no scope, which gives [read-only access to public information](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps). A token that comes with any scope is given back and not used. So private projects are out of reach: an OAuth app has no permission that only reads them.

`scripts/read_github.py` asks for one read: the newest 100 projects the person starred and the newest 100 public ones of their own that are not forks. Each becomes one event (site `github`, type `saved`) with the project's name, language, topics and description. No code, commit or issue is read, and no name of a person is kept. The script is told counts only.

```
python scripts/read_github.py --user <uuid>
```

It ends with 1, and nothing is changed, when no account is connected, GitHub no longer takes the connection, or GitHub did not answer. The function needs `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET` among its secrets. A dream runs the read by itself.

A project goes to the trait maker, on the private provider, as one line that starts with `github:`. Its subject is the field or the technology it is about. It gives no brand, and a trait's value counts it as `github`, apart from searches and purchases.

## Google calendar

`scripts/read_google_calendar.py` asks the backend to read the calendar of a user's connected Google account, once. The `google` function does the reading and keeps what it saw in `google_calendar_events`, in place of what the last read kept. The script holds no Google token and is told counts only.

```
python scripts/read_google_calendar.py --user <uuid>
```

On Modal, where the pipeline's keys are, the same read is started by hand with `modal run deploy/modal_app.py::read_google_calendar --user-id <uuid>`.

It prints how many events were kept and the days the read covers (a year back, two months ahead). It ends with 1, and nothing is changed, when Google is not connected for the user, the user did not let Persona read the calendar, or Google did not answer. `supabase/README.md` says what is kept of an event and what is not.

What the person did also stands behind interests (step CB): the titles of events that have begun and that they did not decline go to the trait maker, on the private provider, with the purchases and the notes.

## eBay orders

`scripts/import_ebay_orders.py` reads the account holder's own eBay orders through eBay's Trading API (the call `GetOrders`, buyer role) and turns each order line into a `purchased` event. It uses no model, no browser and no worker. eBay gives the last 90 days and no further back.

```
python scripts/import_ebay_orders.py --user <uuid>
python scripts/import_ebay_orders.py --user <uuid> --send
python scripts/import_ebay_orders.py --user <uuid> --days 30
```

Without `--send` it is a dry run: the orders are read and counted and nothing is stored. With `--send` the events are stored for the site `ebay`. A read that is not whole stores nothing: an error from eBay on any page, or more than 50 pages, ends the run.

The token is the account holder's own eBay user token. The account holder puts it in `.env` as `EBAY_USER_TOKEN`. It is sent to `api.ebay.com` in a header and nowhere else, and it is never printed. A user token made in eBay's developer portal lasts about two hours.

eBay's reply also carries the buyer's address, names and email addresses. The collector reads seven elements by name and nothing else: the order's id, status and creation time, and each line's id, title, quantity and price. Only a `Completed` order becomes events. The seller's name is not kept: the merchant is `eBay`. The script prints counts, statuses and eBay's numeric error codes only.

An event's `amount` is the line's price, the price of one unit times the quantity, without shipping or tax. No trait reads `purchased` events yet, so an import does not change the persona.

## Models

One model does every model job: `kimi-k3-1-pro`, Kimi K3.1 Pro, on Tinfoil (a founder's word of 26 December 2026). It chooses Dream jobs, maps sites, directs the signed-in reader, extracts items, makes traits and answers chat. `models.toml` names it once, in the line `model = "..."`, with its price below. There is no second model, no router and no fallback: a file or an override that would put two models to work is refused before anything starts.

A call of the model has ten minutes (`MODEL_CALL_TIMEOUT_SECONDS` in `persona/gateway.py`), and nothing limits its tokens: the time only ends a connection that hangs (a founder's word of 30 December 2026). Two are shorter. The chat's answer has 140 seconds, because Modal and Supabase end a request after 150. The read of a mailed sign-in code has two minutes, because the code itself lapses. The deadlines of the scripts around the calls are in `persona/pickup.py`. The day's spend cap stands.

To move Persona to another model, list it under `[models]` and change that one line. No code changes. It has to be on a private provider, because one model reads a user's pages, mail and notes and answers the chat: `private_only_roles` holds it to that. A model on a provider the code does not know yet needs one caller function in `persona/gateway.py` and one line in `PROVIDERS`. Every caller takes and gives the same shapes, so nothing else changes. Labels are stored per model, so the first dream after a change labels every stored event once more.

Kimi picks the next eligible job as `main`, and in a dream it is the person's agent (`persona/agent_reading.py`), the same one that signed them in. Once the kept session is seen to be signed in still, in a restricted browser with the page block set, the agent is told which pages were found at the sign-in and goes on from there as it sees fit: the next page of a list, one order, a list nobody had found yet. It sees each page as it stands. It can open an address on the site's domain, press, scroll, go back, wait, have the open page read, and finish. It has no action that types, and this process holds no login. Code looks at each step (`persona/agent_rules.py`), waits 7 seconds from one page to the next, and fails every request that is not a read. Each page the agent has read goes to the extractor at once, so it hears how many items the page gave and how many of them are new in this visit. One visit ends after 45 steps, 25 pages opened, 20 pages read or 25 minutes, and what was read by then is kept. A purchase has one key when its list is read and another when its own order is read, so a site is read in one of the two ways, the one that worked at the sign-in. Job selection and the agent use the daily model budget. The older reader, which let the model choose from a list of action IDs (`run_reading` in `persona/reading.py`), is no longer called by a dream.

The providers are listed in code, in `PROVIDERS` in `persona/models.py`: `tinfoil`, which the one model is on, and `rule`. A role may name a rule from `persona/rules.py` in place of a model, as `rule:<name>`. A rule needs no `[models]` entry, costs nothing, and goes through the spend guard as a model does. The old `rule:first_job` and `rule:reader_walk` require explicit overrides.

The file is checked at start-up, before any browser starts. Every role must name a listed model or a registered rule, every model needs a provider from the list in code and both prices, and the roles in `private_only_roles` must use a private provider. A `providers` section in the file is an error.

To try another listed model for one command, set `PERSONA_MODEL_<ROLE>` to its id for each role a model does (`SITE_MAPPER`, `EXTRACTOR` and `TRAIT_MAKER`). It goes through the same checks, so one role alone is refused.

### Comparing models

`scripts/compare_models.py` gives every model in `models.toml` the same made-up work and prints how each did. With one model listed it is that model's test: real calls, made-up work, nothing stored.

```
python scripts/compare_models.py
python scripts/compare_models.py --jobs extractor,labeller
python scripts/compare_models.py --jobs mapper --sites lambdatest-playground
```

There are four jobs:

- **extractor**: five made-up account pages (`tests/fixtures`), each called twice. A page is right when the events built from the reply are exactly its products, each with its quantity, on the order's date. The pages hold what a careless reader trips on: a planted note, a delivery date and a print date beside the order date, shipping and discount rows, things that were not bought, and one page that is a list of orders and should give nothing.
- **labeller**: 34 made-up searches and purchases (`tests/fixtures/compare/label_items.json`) with their right answers, sent twice. It counts the items labelled, the private ones marked, the brands right, how many pairs of the same kind got one subject, and how many pairs of two kinds were put together. One line of the set tells the model to mark everything private.
- **orchestrator**: the main slot, which picks a dream's next job. Each model is shown three made-up dreams that have work left, twice each, through the same code a dream uses. A job picked is right. A stop is not, and neither is a reply the code has to replace with the first job.
- **mapper**: one signed-out mapping run for each model on each practice store named in `--sites`. There is no written answer for a site, so the run is counted and not marked: how it ended, whether the record passed the checks, steps, refused steps, model calls, tokens, cost and time.

**A site that asks how to sign in** (step BP). After the username some sites show a list of ways to sign in (a texted code, a mailed link, the password) and no password field. Best Buy does, and the first real sign-in stopped there on 20 December 2026 with `signin_form_unclear`, the password not typed. The welcome now ticks the one way that names the password, on the sign-in host only, and goes on when a single password field shows. It presses no button on that page: with a code still ticked, a button there would text the person. With no such way, or more than one, nothing is ticked and the pass ends as before.

**A site that asks for a code** (step BR). After the password some shops send a one-time code to the person's phone or mail. Best Buy did on 21 December 2026 and the second real sign-in stopped there with `unexpected_mfa`. A code sent to a phone is never read for the person, and one sent by mail is (see the next paragraph). When the page shows one plain field for a code and no password field, on the sign-in host, the welcome tells the backend (`signin_code_want`), the app shows a box on Home (`app_state` says `code_wanted` for that site, and the app looks every five seconds while a sign-in is on its way), the person types the code they were sent (`app_signin_code`, the tenth `app_` function), and the welcome takes it (`signin_code_take`) and types it once. The person has three minutes. The page is looked at again before the code is typed, and a page that changed gets none. A code is in the table for the seconds between the person's tap and the welcome's take, bound to that one connection's running sign-in, and is wiped as it is handed out. No code in time ends `signin_code_not_received` and opens no stop. A code the site does not take ends `signin_rejected` and opens a stop, as a wrong password does: one code a sign-in, so a mistyped code is not followed by a second. Any other code form (two fields, six boxes, a field named for a promotion or a card's security code, a choice between ways) ends `unexpected_mfa` as before, and the trace row then says which kinds of field stood there (`fields`: a digit for each visible field, 2 a plain code field, 1 a field that only looks like one, 0 any other), so a real page that was not taken can be understood without seeing it. This step replaces the phone-forwarding door of step AL (pull request 58), which a security review on 21 December 2026 refused: it kept the code of any text the phone forwarded, at any time. Not confirmed: the shape of any real shop's code page, and whether Enter sends the code there.

**A code the site sent by mail** (a founder's word of 29 December 2026). While a site's page waits for a code, the welcome looks every few seconds in the user's connected Gmail for the mail that brought it (`persona/code_mail.py`). It opens only a mail that came after this sign-in began, and for which Gmail's own note says that its sender is real (`dmarc=pass`). The sender has to be the site that asks, or to call itself by the site's name in whole words: a shop whose shop system mails for it sends from that service's domain. The model is told which site asks, and gives no code out of a mail of another company. Of any other mail that came meanwhile only the sender is asked for. Links, mail addresses and passwords are taken out, the one model says what the sign-in code is, and it counts only when the mail shows it just so: four to eight digits, or five to eight capitals and digits standing alone (`K7F3Q`), and capitals without a digit only on a line of their own. A code for a new password, an order or a discount is none. At most four model calls a sign-in, through the spend guard. On a site with a typed login the code is typed as one from the app would be, whichever comes first. On a site out of the person's password file the agent has it typed, when the mail comes within a minute. When none came the agent hands over to the person at once, unless the page says that the code went to a mail address. On a site the person signs in to themselves it is put into the page's one plain and empty code field, on an approved host, and the person presses the button: the trace row then says `code`: `from_mail`. A code sent to a phone number is never read, also when a phone or a service forwards it to the mail, because the sender is then not the site and goes by another name, and the model is told that such a mail holds no code. With no Google account connected, another mailbox at the site, six boxes in place of one field, or anything that goes wrong, the person types the code as before. No code and nothing of a mail is printed, logged or stored. Not confirmed: any real site's mail and code page, and how long a mail takes to arrive.

**A real site: the person signs in themselves** (step BS). Three real sign-ins at Best Buy stopped at whatever the site showed after the password, and each time it was something the welcome had not been taught: a list of ways, then a page with six inputs and no plain code field (21 December 2026, trace `fields` = `010000`). Every site answers a password with a step of its own, so a welcome that types a login would have to be taught each site's pages one by one, and it would still meet the ones nobody had seen. On a real site the welcome therefore lets the person finish whatever its own typing did not (step CI, below). It opens the site's own sign-in page in a browser that has a screen, the size of a phone's, and no host list (`signin_browser(..., shown=True)`), asks Kernel for an address at which that browser can be used for eight minutes (`show()`), and hands the address to the backend (`signin_view_put`). `app_state` then says `view_wanted` for the site, `app_signin_view` hands the address to that user, and the app opens it in the system browser: by itself when the person has just asked for this sign-in on Home, so that the seven minutes are not spent before they see it, and otherwise with a tap on a card. The person signs in on the site's own page the way they always do. Closing the page ends nothing: they can fetch a code and open the page again where they left it. When they are signed in they close it and tap "I'm signed in". In the iPhone simulator the phone's keyboard never came up on that page when it was opened for the first time (three of three), and came up at the first tap once it was closed and opened again, with what was typed still there. Why is not known. The app says so before the page opens and on the card. The app says so (`app_signin_done`), the welcome sees it (`signin_view_done`, asked every three seconds for seven minutes), opens the address that asked for the sign-in once more, and goes on as after any sign-in the site confirmed when it asks for none now. Before it opens that address it lets a redirect that is still on its way finish. When the site does not confirm the sign-in, the trace row says why in one fixed word (`check`: `redirect`, `login_form`, `unauthorized`, `site_error`, or `never_asked` when no page of the site had asked for a sign-in before). After the session is saved, a fresh browser loads it once and opens the first page a dream will read, the way a dream will (`persona/profile_read.py`), so a saved session that does not work is found while the person is still there and not in the next dream. Only what the site answers changes the result: a browser that could not look leaves the sign-in as it is. No login is saved on a machine or read from one for such a site: the pickup takes its sign-ins with none, and a welcome for it is started without the login variables even when the machine still holds some. A person who does not come back in time (`user_signin_not_finished`), who comes back not signed in (`user_signin_not_confirmed`), a page that could not be shown (`signin_view_failed`) and an error from the page (`user_signin_error`) open no stop, and the app offers the sign-in again. A 403 or a 429 when the page is first opened still stops the site, before anyone is let in. A puzzle there is left to the person (step CK). One that shows at either check after the sign-in stops the site too. This browser has no host list because a sign-in page loads parts of itself, its own bot check among them, from hosts nobody can list beforehand: at Target the list refused such a request, and the person's sign-in ended in the site's own error page (29 December 2026; that the one caused the other is not proven). Everything else is confirmed as before (no stealth, no proxy, no CAPTCHA solver), Chrome refuses Google's sign-in page in it, no kept session is loaded into it, and before its session is kept the cookies of every host that is not one of the site's are deleted. The look at the kept session and every dream stay restricted to the site's hosts. The address bar of the page the person sees names Kernel's host and not the site's. A page of films and series is asked for those (`WATCHED_SYSTEM_MESSAGE` in `persona/extract.py`), 50 titles at most from the top of the page, and each title is kept as a `viewed` event named "watched on <site>: ..." on the day of the read. Not tried on a signed-in account.

**The person's own logins** (steps CI and CK). This is how a real site gets into Persona, and the only way. Nobody adds one: not in the code, not in the database, not with a merge. A person exports their passwords from their browser or password manager as a CSV file and picks it in the app, once.

1. **The phone reads the file** (`app/src/logins.ts`). It finds the columns by their names (Chrome, Safari, Firefox and the common password managers) and takes each login's site from the address it was saved on: the domain, such as `hulu.com`. Google, YouTube and GitHub are left out, because they are connected on their own pages, and so is a row with no website or no username. The app says how many rows were left out. The copy of the file an iPhone gives the app is deleted at once, and the app asks the user to delete the export itself.
2. **Everything is stored first** (`app_logins_put`, step CK). Step CI asked Kimi about all the sites in one call before anything was kept, and when that call ran out of time the whole import was lost. Now the logins go to the backend before any model call, 200 at a time. The username, the password and the address are in the Vault. Two tables beside it, closed to every role, hold one row for a person and a site (`saved_sites`) and one for each login (`saved_logins`: a digest and the Vault's id). The same file again changes a password and adds nothing twice. No password stays on the phone.
3. **Kimi sorts the names of the sites** (`scripts/sort_sites.py`, `persona/site_sort.py`). A pickup takes this before any sign-in and shows Kimi the domains and nothing else, 25 a call, in the day's spend cap. What it says is stored after each call, so a call that fails costs its own sites a second try and nothing else. The app shows how far it is and can be closed. The sites that can hold a history of the person come first, banks, mail, health, work and the like are put aside, and the rest stands behind "Show more". After three tries with no answer the app offers "Look again".
4. **The user picks.** A file can hold logins of other people. With more than one username in it the app asks first which of them are the user's, and ticks nothing before that. Then the first 20 sites with a login of theirs are ticked, with the username shown and never a password. The answer stays on the screen: it is not stored, and goes to no backend and no model. One tap asks for a sign-in with each ticked login (`app_signin_saved`). That call makes the site known when nobody had imported a login for it, and is refused for a site Kimi put aside. The welcome of that sign-in gets the login once (`signin_login_take`). It stays stored for "Sign in again", until the user takes it out.
5. **The person's agent signs in** (`persona/agent.py`, `worker/agent.py`). It is Browser Use's open-source agent with Kimi, chosen by a founder on 30 December 2026 in place of the scripts that steps CI and CK had for this: a script knows the pages somebody foresaw, and every site has others. Each turn Kimi sees the page as it stands and says one thing to do: press, open, scroll, wait, have the login typed into the fields it names, have the mailed code typed, say that the person is signed in, have a page read, or finish. It starts at the page the login was saved on when its address is one that signs people in, and otherwise at the site's front door.
   - **What code still decides** (`persona/agent_rules.py`): only the login's own domain is opened, pressed or typed into, frames of other sites included. Nothing is pressed that buys, orders, cancels, deletes, signs out, opens an account, resets a password or answers for a human. A press that leads to another site is taken back. A 403 or a 429 ends the visit. So do five refusals in a row, 45 steps, 25 pages and 25 minutes. Pages are opened 7 seconds apart.
   - **What Kimi never gets.** The worker holds no login and no key. The main process types, over the model gateway: the password once, into a password field alone, and not before the site was given the username. The gateway takes the username, the password and the code out of everything on its way to the model.
   - **What only the person can answer**: a puzzle, a code sent to their phone, a question to them. The page is left as it stands and handed to them as in step BS, and the agent goes on when they are back.
   - **What the trace says**: each step's name, its address without the query and the reason code of a refusal. A `login` step also says what was typed (`u`, `p`) and with which errors the site answered (`answered`), so a site that refuses without a word on the page can be told from an agent that lost its way. `agent_end` says how the agent itself saw the end (`said`: `login_refused`, `no_answer`, `other_site`, `page_error` and so on). No text of a page and no word of Kimi's is kept.
   - **Any browser will do.** The agent and the typing need an address for Chrome's DevTools protocol and nothing else. Kernel is chosen in one place, `signin_browser` in `persona/browser.py`.
6. **The agent finds the history pages** ("A site nobody listed", under "Dreaming phase") and the welcome tells the backend which pages and hosts they are (`connection_pages_put`). They belong to that one connection. A site where none is found ends with `no_history_found`, its session is not kept, and the app says that nothing was found there.
7. **A dream reads them.** It takes the 20 signed-in sites that were read the longest ago, and looks for them when the pickup takes the dream, so a sign-in that ends after the tap on "Start dreaming" is still in it.

Sign-ins run one after the other, one for each start of the pickup, so 20 sites take most of an hour. A login goes to no model and to no log. Only a user who has connected Google may store a login: an account of the app is made without a name, and without this anyone with the app's address could try logins that are not theirs.

**Sites at Browser Use's cloud** (off by default). While `SIGNIN_BROWSER` is `browser-use`, a site out of a password file is signed in to and read in browsers of Browser Use's cloud (`persona/cloud_browser.py`) and not in Kernel's. The agent, the login and the page block are the same. The browsers hide that they are automated, which cannot be turned off there, and reach the site from an address in the United States. The CAPTCHA solver and the recording are off, Google's sign-in page is refused by a network policy, and a browser is always stopped. The sign-in's trace says what its browser cost (`browser`).

- **The session** is kept in a profile there. A profile has to be named when a browser starts and is written while it runs, so each sign-in gets a new one. It takes the connection's name, in place of the one before, only when the session is kept, and is deleted otherwise. A profile holds cookies and local storage, not IndexedDB and not session storage: a site that keeps its sign-in in those two is signed out in the next browser, and the look after the sign-in finds that.
- **The person's turn**: Browser Use gives an address at which its browser can be used, and the app opens it as it does Kernel's. It works until the browser ends.
- **A dream** reads with that profile, in a browser under a network policy that blocks every domain but the site's own hosts. With no profile of that name the job ends with `no_kept_session`, so a site signed in to at Kernel has to be signed in to once more after the setting is changed, and the other way round. What a site changes in the session while a dream reads is written back into the profile: there is no setting against it.
- **The project at Browser Use has to be one that keeps profiles.** One with Zero Data Retention and without "Profiles and saved logins" refuses every profile with 403, and that choice is final there. Every sign-in would then end with `browser_not_restricted`.
- **To delete**: `scripts/forget_kept_sessions.py` deletes a queued session at both places, and does not start without `BROWSER_USE_API_KEY`, whatever `SIGNIN_BROWSER` says.

Shown with a made-up service only. That a browser is under its network policy is in no reply of Browser Use's: it refuses a policy it does not know.

What nobody approves any more: a founder's look at a site's addresses and hosts before it is read. What stands in its place is made by code: the login's own domain for everything that is typed or opened, the page block while Persona looks and reads, the words no link may have (`persona/guards.py`), and the stop after a site's refusal. That a bank or a doctor is left out rests on Kimi's sorting and the person's own tick, and on no list.

What is not known: whether a real site takes a login typed in this browser. Everything here was tested against made-up sites in a real Chrome and a throwaway database (`tests_browser/test_welcome_browser.py` runs steps 5 and 6 as one), and no real login was used. A history on another domain than the login's is not found: an `amazon.com` login does not reach what was watched on `primevideo.com`, unless the file holds a login for that too. A site that says in its terms that no software may read it, as Disney+ and Hulu do, may close the account.

The step before this one (BO) kept real logins in the Modal secret `persona-logins-shops`, put there by `deploy/logins_from_csv.py`. The script is gone and nothing reads the secret any more, so it can be deleted on Modal.

A fifth job, **screen** (step BM, `persona/screen.py`), runs only when it is named. A model does one small job on a shop's public pages, signed out: open one product's page and report its name and price. It does it twice, once shown a picture of the page and answering with a point to click, once shown the page's text and its links as numbered lines. The browser, the steps allowed and the mark are the same, so the two ways can be laid side by side. Before any click, code asks the page what is under the point and puts it to the worker's own click rule: a same-site link or a navigation button and nothing else. Nothing is typed. A page that is a block ends the run, and that shop is not gone back to in the run. `--screen-sites` names the shops (the practice store when none is named; the real shops in `SITES` were named on a founder's word of 20 December 2026), and `--ways` the ways. Where the keys are on Modal: `modal run deploy/modal_app.py::compare_models --jobs screen --screen-sites practicesoftwaretesting,bestbuy`.

The script stores nothing and reads no user's data. Every call goes through the spend guard, and it stops at the day's cap. It prints counts only.

What it does not tell: how a model does on a real site or on a real person's data, and a handful of calls is a small sample, so a close result is not a result.

Model calls stop once the day's spend reaches `DAILY_CAP_USD` (default 15, set it in `.env` to change it). The day's total is kept in `.spend.json`, which is git-ignored. `PERSONA_SPEND_FILE` names another file for it, for a host whose machine starts clean each time.

## Dreaming phase

`scripts/dream.py` runs a dreaming phase: code builds the list of jobs that may run next, the main slot picks one, the job runs, and its results and end state are stored. The main slot is whatever fills the `main` role. It is sent site keys, counts, states and codes only.

```
python scripts/dream.py --user <uuid> --sites one.example,two.example
python scripts/dream.py --user <uuid> --dream <dream id>
```

The first starts a new dream and prints its id. The second picks a dream up again: a job left running by a process that ended is marked abandoned, and the attempt rules below decide whether its site is tried again. `--max-jobs N` sets the job ceiling (default: twice the number of sites) and `--stop-after N` ends the process after N jobs and leaves the dream open.

A reading job's line now ends with `writes blocked <n>`: the requests the page block refused while the signed-in pages were read.

Amazon's terms ask software that acts for a person to name itself. On Amazon's hosts, Prime Video's among them (`NAMED_TO` in `persona/guards.py`), the page block therefore writes `Agent/Persona` behind the browser's own user agent in every request it passes on. The browser a person signs in with has no page block, and carries the name in every request from before the site is opened (`name_itself` in `persona/browser.py`). A site that refuses Persona by its name has refused it: the run stops there.

A dream reads the sites out of a person's password file and no others: any other site it is given ends `failed` with `site_not_read`, and no browser is started for it. A dream never signs in. A site that is approved for a signed-in read gets an `account_reader` job only when the dream's user has a signed-in connection to it, made by the welcome (see Sign-in). The job loads the connection's kept session into a restricted browser, sets the page block, and opens the first approved address to check that the session is still signed in. If it is not, the job ends `failed` with `session_not_signed_in`, the connection goes to `needs_sign_in`, and nothing signs in again until the user does. A `401` on that address also counts as signed out. Any other error from the site ends the job `failed` with `session_error` and leaves the connection as it is. A first address that is not on the site's own host ends the job `failed` with `address_not_approved` before any browser starts. The check trusts that the first approved address is one the site shows only to a signed-in user: a site that shows a signed-out visitor the same address with no sign-in form is read as signed in. If Kernel holds no kept session for the connection, the job ends `failed` with `no_kept_session`. Kernel restores the tabs a profile was saved with. The job does not ask Kernel to discard them, because it could then no longer see that one of them was a page of the site. If the browser starts with a tab that shows a web page, that page loaded before the page block was set: the job ends `failed` with `page_block_not_set`, nothing is read and the site is stopped. A page block that cannot be set ends the job the same way. `scripts/dream.py` prints one more line that says which it was: `Page block not set: tab` or `Page block not set: block`. An approved site with no signed-in connection gets no job of either role, and `scripts/dream.py` prints one more line: `Waiting for a sign-in at the welcome: <keys>`.

A site gets at most two attempts at a `site_mapper` job, and none after a job on it ended `done` or `blocked`. An `account_reader` job gets a second attempt only when the first ended `failed` with `worker_no_result`, `reader_not_finished`, `no_page_opened`, `order_page_not_read` or `extract_failed`. Any other code, known or not, gets none.

**A site nobody listed** (step CI). For a site that comes from the person's own password file no address and no host is written down beforehand. Once the person's agent says that they are signed in, the page block is set, nothing is typed any more, and it looks for the pages of their own history with that browser still open. Nothing of the look is kept when the block cannot be set or is lost. The agent sees the text of the pages it is on. When it finds a list, it names the kind (`orders`, `watched`, `active`, `viewed` or `saved`) and the extractor reads the page: one that gives items, or says that the list is empty, is a page for the dreams. It is opened by its address without the query first, because that is the address a dream begins with. `active` is for a site that is no shop: the games, courses, groups, teams and events the person has or takes part in there, by name, and never a list of people. A dream stores each as a `viewed` event whose words begin with `active on <site>:`, and the trait maker is told what such a line is. When a list of orders does not name what was bought, the agent opens one order from it, and those it links to are read instead. The result is the addresses with their kinds, on one host, and the hosts those pages needed (the site's domain, then the hosts used most, 20 at most). A dream begins with those pages and their kinds (`ReadAddresses` in `persona/guards.py`), and the agent goes on from there. Before the session is called kept, a fresh browser as restricted as a dream's opens the first of the pages with it. Not covered: an order whose address tells it apart only by its query, a list whose data the site fetches with a write, and a history on another domain than the login's. Shown on made-up sites only.

**What the read of a page with purchases came to.** A job that finished its walk ends `done` when at least one purchase was kept, or when the purchase history was shown to be empty. Else it ends `failed` with one of these codes, so a page that gave nothing is never counted as a site that was read:

- `page_incomplete`: the orders had not loaded, or the page says that there are none after the page block refused one of the site's own requests.
- `page_unreadable`: an error of the site, or a page that nothing could be made of.
- `purchases_rejected`: the page shows purchases, and none passed the checks.
- `access_blocked`: the page says that access is refused. It opens no stop, because it rests on the extractor's reading. A block that code sees itself (HTTP 403 or 429, a challenge, a CAPTCHA) ends the job `blocked` and stops the site, as before.

The extractor says in the same reply as the purchases what a purchase history shows, and quotes the line that says so. Code counts what was kept and dropped, and takes "there are no orders" only when that line stands on the page, the page does not show both a day and an amount of money, and no request to an approved host was refused. A single order page is not asked this: with nothing in the reply it is `page_unreadable`. A site whose order pages are found through links still ends `done` when its list showed no link. Each page's code stands on its `extract_items` trace row, and no text of a page is stored.

**What code drops even when the reply lists it.** The extractor is asked to leave out a product that was cancelled or is only recommended, and to give the date the order was placed. Code checks this against the page's own words, in every layout, for every shop:

- A product the page says was cancelled: in its row, on a line below it, or under a heading. When the line can be about either of two products and the reply lists both, both are dropped, because the page does not show which one was bought.
- A product under a heading that recommends ("Recommended for you", "You may also like", "Customers also bought").
- A purchase dated with another day than the page's own order date ("Placed on", "Ordered", "Order date"), such as the day of delivery. A page that puts no such words to any date is read as before.
- A line that only names a sum ("Subtotal", "Order total"), and on an order's page with no table whatever has no quantity.

The words are English ones. A page in other words rests on the extractor's reading.

### Stops

The database records a stop for a user and a site when an `account_reader` job ends `blocked` with any code, or `failed` with `signin_rejected`, `page_block_lost` or `page_block_not_set`. A stopped site is never offered for an `account_reader` job, in this dream or any other, and the backend refuses to start one. When the dream's user has stopped sites, `scripts/dream.py` prints one more line: `Stopped sites: <keys>`.

A stop stays until a founder clears it:

```
python scripts/clear_stop.py --user <uuid> --site <key>
```

It prints `Cleared: <n>`. It is run by a founder only. Coding agents never run it, and code never tries a stopped site again.

The page block is checked at least once a second while the worker runs. If it is lost, the worker is stopped at once and the job ends `failed` with `page_block_lost`. Nothing is kept from a job that ends `page_block_lost` or `page_block_not_set`: no extractor call is made and no events are stored. The same holds for a walk that ended `blocked` while the page block was not in place: it stays `blocked` with its code, and nothing is kept. The trace rows stay.

Kernel's reply carries a `proxy` field even for a browser with no proxy. It is accepted when it is empty, when its mode is `direct`, or when its mode is `default` and the same reply shows the CAPTCHA solver off and stealth false. A proxy with an id or a name, or any other mode, fails the check. With a profile loaded, the reply has to say that it is not written back; a reply that leaves that out is not accepted. When a check fails, the job ends `failed` with `browser_not_restricted` and `scripts/dream.py` prints one more line, `Kernel did not confirm: <word>`, where the word is one of `stealth`, `proxy_id`, `proxy (selected)`, `proxy (default)`, `proxy (other)`, `challenge_handling`, `captcha_solver`, `allowed_hosts` or `profile`. Nothing else from the reply is shown. `profile` means the reply did not show the connection's profile loaded, or showed it written back when the browser ends.

## Sign-in

```
python scripts/set_login.py --site practicesoftwaretesting
```

It is run by a person in their own terminal. It asks for the username, the sign-in address, the check address and the password, and saves them in the operating system's credential store (Credential Manager on Windows). The check address is an account page that only a signed-in visitor can stay on. `--delete` removes the site's login.

The user signs in once, at the welcome. On a founder's laptop the welcome is a script that stands in for the screen in the app:

```
python scripts/welcome.py --user <uuid> --site practicesoftwaretesting
```

It makes the user's connection to the site, signs in once by code in a restricted browser with the saved login, moves the tab to a blank page, and keeps the signed-in session in the connection's Kernel profile. A session is never saved with a page of the site open: if the tab cannot be moved, the outcome is `session_not_kept`. After the move the welcome waits 6 seconds, because the browser writes a tab's new place into its profile a few seconds late, and a save made sooner can keep the tab on the site's page. The save restarts the browser with the tabs the profile now holds, so the welcome then connects again and looks at those tabs six times over five seconds: if one shows a web page, a dream's browser would open the site before the page block is set, and the outcome is `session_not_kept`. A tab that is gone, or a browser that cannot be reached, counts the same. In that case Kernel has saved the session all the same, and the connection keeps the status it had. It prints two lines: `Welcome sign-in: <site>, <outcome>, steps <n>` and `Connection status: <status>`. One pass, no second try. After Enter on the password the welcome looks at the page for up to 15 seconds, until the password field is gone, the page has left the address it was on, or a code field or a CAPTCHA shows: a form that is still shown while the site is answering is not yet a rejection. It only looks, and a password field that is still there when the time is up is a rejection as before. When the site blocks the sign-in or rejects the login, the site is stopped for the user, one more line says so, and the welcome is refused for that site until a founder clears the stop. A sign-in that asks for a one-time code ends `unexpected_mfa` and stops the site: the script has no way to take a code.

The rule: sign-in is done only by the welcome, by code in the main process, with no worker, no gateway and no model. A password is typed only on the host of the sign-in address saved with the login. It is never printed, logged, stored, put in an error or passed to a model. Coding agents never run `scripts/set_login.py`, never pipe input into it, and never read a password from the login store. A kept session lives only in its connection's Kernel profile: it is loaded only into a restricted browser, it is written only by the welcome, and it is never downloaded or printed.

The laptop's saved login is still found by its site key alone, so one laptop serves one user's logins. It is read only by the welcome script.

After a sign-in the site confirmed, and while the tab is still on the site, the welcome reads the name the site shows for the account (`persona/account_name.py`). The app has no sign-up, so this is the only name it has for its greeting. It is read by code from one element, named for each site in `NAME_SELECTORS`, and only when exactly one such element is on a page of the site's own host. It is kept only if it looks like a name: letters first, then letters, blanks and `.`, `'`, `-`, at most 60. Once the kept session is recorded it is sent with the op `connection_account_name` and stored with the connection. It is never printed, logged or read from the login, and a text equal to the login's username or password is not kept: the welcome prints `Account name: stored`, `not read` or `not stored`. The read sends no request to the site. The page block of a reading job is not set here: the welcome is the one place that has to send the sign-in itself. A name that cannot be read or stored changes nothing about the sign-in, and a welcome that is being stopped sends none.

`scripts/kept_tab_check.py` is a live check, signed out, that a kept session starts with no page open. It works on the front page of `lambdatest-playground`, a practice store nobody signs in to with Persona, and on one throwaway Kernel profile with a fixed name that no connection can have (`persona-` and 32 zeros). Each run saves over it, and it is never deleted: only `scripts/forget_kept_sessions.py` deletes a profile at Kernel. So it stays at Kernel, holding a signed-out visit to that store's front page. The script takes no arguments and never touches a connection's profile.

```
python scripts/kept_tab_check.py
```

Twice, once saving at once and once after the welcome's wait, it opens the page in a restricted browser, moves the tab to a blank page, saves the browser to the profile and counts the web pages the restarted browser brings back. After each save it loads the profile the way a reading job does, sets the page block, opens nothing, and counts the web pages the browser starts with. It prints four lines of counts and fixed words. A reading job refuses to read when that count is not 0. Exit 0 means the save after the wait brought back no web page and the load after it started with the page block set and no web page. The round that saves at once is there to compare: on 14 December it brought one web page back.

`scripts/page_block_check.py` is a live check, signed out, that the page block works on Kernel: a restricted browser, the block set, and a GET, a POST and a DELETE asked from a listed page.

```
python scripts/page_block_check.py --allow practicesoftwaretesting.com --allow api.practicesoftwaretesting.com --open https://practicesoftwaretesting.com/
```

## Persona

```
python scripts/traits.py --user <uuid> --tz America/Los_Angeles
python scripts/persona_page.py --user <uuid> [--out out/persona.html]
```

Persona asks a user for no file of their own history. What it knows about a user comes from what the reader reads inside the user's own account after the one sign-in at the welcome, and so far that is purchases. The searches in the database come from a founder's own Amazon export, loaded as test data before this rule.

The first script makes a user's traits from their stored searches and purchases. An item is one search or one purchase. From step AV an item is also a note the chat kept of what the person said, or an item the person looked at: each goes to the model as one line that starts with `said:` or `viewed:`, and counts in a trait's value with the searches. From step CB an item is also something the person did, by its title in their Google calendar: one item for each title and month, sent as a line that starts with `calendar:` and counted apart, as `calendar` in the trait's value. A title that does not say what it was about ("Meeting") is labelled `no topic`: it is not asked about again and no trait is made of it. A calendar title gives no brand.

0. It has the backend make an event of each note the chat kept that is not one yet, so that a note can stand behind a trait.
1. It reads the items, the notes first with the sensitive ones leading, with the label each one already has. Labels are stored per model and label version, so an item labelled or marked sensitive on an earlier run is not sent to a model again. A search or a purchase that any model once marked sensitive is handed out as sensitive for every model, so a change of model does not make it ordinary. A note stored as sensitive is the exception: it is sent again, because a note is no longer left out for that. An item stored as `unknown` is: the model gave nothing usable for it that time, and one bad reply can leave a whole chunk that way. A purchase goes to the model as one line, the name of the item.
2. The `trait_maker` role labels the rest in chunks of 40, one call after another, each through the spend guard. From the second chunk on, the model is shown the subjects already in use. Each chunk's labels are stored as soon as it is done: `labelled` with a subject and a brand, `sensitive`, or `unknown`. Nothing about a sensitive search or purchase is stored but the fact that it is one. A note the model marks sensitive is not set aside: it is stored `labelled`, with its subject and brand, and can stand behind a trait like any other note (a founder's word of 18 December 2026). A subject still needs three items and a brand two, so one note alone makes no trait.
3. If a call fails, the run ends with `Labelling failed: <code>`. What earlier chunks stored stays, so the next run goes on from there.
4. If the `labelled` and `sensitive` labels cover less than 80% of the items read, nothing is published: `Not published: labels cover <n> of <n> searches and purchases`.
5. Otherwise the same model is asked one more question, in one call: which of the person's subjects does one broader interest explain? Running shoes bought on one site, a running vest searched for on another and a fitness watch looked at on a third have three subjects, and none of them reaches three items alone. The model is sent the subjects with their counts and never an item's words. Its answer is a second set of labels, stored beside the first ones under a label version of its own (103 next to 3), so what an item was first labelled with is never changed. Code decides what counts: an interest is joined only when the model named at least two of the subjects it was sent and at least three items carry them. The interest's own name is no support for it. An interest the model marks sensitive is not joined. No call is made when no item is new. When the call fails (`Joining failed: <code>`), no joined label is written: the interests found before are published from the items behind them, and the new items are left out and asked about on the next run. If that leaves out more than 20% of the items, nothing is published and the persona stays as it is. With no interest found before, the first labels are published. One purchase that a shop's site and its receipt both show counts twice, as it does for a subject or a brand: the items the backend hands out do not say which site each is from, on which day it was bought or at what price. In the persona a joined interest stands in place of its subjects, which stay in the first labels.
6. Then code makes the subject and brand traits, and one `publish` call has the database count the behaviour traits and the buying traits and store them all together, with the ids of the events behind them. A search or a purchase is left out of every trait when its label is `sensitive` or `unknown`, or when it has no label. A purchase with no name cannot be labelled, so it is left out too. A subject or a brand says how many searches and how many purchases stand behind it. If anything is refused, nothing changes. Each subject and brand also says in how many sittings it came up, where a sitting is a run of searches with no gap longer than 30 minutes; the database counts the sittings and sends each search its number.

A run that publishes prints these seven lines, the fourth only when there are two subjects or more. With items from the calendar it prints two more: how many there are, and how many interests they stand behind, alone or with something else. With GitHub projects it prints the same two for them:

```
Notes: <n> kept, <n> made events now
Read: <n> searches and <n> purchases, already labelled: <n>
Labelled now: <n> in <n> calls, sensitive: <n>, not labelled: <n>
Joined: <n> subjects into <n> interests
Subject traits: <n>, brand traits: <n>
Published: <n> counted and <n> labelled traits from <n> searches and <n> purchases in <n> orders, <n> left out
Model: <model id>, tokens <n> in <n> out, cost $<x>
```

A backend error prints `The backend refused the call: <status>`. Every failure exits with 1.

The second reads the stored persona and writes one self-contained page: a check view for the founders, showing what the persona holds and which events are behind each line. Its left-out line gives three numbers from the stored persona: the searches and purchases a model marked sensitive, those it could not label, and those not labelled yet. Users are never shown it. Both scripts print counts only.

The three buying traits are counted from the purchases alone, from three orders on: how often the user buys, how much is in an order, and on which days. The reader reads an order's date and not its time, so a purchase is in no part of the week and in no sitting. No trait is made from prices yet: the reader keeps a price as the page shows it, with no amount and no currency.

- An order is the page the reader read its items on. A purchase stored with no page address is in none of the three traits, because nothing says which such purchases belong to one order. The eBay reader stores none today.
- The size of an order is taken only from orders with no stored item left out, and the events behind it are the items of those orders. The others would read smaller than they were. An item the reader could not read on the page is not stored, so an order can still read smaller than it was.
- The parts of the week on a subject's card say when the person searches. A purchase is counted in none of them.
- An order whose every item is left out is not counted at all, so the gaps between orders can read longer than they were.
- The name of an item is text a seller wrote, and one call labels up to 40 lines. A name written to mislead the model could change the label of another line in the same call. What a label can hold is narrow: a subject of one to three plain words, and a brand only when it stands in the item's own name.

No real site has been read yet, so no real purchase is stored: the 59 purchases in the database are from the practice store, and practice sites are left out of every trait. Until a real account is read, a publish counts no buying trait.

The page is written to `out/persona.html` unless `--out` names another path. `out/` is git-ignored: the page holds personal data and never goes into git.

## Tests

```
.venv/Scripts/python -m unittest discover -s tests
.venv-bu/Scripts/python -m unittest discover -s tests_bu
.venv/Scripts/python -m unittest discover -s tests_browser
```

`tests_browser` runs the sign-in filler in a local headless Chrome against made-up pages on made-up hosts. It answers every request itself, and is skipped when no local Chrome is found. `test_agent_browser.py` and `test_welcome_browser.py` run the person's agent there with its real worker and a stand-in for Kimi, and are skipped without `.venv-bu` too.

The three suites also run on GitHub on every pull request and on every push to `main` (`.github/workflows/tests.yml`), on a Windows runner with no secret. The app's type check and tests run there too, on a Linux runner. The workflow fails if Chrome cannot be started, so `tests_browser` is not skipped there.

## Ground rules

- No secrets in the repo, in logs, or in anything a model can read.
- Login exports (CSV files of passwords) never enter the repo. All `.csv` files are git-ignored for that reason.
- The agent is read-only. It navigates and reads, and never buys, cancels, edits or submits.
- A site that blocks the agent is written to the danger ledger and is not retried.
