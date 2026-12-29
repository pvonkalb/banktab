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
  global and per-account limits; it gets its own 10 per 15 minutes instead.
  Trade-off: **for as long as an attacker keeps the flood going**, nobody can log in from a new
  browser (a new phone, cleared cookies, a private window). It clears within a minute after the
  flood stops. Existing sessions and known devices are not affected.
- Passwords are hashed (scrypt) outside the global request lock, so wrong-password floods
  can't stall the rest of the app. Attempts are counted before hashing and refunded on success.
  Attempts for the same IP and username (and a user's password confirms) run one at a time, so
  a double-click on Log in after a few typos isn't refused.
- The known-device cookie's key is `<data>/device.key` (mode 0600). Changing the password
  forgets every device; deleting the key file forgets all devices for everyone.

## Input validation

Every request is checked before it reaches the database (see `docs/DECISIONS/0011-input-limits.md`):

- Ids in paths, queries and bodies must be from 1 to 2^63 - 1, the range SQLite can store.
  Anything else is a 422, never a 500.
- Every text field and list has a length limit. A unit test fails if a new field has none.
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

## Money input (data integrity)

- **Threat:** a typed or imported amount saved as a different amount from what was meant (decimal comma read as thousands, trailing junk dropped, non-ASCII digits, huge numbers). This is an integrity risk, not only a usability one.
- **Control:** one strict parser in the browser (`app/static/money.js`) and the same rule in the server's search (`app/main.py`, ASCII digits only). Ambiguous input is refused with a reason. Amounts sent to the API are integers (`StrictInt`) with a cap below 10**10 cents, so the server never parses money text for writes.
- **Currency:** `PATCH /api/household` refuses currencies whose ISO 4217 minor unit isn't 2, so stored cents can't be mis-scaled. Existing households are warned, not rewritten.
- Messages are shown with `textContent`; the typed text is never put into HTML.

---

# Threat model

Method: **STRIDE** (Spoofing, Tampering, Repudiation, Information disclosure, Denial of service,
Elevation of privilege; Microsoft, "The STRIDE Threat Model") applied to each trust boundary, with
the control list checked against **OWASP ASVS 4.0.3 level 2** (summary at the end). Evidence
comes from a security review in December 2026 (`SEC-NNN` ids below), which read the code at commit
`d33abe3` and tested a running copy. "Open" means the gap is known and not fixed yet. "Fixed" means
a later change closed it; the tests named prove it.
Last reviewed: 2026-12-29 (fixes through the strict-money, login-limit and input-limit changes).

## What Banktab is, in security terms

One Python process. A SQLite file per household plus one `accounts.db`, all in `BUDGET_DATA_DIR`.
Browser talks JSON to `/api`; AI apps talk to `/mcp`. No third-party scripts in the browser.
Every request takes one global lock (SEC-020).

## Assets

| Asset | Where it lives | Why it matters |
|---|---|---|
| Household money data (transactions, budgets, vault balances, notes) | `households/*.db`, local backups, off-site backups | The product. Private by nature. |
| Credentials: password hashes (scrypt), session tokens, reset/verify/invite tokens | `accounts.db` (tokens stored hashed) | Account takeover. |
| TOTP secrets and recovery codes | `accounts.db`, copied into local backups | Bypass of 2FA. Secrets are plaintext today (SEC-013). |
| Backups | `<data>/backups` (plain), off-site (`age`-encrypted) | A copy of everything. |
| AI keys (`btai_…`) | Hashed in `accounts.db`; shown once | Permanent read-everything access over `/mcp`. |
| SMTP password, `BUDGET_*` settings | Environment | Send mail as the server. |

## Actors

| Actor | Trust | Can |
|---|---|---|
| Outsider (internet) | None | Reach whatever the proxy exposes: login, sign-up if open, forgot password, join/invite links, display-key and `/mcp` endpoints. |
| Household member | Trusted for their household only | Almost everything except the owner-only list below (SEC-019). |
| Household owner | Trusted for their household | Members' powers plus rename/currency, invites, roles, removing members, backup download, delete household. |
| Server operator | Fully trusted | Reads every household by design (out of scope). |
| Other local user / container on the host | None | Can read files if modes are loose (SEC-012). |
| Reverse proxy | Trusted for client IP and HTTPS only | Sets `X-Forwarded-For` and `X-Forwarded-Proto`. Only the addresses in `FORWARDED_ALLOW_IPS` are trusted (Docker default `127.0.0.1`; SEC-001, fixed). |
| AI client (an app holding an AI key) | Trusted to read one household; its text input is not trusted | Calls nine read-only tools. Output may carry other people's text (SEC-011). |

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
| 1 | Web UI and `/api/*` (110 routes) | Cookie `budget_session` (HttpOnly, SameSite=Strict, Secure on HTTPS), plus `X-Budget: 1` on every write | Every route has an auth dependency (see V4 below). |
| 2a | Public, rate-limited: `POST /api/login` (5 fails/15 min per IP+name, 30/15 min per IP, 20/h per account), `POST /api/login/2fa` (10 tries/15 min per user, not per IP), `POST /api/signup` (5/h per IP), `POST /api/join` (10/h per IP, shared with sign-up), `POST /api/forgot` (5/h per IP), `POST /api/first-run` (10/h per IP) | None | A forged `X-Forwarded-For` no longer gets around the per-IP limits (SEC-001, fixed; `tests/test_proxy.py`). IPv6 is limited per /64. A global throttle (30 failed logins a minute) also applies, and a browser that logged in before is never locked out by it (decision 0012). |
| 2b | Public, **not** rate-limited: `POST /api/verify`, `POST /api/reset`, `GET /api/invite` (each needs a one-time token from `secrets.token_urlsafe(32)`, 256 bits, stored hashed, so guessing is not practical); `GET /api/config`, `GET /api/health` (read-only, no secrets) | None (verify and reset also need `X-Budget: 1`) | No limit is needed for guessing; the cost of a flood is covered by T21. |
| 2c | Public static files: `/static/*`, `/sw.js`, `/manifest.webmanifest`, and the `/{path:path}` fallback that returns `index.html` for any non-`/api/` path | None, not rate-limited | Fixed files from `app/static/`; Starlette's `StaticFiles` rejects paths outside its directory, and the fallback ignores the path. |
| 3 | `/mcp` | Bearer AI key; 20 bad keys/5 min per IP, 60 calls/min per key | Read-only tools. |
| 4 | `/api/display/summary` | Bearer display key | 30 failures/5 min per IP. |
| 5 | CSV import (`/api/import/*`, `/api/cards/import`, positions import) | Member session | Parsed server-side; heavy (SEC-020). |
| 6 | Outbound: Yahoo Finance | n/a | Ticker symbols only. `BANKTAB_NO_PRICES=1` turns it off. |
| 7 | Outbound: SMTP | Server's SMTP login | Sends links and notices; without SMTP the whole email goes to the log (SEC-016). |
| 8 | Off-site backup (`tools/offsite_backup.py`, host side) | `age` public key; rclone remote | Encrypted before upload, verified after. |
| 9 | Files in the data directory | OS permissions | Default modes are loose (SEC-012). |

## Threats (STRIDE)

"Control" is what exists today. "Gap" is the SEC id that tracks what is missing.

| ID | STRIDE | Threat | Control today | Gap |
|---|---|---|---|---|
| T1 | S | Outsider guesses or sprays passwords | scrypt hashing; 5 fails/15 min per IP+name, 20/h per account; global failed-login throttle; 2FA per-user limits; weak-password check | The weak list has 13 words (SEC-006). Forged `X-Forwarded-For` fixed (SEC-001) |
| T2 | S | Stolen session cookie used elsewhere | HttpOnly, SameSite=Strict, Secure; password reset, 2FA enable and member removal end other sessions; "sign out others" | 90-day fixed life, no idle timeout, no device list (SEC-018) |
| T3 | S | Account takeover by changing the email, then Forgot password | Verify link to the new address; 2FA protects login | Email change needs no password (SEC-004) |
| T4 | S | Guess the first-run setup code on a fresh install | 8 hex digits; 10 wrong tries/h per IP | None open (SEC-001 fixed) |
| T5 | S | Find which emails have accounts | Forgot password answers the same for all emails | Sign-up/join answer differently (SEC-015) |
| T6 | T | Cross-site request forgery | `SameSite=Strict` cookie and a required custom header `X-Budget` on every write (tested: 403 without) | None found |
| T7 | T | XSS: stored text (payee, notes, names) runs as script | No `innerHTML` anywhere; DOM built with `createElement` and text nodes; strict CSP (no inline script or style, `frame-ancestors 'none'`, `base-uri 'none'`); payloads tested as plain text | None found |
| T8 | T | SQL injection | Parameterised queries throughout; tested with `' OR 1=1--` | None found |
| T9 | T | Path traversal via file names | Backups and exports use fixed names from the server; tested with `../../etc/passwd` | None found |
| T10 | T | CSV formula injection (`=cmd…`) in exports | Export cells are neutralised (tested) | None found |
| T11 | T | A retried write is swallowed or replayed wrongly | `Idempotency-Key` support | Key not bound to the request body (SEC-014) |
| T12 | T | Bad input corrupts data or breaks pages (huge ints, huge strings, `12,50` read as 1250) | Pydantic models; 3 MB body cap; strict money input; bounded ids, strings and lists; strict months, dates and email | None open (SEC-002, SEC-007, SEC-008, SEC-022 fixed; `tests/test_money_input.py`, `tests/test_input_hardening.py`) |
| T13 | R | A member denies an action (no audit trail) | Entries record who added them | No general audit log; accepted for a household app (not tracked) |
| T14 | I | One household reads another's data | One SQLite file per household, chosen from the session; tested with two households (no IDOR) | None found |
| T15 | I | Another local user or container reads database files | Container runs as a non-root user | Files are 0644 by default (SEC-012) |
| T16 | I | Leaked local backup exposes TOTP secrets | Off-site copies are `age`-encrypted | Secrets plaintext in DB and local backups (SEC-013) |
| T17 | I | One-time links and tokens read from logs | Tokens are stored hashed; links expire (reset 1 h, verify 48 h, invite 7 d) | Links appear in the log without SMTP and in access logs (SEC-016) |
| T18 | I | Browser sends data to third parties | CSP has no third-party sources; no analytics | None found |
| T19 | I | Server sends budget data to Yahoo | Only ticker symbols; can be switched off | None; documented here and in the README |
| T20 | I | A password-confirm action leaks via error text | Uniform messages on login and forgot | See T5 |
| T21 | D | Flood or slow the server | Body cap; per-IP limits on the login, sign-up, join, forgot and first-run routes (rows 2a and 2b list which public routes have no limit); one lock keeps the DB consistent | Out of scope as volumetric flooding; cost per request is SEC-020; `scrypt` now runs outside the lock (SEC-001, fixed) |
| T22 | D | A member makes the Bank page unusable (31,000 px-wide group name) | Length limits on every name (group names 40 characters); layout tests with hostile data | None open (SEC-008 fixed) |
| T23 | D | Bad input returns a 500 and a traceback | Generic error handler; bounded input models | None open (SEC-007, SEC-009 fixed; `tests/test_input_hardening.py`) |
| T24 | E | Member uses owner-only routes | `owner` dependency on every owner route; tested (all 403) | None found |
| T25 | E | Member does destructive or high-privilege things the owner might not expect | Owner-only for roles, invites, backup, delete | Permission model undecided (SEC-019) |
| T26 | E | A web page attacks `/mcp` (DNS rebinding) | Needs a Bearer key a page doesn't have; Origin check | Origin compared with the `Host` header (SEC-010) |
| T27 | E | Prompt injection through stored text returned to an AI client | Tools are read-only; one instruction sentence | Text not marked as untrusted (SEC-011) |
| T28 | E | Forged `X-Forwarded-Proto` or IP | Only `FORWARDED_ALLOW_IPS` may set them (Docker default `127.0.0.1`) | None open (SEC-001 fixed; `tests/test_proxy.py`) |

UI-only findings with no security impact, so no threat row: SEC-017 (horizontal scroll at 320 px, fixed) and SEC-023 (a console error when logged out). With these, every id from SEC-001 to SEC-024 is accounted for.

## Member and owner permissions (as of today)

**Pending the maintainer's decision (SEC-019).** This describes what the code does now, not what is
intended.

| Action | Member | Owner |
|---|---|---|
| Add, edit, delete entries, moves, income, bills | yes | yes |
| Create, rename and **delete** categories, tags/trackers, cards, vaults | yes | yes |
| Close and **reopen** a month, set budgets | yes | yes |
| Set the emergency fund | yes | yes |
| **Create and revoke AI keys** (read-everything credential) | yes | yes |
| Import CSV files | yes | yes |
| Export CSV | yes | yes |
| Change own email, password, 2FA | yes | yes |
| Rename household, currency, buffer | no | yes |
| Invite, change roles, remove members | no | yes |
| Download the full household backup | no | yes |
| Delete the household | no | yes (password required) |

The review suggests requiring the owner at least for deleting vaults/cards/trackers, reopening
closed months and creating AI keys. Nothing changes until that is decided.

## Out of scope

- A hostile server operator or anyone with the data directory: they can read everything by design.
- Volumetric denial of service and the TLS/proxy configuration of a given deployment.
- Malware on a member's device, and a member who shares their own password.
- Yahoo Finance, the mail server, and the off-site storage provider's own security.
- A hostile owner of one household against other households (separate files; no cross-household API).

## ASVS 4.0.3 level 2 summary

Status: **Met** (tested or read in the review), **Partial** (some requirements open), **N/A**.
This is a summary against the chapters, not a line-by-line assessment of all ~280 requirements.

| Chapter | Status | Evidence or open items |
|---|---|---|
| V1 Architecture, design, threat modelling | Partial | This threat model; one process, one file per household. No formal design review yet. |
| V2 Authentication | Partial | scrypt, 2FA with replay protection, uniform forgot reply. Open: SEC-004, SEC-006, SEC-013, SEC-015, SEC-024. |
| V3 Session management | Partial | HttpOnly/SameSite/Secure cookie; logout and reset kill sessions. Open: SEC-018, SEC-021 (cookie prefix). |
| V4 Access control | Met, with a decision open | Every route has a dependency; 93 session routes returned 401 anonymously, owner routes 403 for a member; no IDOR across households. Permission model: SEC-019. |
| V5 Validation, sanitisation, encoding | Met | No `innerHTML`; parameterised SQL; CSV formula guard; strict money input; bounded ids, strings and lists; strict months, dates and email; safe export names. SEC-002, SEC-005, SEC-007, SEC-008, SEC-009 and SEC-022 fixed. |
| V6 Stored cryptography | Partial | Tokens hashed, scrypt, `age` for off-site backups. Open: SEC-013. |
| V7 Error handling and logging | Partial | Generic errors; bounded input. Open: SEC-016. No security event log. SEC-007 and SEC-009 fixed. |
| V8 Data protection | Partial | `Cache-Control: no-store` on `/api` and `/mcp`; no third parties in the browser. Open: SEC-012. |
| V9 Communications | Partial | HTTPS is the proxy's job (README, hardening list); HSTS sent. Open: SEC-021. SEC-001 (forged forwarded headers) fixed. |
| V10 Malicious code | Met | Dependencies pinned and audited in CI (`pip-audit`); licences in `THIRD_PARTY.md`; secret scan clean. |
| V11 Business logic | Partial | Idempotency keys; month close/reopen. Open: SEC-003, SEC-014, SEC-020. |
| V12 Files and resources | Partial | 3 MB request cap; CSV only. Open: SEC-020 (row counts). Wrong-file-type handling is covered by parse errors, not by a dedicated test. |
| V13 API and web service | Partial | Custom-header CSRF guard; JSON only. Open: SEC-010, SEC-011 (MCP). |
| V14 Configuration | Partial | Strict CSP, non-root container, `pip-audit` in CI, Docker trusts forwarded headers only from `127.0.0.1`. Open: SEC-012, SEC-021. SEC-001 fixed. |

## Keeping this current

Update this section whenever a route, an outbound call or a stored secret is added. When a
`SEC-NNN` is fixed, change its row here to name the control and the test that proves it.

## Response compression

Responses over 1,000 bytes are gzipped in the app (decision 0015). The security headers are added
after compression, so CSP and `Cache-Control: no-store` are always present. BREACH doesn't apply:
no secret token is ever placed in a response body (CSRF uses a header, and sessions use an
HttpOnly cookie).
