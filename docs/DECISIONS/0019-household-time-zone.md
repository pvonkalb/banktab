# 0019: Each household has its own time zone for "today" and "this month"

Date: 2026-12-29 · Status: accepted

## Problem
"Today" and the current month came from the server's clock (`dt.date.today()` in 20 places). On a UTC
server, a New York household's 11:30 pm entry on Dec 31 defaulted to January. An Auckland household saw
yesterday's date until about noon. Both happen at every month end, which is exactly when people close months.

## Decision
- `households.timezone` holds an IANA zone name such as `Pacific/Auckland`. It can be NULL.
- `app/clock.py` has the only `household_today(household)`. Every request path passes the household's date
  down. Core functions take an optional `today` and fall back to server time only for scripts.
- **NULL means the server's zone, and every existing household starts at NULL.** If an upgrade guessed a
  zone, it could move "today" for a household in the middle of a month, so open months and the Add form's
  date could change under people without warning. Keeping NULL means nothing moves. The owner chooses a
  zone in Settings → Household, and the change only affects "today" from then on.
- New households get the browser's zone at signup, from `Intl.DateTimeFormat().resolvedOptions().timeZone`.
  Settings also offers a "Use this device's zone" button.
- Zone names are checked against `zoneinfo.available_timezones()`, which works as an allow-list, with a
  64-character cap. A name is never passed to `ZoneInfo()` unless it is on that list, because a key is a
  file path under TZPATH (PEP 615 asks implementations to avoid path traversal). The list is built once per
  process, because the Python docs say it "may open a large number of files" and is "recalculated on every call".
- Only owners can change the zone (`PATCH /api/household` already uses `Depends(owner)`).
- Timestamps that are not "what day is it for the household" stay in UTC, or move to it:
  sessions, tokens, `fund_set_at`, `set_at`, SQLite `datetime('now')`, backup folder names (now ending in
  `Z`), and the client's debug log (`toISOString()`). Epoch timers (`time.time()`) have no time zone.
- Zone data comes from the system's zone database. I couldn't check here whether the `python:3.13-slim` image
  ships it: run `docker run --rm python:3.13-slim ls /usr/share/zoneinfo` to see. If a host has none, the list is
  empty, the picker only offers server time, and every household stays on server time. Adding the `tzdata` PyPI package would fix that. It's
  not added now, so there's no new dependency.

## Reversing it
Revert the branch. The `timezone` column can stay, because older code ignores it. To undo it for one
household without code changes: `UPDATE households SET timezone=NULL WHERE id=?`.
