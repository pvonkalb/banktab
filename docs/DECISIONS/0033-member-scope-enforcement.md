# 0033: Member category scope — one dependency filters every category-bearing route

Date: 2026-12-31 · Status: accepted

## Context
Decision 0031 stored a Member or Viewer's category scope in `accounts.db` and added
`roles.visible_categories()` as the one answer to "which categories?". This finishes the job:
every read and write path in the API, the AI connector and search must filter by that answer, and
a route that forgets must fail the build.

## Decision
- **One dependency, declared on every category-bearing route.** `main.visible_scope` depends on
  the signed-in user and both databases and returns `scope.resolve(...)`: `None` for every
  category, or the stored ids that still exist and are not archived. `roles.visible_categories`
  is still the only place that decides the stored answer. The dependency reads the scope afresh
  on every request, so narrowing someone's categories applies to their next request without a
  restart or a stale cache. `tests/test_member_scope_paths.py` walks `app.routes` like the roles
  gate: every route is either in the hand-written table of routes that declare the dependency or
  in the table of routes with no household category data (with the reason).
- **Filtering helpers in `app/scope.py`.** `condition(column, visible)` returns a SQL condition
  (`1` for all, `0` for the empty scope, an `IN` list otherwise), `literal()` is the same for a
  SELECT list, and `sees()` checks one row. Core readers (`month_summary`, `bank_history`,
  `report_rows`, `top_places`, `budget_vs_actual`, `bills_due`) take an optional `visible` set
  and pass it into SQL; routes never compute a category set themselves.
- **What a limited person sees.** Categories, the month summary and its totals (the sum of their
  visible categories only), entries, search, reports and top places, budget check, bills (a bill
  with no category is hidden), vaults linked to a hidden category, emergency-fund transfers and
  its estimate, tracker totals, side-rail category tags, suggestions, frequent categories, the
  member scope list, CSV exports and every AI connector tool. Income lines stay household-level
  because income has no category; Left to assign is that income minus the visible categories'
  budgets, so it is the scoped person's figure. Every category total is visible-only. Display
  keys stay household keys and are not scoped; the AI connector uses the key owner's scope.
- **What is hidden.** Entries in a hidden category look missing: by id they answer `404` on every
  route that takes one (including the other half of a move and the `move_other` name), and a
  tracking-only record has no category, so a scoped person does not see or touch records either.
  Asking for a hidden category id on search (`?category_id=` or `/api/history/{id}`) answers
  `404`, not an empty list and not `403`. A move's stored description names both categories, so
  for a scoped person the hidden half's name is replaced by "another category" in the list, the
  AI connector and CSV exports, and text search matches that visible-only description.
  Searching a hidden category's exact name therefore returns nothing.
- **What a limited Member may write.** Spending, batch rows, imports and bill logging must use a
  category in their scope; anything else, including a nonexistent id or a record, answers `403`
  `You can only use the categories you were given.` and writes nothing. Patching or deleting a
  hidden entry answers `404`. Moves, budgets and management routes also check the scope, so the
  rule holds if a scoped person ever holds those roles; Owners and Partners always see all.
- **Archiving and deleting.** Archiving a category deletes its `member_scope` rows for the
  household; deleting it leaves the row dormant, and the effective scope always intersects with
  the live, unarchived categories. Unarchiving or adding a category never adds it to a scope.
- **Two tabs.** Because the dependency reads the scope per request and every write holds the
  existing global lock, an Owner narrowing a scope while a Member is on the month view changes
  the very next response, with no 500.

## Alternatives considered
- **Filtering inside each route.** Easy to miss a path and easy to drift; the route-walking test
  would only prove that something was declared. The shared condition helpers keep the SQL
  identical everywhere.
- **A scope-aware connection wrapper.** Would hide the filtering, but rewriting SQL for every
  query is fragile; explicit `visible` parameters are reviewable.
- **Showing hidden entries as "someone else's"**. Leaks the category name, amount and count; the
  agreed rule is that a hidden category does not exist for that person (404).

## Consequences
- A stored scope is now enforced on every screen and API. The Settings → Household control and
  the calm empty state follow in the next change.
- `app/core.py` readers gained an optional `visible` argument (default `None`, so existing
  callers and tests are unchanged).
- `tests/test_member_scope_paths.py` walks every route and every GET answer as a scoped Member,
  checks hidden ids answer 404, checks the 403 message on writes, proves totals equal the sum of
  the visible categories with a Hypothesis property, covers the AI connector and search, and
  runs the two-tab scope change.
- The committed OpenAPI reference file (docs/openapi.json) includes the two scope routes; the
  branch was rebased onto the OpenAPI reference change and `tools/openapi.py --check` passes.
