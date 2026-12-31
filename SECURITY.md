# Security policy

Banktab holds people's financial records, so security reports are very welcome.

## Reporting a vulnerability

Please **don't open a public issue**. Use GitHub's private reporting instead:
**Security → Report a vulnerability** on this repository. Include what you found, how to
reproduce it, and what an attacker could do with it.

You'll get a reply within a week. Once a fix is released you're welcome to be credited in the
release notes.

## Supported versions

Only the latest release gets security fixes. Self-hosters should update regularly:

```sh
git pull && docker compose up -d --build
```

## Password again for sensitive actions

Some actions need the current password again, plus a two-step code when two-step login is on, even
with a valid session: changing the account email (`PATCH /api/account`, only when the email
actually changes), creating an AI key (`POST /api/ai-keys`), downloading a household backup
(`POST /api/household/backup`), downloading a CSV export (`POST /api/export.csv` and
`POST /api/tags/{id}/export.csv`), creating an invite link (`POST /api/household/invites`), making
someone a Partner (`PATCH /api/household/members/{id}` with `role: partner`), handing over ownership
(`POST /api/household/transfer`), and — for a Partner only — deleting a vault, card or tracker
(`DELETE /api/vaults/{id}`, `/api/cards/{id}`, `/api/tags/{id}`).
Why: a stolen session cookie must not be enough to take over the account (change email, then reset
the password) or to take a permanent read key or the whole database. Invites and granting Partner
are gated because otherwise the cookie could invite itself, join with a password it chose, be made
Partner or Owner, and then pass every other prompt with its own password. Lowering a role, removing
a Member or Viewer, cancelling an invite, revoking an AI key (`DELETE /api/ai-keys/{id}`), and the
Owner deleting a vault, card or tracker only take power away, so they need no password. Answers: 403
nothing was sent, 401 wrong password or code, 409 your role changed while the password was being
checked (refresh and try again), 429 too many tries (the same limit as the other password checks:
5 per 15 minutes for the password, 10 for codes). Codes can't be replayed. The old backup `GET`
link is gone, so no password or token can end up in a URL or log. A change of email also emails the
old address (no link in it). Idle timeout and a device list are still to do.

CSV export is gated for the Owner and Partners: `POST /api/export.csv` (every entry) and
`POST /api/tags/{id}/export.csv` (one tracker, optional `year` in the body) both call the same
`_step_up` as the backup, with the same answers and the same shared rate limit. Why: the export
hands over the whole history (notes and who entered what) in one request, which is the same risk as
the backup. The old `GET` links answer 405 with a plain message ("Downloads now ask for your
password first") and never the file. The CSV is sent with `Cache-Control: no-store`, the browser
saves it through a short-lived `blob:` link (never a page URL), the debug log never sees the
request (it doesn't go through `api()`), and the service worker never caches `/api/` or non-GET
requests. To reverse it: turn the two routes back into GETs without `_step_up` and put the
`<a href>` buttons back.

**What this does not stop (known gap).** The step-up stops the **one-request file**, not reading.
A stolen session can still read a whole tracker in one request (`GET /api/transactions?tag_id=…` returns every
row of that tracker, with notes and who entered each one), and every search returns up to 2,000 entries, so a
handful of searches can list most of a household's history. Those are the screens the app itself uses, so they
stay open: gating them would mean a password prompt on every page. The real fix for a stolen session is an
idle timeout and a device list. `tests/test_csv_step_up.py::test_tracker_rows_without_step_up` pins this gap,
so closing it has to update this paragraph too.

## Household roles

A household has four roles. The server checks the role on every route through one permission map
(`app/roles.py`); hiding a button is not a control.

| Action | Owner | Partner | Member | Viewer |
|---|---|---|---|---|
| See budget and balances | yes | yes | yes | yes |
| Add or edit spending | yes | yes | only entries they created | no |
| Move money between categories | yes | yes | no | no |
| Edit categories and bills, close a month | yes | yes | no | no |
| Delete vaults, cards or trackers | yes | yes, with password step-up | no | no |
| Download the household backup | yes, with step-up | yes, with step-up | no | no |
| CSV export, creating AI keys | yes, with step-up | yes, with step-up | no | no |
| Invite people, change roles | yes | yes, only to Member or Viewer | no | no |
| Remove the Owner, delete the household, transfer ownership | yes | no | no | no |
| See the activity log | yes | yes | no | no |

How it is enforced:
- Every route declares one action with `Depends(allow("<action>"))`. An app-wide dependency refuses
  any route that declares none (default deny), and `tests/test_roles.py` enumerates the routes from
  the router so a new route without a row in its expected table fails the build.
- A refusal is `403` with a plain JSON message ("Your role (Viewer) can't move money between
  categories. Ask the household Owner."), never a 500 or a silent no-op.
- "Only entries they created": each entry records its author (`entered_by`). A Member can edit or
  delete only rows whose author is them, and never a move. Old rows with no recorded author are
  credited to the household Owner.
- A Partner can grant only Member or Viewer, and cannot change or remove the Owner or another
  Partner. Ownership moves only through the atomic `POST /api/household/transfer` (Owner password
  required), which makes the old Owner a Partner and the chosen person the Owner in one transaction.
  A partial unique index (`ux_one_owner`) guarantees exactly one Owner per household. If the role
  changes while the password is being checked (for example, two tabs handing over ownership at
  once), the answer is 409 "Your role changed just now. Refresh and try again." — never a wrong
  password message.
- An invite is a ceiling: the role it gives is the stored role narrowed to what whoever made it
  can still grant. If that person was removed or lowered before the invite is accepted, the new
  person gets the most the inviter may still give without exceeding the invite, or Viewer when the
  inviter can grant nothing, so a Viewer invite never joins as more than a Viewer. Invites from
  before roles existed have no stored role and still join as Member. The pending-invite list shows
  the role the link will actually give.
- The activity log (`GET /api/activity`) needs the `log` action: Owner and Partner only. Members
  and Viewers get `403` with a plain message; a logged-out request or a display key (not a
  session) gets `401`. The route reads only the session's own household database, is read-only
  (GET), sends `Cache-Control: no-store`, and refuses bad ids, limits and unknown action filters
  with `422` (decision 0025; `tests/test_activity_api.py`).
- Every mutating household route records one activity row through `app/activity.py` (decision
  0028; `tests/test_activity_writes.py`). Budget-file changes and their rows share one transaction;
  accounts-file changes (household settings, emergency fund, invites, roles, member removal,
  ownership transfer) write the accounts file first and add the row right after that commit, with
  the whole request holding the lock. Refused, rolled-back, no-op and replayed-idempotent requests
  record nothing; read-only POSTs, personal account settings and sign-in/sign-up are not logged.
  Summaries hold names, categories and formatted amounts only — never a password, token or email,
  and never HTML. A route missing from the write-path table fails `tests/test_activity_writes.py`.
- The screen in Settings → Household is rendered only when the permission map includes `log`,
  and shows stored actor names and summaries as text only (`tests/browser/test_activity_ui.py`).
- Revoking an AI key only takes access away, so unlike creating one it needs no password; Members
  and Viewers cannot manage keys at all.
- Demoting someone to Member or Viewer deletes their AI keys in the same transaction; the MCP
  connector refuses a key whose person can no longer hold one. Display keys are not a role: they
  stay read-only and unchanged.
- Migration: opening `accounts.db` widens `users.role`'s CHECK constraint to the four roles and
  turns every existing `member` into `partner`, so nobody loses abilities they had. It runs once
  (`PRAGMA user_version = 1`) and is idempotent. Changing a role takes effect on the person's next
  request because every request reads the role from the database.
- Category scope (decisions 0031 and 0033): `PUT /api/household/members/{id}/scope` (action
  `invite`: Owner, or Partner for Member/Viewer) limits a Member or Viewer to chosen categories,
  stored in `accounts.db` (`users.scoped` and `member_scope`). Owner and Partner rows have no
  scope and always see every category; role changes — including handing over ownership, which
  resets both people — clear a stored scope. Category ids are checked against
  the household's own category list (unknown, archived and other-household ids are `400`), at
  most 500 ids, duplicates deduplicated, wrong types `422`; unknown or other-household members
  are `404`. `GET` (action `view`) returns the same shape to anyone in the household, with deleted
  or archived categories dropped and the answer intersected with the caller's own visible
  categories when the caller is scoped, so a limited Member or Viewer never learns a hidden
  category id. Changes log one `household.scope` row.
  - `roles.visible_categories` is the single answer to "which categories?"; `app/scope.py`
    applies it to SQL and row checks, and the `visible_scope` dependency declared on every
    category-bearing route reads it afresh on each request. `tests/test_member_scope_paths.py`
    walks `app.routes` and fails if a new category-bearing route forgets the dependency, like the
    roles gate.
  - A limited person's reads are filtered everywhere: categories, month summary and totals (the
    sum of their visible categories only), entries, search, reports, bills (a bill with no
    category is hidden), vaults linked to a hidden category, emergency-fund transfers and
    estimate, tracker totals, category tags, the Add form's suggestions, CSV exports and the AI
    connector tools. A tracking-only record has no category and is hidden from them. Display
    keys are household keys, not people, and stay household-wide; an AI key uses the scope of the
    person who owns it.
  - Hidden data looks absent, not forbidden: a hidden category, entry, bill or vault id answers
    `404` on every route that takes one (including a move whose other half is hidden, and the
    other-half name in search). A write into a hidden category (entry, batch, import, bill log,
    or a patch that changes the category) answers `403` "You can only use the categories you
    were given." and writes nothing.
  - Archiving a category removes it from every scope; unarchiving or adding a category never adds
    it to a scope. A scope with no categories sees nothing, not everything. The Settings →
    Household control follows in the next change.

## Scope

In scope: the app in this repository (`app/`, `tools/`, the Dockerfile and Compose file).

Out of scope (short version; the full list is under "Threat model"): how a particular server is deployed (reverse proxy, TLS, host OS), denial of
service by flooding, and anything needing access to the server's data folder, which by
design holds every household's data.

## Proxy headers and login throttling

- `FORWARDED_ALLOW_IPS` (default `127.0.0.1`) lists the only addresses whose `X-Forwarded-For`
  is believed. Any other client's header is ignored, so it can't be used to dodge the per-IP
  limits (ASVS 2.2.1 anti-automation, 13.2 / 14.5 trusted-header handling). Set it to your
  proxy's address; `*` is only safe when nothing but the proxy can reach port 8000.
- IPv6 clients are limited per /64, not per address, because one home connection can usually
  choose any address in its /64. IPv4-mapped addresses count as the IPv4 address.
- Login is also limited globally: 30 failed logins in a minute, across all accounts and
  addresses, return 429 to logins from new browsers. This stops password spraying from rotating
  IPs. A browser that has logged in to that account before holds a signed known-device cookie
  (`budget_device`, ADR [0012](docs/DECISIONS/0012-known-device-login-cookie.md)) and skips the
  global and per-account limits; it gets its own 10 per 15 minutes instead. The cookie is
  HttpOnly, SameSite=Strict, Secure on HTTPS, sent only to `/api/login`, and lasts 180 days.
  Trade-off: **for as long as an attacker keeps the flood going**, nobody can log in from a new
  browser (a new phone, cleared cookies, a private window). It clears within a minute after the
  flood stops. Existing sessions and known devices are not affected.
- Passwords are hashed (scrypt, n=2**15, r=8, p=1) outside the global request lock, so
  wrong-password floods can't stall the rest of the app. Attempts are counted before hashing and
  refunded on success. Attempts for the same IP and username (and a user's password confirms)
  run one at a time, so a double-click on Log in after a few typos isn't refused. Each saved hash
  records the cost it was made with (`scrypt$n$r$p$salt$hash`); hashes saved before that
  (`scrypt$salt$hash`) are checked as n=2**15, r=8, p=1. Production parameters are module
  constants, not environment variables; only the test suite lowers the cost, through a fixture
  (ADR [0027](docs/DECISIONS/0027-scrypt-cost-in-the-hash-line.md)). New passwords may not
  contain a NUL character, because scrypt ignores trailing NUL bytes and `passphrase\0` would then
  unlock the same account as `passphrase`; hashes saved before this rule still verify unchanged.
- The known-device cookie's key is `<data>/device.key` (mode 0600). Changing the password
  forgets every device; deleting the key file forgets all devices for everyone.

## Input validation

Every request is checked before it reaches the database (see `docs/DECISIONS/0011-input-limits.md`):

- Time zone names (`PATCH /api/household`, signup) must be on this server's `zoneinfo.available_timezones()`
  list, at most 64 characters. That list is an allow-list, so path tricks such as `../../etc/passwd` never reach
  `ZoneInfo()`, which reads a file named after the key. Entries on that list that aren't places
  (`localtime`, `Factory`, `posixrules`, `posix/…`, `right/…`) are refused too. The PATCH needs the manage permission (Owner or Partner). Signup drops a bad zone instead of failing. (ADR 0019)
- Ids in paths, queries and bodies must be from 1 to 2^63 - 1, the range SQLite can store.
  Anything else is a 422, never a 500.
- Every text field and list has a length limit. A unit test fails if a new field has none.
- Display names and household names are stored on one line everywhere they are saved (API, sign-up,
  management CLI, legacy migration): line breaks and tabs become one space and other control
  characters and unpaired surrogates are dropped. Unpaired surrogates in JSON are cleaned before
  validation, and validation error details strip them too, so they cannot turn a 422 into a 500.
  Email headers are cleaned again when sending, so a name can neither break an invite email nor
  inject a header (`Bcc:`). Old saved names with a newline still send. (ADR 0026)
- Months are `YYYY-MM` in ASCII digits and dates are `YYYY-MM-DD`, both with years 1970 to 2099.
- Download file names are ASCII-folded, with a UTF-8 `filename*` (RFC 6266 and RFC 8187). Dots,
  slashes, quotes, control and zero-width characters are removed.
- Threat: one household member could store text that breaks a shared page (a very long group
  name), or crash an endpoint for everyone. The limits above close those paths. Text is always
  shown as text (the DOM is built without `innerHTML`).

## Hardening checklist for self-hosters

- Set `FORWARDED_ALLOW_IPS` to your reverse proxy's address (never `*` if port 8000 is reachable).
- Serve it over HTTPS only (Cloudflare Tunnel, Caddy or `tailscale serve`); never expose port 8000.
- Set `BUDGET_BASE_URL` before turning on email.
- Leave `BUDGET_SIGNUP=closed` unless you mean to host strangers; invites work either way.
- Copy `<data>/backups` somewhere off the server. `tools/offsite_backup.py` does this encrypted and verified (see the README, "Off-site backups").
- The server makes one outbound call besides email and off-site backup: vault prices from Yahoo Finance (`app/vaults.py`). It sends ticker symbols only, never budget data. Set `BANKTAB_NO_PRICES=1` to turn it off.
- Run `pip-audit -r requirements.txt` (CI does this on every push) and rebuild when it reports anything.

## Reset-link check

- **Endpoint:** `POST /api/reset/check {token}` tells the reset page whether a link still works, so
  nobody types a new password for a dead link. It **peeks** at the token (`accounts.peek_token`) and
  never marks it used.
- **Threats and controls:**
  - *Token guessing:* tokens are 256-bit random values (`secrets.token_urlsafe(32)`), stored only as
    SHA-256, and live for 1 hour. The check is also rate limited, at 30 per 15 minutes per IP.
  - *Account discovery:* the answer is only `{"ok": true|false}`, with no email, name or expiry.
  - *Token in logs:* it's a POST body, not a query string, and the path is in `_PRIVATE_PATHS`
    (prefix `/api/reset`), so debug logs never record the body.
  - *CSRF:* it needs the `X-Budget` header like every other write ([ADR 0005](docs/DECISIONS/0005-custom-header-csrf-guard.md)).
    It changes nothing, but the guard keeps every auth route the same.
- **Show password:** the box goes back to `type=password` before every submit and on a back/forward
  cache restore, so browsers don't save it or bring it back as plain text. `spellcheck=false` keeps a
  shown password away from cloud spell checkers.
- **Not-found note:** the address is shown with `textContent` inside `<code>`, never as HTML. The
  browser tests open `#/<img src=x onerror=alert(1)>` and `#/"><script>` and check that nothing runs.

## Money input (data integrity)

- **Threat:** a typed or imported amount saved as a different amount from what was meant (decimal comma read as thousands, trailing junk dropped, non-ASCII digits, huge numbers). This is an integrity risk, not only a usability one.
- **Control:** one strict parser in the browser (`app/static/money.js`) and the same rule in the server's search (`app/main.py`, ASCII digits only). Ambiguous input is refused with a reason. Amounts sent to the API are integers (`StrictInt`) with a cap below 10**10 cents, so the server never parses money text for writes.
- **Currency:** `PATCH /api/household` refuses currencies whose ISO 4217 minor unit isn't 2, so stored cents can't be mis-scaled. Existing households are warned, not rewritten.
- Messages are shown with `textContent`; the typed text is never put into HTML.

---

# Threat model

Method: **STRIDE** (Spoofing, Tampering, Repudiation, Information disclosure, Denial of service,
Elevation of privilege; Microsoft, "The STRIDE Threat Model") applied to each trust boundary, with
the control list checked against **OWASP ASVS 4.0.3 level 2** (table at the end). Evidence
comes from a security review in December 2026 (`SEC-NNN` ids below), which tested a running copy,
and from a second read of every claim against the code as of 2026-12-31. "Open" means the gap
is known and not fixed yet. "Fixed" means a later change closed it; the tests named prove it.
Last reviewed: 2026-12-31 (household roles, the activity log API, and the password
step-up for sensitive actions and CSV export). Not built yet, so not claimed here: re-authentication
before CSV import, an idle timeout, and a device list.

## What Banktab is, in security terms

One Python process. A SQLite file per household plus one `accounts.db`, all in `BUDGET_DATA_DIR`.
Browser talks JSON to `/api`; AI apps talk to `/mcp`. No third-party scripts in the browser.
Every request takes one global lock (SEC-020).

## Assets

| Asset | Where it lives | Why it matters |
|---|---|---|
| Household money data (transactions, budgets, vault balances, notes) | `households/*.db`, local backups, off-site backups | The product. Private by nature. |
| Household activity log (actor id and display name at the time, action key, plain-words summary, category id) | `households/*.db`, local backups, off-site backups; read through `GET /api/activity` and shown in Settings → Household by Owners and Partners only, as text | Who changed what in the household. Capped at 10,000 rows per household; never passwords, tokens or emails. |
| Credentials: password hashes (scrypt), session tokens, reset/verify/invite tokens | `accounts.db` (tokens stored hashed) | Account takeover. |
| TOTP secrets and recovery codes | `accounts.db`, copied into local backups | Bypass of 2FA. Secrets are plaintext today (SEC-013). |
| Backups | `<data>/backups` (plain), off-site (`age`-encrypted) | A copy of everything. |
| AI keys (`btai_…`) | Hashed in `accounts.db`; shown once | Permanent read-everything access over `/mcp`. |
| SMTP password, `BUDGET_*` settings | Environment | Send mail as the server. |
| Known-device key | `<data>/device.key` (mode 0600) | Forging a known-device cookie skips the login throttles (still needs the password). |
| Debug recordings | `<data>/debug/<id>.jsonl`, 7 days, not in backups | What one person tapped and what each save sent: budget data. Secrets are scrubbed on both sides (`_scrub` in `app/main.py`). |
| Disk space | The data directory | Every household shares it; full disk means failed writes and backups for all. |

## Actors

The first six rows are the ones the threat table is built around; the rest are supporting actors.

| Actor | Trust | Can | Main threats |
|---|---|---|---|
| Signed-out attacker (internet) | None | Reach whatever the proxy exposes: the 15 public `/api` routes (login, sign-up if open, forgot password, join/invite links, health, config, the reset-link check, and the two retired CSV `GET` links that only answer 405), static files, display-key and `/mcp` endpoints. | T1, T4, T5, T6, T21, T26, T28 |
| Household person with a lower role | Trusted for their household only | Four roles: Owner, Partner, Member, Viewer (`app/roles.py`). A Viewer reads only; a Member adds spending and changes only entries they added; a Partner runs the budget but deletes and exports with the password again and can grant only Member or Viewer; an Owner can do everything. | T24, T25, T22, T30, T31, T32, T33, T34 |
| Someone holding a stolen session | Whatever the victim had, minus the step-up actions | Uses a copied `budget_session` cookie from another browser until it expires (90 days) or the victim ends it. Can read every screen its role can see, but can't change the email, create an AI key, download a backup or CSV export, create an invite, grant Partner or hand over ownership without the victim's password (and 2FA code when on); a Partner's stolen session also can't delete a vault, card or tracker. | T2, T3, T29, T33 |
| A malicious CSV or import file | None (it is data) | Arrives through a member's upload: bank statements, card statements, positions. Can be huge, malformed, or carry formula or script text. | T12, T10, T7, T36 |
| Prompt injection through the AI connection | None (it is data) | Text someone stored (a payee, a note) reaches an AI app through the read-only `/mcp` tools and tries to steer it. Banktab itself runs no AI model, so the risk is to the AI app and its user. | T27 |
| Household owner | Trusted for their household | Partners' powers plus transfer ownership, delete household. | Out of scope against their own household |
| Server operator | Fully trusted | Reads every household by design. | Out of scope |
| Other local user / container on the host | None | Can read files only where the OS permissions allow: the data folder is private (0700/0600, SEC-012 fixed). | T15, T16 |
| Reverse proxy | Trusted for client IP and HTTPS only | Sets `X-Forwarded-For` and `X-Forwarded-Proto`. Only the addresses in `FORWARDED_ALLOW_IPS` are trusted (Docker default `127.0.0.1`; SEC-001, fixed). | T28 |
| AI client (an app holding an AI key) | Trusted to read one household; its text input is not trusted | Calls nine read-only tools (`TOOLS` in `app/ai.py`). Output may carry other people's text (SEC-011). | T26, T27 |

## Trust boundaries and entry points

```mermaid
flowchart LR
  B[Browser] -- HTTPS --> P[Reverse proxy / tunnel]
  A[AI client] -- "HTTPS + Bearer btai_" --> P
  D[Display device] -- "HTTPS + Bearer key" --> P
  P -- "HTTP, X-Forwarded-*" --> S[Banktab process]
  S --> DB[(SQLite files + backups)]
  S -- SMTP --> M[Mail server]
  S -- "HTTPS, ticker symbols" --> Y[Yahoo Finance]
  H[Host tool: offsite_backup.py] -- reads --> DB
  H -- "age-encrypted" --> O[Off-site storage via rclone]
  I[CSV files] -. "uploaded by a member" .-> S
```

| # | Entry point | Authentication | Notes |
|---|---|---|---|
| 1 | Web UI and `/api/*` (113 routes: 15 public, listed in rows 2a, 2b and 4; 98 need a session) | Cookie `budget_session` (HttpOnly, SameSite=Strict, Secure on HTTPS, 90 days), plus `X-Budget: 1` on every write | Every route declares one action (`allow("<action>")`); a route that declares none is refused by `_route_gate`. See V4 below. |
| 2a | Public, rate-limited: `POST /api/login` (5 fails/15 min per IP+name, 30/15 min per IP, 20/h per account), `POST /api/login/2fa` (10 tries/15 min per user, not per IP), `POST /api/signup` (5/h per IP), `POST /api/join` (10/h per IP, shared with sign-up), `POST /api/forgot` (5/h per IP), `POST /api/first-run` (10/h per IP) | None | A forged `X-Forwarded-For` no longer gets around the per-IP limits (SEC-001, fixed; `tests/test_proxy.py`). IPv6 is limited per /64. A global throttle (30 failed logins a minute) also applies, and a browser that logged in before is never locked out by it (decision 0012). |
| 2b | Public, **not** rate-limited: `POST /api/verify`, `POST /api/reset`, `GET /api/invite` (each needs a one-time token from `secrets.token_urlsafe(32)`, 256 bits, stored hashed, so guessing is not practical); `GET /api/config`, `GET /api/health` (read-only, no secrets); `GET`/`HEAD` on the retired `/api/export.csv` and `/api/tags/{id}/export.csv` links (always 405 with a short message, never data). Also public: `POST /api/reset/check` (sniffs a reset token without using it; 30 tries/15 min per IP) | None. Every public write in 2a and 2b (login, login/2fa, first-run, sign-up, verify, forgot, reset/check, reset, join) also needs `X-Budget: 1` (`_require_header`), so a cross-site form can't log a victim in to an attacker's account. | No limit is needed for guessing a 256-bit token; the cost of a flood is covered by T21. |
| 2c | Public static files: `/static/*`, `/sw.js`, `/manifest.webmanifest`, and the `/{path:path}` fallback that returns `index.html` for any non-`/api/` path | None, not rate-limited | Fixed files from `app/static/`; Starlette's `StaticFiles` rejects paths outside its directory, and the fallback ignores the path. |
| 3 | `/mcp` | Bearer AI key; 20 bad keys/5 min per IP, 60 calls/min per key | Read-only tools. |
| 4 | `/api/display/summary` | Bearer display key | 30 failures/5 min per IP. |
| 5 | CSV import (`/api/import/*`, `/api/cards/import`, positions import) | Signed-in session with the right role: bank imports need `spend` (Owner, Partner, Member); card and positions imports need `manage` (Owner, Partner) | Bank and card statements are parsed in the browser (`parseCSV` in `app/static/app.js`), and the server gets JSON rows checked by Pydantic: at most 5,000 rows per import list and 500 per batch add. Brokerage positions files are parsed on the server (`parse_positions` in `app/vaults.py`, 2 MB cap, 300 holdings, Python's `csv` module, readable error on a bad file). All of it is inside the 3 MB body cap. The cost of a big import under the global lock is SEC-020. |
| 5b | Debug recorder (`/api/debug*`) | Any signed-in role (`self` action); each person sees only their own recordings | Writes `<data>/debug/<id>.jsonl` (5 MB per file, 256 KB per batch, 7 days). At most one active recording per person and three per household, and ten starts per person per hour (SEC-025, fixed; T30). |
| 6 | Outbound: Yahoo Finance | n/a | Ticker symbols only. `BANKTAB_NO_PRICES=1` turns it off. |
| 7 | Outbound: SMTP | Server's SMTP login | Sends links and notices; without SMTP the whole email goes to the log (SEC-016). |
| 8 | Off-site backup (`tools/offsite_backup.py`, host side) | `age` public key; rclone remote | Encrypted before upload, verified after. |
| 9 | Files in the data directory | OS permissions | 0700 folders and 0600 files on Linux and macOS: `umask 077` plus a startup `chmod` walk (`core.private_files`, `tests/test_file_modes.py`); existing loose installs are tightened at startup. On Windows the folder's ACLs are relied on. |

## Threats (STRIDE)

"Control" is what exists today. "Gap" is the SEC id that tracks what is missing.

| ID | STRIDE | Threat | Control today | Gap |
|---|---|---|---|---|
| T1 | S | Outsider guesses or sprays passwords | scrypt hashing; 5 fails/15 min per IP+name, 20/h per account; global failed-login throttle; 2FA per-user limits; weak-password check | The weak list has 13 words (SEC-006). Forged `X-Forwarded-For` fixed (SEC-001) |
| T2 | S | Stolen session cookie used elsewhere | HttpOnly, SameSite=Strict, Secure; a new token on every login; only its SHA-256 is stored; password change, password reset and 2FA enable end other sessions; "sign out others"; the password again (plus 2FA code) for the step-up actions (`_step_up`) | 90-day fixed life, no idle timeout, no device list (SEC-018) |
| T3 | S | Account takeover by changing the email, then Forgot password | Changing the email needs the current password (plus 2FA code when on); verify link to the new address; a notice to the old address, without a link | None open (SEC-004 fixed; `test_SEC_changing_email_needs_the_password`, `test_email_change_notifies_the_old_address_without_a_link`) |
| T4 | S | Guess the first-run setup code on a fresh install | 8 hex digits; 10 wrong tries/h per IP | None open (SEC-001 fixed) |
| T5 | S | Find which emails have accounts | Forgot password answers the same for all emails | Sign-up/join answer differently (SEC-015) |
| T6 | T | Cross-site request forgery | `SameSite=Strict` cookie and a required custom header `X-Budget` on every write (tested: 403 without) | None found |
| T7 | T | XSS: stored text (payee, notes, names, activity summaries and actor names) runs as script | No `innerHTML` anywhere; DOM built with `createElement` and text nodes; strict CSP (no inline script or style, `frame-ancestors 'none'`, `base-uri 'none'`); payloads tested as plain text, including the activity log screen (`tests/browser/test_activity_ui.py`) | None found |
| T8 | T | SQL injection | Parameterised queries throughout; tested with `' OR 1=1--` | None found |
| T9 | T | Path traversal via file names | Backups and exports use fixed names from the server; tested with `../../etc/passwd` | None found |
| T10 | T | CSV formula injection (`=cmd…`) in exports | Export cells are neutralised (tested) | None found |
| T11 | T | A retried write is swallowed or replayed wrongly | `Idempotency-Key` support | Key not bound to the request body (SEC-014) |
| T12 | T | Bad input corrupts data or breaks pages (huge ints, huge strings, `12,50` read as 1250) | Pydantic models; 3 MB body cap; strict money input; bounded ids, strings and lists; strict months, dates and email | None open (SEC-002, SEC-007, SEC-008, SEC-022 fixed; `tests/test_money_input.py`, `tests/test_input_hardening.py`) |
| T13 | R | A member denies an action, a Member or Viewer reads the audit log, or a change goes unrecorded | Entries record who added them; each household database has an append-only `activity_log` table (actor id and display name at the time, action key, plain-words summary, optional category id), trimmed to the newest 10,000 rows; every mutating household route records one row (budget-file changes and their rows share one transaction; accounts-file changes write the accounts file first and add the row right after that commit, with the whole request holding the lock; refused, rolled-back, no-op and replayed requests record nothing); `GET /api/activity` reads it (cursor paged, filtered) for Owners and Partners only, from the session household only, with `no-store`, and `403` for Members and Viewers (`tests/test_activity_writes.py`, `tests/test_activity_api.py`, `tests/test_roles.py`); the Settings → Household screen renders only with the `log` action and shows stored actor names and summaries as text (`tests/browser/test_activity_ui.py`) | No screen gap left: the screen is built in Settings → Household for Owners and Partners. Sign-in, sign-up and personal account changes are not household activity and are not logged; the app's automatic month opening is not recorded as a person's change |
| T14 | I | One household reads another's data | One SQLite file per household, chosen from the session; tested with two households (no IDOR) | None found |
| T15 | I | Another local user or container reads database files | `umask 077` and a startup `chmod` walk (0700 folders, 0600 files, symlinks skipped; `core.private_files`); container runs as a non-root user and creates `/data` with mode 0700 | None on Linux and macOS; on Windows the folder's ACLs are relied on (SEC-012 fixed; `tests/test_file_modes.py`) |
| T16 | I | Leaked local backup exposes TOTP secrets | Off-site copies are `age`-encrypted | Secrets plaintext in DB and local backups (SEC-013) |
| T17 | I | One-time links and tokens read from logs | Tokens are stored hashed; links expire (reset 1 h, verify 48 h, invite 7 d) | Links appear in the log without SMTP and in access logs (SEC-016) |
| T18 | I | Browser sends data to third parties | CSP has no third-party sources; no analytics | None found |
| T19 | I | Server sends budget data to Yahoo | Only ticker symbols; can be switched off | None; documented here and in the README |
| T20 | I | A password-confirm action leaks via error text | Uniform messages on login and forgot | See T5 |
| T21 | D | Flood or slow the server | Body cap; per-IP limits on the login, sign-up, join, forgot and first-run routes (rows 2a and 2b list which public routes have no limit); one lock keeps the DB consistent | Out of scope as volumetric flooding; cost per request is SEC-020; `scrypt` now runs outside the lock (SEC-001, fixed) |
| T22 | D | A member makes the Bank page unusable (31,000 px-wide group name) | Length limits on every name (group names 40 characters); layout tests with hostile data | None open (SEC-008 fixed) |
| T23 | D | Bad input returns a 500 and a traceback | Generic error handler; bounded input models | None open (SEC-007, SEC-009 fixed; `tests/test_input_hardening.py`) |
| T24 | E | A Member or Viewer calls a route their role can't use | One permission map (`app/roles.py`); every route declares its action; default-deny gate; 403 with a plain message; parametrised route × role matrix in `tests/test_roles.py` | None found |
| T25 | E | A Partner escalates: grants Partner or Owner, demotes or removes the Owner or another Partner; an invite outlives its inviter's power | Only the Owner may grant Partner or hand over ownership (step-up); ownership moves only by atomic transfer; Partner can grant only Member/Viewer and manage only Members/Viewers; an invite is narrowed to what its inviter can still grant (a Viewer invite never joins as more than Viewer, legacy no-role invites still join as Member); a role change during a password check answers 409; tested | None found |
| T26 | E | A web page attacks `/mcp` (DNS rebinding) | Needs a Bearer key a page doesn't have; Origin check | Origin compared with the `Host` header (SEC-010) |
| T27 | E | Prompt injection through stored text returned to an AI client | Tools are read-only; one instruction sentence | Text not marked as untrusted (SEC-011) |
| T28 | E | Forged `X-Forwarded-Proto` or IP | Only `FORWARDED_ALLOW_IPS` may set them (Docker default `127.0.0.1`) | None open (SEC-001 fixed; `tests/test_proxy.py`) |
| T29 | I | Stolen session cookie downloads the whole history (every entry, notes, who entered it) as one CSV | `POST` only, Owner or Partner, password again plus 2FA code when on (`_step_up`, shared 5/15 min limit); old `GET` links answer 405, never the file; `no-store`; saved via `blob:`, never in a URL, log or service-worker cache | The step-up stops the one-request file, not reading: the same cookie can still read a whole tracker in one request (`GET /api/transactions?tag_id=`) and up to 2,000 entries per search, so a few searches list most of the history. Screen APIs stay open on purpose (gating them breaks the app). An idle timeout and a device list are the fix; `test_tracker_rows_without_step_up` pins the gap |
| T30 | D | One member fills the shared disk with debug recordings | Each file stops at 5 MB; each batch at 256 KB; at most one active recording per person and three per household, and ten starts per person per hour; files expire after 7 days. A stopped, deleted, full or expired recording frees its place (`ended_at` or `ends_at`), slots are counted from the database so a restart leaves none, and an orphaned row expires at most four hours after it starts (`tests/test_debug_limits.py`, `tests/test_debug.py`) | None open (SEC-025, found in review, fixed) |
| T31 | E | A Member changes or deletes an entry someone else added (by id or by guessing ids) | Entries record `entered_by`; Member edits only rows they added and never a move; old unattributed rows belong to the Owner; tested | None found |
| T32 | E | A demoted person keeps read access through an old AI key | Demotion to Member/Viewer deletes their AI keys in the same transaction; MCP refuses keys whose person can't hold one; tested | None found |
| T33 | E | A stolen session cookie deletes vaults/cards/trackers or exports as a Partner/Owner | Partner deletes and all CSV/backup exports ask for the password again (401 wrong, 403 missing); same rate limit as other prompts | Stolen session still reads everything its role can see (see above) |
| T34 | T | A role is left half-changed (two Owners, or nobody an Owner) | `ux_one_owner` partial unique index; transfer updates both roles in one transaction; migration picks the earliest owner and makes the rest Partners; tested | None found |
| T35 | I | A debug recording keeps a password or code, or another member reads it | Secrets scrubbed in the browser and again on the server; login, sign-up, reset, join, password and 2FA requests never recorded; only the person who started a recording can list or read it; deleted after 7 days; never in backups (`tests/test_debug.py`: `test_debug_scrubs_secrets`, `test_debug_sessions_are_private`) | None found |
| T36 | D | A huge or malformed import file stalls the app | 3 MB body cap; 5,000 rows per import list; a positions file over 2 MB or without a known header is refused with a readable message; a malformed statement only ever reaches the server as bounded JSON rows | Cost of one big import under the global lock (SEC-020) |

UI-only findings with no security impact, so no threat row: SEC-017 (horizontal scroll at 320 px, fixed) and SEC-023 (a console error when logged out). With these, every id from SEC-001 to SEC-025 is accounted for.

## Household roles in practice

The permission table in [Household roles](README.md#household-roles) is the source of truth and is enforced
on every route. `tests/test_roles.py` holds a hand-written copy of the table and checks every route
for every role, the display key and a logged-out request; the browser tests check that the screens
hide or disable controls a role can't use. See
[decision 0021](docs/DECISIONS/0021-household-roles.md) for the reasoning and how to reverse the
migration.

## Out of scope

- A hostile server operator or anyone with the data directory: they can read everything by design.
- Volumetric denial of service and the TLS/proxy configuration of a given deployment.
- Malware on a member's device, and a member who shares their own password.
- Yahoo Finance, the mail server, and the off-site storage provider's own security.
- A hostile owner of one household against other households (separate files; no cross-household API).

## ASVS 4.0.3 level 2 checklist

Version: OWASP ASVS **4.0.3** (October 2021). ASVS 5.0.0 (May 2025) is now the current release and
renumbers most requirements; moving this table to 5.0 ids is future work. Ids below are 4.0.3 ids.

Status: **Met** (code read and, where named, tested), **Partial** (some of it), **Not met**,
**N/A** (with the reason). Evidence is a function in `app/` or a test in `tests/`. This covers the
level 2 requirements that apply to Banktab in seven chapters; the other chapters are summarised
after it.

### V2 Authentication

| Req | Status | Evidence |
|---|---|---|
| 2.1.1 Passwords at least 12 characters | Not met | `check_new_password` in `app/accounts.py` asks for 10. |
| 2.1.2 Passwords of 64+ characters allowed | Met | Password fields allow 200 characters (`Field(max_length=200)` in `app/main.py`). |
| 2.1.7 Refuse breached or common passwords | Partial | A 13-word weak list only (SEC-006). |
| 2.1.9 No composition rules | Met | `check_new_password` checks length, the weak list and at least four distinct characters. |
| 2.2.1 Anti-automation | Met | Per IP+name, per IP, per account and global login limits; 2FA tries per user. `tests/test_proxy.py`, `test_wrong_password_and_throttle`. |
| 2.2.3 Notify after changes to credentials | Met | A new email address must be verified, the old address gets a notice without a link (`edit_account`; `test_email_change_notifies_the_old_address_without_a_link`), and changing the email requires the password again. |
| 2.4.1 Passwords stored with a slow salted KDF | Met | scrypt, N=2^15, r=8, p=1, 16-byte salt; the cost is stored in each hash line (`hash_password`, `verify_password`; `tests/test_password_hashing.py`). |
| 2.5.2 No secret questions or hints | Met | None exist. |
| 2.5.4 No default or shared accounts | Met | The first owner needs a one-time setup code (`test_first_run_needs_setup_code`). |
| 2.5.6 Secure password recovery | Met | One-time 256-bit token, stored hashed, 1 hour; a reset doesn't skip 2FA. `test_password_reset`, `test_reset_link_does_not_skip_two_step`. |
| 2.5.7 Losing 2FA doesn't weaken it | Met | Recovery codes are one-time; turning 2FA off needs the password and a code (`test_turn_off_and_new_codes_need_password_and_code`). |
| 2.8.1 / 2.8.3 Time-based one-time codes, approved algorithm | Met | RFC 6238 TOTP (`app/totp.py`, `test_totp_rfc6238_vectors`). |
| 2.8.4 A code works only once | Met | `totp_last_step` refuses a reused step. |
| 2.10.4 No secrets in source | Met | SMTP and other settings come from the environment; `.env.example` holds placeholders; secret scan clean. |

### V3 Session management

| Req | Status | Evidence |
|---|---|---|
| 3.1.1 Token never in the URL | Met | Cookie only (`_start_session`). |
| 3.2.1 New token at login | Met | `_start_session` makes a fresh `secrets.token_urlsafe(32)` each time. |
| 3.2.2 At least 64 bits of entropy | Met | 256 bits. |
| 3.2.3 Stored in a cookie with safe attributes | Met | See 3.4.x. Only the SHA-256 of the token is stored on the server. |
| 3.3.1 Logout ends the session on the server | Met | `logout` deletes the token's row. |
| 3.3.2 Re-authentication within 12 hours or 30 minutes idle | Not met | Sessions last 90 days with no idle timeout (SEC-018). |
| 3.3.3 Option to end other sessions after a password change | Met | Password change, reset and turning on 2FA end other sessions; "sign out others" exists. `test_change_password`. |
| 3.3.4 See and end active sessions | Partial | "Sign out others" exists; there is no list of devices (SEC-018). |
| 3.4.1 / 3.4.2 / 3.4.3 Secure, HttpOnly, SameSite | Met | `budget_session` and `budget_device` both set all three (Secure on HTTPS). `test_secure_cookie_over_https`. |
| 3.4.4 `__Host-` prefix | Not met | SEC-021. |
| 3.4.5 Most precise cookie path | Partial | The known-device cookie is limited to `/api/login`; the session cookie uses `/`, which is right while Banktab owns its whole host name. |
| 3.5.2 Session tokens, not static secrets | Partial | Browsers use sessions. AI and display keys are static Bearer keys by design: hashed, shown once, revocable (`test_keys_api`). |
| 3.7.1 Re-authenticate before sensitive actions | Partial | The password is needed to change the password, manage 2FA and delete the household. `_step_up` asks for the password, plus a 2FA code when on, before changing the email, creating an AI key, downloading a backup or a CSV export, creating an invite, making someone a Partner and handing over ownership, and (`_step_up_if_needed`) before a Partner deletes a vault, card or tracker (403 none sent, 401 wrong, 409 role changed while checking, 429 after 5 wrong passwords or 10 wrong codes in 15 minutes, shared with the other prompts). `tests/test_step_up.py`, `tests/test_csv_step_up.py`, `tests/test_roles.py`. Still not asked for: CSV import; and reading every screen stays open to a session (T29). |

### V4 Access control

| Req | Status | Evidence |
|---|---|---|
| 4.1.1 Enforced on the server | Met | `current_user`, `allow(action)`, `_route_gate`, `db` and `household_conn` in `app/main.py`; `test_requires_login`, `tests/test_roles.py`. |
| 4.1.2 Users can't change their own attributes | Met | The household comes from the session, never from the request. |
| 4.1.3 Least privilege | Met | Four roles (Owner, Partner, Member, Viewer) in `app/roles.py`, enforced on every route by `allow(action)` and the default-deny `_route_gate`; Members change only entries they added; grants, ownership transfer, exports, account changes and Partner deletes need the password again. `tests/test_roles.py`. No admin MFA requirement (4.3.1). |
| 4.1.5 Fails closed | Met | A missing or expired session is a 401 before the handler runs; a route with no declared action is 403. |
| 4.2.1 No IDOR | Met | One database per household; ids only resolve inside it. `test_households_are_isolated`, `test_households_and_people_are_separate`. |
| 4.2.2 CSRF protection | Met | SameSite=Strict plus `X-Budget: 1` on every write. `test_writes_need_custom_header`. |
| 4.3.1 Admin functions use MFA | Partial | 2FA is available to every account but not required for owners. |
| 4.3.2 No directory listing | Met | Static files are served by name only; the SPA fallback ignores the path. |

### V5 Validation, sanitisation and encoding

| Req | Status | Evidence |
|---|---|---|
| 5.1.3 All input validated | Met | Pydantic models with bounds on every field; `test_every_string_list_and_id_in_the_api_models_is_bounded`, `test_ten_thousand_characters_are_refused_in_every_text_field`. |
| 5.1.4 Strongly typed structured data | Met | `StrictInt` cents, bounded ids, `YYYY-MM` months, dates 1970-2099. `test_out_of_range_body_ids_are_422`, `test_api_refuses_foreign_digit_months_and_far_dates`, `tests/test_money_input.py`. |
| 5.1.5 Redirects only to allowed places | N/A | The server never redirects to a URL from input. |
| 5.2.4 No `eval` or dynamic code | Met | None in `app/static/`. |
| 5.3.1 / 5.3.3 Output encoded for its context; XSS | Met | DOM built with text nodes, no `innerHTML`; CSP has no inline script. `test_hostile_and_international_text_is_stored_as_text`. |
| 5.3.4 Parameterised SQL | Met | Every query uses `?` placeholders. |
| Extra (no 4.0.3 id): formula injection in CSV exports | Met | Export cells starting with `= + - @` are neutralised. |
| 5.5.3 No unsafe deserialisation | Met | JSON only, into Pydantic models. |
| Extra: file names in downloads | Met | ASCII fold plus `filename*`; `tests/test_qa_r09_filenames.py`, `test_export_filename_keeps_the_script_and_folds_accents`. |

### V8 Data protection

| Req | Status | Evidence |
|---|---|---|
| 8.1.1 Sensitive data not cached by servers | Met | `Cache-Control: no-store` on `/api` and `/mcp` (`security_headers`). `test_security_headers_and_spa`. |
| 8.2.1 Anti-caching headers | Met | As 8.1.1; the service worker never caches `/api`. |
| 8.2.2 Browser storage holds no sensitive data | Partial | Unsaved "Add several" drafts are kept in `localStorage` and removed on Log out (`forgetDrafts`). Other keys are view settings. |
| 8.2.3 Data cleared after the session | Partial | As 8.2.2. |
| 8.3.1 Sensitive data not in query strings | Partial | Reset, verify and invite links carry one-time tokens in the URL, so they reach access logs (SEC-016). |
| 8.3.4 Sensitive data identified, with a policy | Met | The assets table above. |
| 8.1.6 Backups stored securely (level 3, listed because backups hold everything) | Partial | Off-site copies are `age`-encrypted (`tests/test_offsite.py`); local backups are private files in 0700 folders (SEC-012 fixed; `tests/test_file_modes.py`). Open: SEC-013 (TOTP secrets are plaintext). |

### V13 API and web service

| Req | Status | Evidence |
|---|---|---|
| 13.1.1 One encoding and parser | Met | JSON everywhere. |
| 13.1.3 No secrets in API URLs | Met | Keys go in the `Authorization` header. |
| 13.1.4 Authorisation per resource | Met | As V4. |
| 13.2.1 Safe methods don't change data | Met | Writes are POST, PATCH and DELETE; a GET only reads (and may delete expired debug files). |
| 13.2.2 Schema validation | Met | Pydantic. `test_misuse_gets_clear_errors_not_crashes`, `test_bad_arguments_get_clear_errors`. |
| 13.2.3 CSRF on RESTful routes | Met | As 4.2.2. |
| 13.2.5 Content-Type checked | Partial | Bodies must parse as JSON for the model; the `Content-Type` header itself is not tested. |
| Extra: message size limits | Met | 3 MB body cap and 411 without a length; 64 KB on `/mcp`. |
| MCP endpoint | Partial | Read-only tools (`test_every_tool_is_read_only`), rate limits (`test_rate_limits`). Origin compared with the Host header (SEC-010); returned text not marked as untrusted (SEC-011). |
| 13.4 GraphQL | N/A | None. |

### V14 Configuration

| Req | Status | Evidence |
|---|---|---|
| 14.2.1 Components up to date | Met | Pinned `requirements.txt`; `pip-audit` in CI. |
| 14.2.3 No third-party CDN | Met | Everything is served from `app/static/`. |
| 14.2.5 Bill of materials | Partial | `THIRD_PARTY.md` lists every pinned dependency with its licence, checked by `tests/test_third_party.py`; it is not a machine-readable SBOM. |
| 14.5.3 CORS allow-list | Met | No CORS middleware, so no `Access-Control-Allow-Origin` is ever sent. |
| 14.3.2 Debug mode off | Met | No framework debug; tracebacks never reach clients. The in-app debug recorder is a signed-in feature, covered in T30 and T35. |
| 14.4.3 Content-Security-Policy | Met | `security_headers`: `default-src 'self'`, no inline script, `frame-ancestors 'none'`, `base-uri 'none'`, `form-action 'self'`. |
| 14.4.4 `nosniff` | Met | `X-Content-Type-Options: nosniff`. |
| 14.4.5 HSTS | Partial | `max-age=31536000` on HTTPS, without `includeSubDomains` (the proxy owns the domain). |
| 14.4.6 Referrer-Policy | Met | `no-referrer`. |
| 14.4.7 Framing | Met | `frame-ancestors 'none'` and `X-Frame-Options: DENY`. |
| Extra: trusted proxy headers | Met | Only `FORWARDED_ALLOW_IPS` may set forwarded headers. `tests/test_proxy.py`. |
| File permissions and cookie prefix | Partial | Data folder files are private (0700/0600; SEC-012 fixed, `tests/test_file_modes.py`). Open: SEC-021 (cookie prefix). |

### Other chapters (summary)

| Chapter | Status | Evidence or open items |
|---|---|---|
| V1 Architecture, design, threat modelling | Partial | This threat model and `docs/ARCHITECTURE.md`; one process, one file per household. No formal design review yet. |
| V6 Stored cryptography | Partial | Tokens hashed, scrypt, `age` for off-site backups. Open: SEC-013. |
| V7 Error handling and logging | Partial | Generic errors; bounded input. Open: SEC-016. No security event log. SEC-007 and SEC-009 fixed. |
| V8 Data protection | Met | `Cache-Control: no-store` on `/api` and `/mcp`; no third parties in the browser; data folder private (SEC-012 fixed; `tests/test_file_modes.py`). |
| V9 Communications | Partial | HTTPS is the proxy's job (README, hardening list); HSTS sent. Open: SEC-021. SEC-001 (forged forwarded headers) fixed. |
| V10 Malicious code | Met | Dependencies pinned and audited in CI (`pip-audit`); licences in `THIRD_PARTY.md`; secret scan clean. |
| V11 Business logic | Partial | Idempotency keys; month close/reopen. Household date and month follow the household's time zone (SEC-003, fixed; `app/clock.py`, `tests/test_timezone.py`). SEC-025 (debug-recording count) fixed. Open: SEC-014, SEC-020. |
| V12 Files and resources | Partial | 3 MB request cap; CSV only; positions files capped at 2 MB and 300 holdings; import lists at 5,000 rows. Open: SEC-020 (row counts). Wrong-file-type handling is covered by parse errors, not by a dedicated test. |
| V13 API and web service | Partial | Custom-header CSRF guard; JSON only. Open: SEC-010, SEC-011 (MCP). |
| V14 Configuration | Partial | Strict CSP, non-root container, private `/data` (0700) and data folder, `pip-audit` in CI, Docker trusts forwarded headers only from `127.0.0.1`. SEC-012 and SEC-001 fixed. Open: SEC-021. |

## Keeping this current

Update this section whenever a route, an outbound call or a stored secret is added. When a
`SEC-NNN` is fixed, change its row here to name the control and the test that proves it.

## Response compression

Responses over 1,000 bytes are gzipped in the app (decision 0015). The security headers are added
after compression, so CSP and `Cache-Control: no-store` are always present. BREACH doesn't apply:
no secret token is ever placed in a response body (CSRF uses a header, and sessions use an
HttpOnly cookie).
