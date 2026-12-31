# Decision records

One short record per real decision, in [Michael Nygard's format](https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions) (Title, Status, Context, Decision, Consequences). Records are not rewritten when things change: a new record supersedes the old one.

| No. | Title | Status |
|---|---|---|
| [0001](0001-two-decimal-currencies.md) | Strict money input, and only two-decimal currencies | Accepted |
| [0002](0002-sqlite-file-per-household.md) | One SQLite file per household | Accepted |
| [0003](0003-money-as-integer-cents.md) | Money as integer cents | Accepted |
| [0004](0004-vanilla-js-no-build-step.md) | Plain JavaScript, no build step | Accepted |
| [0005](0005-custom-header-csrf-guard.md) | Custom-header CSRF guard | Accepted |
| [0006](0006-service-worker-never-caches-api.md) | The service worker never caches `/api/` | Accepted |
| [0007](0007-single-process-global-lock.md) | One process, one global lock | Accepted |
| [0008](0008-rollover-bank-overspending.md) | Rollover bank: overspending carries forward | Accepted |
| [0009](0009-no-hold-for-next-month-yet.md) | No "hold income for next month" while income is a planned monthly figure | Proposed |
| [0010](0010-irregular-costs-step-in-setup.md) | Ask about irregular costs during setup | Proposed |
| [0011](0011-input-limits.md) | Input limits at the edge (ids, lengths, months, dates, email) | Accepted |
| [0012](0012-known-device-login-cookie.md) | Known-device cookie and IPv6 /64 buckets for login limits | Accepted |
| 0013, 0014 | Reserved for decisions still in review. Don't reuse these numbers. | Reserved |
| [0015](0015-gzip-in-the-app.md) | Compress responses in the app (GZipMiddleware) | Accepted |
| [0016](0016-month-rollover-outside-page-views.md) | Month rollover happens once per month, not on every page view | Accepted |
| [0017](0017-no-new-transaction-indexes.md) | No new `(date)` or `(category_id, ym)` index on transactions | Accepted |
| [0018](0018-csv-export-step-up.md) | CSV export asks for the password again | Accepted |
| [0019](0019-household-time-zone.md) | Each household has its own time zone for "today" and "this month" | Accepted |
| [0020](0020-coverage-floor.md) | Coverage baseline lives in TESTING.md and a last-collected test enforces it | Accepted |
| [0021](0021-household-roles.md) | Household roles (Owner, Partner, Member, Viewer) | Accepted |
| [0023](0023-show-password-toggle.md) | Show-password button: the name changes, with no `aria-pressed` | Accepted |
| [0024](0024-activity-log.md) | Household activity log in each household's own database, append-only and capped | Accepted |
| [0025](0025-activity-log-api.md) | Activity log API: cursor paging, fixed action keys, Owner and Partner only | Accepted |
| [0026](0026-one-line-names.md) | Display names and household names are stored on one line | Accepted |
| [0027](0027-scrypt-cost-in-the-hash-line.md) | The scrypt cost is stored in each password hash so tests can hash cheaply | Accepted |
| [0028](0028-activity-log-writes.md) | Activity log write path: one plain-words row per household change, in the same transaction | Accepted |
| [0029](0029-activity-log-screen.md) | Activity log screen in Settings → Household: one cursor-paged list, roles hidden | Accepted |
| [0030](0030-api-reference-file.md) | The API reference is a generated file; the live docs URLs stay off | Accepted |
| [0031](0031-member-category-scope.md) | Member category scope: stored with the membership, one helper, API first | Accepted |
| [0032](0032-private-file-modes.md) | Private data folder: umask 077 and a 0700/0600 chmod walk at startup | Accepted |
| [0033](0033-member-scope-enforcement.md) | Member category scope: one dependency filters every category-bearing route | Accepted |

Next number: 0034.
