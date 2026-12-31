# 0024: Household activity log stored in each household's own database

Date: 2026-12-30 · Status: accepted

## Context
Everyone in a household can change the shared budget, and until now the app only kept who added
an entry (`transactions.entered_by`). People want to know "who changed what": who moved money,
renamed a category, closed a month or changed someone's role. The household roles table (decision
record 0021) says Owners and Partners can see that record; Members and Viewers cannot. A record
that is written by hand at each route drifts from the truth, so it has to be written in the same
place and the same transaction as the change itself.

## Decision
- **One append-only table per household, in the household's own database.** `activity_log` lives
  in `households/<id>.db` next to the data it describes. That makes it household-scoped by
  construction (no query can see another household's rows), removes it with the household, and
  includes it in every backup without extra code.
- **Schema.** `activity_log(id, at, user_id, user_name, action, summary, category_id)`. `at` is UTC
  `YYYY-MM-DD HH:MM:SS`; the screen converts it using the household time zone. `user_name` is the
  display name at the time, so renaming or removing a person does not rewrite history. `user_id`
  is `NULL` for changes the app makes itself (the month rollover). `action` is a machine key like
  `entry.add` or `category.rename` for filtering. `summary` is one line of plain words, at most
  300 characters. `category_id` has no foreign key on purpose: deleting a category must neither
  delete its history nor stop the log from being written.
- **Append-only.** A trigger refuses any `UPDATE` on the table. Rows are inserted and never
  edited. The oldest rows are trimmed once there are more than 10,000 (`ACTIVITY_KEEP` in
  `app/activity.py`), because a log that grows forever is a silent disk leak. Trimming keeps the
  newest rows and touches nothing else.
- **Written inside the change's transaction.** `activity.record(conn, user, action, summary, *,
  category_id=None, at=None)` inserts the row in the caller's transaction, so a rolled-back
  change leaves no row behind, and an idempotent replay (`_Once`) records the change once.
  `category_id` and `at` are keyword-only; `at` overrides the stored UTC time
  (`YYYY-MM-DD HH:MM:SS`) and defaults to now. The caller composes the plain-words summary; the
  helper cleans it to one line and caps it.
- **No secrets.** Rows hold ids, the actor's display name, an action key, plain words and a
  category id. Never passwords, tokens, invitation links, email addresses or recovery codes. The
  helper reads only `id` and `display_name` from the person dict and accepts no extra keyword
  fields, so a caller cannot pass a secret dict by accident. Sign-in and personal account changes
  (password, theme, two-step login, AI keys) are not household activity and are not logged.
- **Existing databases.** `core.init_db` runs `schema.sql` on every household open, and the table,
  index and trigger use `IF NOT EXISTS`, so an existing file gains them without its rows being
  touched. The migration test runs on a copy of the demo database and opens it twice.

## Alternatives considered
- **Storing the log in `accounts.db`:** every query would need a household filter and household
  deletion would need explicit cleanup, and the shared file would grow for all households at once.
- **A structured before/after diff in JSON:** larger rows, more ways to copy private values into
  the log, and harder to read. The action key plus one sentence is enough to filter and display.
- **Unbounded retention:** simple, but grows without limit; a row cap is predictable. Time-based
  retention can be added later without changing the schema.

## How to reverse
Remove the `activity_log` block from `app/schema.sql`, delete `app/activity.py` and its tests, and
drop the table from existing databases with `DROP TABLE activity_log` (the trigger and index go
with it). No other table references it.
