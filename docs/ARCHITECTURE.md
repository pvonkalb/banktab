# Architecture

Banktab is a self-hosted envelope-budgeting app. It runs as **one Python process** (FastAPI), keeps each household's budget in **its own SQLite file**, and serves a **plain-JavaScript PWA** with no build step.

Line numbers below are for the commit this document was written against. Run `python -m pytest -q tests/test_docs_links.py` to check that every file path and link here still exists.

## Diagram

```mermaid
flowchart LR
    subgraph Browser
        PWA["PWA: index.html + app.js<br/>(static/)"]
        SW["Service worker sw.js<br/>(app shell only)"]
        PWA --- SW
    end
    AI["AI app (Claude, etc.)"]

    subgraph Server["One FastAPI process (app/main.py)"]
        MW["Middleware: size limit,<br/>security headers"]
        LOCK["_locked: global threading.Lock"]
        AUTH["current_user: session cookie<br/>+ X-Budget header"]
        DB["db(): household connection"]
        MCP["/mcp (ai.py): read-only"]
        BK["Backup thread (daily)"]
        MW --> LOCK --> AUTH --> DB
    end

    ACC[("data/accounts.db<br/>logins, sessions, keys")]
    HH[("data/households/&lt;id&gt;.db<br/>one budget per household")]
    BAK[("data/backups/")]

    PWA -- "/api/*, cookie + X-Budget: 1" --> MW
    AI -- "/mcp, Bearer key" --> MCP
    AUTH --> ACC
    DB --> HH
    MCP --> HH
    BK --> ACC
    BK --> HH
    BK --> BAK
```

## Components

| Component | What it is | Where |
|---|---|---|
| FastAPI app | Every route, the auth dependencies, headers, limits, the backup thread | `app/main.py` |
| Budget rules | Months, envelopes, balances, closing a month, bills | `app/core.py` |
| `accounts.db` | Households, users, sessions, tokens, 2FA, API and AI keys | `app/accounts_schema.sql`, `app/accounts.py` |
| Household DBs | One SQLite file per household, `households/<id>.db` | `app/schema.sql`, `app/accounts.py:47` |
| Static PWA | One HTML page and one ES module, `app.js` (5,855 lines), plus `styles.css`, `theme.js` | `app/static/` |
| Service worker | Caches the app shell so it opens offline; never caches `/api/` | `app/static/sw.js` |
| MCP connector | Read-only tools for an AI app, behind a per-person hashed key | `app/ai.py`, routes at `app/main.py:2552-2580` |
| Cards, vaults | Card-reward estimates; investment vaults and price fetches | `app/cards.py`, `app/vaults.py` |
| 2FA | TOTP codes | `app/totp.py` |
| Backups | A daily thread copies every DB into `data/backups/`; `tools/backup.py` does it by hand | `app/main.py:115-138`, `app/accounts.py:77` |
| Tools | Demo data, management, backup and offsite copy | `tools/` |

## One request, start to finish

Take `POST /api/transactions` from the page.

1. **Browser.** `app.js` sends the request with the cookie and the header `X-Budget: 1` (`app/static/app.js:242`). Saves also carry an `Idempotency-Key`.
2. **Middleware** (`app/main.py:262`). A write that sends `Transfer-Encoding` with no `Content-Length` gets 411, so a streamed body can't skip the size check (`app/main.py:265-269`). A write whose `Content-Length` is over `MAX_BODY` gets 413. A write with neither header is let through to the route. After the route runs, it adds the CSP and the other security headers, and `Cache-Control: no-store` on `/api/` and `/mcp`.
3. **`_locked`** (`app/main.py:75`). `acct()` depends on it, so every route that needs a login takes a process-wide `threading.Lock` first. One request runs at a time. See [ADR 0007](DECISIONS/0007-single-process-global-lock.md).
4. **`acct()`** (`app/main.py:81`). Opens `accounts.db` on first use.
5. **`current_user`** (`app/main.py:188`). Looks up the session cookie's SHA-256 in `sessions`. No cookie or an expired one gives 401. **Then the CSRF check:** any method other than GET or HEAD without `X-Budget: 1` gives 403 (`app/main.py:196-198`). See [ADR 0005](DECISIONS/0005-custom-header-csrf-guard.md).
6. **`owner`** (`app/main.py:202`), for owner-only routes, checks the role.
7. **`db()`** (`app/main.py:208`). Returns the connection for the **user's own** household (`household_conn`, `app/main.py:141`). The household id comes from the session row, never from the request, so a route using `db()` cannot reach another household's file.
8. **The route** validates the body with Pydantic (money fields are `StrictInt`), runs its SQL in one transaction, and returns JSON.
9. **Errors.** `core.BudgetError` becomes a 400 with a plain-language message; `sqlite3.IntegrityError` is caught as a safety net (`app/main.py:298`).

Auth routes (login, sign-up) use `acct()` only, since no session exists yet. `/mcp` takes the same lock inside `_mcp_locked` (`app/main.py:2572`) and authenticates with an AI key instead of a cookie.

## Data model

Two kinds of database:

- **`accounts.db`** (`app/accounts_schema.sql`): `households`, `users`, `login_challenges`, `recovery_codes`, `sessions`, `display_keys`, `tokens`, `debug_sessions`, `ai_keys`, `ai_log`. Passwords, session hashes and key hashes live only here.
- **`households/<id>.db`** (`app/schema.sql`), one per household: `categories`, `months`, `month_budgets`, `transactions`, `bills`, `bill_skips`, `income`, `tags`, `transaction_tags`, `category_tags`, `category_tag_members`, `cards`, `card_rates`, `card_txns`, `vaults`, `vault_balances`, `vault_holdings`, `prices`, `request_log`, plus a small copy of the members (`users`, `sessions`) so entries can say who added them (`app/accounts.py:138`).

Key ideas:

- **A category is an envelope.** Each month copies the category's default budget into `month_budgets`, so changing a default never rewrites a closed month (`app/schema.sql:44-52`).
- **A transaction has a kind**: `spend`, `add`, `move` (both halves share a `move_id`) or `record` (tracking only) (`app/schema.sql:53-70`). Positive means money leaving an envelope.
- **Per month:** `left = budget + moved + added - spent`. **The bank** is that figure summed over every month up to the one shown (`app/core.py:471-477`; `bank_total` at `app/core.py:546`). A negative bank is allowed. See [ADR 0008](DECISIONS/0008-rollover-bank-overspending.md).
- **Closing a month** locks its entries and balances; months close oldest first (`app/core.py:332-340`).

### The money rule: integer cents

All money is stored as **integer cents** (`app/schema.sql:1`, every `*_cents` column is `INTEGER`). The API takes cents as `StrictInt` with a bound (for example `app/main.py:715`). The browser turns what the user types into cents once, in `parseMoney` (`app/static/app.js:180`), and turns cents back into text for display. Floats exist only in estimates and display (card rewards, price quotes, the AI search filter), never in stored budget amounts. A code-health review found no float path that stores a wrong amount. See [ADR 0003](DECISIONS/0003-money-as-integer-cents.md).

## Cross-cutting design

- **Schema upgrades** are forward-only and run when a household opens: `core.init_db` (`app/core.py:63`) adds missing columns. Backups use SQLite's online backup API via `accounts.backup_all`.
- **SQLite settings** (`app/core.py:27-34`): WAL, foreign keys on, 5 s busy timeout.
- **Static files** are served with `Cache-Control: no-cache`, so a normal refresh gets the new app (`app/main.py:289`). `/sw.js` is served the same way (`app/main.py:2851-2853`).
- **Content Security Policy** allows only same-origin scripts and styles (`app/main.py:272-275`). `app.js` builds the page with `textContent`, not `innerHTML`, so user text cannot inject markup (`app/static/app.js:2`).

## Trade-offs

| Choice | Gain | Cost |
|---|---|---|
| One SQLite file per household | Strong isolation, trivial backup and delete | Many open connections; no cross-household queries |
| Global lock | No concurrency bugs on a shared connection | A slow request (a 3 MB CSV export) blocks everyone. Fine for a few households |
| No build step | Nothing to install or audit; view-source works | One 400 KB file, uncompressed today; no tree-shaking |
| Network-first service worker | Updates show at once | A weak connection waits on the network before the cache is tried |

Known gaps in these areas are tracked as issues.
