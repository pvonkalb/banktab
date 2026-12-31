# Testing

```sh
.venv/bin/python -m pytest -q --ignore=tests/browser     # unit tests
.venv/bin/python -m pytest -q tests/browser              # browser tests (Playwright Chromium)
```

## Using an installed Chromium

If Playwright's bundled Chromium isn't available, point the browser tests at one you have:

```sh
BANKTAB_BROWSER_PATH=/usr/bin/chromium .venv/bin/python -m pytest -q tests/browser
```

- A wrong path stops the run at once with a clear message. There is no fallback to another browser.
- `BANKTAB_BROWSER_CHANNEL=chrome|msedge` still works; if both are set, the path wins.

## Setup

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/pip install pip-audit                     # only for the dependency audit below
.venv/bin/python -m playwright install chromium    # skip if you use BANKTAB_BROWSER_PATH
```

Run a single file or test: `.venv/bin/python -m pytest -q tests/test_core.py -k bank`.

## The suites

| Suite | Where | What it is |
|---|---|---|
| Unit and API | `tests/test_*.py` | Fast tests. Most call the FastAPI app through its test client against a temporary data folder; `test_core.py` tests the budget rules directly. This is what CI's `test` job runs (`python -m pytest -q tests`). |
| Browser | `tests/browser/` | Playwright Chromium against a real server on made-up demo data. Every test gets a fresh, logged-in context and fails on any JavaScript error. Skipped when Playwright isn't installed. |
| Docs checks | `tests/test_docs_links.py`, `tests/test_env_docs.py`, `tests/test_third_party.py` | Every link and file path in the docs (including README and ACCESSIBILITY) must exist; every environment variable the code reads must be documented in `.env.example`; every pinned requirement must be listed in `THIRD_PARTY.md` at the same version. |
| Accessibility claims | `tests/browser/test_a11y_claims.py` | Backs the hand-checked claims in `ACCESSIBILITY.md`. Two known failures (A11Y-001, A11Y-004) are strict `xfail`s, so fixing either one fails the run until the report is updated. |

### Which file covers what

| File | Covers |
|---|---|
| `tests/test_core.py` | Budget rules: months, balances, bills, closing |
| `tests/test_api.py` | Routes, auth, validation, CSRF header, limits |
| `tests/test_accounts.py` | Households, logins, tokens, backups, migration |
| `tests/test_account_names.py`, `tests/test_email_delivery.py` | Display and household names stored on one line, cleanup on every write path, SMTP delivery (587/465, log fallback, failures) and invite emails from old rows |
| `tests/test_mcp.py`, `tests/test_ai_tool_outputs.py` | The read-only AI connector and its keys; tool outputs for every entry kind (wording, filters, totals and empty-budget errors) |
| `tests/test_proxy.py`, `tests/test_qa_r02.py`, `tests/test_qa_r02_round2.py`, `tests/test_qa_r02b.py` | Proxy headers, login throttles, parallel logins and the known-device cookie (SEC-001) |
| `tests/test_budget_check.py`, `test_cards.py`, `test_vaults.py`, `test_rail.py`, `test_debug.py`, `test_debug_limits.py`, `test_offsite.py`, `test_schema_migration.py` | The feature each file is named for (`test_debug_limits.py`: per-person and per-household caps, hourly starts, slot freeing, API matrix, parallel starts; `test_schema_migration.py`: the payback-track schema rewrite on a copy of a household database) |
| `tests/test_account_text_props.py`, `tests/test_auth_helpers_props.py`, `tests/test_totp_props.py`, `tests/test_ai_input_props.py`, `tests/test_vault_positions_props.py` | Property and boundary tests (Hypothesis) for one-line names and stored password hashes, email and new-password rules, two-step and recovery codes, AI connector arguments, and brokerage positions and price responses |
| `tests/test_file_modes.py` | Private data folder (SEC-012): umask 077 makes new files `0600` and folders `0700`; the startup walk tightens an old loose install, skips symlinks (targets outside unchanged), logs at most five warnings plus a count when `chmod` fails and the app still serves `/api/health`; fresh startup, households, backups and debug files are private; Windows skips the walk; the manage, backup and off-site tools tighten the folder first (skipped as root and on Windows) |
| `tests/test_request_body_limits.py` | Every route that reads a request body: a streamed body with no Content-Length gets 411, anything over `MAX_BODY` gets 413, and the AI connector keeps its own 64 KB cap |
| `tests/test_timezone.py`, `tests/test_timezone_edges.py` | Household time zone: frozen instants across year ends, leap day and DST changes; arbitrary zone names and instants, the signup and settings routes, two tabs, and the migration on a copy of the demo database |
| `tests/browser/test_ui_edges.py`, `test_not_found_and_password_live_line.py` | Edge cases: bad, expired and good reset links; the show-password button by keyboard; not-found notes, with hostile and broken-%-encoding addresses; the live line never says "visible" after submit hides the password; no sideways scroll at 195, 320 and 2560 px (Settings → Household included) and at 200% zoom; no Bank tile overlap at 195 px; and the big-screen scale, with no change at 1280. It runs on its own demo server, because a good reset signs that person out everywhere. |
| `tests/browser/test_date_picker.py`, `test_month_picker.py`, `test_month_search.py`, `test_add_several.py`, `test_suggestions.py`, `test_top_places.py` | The matching screens. Every screen is also checked for layout at phone widths (`tests/browser/test_layout_overflow.py`). |
| `tests/test_roles.py`, `tests/browser/test_roles_ui.py` | Household roles: the map, the route × role matrix, misuse and the migration; the role screens and hidden controls in a real browser |
| `tests/test_member_scope.py`, `tests/test_member_scope_paths.py` | Member category scope: the helper, the scope API and migration; the route-walking gate, every GET route as a scoped Member, hidden ids as 404, write refusals, visible-only totals (Hypothesis), the AI connector, archiving and two tabs |
| `tests/test_activity_log.py`, `tests/test_activity_api.py`, `tests/test_activity_writes.py`, `tests/test_activity_log_migration.py` | Activity log: storage, retention and paging helpers (unit and Hypothesis properties); `GET /api/activity` for every role, signed out, display key, expired session, household isolation, paging and filter boundaries, hostile text as JSON; the write path — every non-GET route classified, one row per household change with its actor, summary and category, nothing on refusal/rollback/replayed key, double submit and two tabs, hostile and RTL text stored verbatim, no secrets; the table migration on a copy of the demo database |
| `tests/test_password_hashing.py` | Password hashing: test runs use a cheap scrypt cost; the production cost and stored format are pinned in a fresh interpreter with `SCRYPT_N`-style environment variables set; hashes made with production parameters verify; hashes saved before the cost was stored still verify; malformed lines fail closed |
| `tests/browser/test_activity_ui.py` | Activity log screen: Owner and Partner see who changed what, newest first, in the household's time zone (DST change day, leap day, year end, and the server-time fallback with its intro wording); **Show older changes** cursor paging (double click, end of log, exact 25 and 26 rows, new changes arriving between pages), loading, empty, first-load and paging error, offline and expired-session states, focus kept in the card after a retry, role change mid-session; Member and Viewer see no section and make no request; hostile names and summaries as text only; keyboard-only focus; every width and both themes for overflow, contrast and target size, including the error banner at 320 and 390 px |
| `tests/test_openapi_reference.py` | API reference: the live app answers 404 for `/docs`, `/redoc` and `/openapi.json`; `docs/openapi.json` matches what `tools/openapi.py` renders now (sorted keys, LF, identical from any folder or environment, no server URLs or secrets); every API route in `app.routes` appears in the file, apart from the retired GET export links, the `/mcp` method hint and the front-end files listed with a reason; each operation has a summary and a known tag; the tool's `--check` and `--out` modes |
| `tests/test_first_run_code_unicode.py` | First-run setup code typed with non-ASCII characters (accented letters, Arabic-Indic or fullwidth digits, emoji, a zero-width space) or a lone surrogate is refused as a plain wrong setup code (400, or 422 for a lone surrogate), never a 500, and the one-time code stays usable |
| `tests/browser/test_help_card.py` | The Bank help card is a one-line named disclosure: open only for a household with no entries, remembers a close on the device, toggles from the keyboard, keeps the original wording and the carry-forward rule in the caption and tooltips, and fits at 320 px |
| `tests/browser/test_vault_badges.py` | Vault and net worth tags read as flat tags, not buttons: not focusable, no hover change, compact rows; outline at 3:1 and text at AA contrast in every accent and both themes; they fit at 2560 px and in phone landscape, and hostile or long vault names wrap in the header and table |

## Coverage

```sh
.venv/bin/python -m pytest -q --ignore=tests/browser --cov=app --cov-report=term-missing --cov-fail-under=96
```

- `pytest-cov` is a test-only pin in `requirements-dev.txt`; `--cov=app` measures the server code
  under `app/` only, never the test files.
- The full unit suite takes 10–15 minutes under coverage on a shared machine (14:24 in the
  scheduled full run on 2026-12-31); it runs longer when other builds share the CPUs.
  The browser suite is left out: it runs a real server and is not part of the percentage.
- Password hashing costs n=2**15 in production and n=2**4 in tests: `tests/conftest.py` lowers the
  cost for the whole test run, and each saved hash records the cost it was made with, so a hash
  written in a test still verifies in the server subprocesses that the proxy and browser tests
  start (ADR 0027). `tests/test_password_hashing.py` pins the production parameters and format.
- The floor is **96%**. The exact total is updated after each full coverage run; the report
  shows as 97%. pytest-cov checks the total twice: its exit status rounds the exact percentage to
  whole points, while its summary line compares the unrounded number and prints `FAIL` when that
  is below the floor. The floor sits a point below the exact total so both checks agree and a
  passing run never prints `FAIL`.
- Two gates keep the total from going down:
  - `--cov-fail-under=96` in the command above and in the CI `test` job.
  - `tests/test_zz_coverage_floor.py` runs last (its `test_zz_` name sorts after every other unit
    test file) and fails with the table below when the total, or any module listed, drops below
    its baseline; for the total it applies both of pytest-cov's checks. Its first tests check that
    this table, the command above and the CI workflow still agree.
- Plain runs without `--cov` skip the floor check. A focused run with `--cov=app` (for example on
  one test file) does not collect the floor test, so partial data never fails it.
- CI's `test` job runs the same flags against `tests` (the browser folder skips itself there).

Baseline measured on 2026-12-31 against the scheduled full unit suite (1899 passed, 2 skipped).
The `Covered` column is the whole percent coverage.py prints; the exact total is 97.37%, and the
floor in the command above is 96%:

| Module | Statements | Missed | Covered |
| --- | ---: | ---: | ---: |
| `app/__init__.py` | 0 | 0 | 100% |
| `app/accounts.py` | 247 | 3 | 99% |
| `app/activity.py` | 107 | 0 | 100% |
| `app/ai.py` | 302 | 10 | 97% |
| `app/cards.py` | 207 | 5 | 98% |
| `app/clock.py` | 39 | 1 | 97% |
| `app/core.py` | 607 | 22 | 96% |
| `app/main.py` | 2693 | 76 | 97% |
| `app/roles.py` | 60 | 0 | 100% |
| `app/scope.py` | 28 | 0 | 100% |
| `app/totp.py` | 48 | 0 | 100% |
| `app/vaults.py` | 194 | 2 | 99% |
| **Total** | 4532 | 119 | **97%** |

When a change raises coverage, raise the matching numbers here (statements, missed and the
percentage) and the `--cov-fail-under` value in the command and in `.github/workflows/ci.yml`;
keep the floor at a whole percent no higher than the exact total, so pytest-cov's summary line
never prints `FAIL`. Never lower them without saying why in the pull request.

## Money input

```sh
node --test tests/js/money.test.mjs                      # the parser table (needs node, no packages)
.venv/bin/python -m pytest -q tests/test_money_input.py  # server table, currency refusal, demo-DB sums unchanged
.venv/bin/python -m pytest -q tests/browser/test_strict_money.py
BANKTAB_SHOTS=1 .venv/bin/python -m pytest -q tests/browser/test_strict_money.py -k screenshots   # refresh docs/screenshots/strict-money-*.png
```
`tests/test_money_input.py` also runs the node tests when `node` is installed.

## Demo data

`tools/demo.py` builds a made-up household ("Mike & Sarah") in a separate folder and prints a login. Nothing in it is real.

```sh
.venv/bin/python tools/demo.py --data demo-data --months 8 --seed 7
BUDGET_DATA_DIR=demo-data .venv/bin/python -m uvicorn app.main:app --port 8000
```

`--months 120` makes ten years for performance checks. The browser tests build their own demo household. Never use real financial data in tests, screenshots or docs.

## Screenshot sweep (any change to CSS or layout)

The tests catch a page that scrolls sideways or a control that gets squeezed. They can't tell you a screen looks wrong.
So for any change to CSS or layout, shoot every screen and look at them:

```sh
BANKTAB_BROWSER_PATH=/usr/bin/chromium .venv/bin/python tools/shots.py --password <demo password> --out shots/
```

It logs in to a running demo server (above) and saves a full-page PNG of every screen and every Settings tab at
320, 390, 768 and 1280 px, in both themes. It also shoots the logged-out pages (log in, sign up, forgot password,
privacy) in a browser with no session. That's 192 images, plus `shots/index.html` (a contact sheet; screens with a
problem have a red outline) and `shots/problems.txt`. A problem is the same thing the browser test
`test_no_control_is_squeezed_on_a_phone` checks, from `tests/browser/layout_checks.js`:
- the page scrolls sideways;
- a button, tab or chip is cut without an ellipsis and a tooltip;
- a short page title is cut ("N…" for "Net worth");
- a table is wider than its card;
- neighbouring controls overlap;
- a JavaScript error.

It exits 1 when there's a problem. `--only settings` and `--widths 320,390` narrow a run.

Why this exists: an earlier layout change made every page fit the screen by letting controls shrink. All tests passed, including the
no-sideways-scroll test, while the seven Settings tabs drew over each other on every phone. QA had shot three screens at
one width and never opened Settings. The first sweep, and a look through its images, found a dozen more.

## Misuse checklist: where each kind lives

The "what would a real user do" list, and where it is tested today. "No" means it is not covered by an automated test yet.

| Kind | Where | Covered |
|---|---|---|
| Hostile input (XSS, SQL injection, path traversal, huge bodies) | `tests/test_api.py`, `tests/test_input_hardening.py` (ids and text fields), `tests/test_request_body_limits.py`, `tests/test_qa_r09_filenames.py` | Partly |
| Money input: zero, negative, decimals, huge, decimal comma, CSV | `tests/test_api.py`, `tests/test_core.py`, `tests/test_money_input.py`, `tests/js/money.test.mjs`, `tests/browser/test_strict_money.py` | Yes |
| Dates: leap day, month ends, year change, DST | `tests/test_core.py`, `tests/test_timezone.py`, `tests/test_timezone_edges.py`, `tests/browser/test_date_picker.py`, `test_month_picker.py`, `test_dates.py` | Yes |
| Double-submit and retries | `tests/test_api.py` (idempotency key) | Yes |
| Auth: expired session, missing header | `tests/test_api.py`, `tests/test_accounts.py` | Yes |
| Unicode, emoji, RTL, zero-width | `tests/test_account_text_props.py`, `tests/test_ai_input_props.py`, `tests/test_input_hardening.py`, `tests/browser/test_add_several.py` | Partly |
| Keyboard only, screen reader names, zoom 200% | `tests/browser/test_a11y_claims.py` (keyboard-only, focus visible, no keyboard trap, text spacing and 200% zoom), `test_step_up.py`, `test_csv_step_up.py`, `test_ui_edges.py`, `test_roles_ui.py` | Partly (screen-reader names checked through ARIA roles, not a real screen reader) |
| Screen widths 320 to 2560 px, phone landscape | `tests/browser/test_layout_overflow.py` (no sideways scroll with very long names; no squeezed control, cut title or hidden table column at 320/390 px; at 320 to 2560 px a pasted 200-character reference, a $1.2M category and a $2.4M group with $99,999,999.99 in savings never widen the Month, category history or Emergency fund tables), `tools/shots.py` for the look | Partly (landscape: no) |
| Offline and service worker | `tests/browser/test_smoke.py` (offline reload still shows the app frame from the service-worker cache), `tests/browser/test_empty_states.py` (a failed load never shows an empty state) | Partly |
| Two tabs at once | `tests/test_roles.py`, `tests/test_timezone.py`, `tests/test_activity_api.py`, `tests/test_qa_r02_round2.py` (API); no browser-only two-tab flow yet | Partly |
| Slow network | `tests/browser/test_suggestions.py` (responses held while typing), `tests/browser/test_empty_states.py` (a failed load) | Partly |

Run the dependency audit locally before a review: `.venv/bin/pip-audit -r requirements.txt -r requirements-dev.txt` (pip-audit comes from the Setup step above). CI's `audit` job (`.github/workflows/ci.yml:52`) checks only `requirements.txt`, so the dev tools (pytest, httpx, Playwright) are audited only by the local run. There is no secret scan in CI; run one by hand over your diff.

## CI

`.github/workflows/ci.yml` runs jobs for the unit tests, the browser tests, a dependency audit and a Docker build with a health check.

## Proxy headers and login throttles

`tests/test_proxy.py` starts a real uvicorn on a free local port, because proxy-header handling
lives in uvicorn, not in the app. It covers:

- forged `X-Forwarded-For` values (the per-IP limits must still apply)
- password spraying across many usernames (the global login throttle)
- a trusted proxy that passes the real client IP through
- garbage, IPv6, very long and empty headers
- `/api/health` latency while 8 threads send wrong logins

`tests/test_qa_r02.py` adds: other address
headers, parallel guesses and parallel right passwords (a double-click after four typos), the
account changing mid-hash, IPv6 /64 buckets, and the known-device cookie (the real owner is not
locked out by a spray; forged, tampered and expired cookies are ignored; changing the password
forgets devices).

The latency test needs a few free CPU cores. On a very busy machine it can be flaky, so rerun it
on its own (`-k health`) before treating a failure as real.

## Input hardening

`tests/test_input_hardening.py` sends huge ids to every route that has an id, 10,000-character and
hostile text to every text field, and runs a demo household through the new rules.
`tests/test_qa_r09_filenames.py` (from QA) checks that export names keep combining marks and whole
emoji sequences, and still drop spoofing and path characters. Run the id
and month checks with asserts stripped as well, so nothing depends on `assert`:

```sh
.venv/bin/python -O -m pytest -q tests/test_input_hardening.py -k "out_of_range or valid_ym or valid_date"
```

## Performance checks

```sh
.venv/bin/python -m pytest -q tests/test_perf_r15.py          # read-only state, query budget, gzip, rollover, money
.venv/bin/python tools/bench_state.py --months 120 --runs 50   # time /api/state on a demo household
.venv/bin/python tools/bench_state.py --months 120 --dump a.json   # run on two branches, then: cmp a.json b.json
```

- `test_state_query_count` fails if `/api/state` goes over its statement budget (13) or writes anything.
- `test_state_makes_no_writes` checks `PRAGMA data_version` from a second connection.
- The bench tool builds its own demo household in a temporary folder and never touches real data.

## Password-again prompts

```sh
pytest -q tests/test_step_up.py                                   # 403 / 401 / 429 / 200, 2FA, reused code, member; invites and making an owner; the invite-join-promote bypass
BANKTAB_BROWSER_PATH=/usr/bin/chromium pytest -q tests/browser/test_step_up.py   # the box: keyboard, name, double submit, invite, 2FA turned on without a reload, an expired login closes the box
pytest -q tests/test_csv_step_up.py                               # CSV export: 403 / 401 / 429 / 200, 2FA and replayed code, CSRF, old GET is 405, expired session, display key, member, hostile passwords
BANKTAB_BROWSER_PATH=/usr/bin/chromium pytest -q tests/browser/test_csv_step_up.py   # Export opens the same box: keyboard, name, announced error, one request on double click, blob: download, no /api/ in the SW cache; writes docs/screenshots/csv-stepup-*.png
```

## What the browser tests cover

| File | What it checks |
| --- | --- |
| `test_smoke.py` | Every screen, at 390 and 1280 px wide. It loads, logs no `console.error` or `pageerror`, and one key control works: the test clicks something only that screen's body draws and checks its visible effect (a dialog opens, a total changes, a figure changes). Each Settings tab is checked inside the tab body, never by its own label, so a blank tab fails. |
| `test_flows.py` | First run and the setup wizard; signup → verify → forgot → reset (links come from the emails the server prints); join a household from a valid invite link (single use); login with the two-step code; close and reopen a month; CSV import upload → review → commit; log out. |
| `test_dates.py` | Server and browser frozen at Dec 31 2026 23:59 UTC and at Feb 29 2028. Today's date, the newest month, Add's "Today" button and where a new entry is filed all agree. |
| the other `test_*.py` | Feature tests: the date picker, the month picker, month search, suggestions, Add several, top places. |

Run only the smoke set (about 4 minutes):

```sh
BANKTAB_BROWSER_PATH=/usr/bin/chromium .venv/bin/python -m pytest -q tests/browser -m smoke
```

Run one group:

```sh
BANKTAB_BROWSER_PATH=/usr/bin/chromium .venv/bin/python -m pytest -q tests/browser/test_flows.py tests/browser/test_dates.py
```

### Misuse the flows include

- Double-click on Close month, Save entry and "Add ticked rows". Each has exactly one effect.
- Refresh in the middle of an import, before committing. Nothing is added.
- Back after logging out. You see the login page, with no figures.
- Reusing a reset link, the old password after a reset, and the two-step code that switched 2FA on. All are refused.

### Frozen dates

No browser test depends on the wall clock.

- **Browser:** Playwright's `page.clock.set_fixed_time` sets the browser's clock.
- **Server:** `tests/browser/frozen_server.py` is a test-only launcher. It runs the server, or builds the demo, as if `BANKTAB_TODAY` (YYYY-MM-DD) were today. Only `date.today()` is fixed. `datetime.now()` stays real, so session expiry, rate limits and two-step codes work normally. It lives under `tests/` on purpose: a "pretend it's another day" switch in the real server could be left on by mistake.

`conftest.launch(data, today=...)` starts one of these servers on its own data. The flow and date tests use it, so they never change the shared demo server the other tests use. The shared server itself is built and run with `today=conftest.TODAY` (2026-12-25), and every page from `conftest._page` freezes the browser clock to the same day (`conftest.CLOCK`).

### Mutation check

To prove a smoke test can fail, break its screen in a scratch worktree (never your own) and run it. For example, add `return;` as the first line of `settingsBills` in `app/static/app.js`, then run `pytest tests/browser/test_smoke.py -k "test_settings_tabs and Bills"`. It must fail. Undo with `git checkout -- app/static/app.js`.

### Known bugs pinned by the smoke set

Each is written as `xfail(strict=True)`, so a test turns red once its bug is fixed. Then remove the mark.

- **Search with an empty box:** opening `#/search` asks `/api/transactions?q=`, which returns 400 and puts a console error on a plain page load.
- **Privacy page while logged in:** opening `#/privacy` directly offers "Back to log in" instead of "Back to the app".

## Time zones

- `tests/test_timezone.py` freezes `app.clock.utc_now` at one exact instant and checks:
  - New York, Auckland and UTC around their own Dec 31 23:30 → Jan 1
  - Feb 29, 2028
  - every half hour of the US (Mar 8 / Nov 1, 2026) and NZ (Apr 5 / Sep 27, 2026) changeover days
  - hostile zone names, Owner/Partner-only access, two tabs, close-month on Jan 31 23:30 New York
  - the migration on a copy of the demo DB
- `tests/browser/test_timezone.py`: the Settings picker (owner and member), the "Use this device's zone" button
  (Playwright `timezone_id`), and two browsers in New York and Auckland showing the same household date.
- Anything that freezes "today" must patch `app.clock.utc_now`. `dt.date.today()` is no longer what the app reads.
