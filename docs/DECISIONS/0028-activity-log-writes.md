# 0028: The activity log write path: one plain-words row per household change

Date: 2026-12-30 · Status: accepted

## Context
The activity log table (decision 0024) and its read API (decision 0025) exist. Next, every
mutating household route has to record what changed, so the screen (built after this) has true
rows to show. The records must be useful to a person reading them later — who changed what, in
plain words — and must never record a change that didn't happen (a refused or rolled-back
request), record one twice (a retried save), or leak a secret.

## Decision
- **One row per successful household change, at the route.** Every route in `app/main.py` that
  changes the household budget or membership calls `activity.record()` exactly once. The
  classification is written out by hand in `tests/test_activity_writes.py`: every non-GET route
  is either in `LOGGED` with its action key or in `NOT_LOGGED` with the reason. A new route that
  is in neither fails the test, and every action key in `activity.ACTIONS` must be used by a
  route (except `household.rollover`, below).
- **In the same transaction as the change.** Routes that write the household budget file call
  `activity.record()` inside the same `with core.tx(conn)` as the change. If the change raises
  (locked month, duplicate name, missing row, bad id), the transaction rolls back and no row is
  left. Routes that write the accounts file (household name/currency/buffer/time zone, emergency
  fund settings, invites, roles, remove member, ownership transfer) record on the household's
  connection right after that change commits. The accounts and household files are separate
  SQLite databases and cannot share one transaction; the whole request holds the global lock,
  so nothing runs between the two writes, and a refused change never reaches the log call.
  `household.delete` records its last row in the doomed file just before the file is removed.
- **Idempotent replays log once.** A replayed `Idempotency-Key` returns the cached response
  before the change or the log call runs again. A refused request does not use up its key.
- **What gets logged.** `LOGGED` covers: setup; entries (add, edit, delete, moves, split moves,
  tracking records, batches, statement import), months (close, reopen, budget, assign), cards
  (add, edit, delete, import), categories (add, edit/rename/retire/restore), bills (add, edit,
  delete, log, skip), income, trackers, category tags, vaults (add, edit, delete, balance,
  positions import), emergency fund settings, household settings, invites, roles, remove member,
  ownership transfer, household delete. Each row carries the category it touched when there is
  one (`category_id`); moves and split moves touch two or more, so they carry none.
- **Not logged, on purpose** (`NOT_LOGGED`): read-only POSTs (statement check, unmatched check,
  positions preview, CSV exports, backup download), the read-only AI connector (`/mcp`), personal
  account settings (theme, display name, email, password, sign-out-other-devices, two-step login,
  AI connector keys), debug recordings, and signing in, signing up, verifying email, resetting a
  password or accepting an invite (no signed-in household member made the change, or the change
  is to a personal account rather than the household budget). `tests/test_activity_writes.py`
  pins the personal-account boundary and checks that no password or invite token is ever stored.
- **Plain-words summaries, formatted once.** The server writes the summary at the time of the
  change, using the shared money formatter (`$12.50`, `€12.50` or `12.50 CHF` for currencies
  without a symbol) and the names as they are at that moment (the category, bill, vault, person).
  Examples: "spent $12.50 in Food/Drink", "added $50.00 to Food/Drink", "moved $5.00 from
  Food/Drink to Misc", "renamed category Groceries to Food", "changed Max from Member to
  Partner", "handed ownership of the household to Pat". Names are stored as plain text exactly as
  typed (XSS, SQLi, RTL, emoji, zero-width); `activity.record()` collapses control characters and
  caps the summary at 300 characters. Nothing in a summary is HTML.
- **A no-op is not a change.** `PATCH /api/household` with nothing to change, cancelling an
  invite that is already gone, and any other successful request that changed no data record
  nothing.
- **An automatic month opening is not a person's change.** `household.rollover` stays reserved
  in `activity.ACTIONS`, but the app's automatic month creation in `_roll_months` does not
  record a row: it happens on the first request of a new month with no person behind it. A
  person's month actions (`month.close`, `month.reopen`, `month.budget`, `month.assign`) are
  logged. If a future change wants the automatic opening visible, it can call `record()` with
  `user=None` there without touching the write path.
- **Household scope by construction.** Rows go to the session household's own database through
  `db()` (or `household_conn()` for accounts-file changes), so one household's changes can never
  appear in another's log. The read API (decision 0025) returns them newest first with the
  existing cursor paging and filters.

## Alternatives considered
- **Log in one middleware over all POST/PUT/PATCH/DELETE requests.** Less code, but the middleware
  knows nothing about what changed: summaries would be generic ("changed something") and refused
  or replayed requests could not be told apart without parsing responses. Recording at the route
  keeps the change and the row in one transaction and lets each summary use real names and
  amounts.
- **A trigger on each table.** Guarantees every write is logged, but SQLite triggers cannot see
  the signed-in person or build plain-words summaries, and old data migrations would fire rows.
- **Storing a structured diff instead of a summary.** Better for programmatic filtering, worse
  for the screen, and more places to leak a field that should not be kept. The action key gives
  coarse filtering; the summary is the human record.
- **Logging personal account changes (password, theme, email) too.** They are about the person,
  not the household budget, and other household members do not need to see them. The boundary
  is pinned by tests.
- **Logging `household.rollover` on automatic month creation.** It would add a "System" row to
  every fresh household and every month change, and would make the write path depend on read
  requests. Left out of the write path; the key stays for later.

## How to reverse
Remove the `activity` import, the helpers (`_money`, `_cat_name`, `_person_name`, `_log`,
`_log_after_acct`, `_entry_summary`) and the `activity.record()` calls from `app/main.py`;
delete `tests/test_activity_writes.py` and this record, and drop the `LOGGED` requirements from
`TESTING.md`. The table, helpers and read API from decisions 0024 and 0025 stay untouched.
