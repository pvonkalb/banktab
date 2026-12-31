# 0031: Member category scope — stored with the membership, answered by one helper

Date: 2026-12-31 · Status: accepted

## Context
A household can have Members and Viewers who should see only some of the budget's categories —
for example a teen who sees "Fun money" and "School". The role table (decision 0021) decides
what a person may do; this adds *what they may see*. The work comes in three pieces: the data
model and scope API, filtering every read and write path, and the Settings screen. This record
covers the shared design and the first piece.

## Decision
- **Where the scope lives: `accounts.db`, next to the membership.** A new table
  `member_scope(household_id, user_id, category_id, PRIMARY KEY (household_id, user_id,
  category_id))`, with foreign keys to `households` and `users` (`ON DELETE CASCADE`), and a
  `users.scoped` flag (`0` = every category, `1` = only the `member_scope` rows). The membership
  and roles already live in `accounts.db`, and `category_id` has no foreign key because
  categories live in the household's own database file. Deleting a person or a household removes
  their scope rows through the cascades. Opening an old `accounts.db` adds the column and table;
  nobody is scoped afterwards and a second start changes nothing.
- **One helper answers "which categories?".** `roles.visible_categories(conn, household, user)`
  returns `None` for every category (Owner, Partner, or an unscoped Member/Viewer) and a set of
  category ids for a limited person. An empty set means *sees nothing*, never "sees all". It reads
  the role and flag from the database row, not from the caller's dict, so a stale dict cannot
  widen a scope, and an unknown person or someone from another household fails closed to the
  empty set. `roles.stored_scope()` returns the same fact as `(all, ids)` for the scope screen.
  Every later query path takes the set from this helper; no route filters by itself.
- **Scope API.** `GET /api/household/members/{id}/scope` (action `view`) returns
  `{"all": bool, "category_ids": [ids, ascending]}` for any member of the session's household; an
  unknown member or one from another household is `404`. Owner and Partner rows always answer
  `all: true`. Categories that were deleted or archived drop out of the answer; the stored rows
  are cleaned up in the later piece. When the caller is themselves limited, the answer is
  intersected with `visible_categories` for the caller, so a scoped Member or Viewer never learns
  a category id outside their own scope (reading their own scope is unchanged).
  `PUT` with the same path (action `invite`: Owner, or Partner for Member/Viewer) accepts
  `{"all": bool, "category_ids": [int]}`: who may set a scope is decided by
  `roles.may_set_scope(actor_role, target_role)` — the invite action, on a Member or Viewer the
  actor manages. `all: true` clears the scope; `all: false` replaces it
  with the listed categories (duplicates deduplicated, an empty list allowed and meaning "sees
  nothing"). `all: true` together with ids is `400`. Each id must be an existing, unarchived
  category of the household (`400` otherwise — including another household's id); at most 500
  ids (`400` beyond that); wrong types are `422` (`StrictBool`, strict positive ids below
  SQLite's integer limit). Setting a scope on an Owner or Partner row is `400`: those rows have
  no control and always see all. No password step-up: limiting someone takes power away, and the
  role-change rule only asks for the password when granting Partner.
- **Role changes reset the scope.** Making someone a Partner or the Owner clears their `scoped`
  flag and rows in the same transaction, so a later demotion starts from "all categories" rather
  than a forgotten old limit. Handing over ownership resets both people in the same transaction:
  the new Owner and the old Owner, now a Partner.
- **Logged in plain words.** A changed scope records one `household.scope` row through the
  accounts-file path (decision 0028): "limited Max to 2 categories", "limited Max to no
  categories", "gave Max all categories". Repeating the same scope logs nothing; refused
  requests log nothing.
- **Pieces.** This change stores and reads the scope. Filtering every read and write path with
  `visible_categories` (including the AI connector and the display summary), and then the
  Settings → Household control with an empty state, follow as separate changes.

## Alternatives considered
- **Store the scope in the household database.**
  - The membership and roles live in `accounts.db`, so the scope would be split across two
    files and cascade cleanup on person removal would be manual. The spec's
    `(household_id, user_id, category_id)` key fits the accounts file naturally.
- **A JSON list on the membership row.** Simpler schema, but no per-category index or
  referential cleanup, and validating ids would mean parsing JSON in every query path.
- **A single "can see category" check inside each route.** Easy to miss a route; the helper is
  the one place and the route-walking test in the next piece proves every path uses it.
- **Requiring the password before changing a scope.** Limiting a Member takes access away; a
  stolen Partner session could only reduce what someone sees, not grant powers.

## Consequences
- `accounts.db` gains a column and a table; the migration is additive, idempotent and leaves
  every existing Member and Viewer unscoped.
- Until the filtering piece lands, a stored scope does not yet hide anything from the API; the
  Settings screen ships with that piece.
- A limited person's scope can become empty when its categories are archived or deleted. Until
  the later piece cleans the stored rows, `visible_categories` and `stored_scope` return the
  stored ids, including categories archived or deleted since; read paths intersect that set with
  the household's live categories, so such a person sees nothing rather than everything. The
  scope API drops archived ids from its answer, and a PUT that repeats the visible scope logs
  no change because the no-op check compares against the live categories.
