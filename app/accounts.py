"""Accounts: households, logins, one-time links (verify / reset / invite) and email.

Layout on disk (BUDGET_DATA_DIR, default ./data):
    accounts.db              users, households, sessions, tokens
    households/<id>.db       one household's budget (app/schema.sql)

Keeping each household in its own file means a query can never return another
household's data, and backing up / exporting / deleting a household is one file.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import hmac
import logging
import os
import secrets
import smtplib
import sqlite3
import threading
import unicodedata
from email.message import EmailMessage
from pathlib import Path

from . import core

SCHEMA = Path(__file__).with_name("accounts_schema.sql")
log = logging.getLogger("budget")


class AccountError(ValueError):
    """Message is safe to show the user."""


# ---------------------------------------------------------------- storage

def accounts_path(data_dir: Path) -> Path:
    return data_dir / "accounts.db"


# New accounts start on the Bank theme with the Gold accent (people can change it in Settings).
# Set explicitly on every new user, because older accounts.db files keep their original column default.
DEFAULT_THEME = "bank"
DEFAULT_ACCENT = "gold"


def household_path(data_dir: Path, household_id: int) -> Path:
    return data_dir / "households" / f"{int(household_id)}.db"


def open_accounts(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    conn = core.connect(accounts_path(data_dir))
    # The unique Owner index is in the schema, but an old file may still have two owners, so the
    # script runs without it first and _ensure_roles adds it once the data fits.
    schema = SCHEMA.read_text(encoding="utf-8")
    conn.executescript("\n".join(ln for ln in schema.splitlines() if "ux_one_owner" not in ln))
    _ensure_autoincrement(conn)
    _ensure_columns(conn)
    _ensure_roles(conn)
    return conn


ROLES_VERSION = 1   # PRAGMA user_version once the four household roles are in


def _ensure_roles(conn) -> None:
    """Four household roles (decision 0021). Runs once per accounts.db, in one transaction:

    - widen users.role's CHECK to owner/partner/member/viewer (a table rebuild: SQLite can't
      change a CHECK in place),
    - make every existing member a partner, so nobody loses anything they could do before,
    - leave exactly one owner per household (the earliest), and add the index that keeps it so.
    PRAGMA user_version records that it's done, so people made Members later stay Members."""
    if conn.execute("PRAGMA user_version").fetchone()[0] >= ROLES_VERSION:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_one_owner ON users(household_id) WHERE role = 'owner'")
        return
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0]
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        with core.tx(conn):
            if "'viewer'" not in sql:
                schema = SCHEMA.read_text(encoding="utf-8")
                create = schema[schema.index("CREATE TABLE IF NOT EXISTS users ("):]
                create = create[:create.index(");") + 2].replace("IF NOT EXISTS users (", "users_new (")
                conn.execute(create)
                new = {r[1] for r in conn.execute("PRAGMA table_info(users_new)")}
                cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)") if r["name"] in new]
                pick = ", ".join("CASE role WHEN 'member' THEN 'partner' ELSE role END" if c == "role" else c for c in cols)
                conn.execute(f"INSERT INTO users_new({', '.join(cols)}) SELECT {pick} FROM users")
                conn.execute("DROP TABLE users")
                conn.execute("ALTER TABLE users_new RENAME TO users")
                conn.execute("CREATE INDEX IF NOT EXISTS ix_users_household ON users(household_id)")
            else:
                conn.execute("UPDATE users SET role='partner' WHERE role='member'")
            # Two owners (allowed before) -> the earliest stays Owner, the rest become Partners.
            conn.execute("""UPDATE users SET role='partner' WHERE role='owner' AND id NOT IN
                            (SELECT min(id) FROM users WHERE role='owner' GROUP BY household_id)""")
            # No owner at all -> the earliest person in the household becomes it.
            conn.execute("""UPDATE users SET role='owner' WHERE id IN
                            (SELECT min(id) FROM users GROUP BY household_id HAVING sum(role='owner') = 0)""")
            # A file made by the new schema script may already have the index; build it fresh on the fixed data.
            conn.execute("DROP INDEX IF EXISTS ux_one_owner")
            conn.execute("CREATE UNIQUE INDEX ux_one_owner ON users(household_id) WHERE role = 'owner'")
            conn.execute(f"PRAGMA user_version={ROLES_VERSION}")
        bad = conn.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"role migration left broken references: {bad[:3]}")
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _ensure_columns(conn) -> None:
    """Columns added after the first release."""
    add = {"households": [("currency", "TEXT NOT NULL DEFAULT 'USD'"), ("buffer_cents", "INTEGER"),
                          ("fund_cents", "INTEGER"), ("fund_as_of", "TEXT"), ("fund_set_at", "TEXT"),
                          ("fund_category_id", "INTEGER"),
                          ("timezone", "TEXT")],   # NULL = server zone, so upgrades move nobody
           "users": [("theme", f"TEXT NOT NULL DEFAULT '{DEFAULT_THEME}'"), ("accent", f"TEXT NOT NULL DEFAULT '{DEFAULT_ACCENT}'"), ("style", "TEXT NOT NULL DEFAULT 'sleek'"),
                     ("totp_secret", "TEXT"), ("totp_on_at", "TEXT"), ("totp_last_step", "INTEGER"),
                     ("scoped", "INTEGER NOT NULL DEFAULT 0")],
           "tokens": [("role", "TEXT")]}
    for table, cols in add.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    # Only Bank (dark) and Paper (light) are left; move people off the retired themes.
    conn.execute("UPDATE users SET theme='paper' WHERE theme='light'")
    conn.execute("UPDATE users SET theme='bank' WHERE theme IN ('dark', 'noir')")


def backup_all(data_dir: Path, dest: Path, keep: int) -> tuple[Path, int, int]:
    """Consistent copies of accounts.db and every household into dest/backup-<time>/.
    Safe while the app runs. Keeps the newest `keep` backups. Returns (folder, files, removed)."""
    import datetime as _dt
    import shutil
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    out = dest / f"backup-{_dt.datetime.now(_dt.timezone.utc):%Y%m%d-%H%M%SZ}"
    out.mkdir(mode=0o700, exist_ok=True)
    files = [p for p in [accounts_path(data_dir), *sorted((data_dir / "households").glob("*.db"))] if p.exists()]
    for f in files:
        target = out / f.relative_to(data_dir)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        src, dst = sqlite3.connect(f), sqlite3.connect(target)
        with dst:
            src.backup(dst)
        dst.close(); src.close()
    runs = sorted(p for p in dest.glob("backup-*") if p.is_dir())
    old = runs[:-keep] if keep > 0 else []
    for d in old:
        shutil.rmtree(d, ignore_errors=True)
    return out, len(files), len(old)


def _ensure_autoincrement(conn) -> None:
    """Older accounts.db files created households/users without AUTOINCREMENT; rebuild them
    (same rows, same ids) so ids are never reused."""
    schema = SCHEMA.read_text(encoding="utf-8")
    for table in ("households", "users"):
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]
        if "AUTOINCREMENT" in sql.upper():
            continue
        create = schema[schema.index(f"CREATE TABLE IF NOT EXISTS {table} ("):]
        create = create[:create.index(");") + 2].replace(f"IF NOT EXISTS {table} (", f"{table}_new (")
        cols = ", ".join(r["name"] for r in conn.execute(f"PRAGMA table_info({table})"))
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            with core.tx(conn):
                conn.execute(create)
                conn.execute(f"INSERT INTO {table}_new({cols}) SELECT {cols} FROM {table}")
                conn.execute(f"DROP TABLE {table}")
                conn.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
        finally:
            conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_users_household ON users(household_id)")


def open_household(data_dir: Path, household_id: int) -> sqlite3.Connection:
    path = household_path(data_dir, household_id)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    conn = core.connect(path)
    core.init_db(conn)
    return conn


def create_household(acct: sqlite3.Connection, data_dir: Path, name: str, setup_done: bool = False,
                     timezone: str | None = None) -> int:
    """timezone: the browser's IANA zone at signup. Anything that isn't a real zone is dropped (NULL =
    server time) rather than failing signup, because the person never typed it."""
    from . import clock
    hid = acct.execute("INSERT INTO households(name, setup_done, timezone) VALUES (?,?,?)",
                       (one_line(name) or "My budget", int(setup_done), clock.valid_zone(timezone))).lastrowid
    path = household_path(data_dir, hid)
    if path.exists():  # leftover from a deleted household with a reused id
        path.unlink()
    open_household(data_dir, hid).close()
    return hid


def sync_member(hconn: sqlite3.Connection, user: dict) -> None:
    """Each household file keeps a small copy of its members (id + name) so entries can say
    who added them. Passwords live only in accounts.db."""
    hconn.execute(
        """INSERT INTO users(id, username, display_name, password_hash) VALUES (?,?,?,'')
           ON CONFLICT(id) DO UPDATE SET username=excluded.username, display_name=excluded.display_name""",
        (user["id"], user["username"], user["display_name"]))


# ---------------------------------------------------------------- passwords

COMMON = {"password", "password1", "password123", "123456789", "1234567890", "qwertyuiop", "iloveyou12",
          "letmein123", "welcome123", "budget1234", "abc1234567", "passw0rd12", "1q2w3e4r5t"}


def check_new_password(pw: str) -> None:
    # scrypt drops trailing NUL bytes, so "passphrase\x00" would share a hash with "passphrase".
    # Refuse NUL in new passwords; hashes already stored are untouched.
    if "\x00" in pw:
        raise AccountError("Passwords can't contain a null character.")
    if len(pw) < 10:
        raise AccountError("Use at least 10 characters for your password.")
    if len(pw) > 200:
        raise AccountError("That password is too long.")
    if pw.lower() in COMMON or len(set(pw)) < 4:
        raise AccountError("That password is too easy to guess. Try a short phrase.")


# Production scrypt cost: about 166 ms per hash or check. Tests lower SCRYPT_N through a
# fixture so signing in and creating households are fast; production always uses these values
# and no environment variable can change them.
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 2**26
_OLD_SCRYPT_N = 2**15   # hashes saved before the parameters were stored in the line


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, maxmem=SCRYPT_MAXMEM)
    # The cost travels with the hash so a hash made under test parameters still verifies in a
    # server process running production parameters (and a later cost change can't strand data).
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${h.hex()}"


def check_password(pw: str, stored: str) -> bool:
    try:
        parts = stored.split("$")
        if len(parts) == 3:
            # Lines written before the cost was stored used n=2**15, r=8, p=1.
            _, salt, h = parts
            n, r, p = _OLD_SCRYPT_N, 8, 1
        else:
            _, n_text, r_text, p_text, salt, h = parts
            n, r, p = int(n_text), int(r_text), int(p_text)
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM)
        return hmac.compare_digest(got.hex(), h)
    except Exception:
        return False


def sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# An address is local@domain (RFC 5322 dot-atom, RFC 6531 for non-ASCII). The local part allows
# what real providers hand out: letters in any script, digits and !#$%&'*+/=?^_`{|}~- (so
# "sam+bills@" works), with single dots between. Each domain label is 1-63 letters or digits in any
# script (IDN: "例え.jp", "bücher.de") with inner hyphens, and the last label isn't all digits.
# Quoted local parts ("a b"@x) and IP literals are refused: no one types them into a budget app,
# and they are where "><script>@example.com used to slip through (SEC-022).
_EMAIL_LOCAL = re.compile(r"(?:[^\W_]|[!#$%&'*+/=?^_`{|}~-])+(?:\.(?:[^\W_]|[!#$%&'*+/=?^_`{|}~-])+)*")
_EMAIL_LABEL = re.compile(r"[^\W_](?:(?:[^\W_]|-){0,61}[^\W_])?")


def clean_email(email: str) -> str:
    email = (email or "").strip()
    bad = AccountError("Enter a valid email address.")
    if len(email) > 254 or email.count("@") != 1 or not email.isprintable():   # also zero-width and RTL marks
        raise bad
    local, domain = email.split("@")
    labels = domain.split(".")
    if (len(local) > 64 or not _EMAIL_LOCAL.fullmatch(local) or len(labels) < 2
            or not all(_EMAIL_LABEL.fullmatch(x) for x in labels) or labels[-1].isdigit()):
        raise bad
    return email


_LINE_BREAKS = re.compile(r"[\r\n\t\v\f\u0085\u2028\u2029]+")


def one_line(text: str) -> str:
    """Collapse line breaks and tabs to single spaces and drop other control characters and
    unpaired surrogates (which SQLite and email cannot encode), so a name is always one line.
    Python's email package refuses a header value that contains a line feed, so a newline in a
    name used to make an email fail in the background."""
    text = _LINE_BREAKS.sub(" ", text or "")
    text = "".join(ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cs"))
    return re.sub(r" +", " ", text).strip()


# ---------------------------------------------------------------- one-time links

TOKEN_HOURS = {"verify": 48, "reset": 1, "invite": 24 * 7}


def make_token(conn, kind: str, *, user_id=None, household_id=None, email=None, created_by=None) -> str:
    raw = secrets.token_urlsafe(32)
    expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=TOKEN_HOURS[kind])
    if kind in ("verify", "reset") and user_id:
        # Only the newest link of each kind works.
        conn.execute("DELETE FROM tokens WHERE kind=? AND user_id=? AND used_at IS NULL", (kind, user_id))
    conn.execute(
        "INSERT INTO tokens(token_hash, kind, user_id, household_id, email, created_by, expires_at) VALUES (?,?,?,?,?,?,?)",
        (sha(raw), kind, user_id, household_id, email, created_by, expires.strftime("%Y-%m-%d %H:%M:%S")))
    return raw


def peek_token(conn, raw: str, kind: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM tokens WHERE token_hash=? AND kind=? AND used_at IS NULL AND expires_at > datetime('now')",
        (sha(raw or ""), kind)).fetchone()
    if row is None:
        raise AccountError("That link has expired or was already used.")
    return row


def use_token(conn, raw: str, kind: str) -> sqlite3.Row:
    row = peek_token(conn, raw, kind)
    conn.execute("UPDATE tokens SET used_at=datetime('now') WHERE token_hash=?", (row["token_hash"],))
    return row


# ---------------------------------------------------------------- email

def email_enabled() -> bool:
    return bool(os.environ.get("BUDGET_SMTP_HOST"))


def send_email(to: str, subject: str, body: str) -> None:
    """Send in the background. Without SMTP settings the message goes to the server log,
    which is how links work during local testing."""
    if not email_enabled():
        log.warning("Email (SMTP not configured) to %s: %s\n%s", to, subject, body)
        print(f"\n--- email to {to}: {subject}\n{body}\n---", flush=True)
        return

    def _send():
        try:
            msg = EmailMessage()
            # Header values may not contain line feeds. Callers store names on one line, but old
            # rows or a legacy migration may still hold them, and the background thread would
            # fail silently, so clean every header here as well.
            msg["From"] = one_line(os.environ.get("BUDGET_SMTP_FROM") or os.environ.get("BUDGET_SMTP_USER", ""))
            msg["To"] = one_line(to)
            msg["Subject"] = one_line(subject)
            msg.set_content(body)
            port = int(os.environ.get("BUDGET_SMTP_PORT", "587"))
            host = os.environ["BUDGET_SMTP_HOST"]
            with (smtplib.SMTP_SSL(host, port, timeout=20) if port == 465 else smtplib.SMTP(host, port, timeout=20)) as s:
                if port != 465:
                    s.starttls()
                if os.environ.get("BUDGET_SMTP_USER"):
                    s.login(os.environ["BUDGET_SMTP_USER"], os.environ.get("BUDGET_SMTP_PASSWORD", ""))
                s.send_message(msg)
        except Exception:
            log.exception("Sending email to %s failed", to)

    threading.Thread(target=_send, daemon=True).start()


# ---------------------------------------------------------------- moving the old single-household database

def migrate_legacy(legacy_db: Path, data_dir: Path, household_name: str) -> int:
    """Turn a pre-households database (users + budget in one file) into accounts.db plus
    households/<id>.db. Existing logins keep working and become owners of the household."""
    if accounts_path(data_dir).exists():
        existing = sqlite3.connect(accounts_path(data_dir)).execute("SELECT count(*) FROM households").fetchone()[0]
        if existing:
            raise AccountError(f"{accounts_path(data_dir)} already has households; not migrating again.")
    acct = open_accounts(data_dir)
    src = core.connect(legacy_db)
    core.init_db(src)  # bring the old file up to date first
    users = [dict(r) for r in src.execute("SELECT id, username, display_name, password_hash FROM users ORDER BY id")]
    for u in users:
        u["display_name"] = one_line(u["display_name"]) or u["username"]
    hid = acct.execute("INSERT INTO households(name, setup_done) VALUES (?, 1)",
                       (one_line(household_name) or "My budget",)).lastrowid
    dest_path = household_path(data_dir, hid)
    dest_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = sqlite3.connect(dest_path)
    src.backup(dest)
    dest.close()
    src.close()
    with core.tx(acct):
        for u in users:  # same ids, so entries keep pointing at the right person
            acct.execute(
                "INSERT INTO users(id, username, display_name, password_hash, household_id, role, theme, accent) "
                "VALUES (?,?,?,?,?,'owner',?,?)",
                (u["id"], u["username"], u["display_name"], u["password_hash"], hid, DEFAULT_THEME, DEFAULT_ACCENT))
    h = core.connect(dest_path)
    h.execute("UPDATE users SET password_hash=''")  # passwords now live only in accounts.db
    for u in users:
        h.execute("UPDATE users SET display_name=? WHERE id=?", (u["display_name"], u["id"]))
    h.execute("DELETE FROM sessions")
    h.close()
    acct.close()
    return hid
