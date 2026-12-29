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
| Docs check | `tests/test_docs_links.py` | Every link and file path in the docs (including README and ACCESSIBILITY) must exist. |
| Accessibility claims | `tests/browser/test_a11y_claims.py` | Backs the hand-checked claims in `ACCESSIBILITY.md`. Three known failures are strict `xfail`s, so fixing them fails the run until the report is updated. |

### Which file covers what

| File | Covers |
|---|---|
| `tests/test_core.py` | Budget rules: months, balances, bills, closing |
| `tests/test_api.py` | Routes, auth, validation, CSRF header, limits |
| `tests/test_accounts.py` | Households, logins, tokens, backups, migration |
| `tests/test_mcp.py` | The read-only AI connector and its keys |
| `tests/test_proxy.py`, `tests/test_qa_r02.py` | Proxy headers, login throttles and parallel logins (SEC-001) |
| `tests/test_budget_check.py`, `test_cards.py`, `test_vaults.py`, `test_rail.py`, `test_debug.py`, `test_offsite.py` | The feature each file is named for |
| `tests/browser/test_date_picker.py`, `test_month_picker.py`, `test_month_search.py`, `test_add_several.py`, `test_suggestions.py`, `test_top_places.py` | The matching screens. Every screen is also checked for layout at phone widths (`tests/browser/test_layout_overflow.py`). |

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
| Hostile input (XSS, SQL injection, path traversal, huge bodies) | `tests/test_api.py` and the audit sketches | Partly |
| Money input: zero, negative, decimals, huge, decimal comma, CSV | `tests/test_api.py`, `tests/test_core.py`, `tests/test_money_input.py`, `tests/js/money.test.mjs`, `tests/browser/test_strict_money.py` | Yes |
| Dates: leap day, month ends, year change | `tests/test_core.py`, `tests/browser/test_date_picker.py`, `test_month_picker.py` | Partly |
| Double-submit and retries | `tests/test_api.py` (idempotency key) | Yes |
| Auth: expired session, missing header | `tests/test_api.py`, `tests/test_accounts.py` | Yes |
| Unicode, emoji, RTL, zero-width | `tests/test_api.py`, `tests/browser/test_add_several.py` | Partly |
| Keyboard only, screen reader names, zoom 200% | `tests/browser/` for the pickers only | Mostly no |
| Screen widths 320 to 2560 px, phone landscape | `tests/browser/test_layout_overflow.py` (no sideways scroll with very long names; no squeezed control, cut title or hidden table column at 320/390 px; at 320 to 2560 px a pasted 200-character reference, a $1.2M category and a $2.4M group with $99,999,999.99 in savings never widen the Month, category history or Emergency fund tables), `tools/shots.py` for the look | Partly (landscape: no) |
| Offline and service worker | None | No |
| Two tabs at once, slow network | None | No |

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
