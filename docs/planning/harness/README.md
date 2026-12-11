# Review harness

Scratch tools the planning chat uses to review a step before any live run. They are not
part of the product and nothing imports them. The data in them is made up: the store, the
account and its password do not exist.

## Set-up in a fresh workspace

```
python -m venv /tmp/venv-tf && /tmp/venv-tf/bin/pip install tinfoil==0.15.0 openai kernel==0.160.0 httpx playwright==1.65.3 keyring==25.7.0
python -m venv /tmp/venv-bu && /tmp/venv-bu/bin/pip install browser-use==0.13.14
mkdir -p /tmp/e2e/cert && openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=localhost" \
  -keyout /tmp/e2e/cert/key.pem -out /tmp/e2e/cert/cert.pem
```

A local Chrome is needed at `/opt/google/chrome/chrome` (`/usr/bin/google-chrome`). Run
everything with the proxy variables cleared, as rule 9 says. The certificate is a throwaway
for 127.0.0.1 and is never committed.

A branch under review is checked out with
`git worktree add --detach /tmp/<name> origin/<branch>` and
`ln -sfn /tmp/venv-bu /tmp/<name>/.venv-bu`. Never `git add -A` in such a worktree: the
link is not ignored.

## The files

| File | What it does |
|---|---|
| `fakestore2.py` | A made-up store on 127.0.0.1:443 shaped like the practice store's real invoice page: values in read-only fields, a line break inside each product cell. Switches in `STATE`: `delay`, `invoices`, `hostile`, `captcha`, `token_dies`, `blank`. |
| `drive_reading.py` | Runs a branch's own `run_reading` with a local Chrome in place of the Kernel browser and a scripted stand-in for the extractor. `REPO=/tmp/<worktree> INVOICES=3 python drive_reading.py <case>`. Cases: `careful`, `sloppy`, `timeout`, `notjson`, `hostile`, `session_dies`, `captcha`, `blank`, `nohosts`. It prints the end state, the trace rows and events, and whether any page text reached a row. |
| `planted_faults.py` | Plants one fault at a time in a copy of the branch and runs the suite. A fault the suite misses is a missing test or a change that alters nothing. Edit the list `M` for each step. |
| `render_fixture_pages.py` | Renders the two invoice fixtures in Chrome and writes the text the page read gives. Needs `read_page.js` from `docs/steps/step-f2b-read-page.js` at `/tmp/f2/read_page.js`. |
| `header_probe.py` | Shows that Playwright sees no headers on a cross-origin `no-cors` fetch that Chrome blocks, which is why the egress check judges a fetch against a control. |
| `migration_test_example.sql` | The pattern for testing a migration: run it and its checks inside one `do` block that ends by raising `ROLLBACK_OK`, so nothing is kept. Then apply it, list the migrations for the version, and name the file after it. |

## Added for step H, the page block

| File | What it does |
|---|---|
| `write_probe_site.py` | A made-up site that tries to write in every way a page can: `fetch` with each write method, XHR, a beacon, a keepalive request, a form posted from a frame, frames on the same and another origin, a worker, a shared worker, a service worker, a link with `ping`, a WebSocket message and a write fired late. It records what arrives. |
| `write_probe.py` | Opens that site in a local Chrome from one connection, with a branch's `persona/page_guard.py` on a second connection, and lists the writes that still arrived. `python write_probe.py none` is the control. `REPO=/tmp/<worktree> python write_probe.py guard` is the run. On 10 December: 33 writes arrived without the guard. With it, what arrived was the WebSocket messages, the shared worker's requests, and the beacon and keepalive requests of a tab that the other connection opened straight at an address. |
| `fakestore3.py` | `fakestore2.py` with a `writes` switch: every account page sends a tracking POST and a beacon, and each invoice page also sends a DELETE of that invoice and posts a form from a hidden frame. `writes_seen` holds what arrived. |
| `drive_reading_h.py` | `drive_reading.py` for a branch that has the page block. `WRITES=1` turns the store's writes on. `BLOCK=cannot_set` and `BLOCK=lost` stand in for a block that cannot be set and one that is lost on the way. |
| `guard_launch_probe.py` | Shows the browser test set-up works: Chrome launched by Playwright with a debugging port, a plain local server, the guard on a second connection, no route on the test's own side. |

The two writes that still arrive in `drive_reading_h.py` with `WRITES=1` are sent by the
account page while the sign-in check has it open, before the block is set.
