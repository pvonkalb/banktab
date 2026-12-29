<p align="center"><img src="app/static/icon.svg" alt="" width="72"></p>
<h1 align="center">Banktab</h1>

<p align="center">
  <b>A self-hosted envelope budget for households.</b><br>
  Give every dollar a job, let what you don't spend roll over, and see where it all went.
</p>

<p align="center">
  <a href="https://github.com/pvonkalb/banktab/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/pvonkalb/banktab/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-blue"></a>
  <img alt="Python 3.13" src="https://img.shields.io/badge/python-3.13-3776AB">
  <img alt="No build step" src="https://img.shields.io/badge/front%20end-no%20build%20step-0f766e">
</p>

<p align="center"><img src="docs/screenshots/bank.png" alt="The Bank page: every category's bank as a tile under pixel-art group tabs, with Fun money's breakdown open (carried in + budget − moved out − spent = bank), and the side rail with pages, the Tags | Vaults switch, Net worth pinned at the bottom, and who's signed in" width="900"></p>

## The method

Every month, your income is split across categories (envelopes). Spending comes out of them, and
whatever a category doesn't spend stays in its **bank** for later: next month's groceries, a trip,
a car repair.

```
  income ──▶  categories  ──▶  spent
  $8,370      Groceries $760     $622.92
              Gas       $220     $201.92      what's left in each one
              Travel    $300       $0.00  ──▶ rolls into its bank, month after month
              ...
```

- **Left to assign** is income minus what you've given to categories. It doesn't have to be $0:
  keeping a small buffer for mistakes is fine, and only a negative number is a problem. It's shown in
  **Settings → Categories**, right where budgets are set, as *Income − Budgets = Left to assign*. Set your
  usual buffer and anything above it is pointed out, with one tap to give the extra a job.
- **Over in one category?** That's fine while its bank covers it. If the bank goes negative too,
  move money in from another category (Cover does it in two taps).
- **Investing counts as spending.** A Roth IRA or brokerage contribution left the month's pool to
  do its job, so it's spent, like the mortgage, on every page. Reports also shows how much of it was invested.
- **Closing a month** locks its entries and what each category had left, so changing next month's
  budget never rewrites history.

## Why it exists

I built this to replace the Google Sheet my wife and I had budgeted with for four years. The
sheet worked, but closing a month meant copying formulas and pasting values by hand, it was
clumsy on a phone, and it couldn't answer simple questions like "what did we spend on food
this quarter?". Banktab keeps the same method and makes the tedious parts one click. One server
can host several households, each completely separate, so friends and family can have their own.

Each category is a *tab* in your household's *bank*, like the tabs in a bank in an old fantasy
MMO: money goes into the tabs at the start of the month, and whatever's left in a tab stays there.

*Every screenshot here uses a made-up demo household. You can generate the same one with
`python tools/demo.py`.*

## Features

**Budgeting**
- **Envelopes that roll over.** Each category gets money every month; whatever isn't spent stays
  in its "bank" so you can save up for a vacation or a repair.
- **Closing a month** locks its entries and leftovers (with a one-step reopen), so changing next
  month's budget never rewrites history. Leave a month open until everything posts, or close it early.
- **Move money between envelopes** when one runs short: tap **Cover** on a category whose bank went below $0 and
  the amount to bring it back to $0 is filled in. Take it from one category or split it across several ($7.40 from one, $5 from
  another); it's saved all at once or not at all. A live check shows the sum, flags anything that doesn't
  add up (with a one-tap fix), and warns when a category will drop below zero. **Add money** for gifts and refunds.
- **Bills drive budgets:** monthly, quarterly and yearly subscriptions roll up into a monthly amount.
- **Due this month:** bills show up on Reports when they're due; one tap logs them (amount
  editable for bills that vary), or skip a month.

**Entering spending**
- **Quick add** with autocomplete: type "costco" and the category fills itself in. The categories you've
  used most lately come first, and amounts of $10,000 or more ask before saving (extra zeros happen).
- **Add several**: a spreadsheet-style grid for catching up on a week of card statements. A blank date means today when adding to the current month.
  <kbd>Enter</kbd> moves down a column, so you can type all the places, then all the prices.
- **Check a statement** (Month page): the weekly routine in one screen. Pick your card's CSV (US Bank,
  Capital One and most banks) and Banktab sorts it into *not logged yet* (categories guessed, ready to add),
  *already logged*, *card payments, transfers and pay* (left out so nothing counts twice), and *in Banktab
  but not on this statement*, which is where typos and double entries show up. It remembers each bank's
  columns, so after the first time it goes straight to the review. Nothing is added until you say so.
  It knows how cards really charge: an order split into several charges (Amazon $42.17 + $65.30) matches
  the one entry for its total, a purchase on the 31st matches an entry logged with the next month, and a
  charge that's probably a typo of something logged ($22.60 vs $22.06) points at that entry instead of
  offering a second copy. New rows are filled with your own name for the store ("costco", not
  "COSTCO WHSE #1030") and the category you usually use with it.

**Seeing where it went**
- **The Bank**, the home page: what every category has saved up, as item slots like a game's bank (or a
  list), under the same group tabs as the Month page, with each tab showing its group's total and a small
  pixel-art icon. The big number on each tile is its bank: gold when funded, gray at $0, red below $0; the small line is what's left of this month's budget. A red
  corner means the bank is below $0, so spending more there digs deeper even if the month still shows money
  left; amber means over this month (the bank covers it) or spending fast. Tap a tile to see how its bank adds
  up: carried in + this month − spent.
- **Month** is the working page, built for checking against the bank's site. A compact table up top
  (Category, Spent, Left in budget, Bank; folds away) and then every entry, one line each like a sheet:
  date, description, category, amount, notes, oldest first like a statement. Find within the month, sort
  by date or amount, and an empty row at the bottom: type a charge you see on the card's site, press
  <kbd>Enter</kbd>, and it's saved and ready for the next one. Group tabs (All, Needs, Fun…) filter
  both, with a dot on any tab that needs a look. A legend under the table spells out the colors (gold
  funded, gray $0, amber over this month, red below $0) and the * on budgets that come from your Bills list.
- **Tags and the side rail.** On a computer, a rail down the left holds the pages, a **Tags | Vaults**
  switch over one list, **Net worth** pinned at the bottom, and who's signed in; fold it to icons or open
  it wide. The switch follows the page (vaults on the Net worth pages, tags everywhere else) and flips in
  place without leaving the page. A tag is
  a quick filter for any set of categories ("Monthly bills", "Upcoming trip", one per person): pick it and
  the Bank and Month pages show only those, with totals for just them. No money moves, a category can be
  in any number of tags, and the household shares them. On a phone the tags are a row of chips you swipe.
- **Every number explains itself:** tap a label like Spent or Bank for one plain sentence on what it means,
  and a short "How Banktab works" card walks a new household through the method.
- **Savings goals:** give a category a target ("$3,000 by June") and see progress, what's left,
  and the monthly amount needed to get there on time.
- **Reports** by month, quarter or year: spending by month, a line of the bank growing, a donut of where
  it went by group, then one table with every category's spent, what it had (budget plus money moved in
  or added), how much of that it used, and last period's spending with the change. Every number is on
  screen; nothing hides behind a hover.
- **Cards** (under More): import a year of credit card exports (any number of CSVs, any of your cards;
  overlapping downloads and card payments are skipped), enter what each card pays per bank category, and
  see spending by the bank's category and which card pays most for each. It opens on **Wrong card**:
  purchases on the lower-paying card grouped by store, biggest loss first, with the card to use there next
  time (and a note when a grocery store is labelled Merchandise), your biggest stores with their card, and
  the share of purchases on the right card month by month.
  Rewards are estimates from your rates. Kept apart from the budget: nothing here changes an entry.
- **Budget check** (on Reports): each category's average budget against what it really spent over the
  last 6, 12 or 24 finished months, a dot per month for over or under, and a suggested "typical month"
  when a budget is clearly too high or too low (off by 10%, or small but steady in 3 of every 4
  months). One tap sets it, after showing the change to Left to assign. The AI connector's
  `budget_vs_actual` uses the same numbers.
- **Emergency fund**: what your budget costs over 3, 6 and 12 months by group, and (if you enter the
  balance of savings kept outside the budget) how many months it covers for Needs only, Needs + Fun, or
  everything, with progress toward 3 and 6 months of Needs. Mark an entry as sent to (or brought back
  from) the fund and the balance keeps itself up to date until you next type it in; Reports counts
  those transfers as saved. Pick a **staging bucket** (the category you save in before moving money
  across): it's labelled "Staged for savings" in the tables, and **Sweep** logs the transfer in one step.
- **Vaults and net worth**: what you own and owe outside the budget, as vaults: savings, a brokerage,
  401(k) or IRA, the home, a mortgage or car loan, each yours, theirs or joint. Investment vaults take
  the positions CSV your brokerage exports (Fidelity, Vanguard, Schwab and most 401(k) sites; the file
  is read, then thrown away) and are re-priced every day from the ticker symbols alone, never amounts
  or accounts; the rest take a balance you type. Net worth shows the household, each person or joint:
  today's change, a chart over time, and assets and debts as two bars with the math spelled out. The
  Bank never counts: budget money already has a job, and it counts here once it lands in a vault. The
  Emergency fund joins as a vault, and a budget category can feed one (a Roth IRA contribution counts
  until the next import).
- **Trackers** for taxes and projects: tag house repairs or medical bills, get yearly totals and
  a CSV for tax time, tick off HSA reimbursements.
- **AI connector** (Settings → Account): ask Claude, Codex, Gemini or a local Ollama model about your
  budget in plain words. Banktab is a read-only [MCP](https://modelcontextprotocol.io) server at `/mcp`:
  month overviews, entry search with exact totals, category history, reports, budget vs actual, the
  emergency fund, bills and trackers, all worked out by the same code as the app, so the AI explains
  numbers instead of calculating them. Keys are per person, shown once, revocable, and every lookup is
  listed in Settings. Setup for each app is shown when you make a key.
- **Debug mode** (Settings → Account) for tracking down a problem: while it's on, a bar on every screen
  shows it's recording, and **Something's wrong** leaves a note where it happens. It records screens,
  taps, which fields changed and what each save sent and got back, plus errors. Off by default, one
  person and one device at a time, off again after an hour (a session can be extended to 4 hours at most); kept on the server only, 7 days.

**Households**
- Several households per server, **each in its own database file**.
- Invite a partner by link; owners and members; sign-up with email confirmation; password reset.
- Optional **two-step login** with any authenticator app, plus one-time recovery codes.
- Two themes: **Bank** (dark wood and gold, the default) and **Paper** (warm parchment), or let it follow your device's light/dark setting. Eight accent colors, picked per person.
- Two window styles: **Sleek** (clean, with raised edges) or **Stone window** (carved, bevelled frames around the tables, tiles and tabs: dark wood on Bank, sandstone on Paper).
- Installable on a phone (PWA), currency per household, CSV export and full-backup download.

<p align="center"><img src="docs/screenshots/month.png" alt="The Month page on the Fun tab: a compact table of spent, left in budget and bank per category, then the month's entries oldest first, with an empty row at the bottom for the next charge" width="900"><br><sub><b>Month.</b> A quick table, then every entry, like the sheet it replaced.</sub></p>

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/add-several.png" alt="Add several: a grid with descriptions, amounts and auto-filled categories"><br><sub><b>Add several.</b> Catch up a week of spending in one go.</sub></td>
    <td width="50%"><img src="docs/screenshots/reports.png" alt="Reports: the By category table with spent, had, used, last month and change for each category"><br><sub><b>Reports.</b> Month, quarter or year, against budget.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/import.png" alt="Statement check sorting a card CSV into not logged yet, already logged, payments, and not on the statement"><br><sub><b>Check a statement.</b> What's new, what's logged, and what the card never charged.</sub></td>
    <td><img src="docs/screenshots/theme-paper.png" alt="The Bank page as a list, in the Paper theme"><br><sub><b>Themes.</b> Bank for dark, Paper for light, or follow your device.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/bills-due.png" alt="Reports opening with Due this month (bills with Skip and Log buttons) and Savings goals"><br><sub><b>Bills due.</b> One tap logs this month's bills; skip the ones you didn't pay.</sub></td>
    <td><img src="docs/screenshots/goals.png" alt="Savings goals card: progress bars for Travel, Gifts, Car maintenance and Emergency fund with on-track and monthly-needed notes"><br><sub><b>Savings goals.</b> Progress, what's left, and the monthly amount to get there on time.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/fund.png" alt="Emergency fund page: a savings balance with months of Needs covered and progress toward 3 and 6 months, the staging bucket with a Sweep button, then what Needs only and Needs + Fun cost"><br><sub><b>Emergency fund.</b> How long your savings last, and a staging bucket you sweep into it.</sub></td>
    <td><img src="docs/screenshots/tags.png" alt="The Month page filtered by the Monthly bills tag: a banner says only its 6 categories are shown, and the tag is picked in the side rail"><br><sub><b>Tags.</b> One click shows just your bills, a trip, or one person's categories.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/networth.png" alt="Net worth for the household: the total with today's change, a chart since June, assets and debts as two bars that add up to net worth, and the vaults grouped by kind"><br><sub><b>Net worth.</b> Everything you own minus what you owe, for the household or each person.</sub></td>
    <td><img src="docs/screenshots/vault.png" alt="A brokerage vault: each fund's shares, price, today's change and value from a positions export, with its chart over time"><br><sub><b>Vaults.</b> Import positions once a month; prices update every day.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/stone-bank.png" alt="Stone window style on the Bank theme: the Month table in a carved dark-wood frame"><br><sub><b>Stone window on Bank.</b> Carved dark-wood frames.</sub></td>
    <td><img src="docs/screenshots/stone-paper.png" alt="Stone window style on the Paper theme: the Month table in a light carved-sandstone frame"><br><sub><b>Stone window on Paper.</b> The same frames in light sandstone.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/screenshots/phone-bank.png" alt="The Bank page on a phone: tag chips you swipe, then tiles three across, with the bottom bar and the round Add button" width="230">
  <img src="docs/screenshots/phone-add.png" alt="Adding an entry on a phone" width="230">
  <img src="docs/screenshots/phone-month.png" alt="The Month page on a phone on the Fun tab: the color legend, then entries two lines each under the quick add form" width="230">
</p>

## Quick start (Docker Compose)

```sh
git clone https://github.com/pvonkalb/banktab.git && cd banktab
cp .env.example .env              # optional: sign-ups, email, backups
docker compose up -d
docker compose logs banktab       # look for "setup code: XXXX-XXXX"
```

Open http://127.0.0.1:8000, enter the setup code and create the first account. It becomes the
owner of the first household; invite others from **Settings → Household**.

For use away from home, put it behind something that adds HTTPS: `tailscale serve` for private
use, or a Cloudflare Tunnel / Caddy to share it with friends. The container only listens on
127.0.0.1:8000. Never publish port 8000 to the internet directly.

**Just want to look around?** Load the demo household instead:

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt     # Windows: .venv\Scripts\
.venv/bin/python tools/demo.py                                         # prints a login
BUDGET_DATA_DIR=demo-data .venv/bin/python -m uvicorn app.main:app --port 8000
```

## How it works

```
Browser (plain JS, no build step)  ──HTTPS──▶  FastAPI  ──▶  data/accounts.db          logins, households, sessions
  installable PWA, strict CSP                    │                                       one-time links (hashed)
                                                 └────────▶  data/households/<id>.db    one household's budget
```

- **One SQLite file per household.** A query can only ever see the household it opened, so one
  household's data can't leak into another's. Backing up, exporting or deleting a household is a
  single file. The budget logic in `app/core.py` has no idea other households exist.
- **Money is integer cents.** Positive = money out of an envelope, negative = money in. Every
  envelope balance is the sum of (budget + moved in + added − spent) over all months up to now.
- **Each month keeps its own copy of every budget**, copied from the defaults when the month opens.
  Changing a default updates open and future months only, which is what makes closing a month safe.
- **The front end** is plain JavaScript (no framework, no build step) that builds the DOM with `textContent`
  only (never `innerHTML`), so nothing a user types can become markup.

## Security

Built to be exposed to the internet by someone who isn't a security expert:

- A fresh install can only be claimed with a **one-time setup code** printed in the server log.
- Optional **two-step login** (TOTP, RFC 6238): codes can't be replayed, wrong codes are rate-limited,
  recovery codes are stored hashed, and email links (reset, confirm) never skip the second step.
- Passwords hashed with **scrypt**. Sessions are random tokens **stored hashed**, in HttpOnly,
  SameSite=Strict cookies that become HTTPS-only automatically over HTTPS.
- **Rate limits** per IP, per account (across any number of IPs), on sign-ups, resets and invites.
  Sign-up has a honeypot and a household cap; unconfirmed sign-ups expire after 7 days.
- **Every write, including login, needs a custom header**, which cross-site requests can't send.
- **Email links** (confirm, reset, invite) are one-use, short-lived, stored hashed, and built from
  a configured base URL rather than the request's Host header. "Forgot password" doesn't reveal
  whether an account exists.
- **Strict Content-Security-Policy**, HSTS, COOP/CORP, Permissions-Policy. No third-party
  scripts, fonts, analytics or trackers in the browser. The server makes one outbound call besides
  email and off-site backup: vault prices from Yahoo Finance (turn it off with `BANKTAB_NO_PRICES`).
- CSV exports are **safe to open in Excel** (formula injection neutralized).
- **AI connector keys** are read-only and scoped to one household: no tool can write, and tests check the
  database is byte-for-byte unchanged after every tool. Keys are stored hashed, limited to 5 per person,
  rate-limited (60 lookups a minute; wrong keys are throttled per IP), only accepted in the
  `Authorization` header, and refused from web pages (Origin check). No emails, usernames or login data
  are ever returned.
- **Debug mode** only records when a person turns it on for themselves. Password, two-step and
  recovery fields are blanked in the browser and again on the server; login and password requests
  never record what was sent. Sessions are visible only to their owner, size-capped, kept in
  `<data>/debug` (not in backups) and deleted after 7 days.
- The Docker image runs as a **non-root user**; the Compose file adds a **read-only filesystem**, no Linux capabilities and `no-new-privileges` (plain `docker run` doesn't get those unless you pass the same flags).
- CI runs the test suite (unit, API and browser tests, including cross-household isolation), `pip-audit` and a Docker build.

Found a problem? See [SECURITY.md](SECURITY.md).

## Accessibility

Banktab aims for WCAG 2.2 AA and **does not fully meet it yet**. [ACCESSIBILITY.md](ACCESSIBILITY.md) is the conformance report: every A and AA criterion, what passes, what is partial and which task fixes each gap.

## Configuration

All settings are optional environment variables (see [`.env.example`](.env.example)):

| Variable | Default | |
|---|---|---|
| `BUDGET_DATA_DIR` | `./data` (`/data` in Docker) | where `accounts.db` and `households/` live |
| `BUDGET_SIGNUP` | `closed` | `open` lets anyone create a household; invites work either way |
| `BUDGET_MAX_HOUSEHOLDS` | `100` | cap on sign-ups |
| `BUDGET_BASE_URL` | request URL | public address for emailed links; **required once email is on** |
| `BUDGET_SMTP_HOST`, `BUDGET_SMTP_PORT`, `BUDGET_SMTP_USER`, `BUDGET_SMTP_PASSWORD`, `BUDGET_SMTP_FROM` | unset | outgoing email; without it, links are printed to the log |
| `BUDGET_BACKUP_KEEP` | `14` | daily automatic backups kept in `<data>/backups`; `0` turns them off |
| `BUDGET_SECURE_COOKIE` | auto | `1` forces HTTPS-only cookies |
| `BUDGET_SOURCE_URL` | unset | link to this copy's source code, shown in Settings → Account |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` in Docker | address(es) of your reverse proxy, comma-separated; only these may set `X-Forwarded-*`. See below |
| `BANKTAB_NO_PRICES` | unset | any value stops the Yahoo Finance price lookups for vaults |
| `BUDGET_LEGACY_NAME` | `Our budget` | household name used by `migrate-legacy` |
| `BANKTAB_BROWSER_PATH` | unset | developer tools only: an installed Chrome/Chromium for the browser tests and `tools/shots.py` |
| `BUDGET_PASSWORD` | unset | password for `manage.py adduser` / `passwd` in scripts, instead of the prompt |
| `OFFSITE_REMOTE`, `OFFSITE_RECIPIENT`, `OFFSITE_KEEP_DAILY` (30), `OFFSITE_KEEP_MONTHLY` (12), `RCLONE_CONFIG`, `HC_PING_URL` | unset | settings for `tools/offsite_backup.py`, below |

### Running behind a proxy (Caddy, Cloudflare Tunnel)

Rate limits are per client IP. The app only believes `X-Forwarded-For` when the request comes
from an address in `FORWARDED_ALLOW_IPS`; anyone else can't fake their IP. If you skip this
step, everyone behind the proxy looks like one IP (the proxy), so limits are shared.

- Proxy on the same machine, app run directly: the default (`127.0.0.1`) is right.
- Docker Compose: set it to the proxy container's address or network, e.g.
  `FORWARDED_ALLOW_IPS=172.18.0.2` (find it with `docker inspect`). Cloudflare Tunnel's
  `cloudflared` is the proxy here: use its container address.
- Never use `*` unless port 8000 is reachable only by your proxy.

Direct installs (no proxy) need no change.

## Command-line admin

```sh
python tools/manage.py households | users                   # list
python tools/manage.py create-household "The Smiths"
python tools/manage.py adduser sam "Sam" 1 [--member] [--email sam@example.com]
python tools/manage.py passwd sam
python tools/manage.py disable-2fa sam                      # lost phone and recovery codes
python tools/manage.py delete-household 2
python tools/manage.py import-household FILE                # bring in a household exported from another server
python tools/manage.py migrate-legacy                       # move an old single-household database into this layout
python tools/manage.py logout-all                           # end every session: use after a suspected stolen login
python tools/manage.py display-key 1 "Kitchen screen"       # read-only key for a wall display
python tools/manage.py display-keys | revoke-display-key 3
python tools/backup.py                                      # one-off backup of everything
python tools/debug.py list | show [id] [--full]             # read debug mode sessions as a timeline
python tools/manage.py ai-keys | revoke-ai-key 3            # AI connector keys (people make their own in Settings)
python tools/demo.py --data demo-data                       # made-up demo household
```

With Docker, prefix these with `docker compose exec banktab`. The image contains `manage.py`,
`backup.py`, `debug.py` and `demo.py`; `offsite_backup.py` needs `age` and `rclone`, so run it from a
source checkout on the host (see below).

### Off-site backups

`<data>/backups` is on the same disk as the data. `tools/offsite_backup.py` makes a fresh, integrity-checked
copy, encrypts it with [`age`](https://github.com/FiloSottile/age) to a key you keep off the server, uploads it with
`rclone`, verifies the upload, prunes old copies and pings a [healthchecks.io](https://healthchecks.io) URL.
Set the `OFFSITE_*` variables above, try `python tools/offsite_backup.py --dry-run`, then run it nightly from cron or a
systemd timer. With Docker, run it on the host and point `BUDGET_DATA_DIR` at the volume's folder. Moving from a spreadsheet? Export
transactions as CSV and use **Settings → Import** (the same review as Check a statement).

### Wall displays (Home Assistant and similar)

A display key can read one household's month totals and nothing else:

```sh
curl -H "Authorization: Bearer bt_disp_..." https://banktab.example.com/api/display/summary
# {"ym": "2026-11", "month": "November", "budgeted": 4200.0, "spent": 2871.4, "left": 1328.6,
#  "percent_spent": 68, "days_left": 4, "over_budget": ["Eating out"]}
```

No transactions, descriptions, notes or names of people are included. Keys are stored hashed,
show when they were last used, and can be revoked at any time.

## Development

```sh
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium   # once, for the browser tests
.venv/bin/python -m pytest -q tests
.venv/bin/python -m uvicorn app.main:app --reload --port 8000
```

No Playwright Chromium (for example on a server)? Point the browser tests at an installed one.
`BANKTAB_BROWSER_PATH` is an exact path and fails fast if the file is missing; `BANKTAB_BROWSER_CHANNEL`
(`chrome`, `msedge`) picks an installed browser by name. The path wins if both are set.

```sh
BANKTAB_BROWSER_PATH=/usr/bin/chromium .venv/bin/python -m pytest -q tests/browser
```

| Path | |
|---|---|
| `app/core.py` | budget rules: months, envelopes, rollover, moves, locking |
| `app/accounts.py` | households, passwords, one-time links, email, backups |
| `app/main.py` | HTTP API, sessions, rate limits, security headers |
| `app/static/` | the whole front end: `app.js`, `styles.css`, service worker |
| `tools/` | admin CLI, backups, demo data |
| `tests/` | API, isolation, security and budget-logic tests |
| `tests/browser/` | clicks through the app in a real browser on demo data (skipped without Playwright) |

## Roadmap

- Custom category groups and more languages
- Restore a downloaded backup from inside the app
- Bank sync via SimpleFIN

## License

[GNU AGPL-3.0](LICENSE). Use it, host it for others, change it. If you run a **modified** version
that other people use over a network, offer them its source (set `BUDGET_SOURCE_URL` and a link
appears in Settings → Account). Running it unchanged for your own household needs nothing extra.
