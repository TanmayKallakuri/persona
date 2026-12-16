# HANDOFF.md

## Metadata
- **Date / Time:** 2026-12-16 10:45 PST
- **Repo / Branch:** `TanmayKallakuri/persona` (private) @ `step-ah` (pull request 54, draft). Planning notes are on `step-3-brief` (`docs/planning/STATE.md` and this file).
- **Base / Relevant Commit:** `step-ah` head `cf908d8`, `main` at `b9222f9`. If either has moved, this summary is stale.
- **Handoff Reason:** checkpoint, asked for by Phoenix

## Goal & Current State
- **Objective:** Persona builds a persona of a user from the user's own accounts during a "dream" in which the user does nothing: the user signs in once at the welcome, agents read each site, the data lands in tables, and traits are made from the tables.
- **Status:** Ready for review. Pull request 54 is green and waits for Phoenix's yes. Nothing of it is live. The part of the pipeline he keeps describing, agents signing in to his real sites with the stored logins, is not started.
- **Running Processes:**
  - Modal: app `persona-pickup` is deployed (workspace `personatesting01`), `pickup` runs every 2 minutes.
  - MacBook: Expo dev server (`npx expo start --localhost --ios`, pids 32703 and 32718, log `/tmp/persona-setup/expo.log`), iPhone 18 Pro simulator booted. Battery at 12% and discharging at 10:44 am.
  - Cloud workspace: none. The throwaway test Postgres is stopped.

## Completed Work
- Google sign-in from the app and the calendar read: live. 226 events for the app user.
- Mail receipts reader (pull requests 49, 50): live. 402 mails read, 199 `purchased` events on site `gmail`, 40 merchants.
- Plaid, Sandbox only (pull requests 51, 52): live. Migration `20261216072041_step_ae_plaid`, Edge Function `plaid` v2. One test bank connected from the app, 120 events on site `plaid_sandbox`.
- `plaid_sandbox` marked as practice (pull request 53, migration `20261216084934_step_ag_plaid_sandbox_is_practice`). First persona from real data: 33 traits (20 subject, 10 brand, 3 counted) from 195 labelled purchases.
- Step AH (pull request 54, draft, NOT live): three calendar traits counted in SQL with no model, the fixes from six reviewers (mail reader, Plaid function, calendar SQL), and the Google card line in the app.

## Files Modified (Uncommitted / Key Paths)
Nothing is uncommitted: the cloud worktree `/tmp/ac`, the planning clone `/home/claude/persona` and the Mac clone `~/Developer/persona` (on `main`, `b9222f9`) are all clean. Key paths in pull request 54 (18 files):
- `supabase/migrations/PENDING_step_ah_calendar_traits.sql` — NOT applied. Adds `persona_calendar`, `traits_compute_calendar` (maker `sql:calendar_v1`), re-creates `persona_publish`, `google_calendar_forget` and `plaid_link_begin` (now returns a boolean).
- `supabase/functions/plaid/core.ts` — NOT deployed, live is v2. One unreadable bank no longer stops the others, a transaction the events table would refuse is left out or made fit, the webhook answers 500 when a bank could not be kept, keys masked in the log.
- `persona/mail.py` — code lines, hidden text and bare 4 to 8 digit lines are not shown to the model; an item's key is made from the mail's own line; network errors and a 401 handled.
- `app/src/words.ts` — the Google card no longer says "Reading it is not built yet".
- `app/src/bank.ts` — `LOOKS` 5 to 10 (the app waits 30 seconds after Plaid's page).
- `scripts/read_mail.py`, `scripts/sync_plaid.py`, `deploy/modal_app.py` — messages and unbuffered output.
- `tests/test_mail.py`, `supabase/functions/plaid/core_test.ts`, `supabase/tests/test_calendar_traits.py`, `supabase/tests/test_plaid.py` — tests for the above.
- `docs/planning/STATE.md` (branch `step-3-brief`) — the full log, 3,496 lines. Read only the last sections.

## Decisions & Constraints

### Phoenix's standing instructions, in his words. The previous agent drifted from these.
- "STOP OVERENGINEERING STUFF". "SIMPLE". Keep things simple.
- "this is too much to and fro ... wasting tokens and not giving me any sort of output".
- "keep going i need the build stop stopping at random conclusions".
- "be smart here rather than building toold to read such stuff search on the web and github becasue people do build stuff". "we use tools like these and make a layer over them so it behaves as we like".
- "we have to work fast". Competitors are catching up.
- No unsolicited suggestions. Answer what was asked.
- "u are not a cofounder i have a cofounder you are just a builder". Phoenix and Sidd make the product calls.
- Call him Phoenix. No emojis, no double dashes, less AI slop.

### Where the drift was
- After "STOP OVERENGINEERING STUFF" (15 December, 6:25 pm) the hours still went to hardening: 802 Python tests, four more rounds of edge-case fixes after 2 am, a 3,496-line state file.
- The pipeline he described on 15 December at 1:26 am (logins, then an agent reads each site, a schema per site, tables, then a dream that finds patterns across them) has no real site running. He typed his logins for six sites into the Modal secret `persona-logins`, and nothing reads it. Login-code capture, which he said "we need", is not built. API connectors (Calendar, Gmail, Plaid) were built instead.
- The same go-live question was put to him three times while other work could have moved.

### Product decisions in force
- Free tiers first. Buy a service where one exists. No vendor contact.
- Browser Use stays (pinned 0.13.14, isolated `.venv-bu`). Kernel cloud browsers. "skip fencio use for this project".
- Every model swappable per role. Top three: Kimi, DeepSeek, GLM. User data goes to private providers only (Tinfoil). The trait maker today is `deepseek-v4-1-flash`.
- The user signs in once, at the welcome. The dream never bothers the user. By "stealth" he means that, not hiding from sites.
- Nobody is shown the persona. How much the agent may spend or act: "Decide later".
- iPhone only. The app opens straight in with no sign-up, for now.
- No export is ever asked of a user.
- No other company's sign-in screen in front of the user, except the source's own page or Plaid's for a bank. Knot and Deck are out. Plaid kept for card spending. Gmail plus our own agent for shopping and food sites.
- The pipeline is hosted on Modal.
- Parked: eBay, encryption (required before any outsider's data), pull request 48 (the mail index).

### Hard limits. Do not loosen.
- `CLAUDE.md` on main has 19 rules. Read it first. The ones that bite most: 1, 2, 3, 5, 9, 10, 11, 14, 16, 17, 18, 19.
- No password, key, token or verification code passes through a chat or a model. Phoenix types or pastes them himself. Never open the Windows `.env` or `~/.modal.toml`, never click Reveal in the Supabase dashboard, never read a Vault value.
- A merge needs his yes naming the pull request. A live migration, a function deploy, a Modal run on his data and any deletion each need his word.
- His data is checked by count and shape only. Never read a mail event's words or a trait's value. Never open `out/persona.html`.
- For a real site, the read addresses, the hosts, the row in `site_login_owners` and the practice flag are set only on a founder's word. None is set today.
- Coding agents never run `scripts/set_login.py` or `scripts/clear_stop.py`. After a rejected sign-in, do not retry.
- No stealth mode, proxies, fingerprint spoofing or CAPTCHA solving. A block is logged and the run stops.
- Chase mail is never read (the Gmail search carries `-from:chase.com`).
- No billing is added anywhere without his word.

### Gotchas
- App user id: `fcac293c-cf1f-433d-8485-eca3a04acadf`. Supabase project `persona`, ref `ruvbwscqoueqjmecnrmo`.
- A migration that is not applied yet is named `PENDING_<name>.sql`. Apply it, rename it to its version in the branch, then merge.
- Deploying an Edge Function through the tool: pass the file contents exactly. A printable `\uXXXX` escape gets turned into the character on the way, so it has to be written `\uXXXX`. `plaid/core.ts` only has control-character escapes, which pass unchanged.
- On the Mac never use `modal run --detach`: it also runs the `pickup` schedule a second time. Expo Go has to be terminated and reopened to load a new bundle. Xcode 27.2 has `DeviceHub.app`, there is no `Simulator.app`.
- App tests need a `node_modules` symlink in `app/`. Remove it before `git add -A`.
- GitHub only through `gh api`. Push with `git -c push.negotiate=true push`.
- SQL test files share one database: run one at a time.
- Plaid Sandbox on Plaid's page: phone `415-555-0010`, code `123456`, then `user_good` / `pass_good`. A real phone number does not work there.
- The 199 stored `gmail` events carry old item keys. Reading the same mails again stores all of them twice.

## Commands Run & Results
- `env -u HTTPS_PROXY -u HTTP_PROXY -u https_proxy -u http_proxy /tmp/venv-tf/bin/python -B -m unittest discover -s tests` -> pass, 802 tests
- `/tmp/deno-bin/deno test --no-lock supabase/functions/` -> pass, 65 tests
- `PERSONA_SQL_TEST_DSN=... python -B supabase/tests/<file>.py`, one file at a time -> pass: app door 32, calendar traits 13, google 25, google calendar 15, purchases 23, pickup 64, plaid 12
- `npx tsc --noEmit` and `npx jest` in `app/` -> pass, 215 tests
- GitHub checks on `cf908d8` -> pass, all four jobs
- `modal run deploy/modal_app.py::read_mail --user-id <app user> --limit 500` -> "402 purchase mails listed, 402 read", 199 items kept, 1 dropped, $0.33
- `modal run deploy/modal_app.py::sync_plaid --user-id <app user>` -> "1 banks, 192 transactions seen, 120 of them purchases, 120 new"
- `modal run deploy/modal_app.py::make_traits --user-id <app user>` -> 195 purchases labelled in 5 calls, 4 sensitive left out, 33 traits published, $0.04
- The QA reviewers' own test files against the fixed code -> mail 81 of 93, Plaid function 48 of 70, calendar SQL 18 of 29, plaid SQL 24 of 25. The remaining failures are behaviour changed on purpose or the accepted losses in `STATE.md`. Those files are not in the repo (`/tmp/qa1`, `/tmp/qa2`, `/tmp/qa3` in the cloud workspace only).

## Immediate Next Steps
1. Go-live of pull request 54, only on Phoenix's yes: apply `PENDING_step_ah_calendar_traits.sql` with Supabase `apply_migration` (name `step_ah_calendar_traits`), `git mv` it to its version on `step-ah` and push, deploy function `plaid` as v3 from `supabase/functions/plaid/index.ts` and `core.ts` (JWT check off), mark the pull request ready and merge it, `git pull` on the Mac and reopen Expo Go, then `modal run deploy/modal_app.py::make_traits --user-id fcac293c-cf1f-433d-8485-eca3a04acadf`.
2. Start what was put off: our own agent on one of his six stored site logins (DoorDash, Uber, Starbucks, Instacart, Netflix, Resy). Existing pieces: `scripts/welcome.py` and `persona/signin.py` (sign-in), `scripts/understand_site.py` and `persona/site_record.py` (what a site is), `scripts/dream.py` and `persona/page_read.py` (reading), `persona/login_store.py` (logins). Needed from Phoenix: which site first, and his word on that site's read addresses and hosts.
3. Make the dream start the reads itself. Today `read_google_calendar`, `read_mail`, `sync_plaid` and `make_traits` in `deploy/modal_app.py` are each started by hand. Simplest form: `pickup` calls them in order.
4. Before any second mail read: delete the 199 `gmail` events for the app user (his yes), read again, run `make_traits` again.
5. Bank spending into traits: Plaid events have no `payload.name`, so `persona_purchases` skips them.

## Blockers & Open Questions
- Phoenix has not answered the go-live question for pull request 54 (put to him at 2:48 am and 10:38 am).
- Phoenix to confirm that "Where the drift was" above is what he means by what was being ignored.
- Plaid, wrong user: someone signed in can begin a connection, send another person the start link, and that person's bank lands in the sender's account. Needs a design call. Must be closed before any outsider or production keys.
- Other Plaid gaps: `plaid_links` holds one try a user, a reconnected bank stores every purchase twice, changed or removed transactions are not read, no `/item/remove` on account deletion, the webhook is not verified.
- Plaid production: his side (Trial access, that secret saved, `PLAID_ENV=production`), and the Sandbox bank removed first.
- Login-code capture: no approach decided. He pointed to Misento and `3eif/imessage-mcp`. The previous agent's line: build on Apple's documented capabilities, do not take Misento's app apart.
- Sidd has the Kernel key, the ingest token and the publishable key from Phoenix. To connect Google he has to be added as a test user: the Google client is in Testing.
- Not confirmed: whether any of the 243 mails that gave no items were receipts the model passed over; whether the trait labels are good (no value was read); whether the mail run of 12:26 am showed the private model a code that stood below its label.
- Before any outsider's data: a lawyer's read of each site's terms, a privacy assessment, encryption, Google's security review for Gmail read access.
- Mac: on battery at 12%. `claude auth login` on the Mac is due before 17 December.
- `add_site_logins.py` (the script he used to type the six logins) is not in the repo yet.
