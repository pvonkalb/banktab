# 0018: CSV export asks for the password again

Date: 2026-12-27 · Status: accepted

## Context
The first step-up work added "enter your password again" (plus a 2FA code when 2FA is on) for the email change, AI keys,
the backup, invites and making someone an owner. It left the CSV export open, on the grounds that a
session can already read entries month by month. On 2026-12-27 the decision was that the export must be
gated too. It hands over the whole history in one request (every entry, its notes and who entered it),
which is the same risk as the backup.

## Decision
- `POST /api/export.csv` and `POST /api/tags/{id}/export.csv` (with `year` in the body) call the same
  `_step_up` as the backup, with the same rate-limit buckets. Every member can export with their own password.
- The old `GET` URLs answer **405** with `Allow: POST` and a plain message. They never send the file.
- The UI reuses the existing `stepUpBox`. The file is saved through a short-lived `blob:` link, so it is
  never in a page URL, the debug log or the service-worker cache. Responses are sent with `no-store`.
- A wrong password answers **401**, not 403. The original request said 403, but the step-up contract is 403 = nothing
  sent, 401 = wrong, 429 = too many tries, and the client (`api()` with `stepUp`, and the box's error
  handling) depends on it. Keeping one contract for every prompt matters more.
- A malformed `year` is refused with 422 before the password is checked. It reveals nothing.

- `year` must be four ASCII digits (`^[0-9]{4}$`). `\d` also matches Arabic-Indic, Persian and full-width
  digits, which crashed the `Content-Disposition` header with a 500. They now get 422.

## What it does not stop (known gap)
The step-up stops the **one-request file**, not reading. A stolen session can still read a whole tracker in one
request (`GET /api/transactions?tag_id=…` has no row limit, and includes notes and who entered each entry), and
every search returns up to 2,000 entries. Those are the app's own screens. Gating them would put a password
prompt on every page, so they stay open. The real fix for a stolen session is an idle timeout and a device
list. `tests/test_csv_step_up.py::test_tracker_rows_without_step_up` pins the gap, so whoever closes it must
update this record and SECURITY.md. Open question: is this enough until an idle timeout and a device list exist?
Recommendation: yes.

## Consequences
Exporting takes one extra step. Spreadsheet users who bookmarked the old link get a message telling
them to use the button.

## How to reverse
Turn the two routes back into `GET`s without `_step_up`, remove `old_export_link`, and put back the
`<a href>` buttons in `app.js` (Settings → Account and the tracker page). Then bump the cache versions.
