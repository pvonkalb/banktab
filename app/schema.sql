-- Budget app schema. All money is stored as integer cents.
-- Sign convention for transactions: positive = money leaving an envelope (spending),
-- negative = money entering an envelope (gift, refund, or the receiving side of a move).

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name  TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    id                   INTEGER PRIMARY KEY,
    name                 TEXT NOT NULL UNIQUE COLLATE NOCASE,
    grp                  TEXT,              -- Needs / Fun / Investing - Long / Investing - Short
    sort                 INTEGER NOT NULL DEFAULT 0,
    default_budget_cents INTEGER NOT NULL DEFAULT 0,
    budget_from_bills    INTEGER NOT NULL DEFAULT 0,  -- 1 = default budget is the sum of linked bills
    archived             INTEGER NOT NULL DEFAULT 0,
    is_investment        INTEGER NOT NULL DEFAULT 0,  -- reports count it as invested, not spent
    goal_cents           INTEGER,           -- savings goal: target bank balance (NULL = no goal)
    goal_ym              TEXT,              -- optional target month 'YYYY-MM' for the goal
    track                TEXT NOT NULL DEFAULT 'spending'  -- how the dashboard judges it:
                         CHECK (track IN ('spending', 'bill', 'saving', 'payback'))  -- pace / paid or not / saving / someone else's money
);

CREATE TABLE IF NOT EXISTS months (
    ym         TEXT PRIMARY KEY,           -- 'YYYY-MM'
    status     TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    closed_at  TEXT,
    closed_by  INTEGER REFERENCES users(id)
);

-- The budget each category had in each month. Copied from the category default when
-- the month is created, so later changes to defaults never rewrite closed months.
CREATE TABLE IF NOT EXISTS month_budgets (
    ym           TEXT NOT NULL REFERENCES months(ym),
    category_id  INTEGER NOT NULL REFERENCES categories(id),
    amount_cents INTEGER NOT NULL,
    PRIMARY KEY (ym, category_id)
);

CREATE TABLE IF NOT EXISTS transactions (
    id           INTEGER PRIMARY KEY,
    ym           TEXT REFERENCES months(ym),          -- NULL for tracking-only records
    category_id  INTEGER REFERENCES categories(id),   -- NULL for tracking-only records
    amount_cents INTEGER NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'spend'
                 CHECK (kind IN ('spend', 'add', 'move', 'record')),
    move_id      TEXT,                                -- shared by both halves of a move
    description  TEXT NOT NULL DEFAULT '',
    notes        TEXT NOT NULL DEFAULT '',
    date         TEXT,                                -- purchase date 'YYYY-MM-DD' (optional)
    posted_date  TEXT,                                -- date the bank posted it (from CSV/link)
    year         INTEGER,                             -- for undated records whose year is known
    intent       TEXT CHECK (intent IN ('want', 'need', 'necessity', 'impulse')),
    reimbursed   INTEGER NOT NULL DEFAULT 0,          -- e.g. HSA reimbursement claimed
    entered_by   INTEGER REFERENCES users(id),
    source       TEXT NOT NULL DEFAULT 'app',         -- app / sheet / csv
    sort         INTEGER NOT NULL DEFAULT 0,
    bill_id      INTEGER REFERENCES bills(id) ON DELETE SET NULL,  -- logged from the bills' due list
    fund         INTEGER NOT NULL DEFAULT 0,          -- 1 = sent to (spend) / came from (add) the emergency fund
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK ((ym IS NULL) = (category_id IS NULL)),
    CHECK ((kind = 'record') = (category_id IS NULL))
);
CREATE INDEX IF NOT EXISTS ix_tx_month ON transactions(ym, category_id);
CREATE INDEX IF NOT EXISTS ix_tx_move ON transactions(move_id);

CREATE TABLE IF NOT EXISTS tags (
    id       INTEGER PRIMARY KEY,
    name     TEXT NOT NULL UNIQUE COLLATE NOCASE,
    kind     TEXT NOT NULL DEFAULT 'project' CHECK (kind IN ('tax', 'project')),
    archived INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS transaction_tags (
    transaction_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
    tag_id         INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (transaction_id, tag_id)
);

CREATE TABLE IF NOT EXISTS bills (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    frequency    TEXT NOT NULL CHECK (frequency IN ('monthly', 'quarterly', 'yearly')),
    renews       TEXT NOT NULL DEFAULT '',     -- free text, e.g. 'Dec' or 'aug 31st'
    category_id  INTEGER REFERENCES categories(id),
    notes        TEXT NOT NULL DEFAULT '',
    active       INTEGER NOT NULL DEFAULT 1,
    due_day      INTEGER CHECK (due_day BETWEEN 1 AND 31),    -- day of the month it's paid (optional)
    due_month    INTEGER CHECK (due_month BETWEEN 1 AND 12)   -- quarterly/yearly: a month it's due in
);

-- "Not paying this one this month": hides a bill from the month's due list.
CREATE TABLE IF NOT EXISTS bill_skips (
    bill_id  INTEGER NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
    ym       TEXT NOT NULL,
    PRIMARY KEY (bill_id, ym)
);

CREATE TABLE IF NOT EXISTS income (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    active       INTEGER NOT NULL DEFAULT 1
);

-- Saves the page has already made, so pressing Save again after a dropped connection
-- returns the first result instead of adding the entry twice. Kept for 7 days.
CREATE TABLE IF NOT EXISTS request_log (
    key        TEXT PRIMARY KEY,
    response   TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Cards page: credit card exports imported for a rewards analysis. Kept apart from the budget:
-- nothing here changes a category, month or entry.
CREATE TABLE IF NOT EXISTS cards (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    last4        TEXT NOT NULL DEFAULT '',     -- comma-separated, e.g. '4821,9912' (each person's card on one account)
    unit         TEXT NOT NULL DEFAULT 'cash' CHECK (unit IN ('cash', 'points')),
    base_rate    REAL NOT NULL DEFAULT 1,      -- % back (cash) or points per dollar, outside the bonus categories
    point_cents  REAL NOT NULL DEFAULT 1,      -- what one point/mile is worth, in cents (points cards)
    sort         INTEGER NOT NULL DEFAULT 0
);

-- A bonus rate for one of the bank's category labels ('Dining', 'Grocery'...), matched without case.
CREATE TABLE IF NOT EXISTS card_rates (
    card_id        INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    bank_category  TEXT NOT NULL COLLATE NOCASE,
    rate           REAL NOT NULL,
    PRIMARY KEY (card_id, bank_category)
);

-- One purchase (+) or refund (-) from a card export. dup_n numbers identical rows within an export
-- (two $5.00 coffees on the same day stay two), so importing an overlapping export skips what's already here.
CREATE TABLE IF NOT EXISTS card_txns (
    id             INTEGER PRIMARY KEY,
    card_id        INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    date           TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    bank_category  TEXT NOT NULL DEFAULT '',
    amount_cents   INTEGER NOT NULL,
    dup_n          INTEGER NOT NULL DEFAULT 1,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (card_id, date, description, amount_cents, dup_n)
);
CREATE INDEX IF NOT EXISTS ix_card_txns_date ON card_txns(date);

-- Side-rail tags: a named set of categories that filters the Bank and Month pages (e.g. "Monthly bills",
-- "Upcoming trip"). A category can be in any number of tags. Only a view: no money moves.
CREATE TABLE IF NOT EXISTS category_tags (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE COLLATE NOCASE,
    icon  TEXT NOT NULL DEFAULT 'letter',     -- letter (first letter of the name) or one of the pixel icons
    sort  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS category_tag_members (
    tag_id       INTEGER NOT NULL REFERENCES category_tags(id) ON DELETE CASCADE,
    category_id  INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    PRIMARY KEY (tag_id, category_id)
);

-- Vaults: what the household owns or owes outside the budget (savings, brokerage, retirement,
-- the home, loans), for net worth. The budget never reads these. owner_id NULL = joint.
-- valued: 'typed' (a balance people enter) or 'holdings' (positions re-priced daily).
-- category_id: a budget category that feeds it (spending there counts as a contribution).
CREATE TABLE IF NOT EXISTS vaults (
    id           INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('cash', 'invest', 'retire', 'property', 'debt', 'other')),
    owner_id     INTEGER REFERENCES users(id) ON DELETE SET NULL,
    valued       TEXT NOT NULL DEFAULT 'typed' CHECK (valued IN ('typed', 'holdings')),
    where_note   TEXT NOT NULL DEFAULT '',
    category_id  INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    sort         INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Balance history. typed=1: entered by someone (debts stored as the positive amount owed);
-- typed=0: a holdings vault's value remembered for the day, for the chart.
CREATE TABLE IF NOT EXISTS vault_balances (
    vault_id  INTEGER NOT NULL REFERENCES vaults(id) ON DELETE CASCADE,
    day       TEXT NOT NULL,
    cents     INTEGER NOT NULL,
    typed     INTEGER NOT NULL DEFAULT 1,
    set_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (vault_id, day)
);

-- Positions from the last brokerage export. symbol NULL = no ticker (cash, a 401(k) stable value
-- fund): value_cents from the file is used as-is.
CREATE TABLE IF NOT EXISTS vault_holdings (
    id            INTEGER PRIMARY KEY,
    vault_id      INTEGER NOT NULL REFERENCES vaults(id) ON DELETE CASCADE,
    symbol        TEXT,
    label         TEXT NOT NULL DEFAULT '',
    name          TEXT NOT NULL DEFAULT '',
    shares_micro  INTEGER,
    value_cents   INTEGER NOT NULL,
    cash          INTEGER NOT NULL DEFAULT 0,
    imported_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_vault_holdings ON vault_holdings(vault_id);

-- Latest price per ticker (only tickers are ever sent out to fetch these).
CREATE TABLE IF NOT EXISTS prices (
    symbol       TEXT PRIMARY KEY,
    price        REAL,
    prev_close   REAL,
    market_time  INTEGER,
    checked_at   REAL NOT NULL
);

-- Who changed what, newest last. Append-only: a trigger refuses edits, and the oldest rows are
-- trimmed past ACTIVITY_KEEP (app/activity.py). No passwords, tokens or addresses here, only ids
-- and plain words. category_id is not a foreign key: the log outlives a deleted category.
CREATE TABLE IF NOT EXISTS activity_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL DEFAULT (datetime('now')),   -- UTC 'YYYY-MM-DD HH:MM:SS'
    user_id     INTEGER,                                   -- NULL = done by the app itself
    user_name   TEXT NOT NULL,                             -- display name at the time
    action      TEXT NOT NULL,                             -- machine key, e.g. 'entry.add'
    summary     TEXT NOT NULL,                             -- plain words, e.g. 'added $12.50 to Groceries'
    category_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_activity_log_category ON activity_log(category_id, id);
CREATE TRIGGER IF NOT EXISTS activity_log_append_only BEFORE UPDATE ON activity_log
BEGIN
    SELECT RAISE(ABORT, 'activity_log rows are append-only');
END;
