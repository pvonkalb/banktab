-- Accounts database: who can log in and which household they belong to.
-- Each household's budget lives in its own database file (data/households/<id>.db),
-- so one household's data can never show up in another's queries.

PRAGMA foreign_keys = ON;

-- AUTOINCREMENT: ids are never reused, so a new household or person can't inherit an old one's id.
CREATE TABLE IF NOT EXISTS households (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    setup_done  INTEGER NOT NULL DEFAULT 0,   -- 0 = show the first-run setup screen
    currency    TEXT NOT NULL DEFAULT 'USD',  -- ISO 4217 code, display only
    buffer_cents INTEGER,                     -- usual Left to assign buffer (optional; above it gets a nudge)
    fund_cents  INTEGER,                      -- emergency fund balance kept outside the budget (optional)
    fund_as_of  TEXT,                         -- date that balance was last entered
    fund_set_at TEXT,                         -- UTC time it was entered; transfers logged after adjust the estimate
    fund_category_id INTEGER,                 -- budget category staged for the fund: NULL = the one named 'Emergency fund', 0 = none
    timezone    TEXT,                         -- IANA zone for "today", see app/clock.py. NULL = the server's zone
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS users (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    username          TEXT NOT NULL UNIQUE COLLATE NOCASE,   -- sign-ups use their email address
    email             TEXT UNIQUE COLLATE NOCASE,            -- NULL for accounts made with manage.py
    email_verified_at TEXT,
    verify_required   INTEGER NOT NULL DEFAULT 0,             -- 1 = must confirm email before logging in
    display_name      TEXT NOT NULL,
    password_hash     TEXT NOT NULL,
    household_id      INTEGER NOT NULL REFERENCES households(id),
    role              TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('owner', 'partner', 'member', 'viewer')),  -- app/roles.py
    scoped            INTEGER NOT NULL DEFAULT 0,            -- 1 = a Member/Viewer limited to member_scope categories (decision 0031)
    theme             TEXT NOT NULL DEFAULT 'bank',           -- bank (dark) / paper (light) / system (follows the device)
    accent            TEXT NOT NULL DEFAULT 'gold',
    style             TEXT NOT NULL DEFAULT 'sleek',          -- window style: sleek / stone (beveled frames)
    totp_secret       TEXT,                                   -- two-step login secret (set while turning it on)
    totp_on_at        TEXT,                                   -- when two-step login was turned on; NULL = off
    totp_last_step    INTEGER,                                -- last code step used, so codes can't be replayed
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_users_household ON users(household_id);
-- Exactly one Owner per household (at most one here; transfer_owner and the migration keep it at one).
CREATE UNIQUE INDEX IF NOT EXISTS ux_one_owner ON users(household_id) WHERE role = 'owner';

-- Which categories a limited Member or Viewer may see (decision 0031). No rows (or scoped = 0)
-- means every category; scoped = 1 with no rows means they see nothing, not everything.
-- category_id has no foreign key: categories live in the household's own database file, so the
-- API checks them and removes rows when a category is deleted or archived.
CREATE TABLE IF NOT EXISTS member_scope (
    household_id INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    category_id  INTEGER NOT NULL,
    PRIMARY KEY (household_id, user_id, category_id)
);

-- Password was right, waiting for the two-step code. Short-lived, stored hashed.
CREATE TABLE IF NOT EXISTS login_challenges (
    token_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    tries       INTEGER NOT NULL DEFAULT 0,
    expires_at  TEXT NOT NULL
);

-- One-time recovery codes for two-step login, stored hashed.
CREATE TABLE IF NOT EXISTS recovery_codes (
    code_hash  TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    used_at    TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at  TEXT NOT NULL
);

-- Read-only display keys (e.g. a kitchen dashboard). A key can only read one household's
-- month summary from /api/display/summary. Made and revoked with tools/manage.py. Stored hashed.
CREATE TABLE IF NOT EXISTS display_keys (
    token_hash    TEXT PRIMARY KEY,
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    last_used_at  TEXT
);

-- One-time links: email verification, password reset, household invites. Stored hashed.
CREATE TABLE IF NOT EXISTS tokens (
    token_hash    TEXT PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN ('verify', 'reset', 'invite')),
    user_id       INTEGER REFERENCES users(id) ON DELETE CASCADE,
    household_id  INTEGER REFERENCES households(id) ON DELETE CASCADE,
    email         TEXT,                      -- invites: who it was sent to (optional)
    created_by    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at    TEXT NOT NULL,
    used_at       TEXT,
    role          TEXT                       -- invites: the role they join with (NULL = member)
);

-- Debug mode: a person records one flow (screens, taps, saves, errors) to help track down a problem.
-- The steps themselves are JSON lines in <data>/debug/<id>.jsonl, kept 7 days, never in backups.
CREATE TABLE IF NOT EXISTS debug_sessions (
    id            TEXT PRIMARY KEY,                    -- random, also the file name
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    household_id  INTEGER NOT NULL,
    device        TEXT NOT NULL DEFAULT '',
    started_at    TEXT NOT NULL DEFAULT (datetime('now')),
    ends_at       TEXT NOT NULL,                       -- turns itself off then (UTC)
    ended_at      TEXT,                                -- stopped early
    steps         INTEGER NOT NULL DEFAULT 0,
    notes         INTEGER NOT NULL DEFAULT 0,
    bytes         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_debug_user ON debug_sessions(user_id);

-- AI connector: read-only keys an AI app (Claude, Codex, Gemini, Open WebUI) uses to look up one
-- household's budget at /mcp. Made and revoked by the person in Settings → Account. Stored hashed.
CREATE TABLE IF NOT EXISTS ai_keys (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash    TEXT NOT NULL UNIQUE,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    household_id  INTEGER NOT NULL REFERENCES households(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    last_used_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_ai_keys_user ON ai_keys(user_id);

-- What each key looked up, shown in Settings so it's clear what an AI read. Kept 30 days.
CREATE TABLE IF NOT EXISTS ai_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    key_id   INTEGER NOT NULL REFERENCES ai_keys(id) ON DELETE CASCADE,
    tool     TEXT NOT NULL,
    summary  TEXT NOT NULL DEFAULT '',
    ok       INTEGER NOT NULL DEFAULT 1,
    at       TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_ai_log_key ON ai_log(key_id, at);
