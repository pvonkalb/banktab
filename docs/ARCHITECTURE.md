# Architecture

Banktab is a self-hosted envelope-budgeting app. It runs as **one Python process** (FastAPI), keeps each household's budget in **its own SQLite file**, and serves a **plain-JavaScript PWA** with no build step.

Code is cited by file and function name, not by line number, because line numbers go stale with every change. Run `python -m pytest -q tests/test_docs_links.py` to check that every file path and link here still exists.

## Diagram

```mermaid
flowchart LR
    subgraph Browser
        PWA["PWA: index.html + app.js<br/>(static/)"]
        SW["Service worker sw.js<br/>(app shell only)"]
        PWA --- SW
    end
    AI["AI app (MCP client)"]
    DISP["Display device"]

    subgraph Server["One FastAPI process (app/main.py)"]
        MW["security_headers middleware:<br/>body-size check, CSP and headers"]
        GZ["GZip middleware"]
        GATE["_route_gate: every route<br/>declares an action"]
        LOCK["_locked: global threading.Lock"]
        AUTH["current_user: session cookie<br/>+ X-Budget header on writes"]
        ROLE["allow(action): role check<br/>(app/roles.py)"]
        DB["db(): the user's own household"]
        MCP["/mcp (ai.py): read-only tools"]
        BK["Thread 'backups' (hourly check)"]
        PR["Thread 'prices-&lt;id&gt;' (on demand)"]
        MW --> GZ --> GATE --> LOCK --> AUTH --> ROLE --> DB
    end

    ACC[("data/accounts.db<br/>logins, sessions, keys")]
    HH[("data/households/&lt;id&gt;.db<br/>one budget per household")]
    BAK[("data/backups/")]
    DBG[("data/debug/&lt;id&gt;.jsonl<br/>debug recordings")]
    KEY[("data/device.key")]
    Y["Yahoo Finance"]
    M["SMTP server"]

    PWA -- "/api/*, cookie + X-Budget: 1" --> MW
    AI -- "POST /mcp, Bearer btai_ key" --> MCP
    DISP -- "GET /api/display/summary, Bearer key" --> MW
    ROLE --> ACC
    DB --> HH
    MCP --> HH
    ROLE --> DBG
    ROLE --> KEY
    BK --> ACC
    BK --> HH
    BK --> BAK
    PR --> HH
    PR -- "ticker symbols only" --> Y
    ROLE -- "verify, reset, invite links" --> M
```

## Components

| Component | What it is | Where |
|---|---|---|
| FastAPI app | Every route, the auth dependencies, headers, rate limits, the background threads | `app/main.py` |
| Budget rules | Months, envelopes, balances, closing a month, bills | `app/core.py` |
| Roles | The one permission map: who may do what, which actions need a password step-up | `app/roles.py`, [ADR 0021](DECISIONS/0021-household-roles.md) |
| Category scope | Which categories a Member or Viewer may see; `visible_scope` on every category-bearing route, SQL helpers and row checks | `app/roles.py`, `app/scope.py`, [ADR 0031](DECISIONS/0031-member-category-scope.md), [ADR 0033](DECISIONS/0033-member-scope-enforcement.md) |
| `accounts.db` | Households, users, sessions, tokens, 2FA, display and AI keys, debug sessions | `app/accounts_schema.sql`, `app/accounts.py` |
| Household DBs | One SQLite file per household, `households/<id>.db` | `app/schema.sql`, `household_path` in `app/accounts.py` |
| Static PWA | One HTML page and one ES module, `app.js` (about 6,300 lines), plus `money.js` (the strict money parser), `styles.css`, `theme.js` | `app/static/` |
| Service worker | Caches the app shell so it opens offline; never caches `/api/` | `app/static/sw.js`, [ADR 0006](DECISIONS/0006-service-worker-never-caches-api.md) |
| MCP connector | Nine read-only tools for an AI app, behind a per-person hashed key | `app/ai.py`; `mcp` and `_mcp_handle` in `app/main.py` |
| Cards, vaults | Card-reward estimates; investment vaults and price fetches | `app/cards.py`, `app/vaults.py` |
| Activity log | Append-only "who changed what" rows per household, capped and paged; every mutating household route records one row (same transaction for budget-file changes, right after the commit for accounts-file changes; ADR 0028); `GET /api/activity` (ADR 0025) and the Settings → Household screen for Owners and Partners (ADR 0029) | `app/activity.py`, `app/main.py`, `app/static/app.js` |
| 2FA | TOTP codes (RFC 6238) and recovery codes | `app/totp.py` |
| Clock | The household's "today" (`household_today`), zone checks, UTC stamps | `app/clock.py`, [ADR 0019](DECISIONS/0019-household-time-zone.md) |
| Debug recorder | A person can record one flow (screens, taps, API calls with secrets scrubbed) to help find a bug | "debug" section of `app/main.py` |
| Backups | A thread copies every DB into `data/backups/`; `tools/backup.py` does it by hand; `tools/offsite_backup.py` encrypts and uploads a copy | `_start_backups` in `app/main.py`, `backup_all` in `app/accounts.py` |
| Tools | Demo data, management, backups and the screenshot sweep | `tools/` |

## One request, start to finish

Take `POST /api/transactions` from the page.

1. **Browser.** `api()` in `app.js` sends the request with the session cookie and the header `X-Budget: 1`. Saves also carry an `Idempotency-Key`.
2. **`security_headers` middleware.** A write that sends `Transfer-Encoding` with no `Content-Length` gets 411, so a streamed body can't skip the size check. A write whose `Content-Length` is over `MAX_BODY` (3 MB) gets 413. After the route runs, it adds the CSP and the other security headers, HSTS when the request came over HTTPS, and `Cache-Control: no-store` on `/api/` and `/mcp` and `no-cache` on `/static/`.
3. **GZip middleware.** Sits inside `security_headers` and compresses replies over 1,000 bytes ([ADR 0015](DECISIONS/0015-gzip-in-the-app.md)).
4. **`_route_gate`** (an app-wide dependency). Every route must declare its permission with `Depends(allow(...))`; a route that declares none is refused with 403 before its code runs. `tests/test_roles.py` enumerates the routes so a new route without a declared action fails the build.
5. **`_locked`.** `acct()` depends on it, so every route that touches a database takes a process-wide `threading.Lock` first. One request runs at a time ([ADR 0007](DECISIONS/0007-single-process-global-lock.md)). Password hashing and price fetches run outside the lock for this reason.
6. **`current_user`.** Looks up the SHA-256 of the `budget_session` cookie in `sessions`. No cookie or an expired one gives 401. **Then the CSRF check:** any method other than GET or HEAD without `X-Budget: 1` gives 403 ([ADR 0005](DECISIONS/0005-custom-header-csrf-guard.md)).
7. **`allow(action)`**, the one permission check: reads the action the route declares and returns 403 with a plain message unless the user's role allows it (`app/roles.py`, [ADR 0021](DECISIONS/0021-household-roles.md)). The household has four roles: Owner, Partner, Member and Viewer. A category-bearing route also declares `Depends(visible_scope)`: `roles.visible_categories` decides the allowed category ids (None = all; an empty set sees nothing), intersected with the unarchived categories; `tests/test_member_scope_paths.py` walks `app.routes` so a new category-bearing route without it fails the build ([ADR 0033](DECISIONS/0033-member-scope-enforcement.md)).
8. **`db()`.** Returns the connection for the **user's own** household (`household_conn`). The household id comes from the session row, never from the request, so a route using `db()` can't reach another household's file. The first open in a calendar month also creates that month (`_roll_months`, [ADR 0016](DECISIONS/0016-month-rollover-outside-page-views.md)).
9. **The route** validates the body with Pydantic (money fields are `StrictInt` with a bound, ids are bounded, every string and list has a length limit; [ADR 0011](DECISIONS/0011-input-limits.md)), runs its SQL in one transaction, and returns JSON.
10. **Errors.** `core.BudgetError` and `accounts.AccountError` become a 400 with a plain-language message, `sqlite3.IntegrityError` a 409, and `OverflowError` a 422.

Auth routes (login, sign-up) use `acct()` only, since no session exists yet. `/mcp` takes the same lock inside `_mcp_locked` and authenticates with an AI key instead of a cookie.

### Where authentication and authorisation are enforced

| Kind of route | Check | Where |
|---|---|---|
| Signed-in `/api/*` routes (98 of the 113 `/api` routes) | Session cookie, then `X-Budget` on writes, then the route's declared action against the role map | `Depends(allow("<action>"))`, which depends on `current_user`; the map is `app/roles.py` |
| Public `/api` routes (15): login, login/2fa, sign-up, verify, forgot, reset/check, reset, join/invite, first-run, config, health, display summary, and the two retired CSV links | No session. Every state-changing one needs `X-Budget: 1` (`_require_header`); per-IP or per-user limits as listed in `SECURITY.md` | each route in `app/main.py`, `allow("public")` |
| Owner-only routes (2): `POST /api/household/transfer`, `POST /api/household/delete` | Owner role, plus the password again for the transfer | `allow("owner")` |
| Password step-up actions: change the email (`edit_account`, only when the email actually changes), create an AI key (`ai_key_create`), download a household backup (`household_backup`), download a CSV export (`export_all`, `tag_csv`), create an invite (`create_invite`), make someone a Partner (`set_role` when `role == "partner"`), hand over ownership (`transfer_owner`), and a Partner deleting a vault, card or tracker (`delete_vault`, `delete_card`, `delete_tag` through `_step_up_if_needed`) | Role and session checks above, plus the current password and a 2FA code when 2FA is on, sent in the JSON body. 403 if missing, 401 if wrong (the session stays), 409 if the role changed while the password was being checked, 429 after 5 wrong passwords or 10 wrong codes in 15 minutes, shared with every other password prompt | `_step_up` in `app/main.py`; `roles.needs_step_up` decides when a Partner needs it for a delete |
| Retired CSV links: `GET`/`HEAD` on `/api/export.csv` and `/api/tags/{id}/export.csv` | None; always 405 with `Allow: POST` and a plain message, never the file | `old_export_link`, `old_tag_export_link` |
| `/api/config`, `/api/health`, `/api/invite` | None (read-only or a one-time token, no secrets) | same |
| `/api/display/summary` | Bearer display key, 30 failures per 5 minutes per IP | `display_summary` |
| `/mcp` | Origin check, then a Bearer AI key, 20 bad keys per 5 minutes per IP, 60 calls a minute per key; takes the same global lock inside `_mcp_locked`; every tool filters by the key owner's category scope | `mcp`, `_mcp_handle`, `app/ai.py` |
| Static files and the page | None; fixed files from `app/static/` | `app.mount("/static", ...)`, `service_worker`, `manifest`, `spa` |

`SECURITY.md` describes what each role can do and why the step-up list is what it is.

## API reference

The live server keeps FastAPI's built-in documentation off: `FastAPI(docs_url=None, redoc_url=None, openapi_url=None)` in `app/main.py`. Nothing answers the schema over HTTP, so the app shell fallback (`spa`) returns 404 for `/docs`, `/redoc`, `/openapi.json` and `/docs/oauth2-redirect` (`DOCS_OFF` in `app/main.py`). The reference is a file in the repository instead:

- `docs/openapi.json` is generated from `app.openapi()` by `tools/openapi.py`. Do not edit it by hand.
- Regenerate after changing any route, model or summary: `.venv/bin/python tools/openapi.py`. To check without writing, run `.venv/bin/python tools/openapi.py --check` (exit code 1 and the command to run when the file is stale).
- The output is stable: sorted keys at every level, two-space indent, LF line endings, one trailing newline. It carries no server URL, no data folder and nothing from the environment (the tool reads only the route declarations).
- Every operation has a `summary` and one tag from `OPENAPI_TAGS` in `app/main.py`. Non-API routes (static files, the service-worker and manifest files, the app-shell fallback, the retired GET export links and the `POST /mcp` method hint) carry `include_in_schema=False` and a named reason in `tests/test_openapi_reference.py`.
- To read it, open `docs/openapi.json` in any OpenAPI viewer (Swagger Editor, Redocly, or an editor extension that previews OpenAPI 3.1). The file is never served by the app.

`tests/test_openapi_reference.py` fails when the committed file is stale, when an API route is missing from it, when an operation lacks a summary or a known tag, or when `/docs`, `/redoc` or `/openapi.json` stops answering 404.

## Background work

There is no job queue. Two kinds of daemon thread run inside the process:

- **`backups`**, started with the accounts database. It waits a minute after start-up, then checks once an hour. If the newest copy in `data/backups/` is more than 20 hours old, it copies every database with SQLite's online backup API (`accounts.backup_all`) and keeps `BUDGET_BACKUP_KEEP` days (14 by default; 0 turns it off). On every pass it also deletes debug recordings older than 7 days and old AI-call log rows. It takes the global lock for each step.
- **`prices-<household id>`**, started on demand when a vault page needs a price that is older than the cache time (`_refresh_prices_soon`). It opens its own connection, so the slow network call never holds the global lock. At most one runs per household. `BANKTAB_NO_PRICES=1` turns it off.

Month rollover is not a job: it happens when a household is first opened and on the first request after the month changes (step 8 above).

## Where import files are read

- **Bank and card statements** are read in the browser (`parseCSV` in `app.js`). The server never sees the file, only JSON rows, which Pydantic bounds (at most 5,000 rows per import list, 500 per batch add). So a malformed file fails in the page, not on the server.
- **Brokerage positions** files are read on the server (`parse_positions` in `app/vaults.py`, Python's `csv` module, 2 MB cap, at most 300 holdings). A file it can't read is refused with a message that says what columns it needs.

## Data model

Files in `BUDGET_DATA_DIR` (default `data/`):

| Path | What it holds |
|---|---|
| `accounts.db` (`app/accounts_schema.sql`) | `households`, `users`, `login_challenges`, `recovery_codes`, `sessions`, `display_keys`, `tokens`, `debug_sessions`, `ai_keys`, `ai_log`. Session tokens, one-time tokens, recovery codes and keys are stored as SHA-256 hashes; passwords as scrypt hashes. TOTP secrets are stored as they are (see `SECURITY.md`). |
| `households/<id>.db` (`app/schema.sql`) | `categories`, `months`, `month_budgets`, `transactions`, `bills`, `bill_skips`, `income`, `tags`, `transaction_tags`, `category_tags`, `category_tag_members`, `cards`, `card_rates`, `card_txns`, `vaults`, `vault_balances`, `vault_holdings`, `prices`, `request_log` (idempotency replies, kept 7 days), `activity_log` (append-only, trimmed to the newest 10,000 rows), plus a small copy of the members (`users`, `sessions`) so entries can say who added them (`sync_member` in `app/accounts.py`). |
| `backups/backup-<time>/` | Copies of all of the above. |
| `debug/<id>.jsonl` | Debug recordings, one per session, at most 5 MB each, deleted after 7 days, never backed up. |
| `device.key` | 32 random bytes that sign the known-device login cookie ([ADR 0012](DECISIONS/0012-known-device-login-cookie.md)). Created with mode 0600. |

Key ideas:

- **A category is an envelope.** Each month copies the category's default budget into `month_budgets`, so changing a default never rewrites a closed month.
- **A transaction has a kind**: `spend`, `add`, `move` (both halves share a `move_id`) or `record` (tracking only). Positive means money leaving an envelope.
- **Per month:** `left = budget + moved + added - spent`. **The bank** is that figure summed over every month up to the one shown (`month_summary` in `app/core.py` returns it as `bank_total`). A negative bank is allowed ([ADR 0008](DECISIONS/0008-rollover-bank-overspending.md)).
- **Closing a month** locks its entries and balances; months close oldest first (`close_month` in `app/core.py`).

### The money rule: integer cents

All money is stored as **integer cents** (every `*_cents` column in `app/schema.sql` is `INTEGER`). The API takes cents as `StrictInt` with a bound below 10^10. The browser turns what the user types into cents once, with the strict parser `parseMoneyEx` in `app/static/money.js`, which refuses ambiguous input (a lone decimal comma, trailing junk, non-ASCII digits) with a reason. Floats exist only in estimates and display (card rewards, price quotes, the AI search filter), never in stored budget amounts. Households can only use currencies with two decimal places ([ADR 0001](DECISIONS/0001-two-decimal-currencies.md), [ADR 0003](DECISIONS/0003-money-as-integer-cents.md)).

## Cross-cutting design

- **Schema upgrades** are forward-only and run when a database opens: `core.init_db` and the account migrations in `app/accounts.py` add missing tables and columns; role migration runs once (`PRAGMA user_version = 1`) and is idempotent.
- **SQLite settings** (`connect` in `app/core.py`): WAL, foreign keys on, 5 s busy timeout.
- **Caching.** `/api/` and `/mcp` replies are `no-store`. Static files, `/sw.js` and the page are `no-cache`, so a normal refresh gets the new app.
- **Content Security Policy** allows only same-origin scripts, styles, images (plus `data:` images) and connections, with `frame-ancestors 'none'`, `base-uri 'none'` and `form-action 'self'`. `app.js` builds the page with `textContent`, never `innerHTML`, so user text can't inject markup.
- **Client address.** Rate limits key on the address uvicorn reports. Uvicorn only believes `X-Forwarded-For` from the addresses in `FORWARDED_ALLOW_IPS` (the Dockerfile sets `127.0.0.1` and runs with `--proxy-headers`). IPv6 clients are grouped by /64 (`_ip`).

## Trade-offs

| Choice | Gain | Cost |
|---|---|---|
| One SQLite file per household | Strong isolation, trivial backup and delete | Many open connections; no cross-household queries |
| Global lock | No concurrency bugs on a shared connection | A slow request (a 5,000-row import) blocks everyone. Fine for a few households. Password hashing and price fetches run outside it for this reason |
| Threads in the process instead of a job queue | Nothing else to deploy | A backup or price fetch dies with the process; the next start picks it up |
| No build step | Nothing to install or audit; view-source works | One large `app.js`; no tree-shaking |
| Network-first service worker | Updates show at once | A weak connection waits on the network before the cache is tried |

Known security gaps in these areas are listed in `SECURITY.md`.
