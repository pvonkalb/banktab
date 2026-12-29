# 0017: No new `(date)` or `(category_id, ym)` index on transactions

Date: 2026-12-26 · Status: accepted

## Evidence
A probe script inflates a 10-year demo copy to 64,832 transactions,
traces the 13 statements of `GET /api/state`, prints `EXPLAIN QUERY PLAN`, and times 40
requests per step (median ms, two rounds):

| Step | ms | Plan for the month-summary join on `transactions` |
|---|---|---|
| as shipped | 80.6 / 74.7 | `SEARCH t USING INDEX ix_tx_month (ym=? AND category_id=?)` |
| `ANALYZE` only | 58.7 / 59.0 | same |
| + `(date)` | 58.0 / 62.9 | same: no `/api/state` query filters on `date` |
| + `(category_id, ym)` | 54.9 / 67.9 | swaps to the new index, within noise |

No query scans `transactions`. The existing `ix_tx_month(ym, category_id)` already serves every
lookup, and the bill query also searches on `ix_tx_month (ym=?)`. The gain came from planner
statistics, not from either new index.

## Decision
Add neither index. Each one costs space and slows down every insert for no measured gain.
Follow-up idea (not done here, because it writes `sqlite_stat1`): run `PRAGMA optimize` when a
household database is opened.

## Sources
- https://www.sqlite.org/eqp.html (read 2026-12-26): SCAN means a full scan, SEARCH means a
  subset of rows; the output format is for debugging and isn't stable.
- https://www.sqlite.org/optoverview.html#autoindex: automatic indexes are built when no
  permanent index fits (the `cur`/`prv` CTE lookups above).
