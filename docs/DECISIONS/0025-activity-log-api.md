# 0025: The activity log API: cursor paging, fixed action keys and a `log` permission

Date: 2026-12-30 · Status: accepted

## Context
The activity log table and helpers exist (decision 0024), and the household roles table says
Owners and Partners can see who changed what. The write path (every mutating route records one
row) and the screen are built on top of a read API, so its contract has to be settled first:
who may call it, how a page works, which filters exist and what a bad request gets back.

## Decision
- **One read endpoint, `GET /api/activity`.** It takes the user from the session and opens that
  user's household database (`db()`), so it can only ever read one household's rows. It is a
  plain GET: no CSRF header is needed, no rate limit beyond the global lock, and `Cache-Control:
  no-store` comes from the existing `/api/` middleware.
- **A new `log` action in `app/roles.py`, allowed for Owner and Partner.** Members and Viewers
  answer `403` with "Your role (Viewer) can't see the activity log. Ask the household Owner.";
  a logged-out request or a display key (not a session) gets `401`. The route declares
  `Depends(allow("log"))` and `tests/test_roles.py` gains a row, so the route × role matrix and
  the default-deny gate cover it like every other route.
- **Cursor paging by id.** `before` is the id to start below (exclusive), always the previous
  page's `next_before`; `limit` defaults to 50 and is 1 to 200. Rows come newest first in id
  order, which is insertion order (`AUTOINCREMENT`). `next_before` is the id of the last row
  returned and is `null` when no older rows match. An id cursor cannot skip or repeat rows when
  a new change arrives between pages; an offset would shift.
- **Response:** `{items, next_before, total_kept}`. Each item has `id`, `at` (UTC
  `YYYY-MM-DD HH:MM:SS`), `user_id` (`null` for the system), `user_name`, `action`, `summary`
  and `category_id`. `total_kept` is always the household's whole kept log, whatever the filters
  or cursor (pinned by the storage helper too).
- **Filters:** `category_id` (1 to 2^63-1) and `action` (one key from the shared list below).
  They combine with each other and with `before`/`limit`. `category_id` filters rows directly and
  does not join the categories table: an id that matches no rows — including a deleted category
  with no history — is an empty page, not a 404 or 500. If rows were logged for a category that
  was later deleted, those rows are still returned, because deleting a category keeps its
  history (decision 0024).
- **Bad input is a 422, not a guess.** Out-of-range or non-integer `before`, `category_id` and
  `limit`, and any `action` not on the list, answer `422`. An out-of-range `limit` is refused
  rather than clamped: a client asking for 0 or 500 rows has made a mistake, and telling it so is
  clearer than silently returning a different page. (The storage helper still clamps its own
  `limit` argument, as decision 0024 specifies; the route's 1–200 bound already keeps it in
  range.)
- **One shared list of action keys, `activity.ACTIONS`.** Keys name the kind of change and are
  the API's `action` filter values. `activity.record()` now refuses a key outside the list, so a
  typo at a write fails loudly instead of storing a row no filter can find.
  `tests/test_activity_log.py` asserts every key is a well-formed lowercase key and every listed key
  can be recorded and filtered. The write path uses only these keys.

The keys are: `setup.done`; `entry.add`, `entry.edit`, `entry.delete`, `entry.move`,
`entry.import`; `bill.add`, `bill.edit`, `bill.delete`, `bill.log`, `bill.skip`; `category.add`,
`category.edit`; `month.close`, `month.reopen`, `month.budget`, `month.assign`; `income.add`,
`income.edit`, `income.delete`; `vault.add`, `vault.edit`, `vault.delete`, `vault.balance`,
`vault.positions`; `card.add`, `card.edit`, `card.delete`, `card.import`; `tag.add`, `tag.edit`,
`tag.delete`; `category_tag.add`, `category_tag.edit`, `category_tag.delete`; `fund.set`;
`household.rename`, `household.invite`, `household.invite_cancel`, `household.role`,
`household.remove`, `household.transfer`, `household.delete`, `household.rollover`.

## Alternatives considered
- **Offset paging (`?offset=50`):** familiar, but a change inserted between two page requests
  shifts every later row by one, so the reader sees a row twice or misses one.
- **Returning the whole log in one response:** simple while the cap is 10,000 rows, but a large
  JSON body every time and no place to add "show older" cleanly.
- **Validating `action` only by its shape (`word.word`):** fewer rules, but a mistyped filter
  would silently answer an empty page. The write path shares the same list, so adding a new
  kind of change means adding one key in one place.
- **Clamping `limit`:** forgiving, but hides a bug and makes the response's page size not match
  what was asked for. The 422 names the expected range.
- **`/api/activity` open to every role:** the agreed roles table says Owners and Partners see it;
  the API enforces that even before the screen hides the section from Members and Viewers.

## How to reverse
Remove the `GET /api/activity` route and its `activity` import from `app/main.py`, the `log`
action and verb from `app/roles.py`, and the `log` rows from `tests/test_roles.py`; delete
`tests/test_activity_api.py`. The table, the rows and the paging helper stay as they were. To
go back to free-form action keys, drop the `action not in ACTIONS` check in `app/activity.py`.
