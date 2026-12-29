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


Next number: 0020 (0018 and 0019 are also reserved).
