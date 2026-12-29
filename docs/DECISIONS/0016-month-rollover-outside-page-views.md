# 0016: Month rollover happens once per month, not on every page view

Date: 2026-12-26 · Status: accepted

## Context
`GET /api/state` opened a write transaction (`BEGIN IMMEDIATE`) on every page view to run
`ensure_months`. That breaks the rule that a read never writes, and it costs three statements
per view.

## Decision
`main._roll_months` runs from `household_conn`. It creates this month (and any skipped ones)
when a household's database is first opened, then again only after the calendar month has
changed. A small in-memory cache, keyed by household and connection, remembers which month is
already done. `GET /api/state` itself is now read-only.

- Rollover behaves as before. The first request in a new month, from any endpoint, creates the
  month before the handler runs. Tested with a frozen clock: Dec 31 → Jan 1, Feb 28 → 29 and
  Feb 29 → Mar 1 2028, and an app left idle for two months.
- Two tabs at midnight: requests are serialised by the global lock (decision 0007), and the
  inserts are `INSERT OR IGNORE`, so the month is created once. Tested with two clients.
- A restored or reopened database gets a new connection object, so it is checked again.
  `close_household` also clears the cache entry.

## Alternatives
- A background timer at midnight. Rejected: a server that was asleep or restarted would show
  last month until the timer fired.
- Only at startup. Rejected: a server running across a month end would never roll over.

## How to reverse
Put `with core.tx(conn): core.ensure_months(conn)` back at the top of `state()`, and drop the
`_roll_months` call in `household_conn`.
