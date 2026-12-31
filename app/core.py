"""Budget logic: months, envelopes, rollover balances, moves, locking.

Everything here works on a sqlite3 connection and integer cents. The web layer
(app/main.py) and the command-line tools both go through these
functions so the rules live in one place.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import sqlite3
import stat
import uuid

from . import clock
from fractions import Fraction
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql")
GROUPS = ["Needs", "Fun", "Investing - Long", "Investing - Short"]
INTENTS = ("want", "need", "necessity", "impulse")
PER_MONTH = {"monthly": Fraction(1), "quarterly": Fraction(1, 3), "yearly": Fraction(1, 12)}
log = logging.getLogger("budget")


class BudgetError(ValueError):
    """A rule was broken (locked month, bad input). Message is safe to show the user."""


# ---------------------------------------------------------------- connection

def private_files(data_dir: Path) -> None:
    """Make the data folder private (decision 0032): umask 077 so new files start private,
    then tighten what's already on disk to 0700 for folders and 0600 for regular files.
    Both are needed: the umask covers new files only, and the walk fixes existing installs.
    Symlinks are skipped, so a link planted in the folder can't make us chmod something
    outside it. Errors only log a warning: a bind mount owned by another user must not stop
    the app. Does nothing on Windows, where chmod can only set read-only."""
    if os.name == "nt":
        return
    os.umask(0o077)
    root = Path(data_dir)
    errors: list[tuple[str, OSError]] = []
    try:
        st = os.stat(root)
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode):
        return

    def tighten(path: Path, current: int, target: int, rel: str) -> None:
        if not current & 0o077:
            return                      # already private: don't touch it
        try:
            os.chmod(path, target)
        except OSError as e:
            errors.append((rel, e))

    tighten(root, stat.S_IMODE(st.st_mode), 0o700, ".")

    def walk_error(e: OSError) -> None:
        errors.append((os.path.relpath(e.filename or str(root), root), e))

    for dirpath, dirnames, filenames in os.walk(root, onerror=walk_error, followlinks=False):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        entries = [(name, True) for name in dirnames] + [(name, False) for name in filenames]
        for name, is_dir in entries:
            path = base / name
            rel = str(path.relative_to(root))
            try:
                st = os.lstat(path)
            except OSError as e:
                errors.append((rel, e))
                continue
            if stat.S_ISLNK(st.st_mode):
                continue                # never follow a link out of the folder
            if is_dir and stat.S_ISDIR(st.st_mode):
                tighten(path, stat.S_IMODE(st.st_mode), 0o700, rel)
            elif not is_dir and stat.S_ISREG(st.st_mode):
                tighten(path, stat.S_IMODE(st.st_mode), 0o600, rel)

    for rel, e in errors[:5]:
        log.warning("Couldn't tighten permissions on %s: %s", rel, e)
    if len(errors) > 5:
        log.warning("...and %d more", len(errors) - 5)


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _allow_payback_track(conn: sqlite3.Connection) -> None:
    """Databases made before the 'payback' track have CHECK (track IN ('spending', 'bill', 'saving')).
    SQLite can't alter a CHECK, but loosening one is safe to do in the stored schema text (every
    existing row still passes; nothing on disk changes). This is SQLite's documented procedure:
    edit sqlite_master with writable_schema, bump schema_version, then integrity_check."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='categories'").fetchone()
    old = "'spending', 'bill', 'saving')"
    if not row or "'payback'" in row[0] or old not in row[0]:
        return
    version = conn.execute("PRAGMA schema_version").fetchone()[0]
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("PRAGMA writable_schema=ON")
        conn.execute("UPDATE sqlite_master SET sql=replace(sql, ?, ?) WHERE type='table' AND name='categories'",
                     (old, "'spending', 'bill', 'saving', 'payback')"))
        conn.execute(f"PRAGMA schema_version={version + 1}")
        conn.execute("PRAGMA writable_schema=OFF")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        conn.execute("PRAGMA writable_schema=OFF")
        raise
    ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if ok != "ok":
        raise RuntimeError(f"integrity check after allowing the payback track: {ok}")


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    # Small forward-only migrations for databases created by older versions.
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)")}
    if "year" not in cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN year INTEGER")
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(categories)")}
    if "is_investment" not in cols:
        conn.execute("ALTER TABLE categories ADD COLUMN is_investment INTEGER NOT NULL DEFAULT 0")
        # Starting point for the imported sheet; changeable in Settings -> Categories.
        conn.execute("UPDATE categories SET is_investment=1 WHERE name IN ('Roth IRA', 'ETF Investment')")
    if "goal_cents" not in cols:
        conn.execute("ALTER TABLE categories ADD COLUMN goal_cents INTEGER")
        conn.execute("ALTER TABLE categories ADD COLUMN goal_ym TEXT")
    if "track" not in cols:
        conn.execute("ALTER TABLE categories ADD COLUMN track TEXT NOT NULL DEFAULT 'spending' "
                     "CHECK (track IN ('spending', 'bill', 'saving', 'payback'))")
        # Starting guess, changeable in Settings -> Categories: anything paid from the bills list
        # or invested is a bill; anything with a savings goal is a saving bucket.
        conn.execute("""UPDATE categories SET track='bill' WHERE budget_from_bills=1 OR is_investment=1
                        OR id IN (SELECT category_id FROM bills WHERE active=1 AND category_id IS NOT NULL)""")
        conn.execute("UPDATE categories SET track='saving' WHERE track='spending' AND goal_cents IS NOT NULL")
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)")}
    if "bill_id" not in cols:
        conn.execute("ALTER TABLE transactions ADD COLUMN bill_id INTEGER REFERENCES bills(id) ON DELETE SET NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_tx_bill ON transactions(bill_id, ym)")
    if "fund" not in cols:
        # Spends sent to / adds that came from the emergency fund kept outside the budget.
        conn.execute("ALTER TABLE transactions ADD COLUMN fund INTEGER NOT NULL DEFAULT 0")
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(bills)")}
    if "due_day" not in cols:
        conn.execute("ALTER TABLE bills ADD COLUMN due_day INTEGER CHECK (due_day BETWEEN 1 AND 31)")
        conn.execute("ALTER TABLE bills ADD COLUMN due_month INTEGER CHECK (due_month BETWEEN 1 AND 12)")
        # Best guess from the old free-text "renews" note, e.g. 'Dec' or 'aug 31st'.
        for b in conn.execute("SELECT id, renews FROM bills WHERE renews != ''").fetchall():
            month, day = parse_renews(b["renews"])
            if month or day:
                conn.execute("UPDATE bills SET due_month=?, due_day=? WHERE id=?", (month, day, b["id"]))
    _allow_payback_track(conn)


MONTH_ABBR = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def parse_renews(text: str) -> tuple[int | None, int | None]:
    """'Dec' -> (12, None); 'aug 31st' -> (8, 31); 'the 15th' -> (None, 15); anything else -> (None, None)."""
    import re
    t = (text or "").strip().lower()
    month = next((i + 1 for i, m in enumerate(MONTH_ABBR) if re.search(rf"\b{m}", t)), None)
    d = re.search(r"\b([0-9]{1,2})(st|nd|rd|th)?\b", t)
    day = int(d.group(1)) if d and 1 <= int(d.group(1)) <= 31 else None
    return month, day


# ---------------------------------------------------------------- bills due

def bill_due_in(bill, ym: str) -> bool | None:
    """True/False if the bill is due in `ym`; None if it can't be known (quarterly/yearly with no month)."""
    if bill["frequency"] == "monthly":
        return True
    if not bill["due_month"]:
        return None
    m = int(ym[5:7])
    if bill["frequency"] == "quarterly":
        return (m - bill["due_month"]) % 3 == 0
    return m == bill["due_month"]


def bill_due_date(bill, ym: str) -> str:
    """Due date inside `ym` (the 31st becomes the month's last day); the 1st if no day is set."""
    import calendar
    y, m = int(ym[:4]), int(ym[5:7])
    day = min(bill["due_day"] or 1, calendar.monthrange(y, m)[1])
    return f"{ym}-{day:02d}"


def bills_due(conn, ym: str, visible: set[int] | None = None) -> dict:
    """Active bills due in `ym`, each with whether it was logged (or skipped) this month,
    plus active quarterly/yearly bills that still need a due month. `visible` is the category
    scope from roles.visible_categories (None = all); a scoped person sees only bills in their
    categories, and only their own categories' logged entries count."""
    from . import scope
    due, unknown = [], []
    cond, extra = scope.condition("t.category_id", visible)
    logged = {r["bill_id"]: dict(r) for r in conn.execute(
        "SELECT bill_id, id AS tx_id, amount_cents AS logged_cents FROM transactions t "
        f"WHERE ym=? AND bill_id IS NOT NULL AND {cond}", (ym, *extra))}
    skipped = {r[0] for r in conn.execute("SELECT bill_id FROM bill_skips WHERE ym=?", (ym,))}
    bcond, bextra = scope.condition("b.category_id", visible)
    for b in conn.execute(f"""SELECT b.*, c.name AS category FROM bills b LEFT JOIN categories c ON c.id = b.category_id
                             WHERE b.active=1 AND {bcond} ORDER BY COALESCE(b.due_day, 99), b.name""", bextra).fetchall():
        is_due = bill_due_in(b, ym)
        if is_due is None:
            unknown.append({"id": b["id"], "name": b["name"], "frequency": b["frequency"]})
            continue
        if not is_due:
            continue
        d = dict(b)
        d["due_date"] = bill_due_date(b, ym)
        d["logged"] = logged.get(b["id"])
        d["skipped"] = b["id"] in skipped
        due.append(d)
    return {"ym": ym, "due": due, "needs_month": unknown}


def log_bill(conn, bill_id: int, *, ym: str, amount_cents: int, date: str | None = None,
             category_id: int | None = None, user_id: int | None = None,
             visible: set[int] | None = None) -> int:
    """Log a bill as paid this month. `visible` is the category scope (None = all): a logged
    entry in a hidden category is not `logged` in bills_due for a scoped caller, so the duplicate
    check uses the same scope, keeping the due list and this endpoint in agreement."""
    from . import scope
    b = conn.execute("SELECT * FROM bills WHERE id=?", (bill_id,)).fetchone()
    if b is None:
        raise BudgetError("That bill no longer exists")
    cond, extra = scope.condition("category_id", visible)
    if conn.execute(f"SELECT 1 FROM transactions WHERE ym=? AND bill_id=? AND {cond}",
                    (ym, bill_id, *extra)).fetchone():
        raise BudgetError(f"{b['name']} is already logged for this month")
    cat = category_id or b["category_id"]
    if not cat:
        raise BudgetError("Pick a category for this bill")
    tx_id = add_entry(conn, ym=ym, category_id=cat, amount_cents=amount_cents, description=b["name"],
                      date=date or bill_due_date(b, ym), user_id=user_id, source="bill")
    conn.execute("UPDATE transactions SET bill_id=? WHERE id=?", (bill_id, tx_id))
    conn.execute("DELETE FROM bill_skips WHERE bill_id=? AND ym=?", (bill_id, ym))
    return tx_id


# Year an entry counts toward in tracker reports: purchase date, else month, else known year.
YEAR_SQL = "COALESCE(substr(t.date,1,4), substr(t.ym,1,4), CAST(t.year AS TEXT))"


class tx:
    """`with tx(conn):` runs the block in one write transaction."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


# ---------------------------------------------------------------- months

def ym_of(d: dt.date) -> str:
    return f"{d.year:04d}-{d.month:02d}"


def next_ym(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:])
    return f"{y + (m == 12):04d}-{m % 12 + 1:02d}"


# The years Banktab accepts for a month or a date (docs/DECISIONS/0011-input-limits.md). A budget
# is about the near past and the near future; anything outside this is a typo ("0226", "9999")
# that would otherwise sort first or last forever and stretch every chart and report.
MIN_YEAR, MAX_YEAR = 1970, 2099

# re.ASCII matters: without it \d also matches Arabic-Indic and full-width digits, which int()
# happily reads, so "٢٠٢٦-١٢" would pass as a month and then match no stored rows.
_YM_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])", re.ASCII)
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)


def valid_ym(ym: str) -> str:
    """'2026-12' -> '2026-12', or BudgetError. No assert: `python -O` strips asserts."""
    if not isinstance(ym, str) or not _YM_RE.fullmatch(ym) or not MIN_YEAR <= int(ym[:4]) <= MAX_YEAR:
        raise BudgetError(f"Bad month '{str(ym)[:20]}'")
    return ym


def valid_date(value: str) -> str:
    """'2026-02-29' -> BudgetError (not a leap year); '2028-02-29' -> itself. Only the plain
    YYYY-MM-DD form: date.fromisoformat also takes '20261225' and week dates since Python 3.11."""
    if isinstance(value, str) and _DATE_RE.fullmatch(value) and MIN_YEAR <= int(value[:4]) <= MAX_YEAR:
        try:
            return dt.date.fromisoformat(value).isoformat()
        except ValueError:
            pass
    raise BudgetError(f"Bad date '{str(value)[:20]}'")


def months_between(a: str, b: str) -> int:
    """Whole months from `a` to `b` ('2026-11' -> '2027-02' is 3)."""
    return (int(b[:4]) * 12 + int(b[5:7])) - (int(a[:4]) * 12 + int(a[5:7]))


def add_months(ym: str, n: int) -> str:
    total = int(ym[:4]) * 12 + int(ym[5:7]) - 1 + n
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def goal_progress(*, balance: int, budget: int, goal_cents: int, goal_ym: str | None, ym: str) -> dict:
    """How a category's bank balance stands against its savings goal, as of the end of `ym`.

    The balance already includes `ym`'s budget, so the months that can still add money are the
    ones after `ym` up to and including the goal month.
    status: done / on_track / behind / due (goal month reached, still short) / open (no date).
    """
    need = max(goal_cents - balance, 0)
    out = {"goal_cents": goal_cents, "goal_ym": goal_ym, "saved": balance, "need": need,
           "pct": max(0.0, min(1.0, balance / goal_cents)) if goal_cents else 1.0,
           "months_left": None, "per_month": None, "eta_ym": None}
    if need == 0:
        return {**out, "status": "done"}
    if goal_ym:
        left = months_between(ym, goal_ym)
        out["months_left"] = max(left, 0)
        if left <= 0:
            return {**out, "status": "due"}
        per = -(-need // left)  # round up to the cent
        out["per_month"] = per
        return {**out, "status": "on_track" if budget >= per else "behind"}
    if budget > 0:
        out["eta_ym"] = add_months(ym, -(-need // budget))
    return {**out, "status": "open"}


PER_YEAR = {"monthly": 12, "quarterly": 4, "yearly": 1}


def bill_yearly_cents(conn, category_id: int) -> int:
    """What a category's active bills cost in a year, exactly (whole cents)."""
    rows = conn.execute(
        "SELECT amount_cents, frequency FROM bills WHERE category_id=? AND active=1",
        (category_id,),
    ).fetchall()
    return sum(r["amount_cents"] * PER_YEAR[r["frequency"]] for r in rows)


def bill_yearly_by_category(conn) -> dict[int, int]:
    """bill_yearly_cents for every category at once, in one grouped query.

    Month rollover and the bill-budget refresh used to run one query per category (and per
    month). sum(amount) * n equals sum(amount * n) for whole cents, so the totals are identical.
    Categories without active bills are absent: use .get(id, 0)."""
    out: dict[int, int] = {}
    for r in conn.execute(
        "SELECT category_id, frequency, sum(amount_cents) AS cents FROM bills "
        "WHERE active=1 AND category_id IS NOT NULL GROUP BY category_id, frequency"
    ):
        out[r["category_id"]] = out.get(r["category_id"], 0) + r["cents"] * PER_YEAR[r["frequency"]]
    return out


def bill_monthly_cents(conn, category_id: int, yearly: int | None = None) -> int:
    """The usual monthly amount (shown as the category's monthly budget)."""
    total = bill_yearly_cents(conn, category_id) if yearly is None else yearly
    return round(Fraction(total, 12))


def bill_month_cents(conn, category_id: int, ym: str, yearly: int | None = None) -> int:
    """This month's share of the yearly bills. Leftover cents are spread across the year so the
    12 months add up to the yearly cost exactly: a $100.00 yearly bill gives $8.33 in most months
    and $8.34 in four, never $99.96 a year. Pass `yearly` (from bill_yearly_by_category) to skip
    the per-category query."""
    total = bill_yearly_cents(conn, category_id) if yearly is None else yearly
    m = int(ym[5:7])
    return total * m // 12 - total * (m - 1) // 12


def ensure_months(conn, upto: str | None = None) -> None:
    """Create every month from the last existing one through `upto` (default: this month).

    New months copy each active category's current default budget.
    """
    upto = upto or ym_of(clock.household_today(None))
    last = conn.execute("SELECT max(ym) FROM months").fetchone()[0]
    if last is None:
        todo = [upto]
    else:
        todo, ym = [], last
        while ym < upto:
            ym = next_ym(ym)
            todo.append(ym)
    if not todo:
        return
    cats = conn.execute(
        "SELECT id, default_budget_cents, budget_from_bills FROM categories WHERE archived=0"
    ).fetchall()
    yearly = bill_yearly_by_category(conn)
    for ym in todo:
        conn.execute("INSERT OR IGNORE INTO months(ym) VALUES (?)", (ym,))
        conn.executemany(
            "INSERT OR IGNORE INTO month_budgets(ym, category_id, amount_cents) VALUES (?,?,?)",
            [(ym, c["id"], bill_month_cents(conn, c["id"], ym, yearly.get(c["id"], 0)) if c["budget_from_bills"]
              else c["default_budget_cents"])
             for c in cats],
        )


def ym_name(ym: str) -> str:
    """'2026-11' -> 'November 2026' for messages (falls back to the text as given)."""
    try:
        return dt.date(int(ym[:4]), int(ym[5:7]), 1).strftime("%B %Y")
    except (ValueError, TypeError):
        return str(ym)


def month_status(conn, ym: str) -> str:
    row = conn.execute("SELECT status FROM months WHERE ym=?", (ym,)).fetchone()
    if row is None:
        raise BudgetError(f"{ym_name(ym)} isn't set up in this budget yet")
    return row["status"]


def require_open(conn, ym: str) -> None:
    status = month_status(conn, ym)
    if status != "open":
        raise BudgetError(f"{ym_name(ym)} is closed, so it can't be changed. Reopen it from its Month page first.")


def open_months(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT ym FROM months WHERE status='open' ORDER BY ym")]


def close_month(conn, ym: str, user_id: int | None, today: dt.date | None = None) -> None:
    if month_status(conn, ym) == "closed":
        raise BudgetError(f"{ym_name(ym)} is already closed")
    earlier = conn.execute(
        "SELECT min(ym) FROM months WHERE status='open' AND ym < ?", (ym,)
    ).fetchone()[0]
    if earlier:
        raise BudgetError(f"Close {ym_name(earlier)} first. Months close in order, oldest first.")
    current = ym_of(today or clock.household_today(None))
    if ym > current:
        raise BudgetError(f"{ym_name(ym)} hasn't started yet, so it can't be closed.")
    conn.execute(
        "UPDATE months SET status='closed', closed_at=datetime('now'), closed_by=? WHERE ym=?",
        (user_id, ym),
    )
    # Closing the current month early (e.g. on the 29th) opens next month right away,
    # so new entries have somewhere to go.
    if ym == current:
        ensure_months(conn, next_ym(ym))


def reopen_month(conn, ym: str) -> None:
    if month_status(conn, ym) != "closed":
        raise BudgetError(f"{ym_name(ym)} is already open")
    later = conn.execute(
        "SELECT max(ym) FROM months WHERE status='closed' AND ym > ?", (ym,)
    ).fetchone()[0]
    if later:
        raise BudgetError(f"Reopen {ym_name(later)} first. Only the most recently closed month can be reopened.")
    conn.execute("UPDATE months SET status='open', closed_at=NULL, closed_by=NULL WHERE ym=?", (ym,))


# ---------------------------------------------------------------- budgets

def set_month_budget(conn, ym: str, category_id: int, cents: int) -> None:
    require_open(conn, ym)
    conn.execute(
        "INSERT INTO month_budgets(ym, category_id, amount_cents) VALUES (?,?,?) "
        "ON CONFLICT(ym, category_id) DO UPDATE SET amount_cents=excluded.amount_cents",
        (ym, category_id, cents),
    )


def assign_unassigned(conn, ym: str, category_id: int, cents: int) -> None:
    """Give part of Left to assign (income - this month's budgets) a job: add it to one category's
    budget for `ym` only. It can't take more than is unassigned, so Left to assign never goes negative
    this way. Categories whose budget comes from the bills list are refused (the bills would reset it)."""
    require_open(conn, ym)
    if cents <= 0:
        raise BudgetError("Enter an amount")
    cat = conn.execute("SELECT archived, budget_from_bills FROM categories WHERE id=?", (category_id,)).fetchone()
    if not cat or cat["archived"]:
        raise BudgetError("Pick a category")
    if cat["budget_from_bills"]:
        raise BudgetError("That category's budget comes from its bills; pick another")
    income = conn.execute("SELECT COALESCE(sum(amount_cents),0) FROM income WHERE active=1").fetchone()[0]
    budgeted = conn.execute("SELECT COALESCE(sum(amount_cents),0) FROM month_budgets WHERE ym=?", (ym,)).fetchone()[0]
    if cents > income - budgeted:
        raise BudgetError(f"Only {(income - budgeted) / 100:,.2f} is left to assign")
    conn.execute(
        "INSERT INTO month_budgets(ym, category_id, amount_cents) VALUES (?,?,?) "
        "ON CONFLICT(ym, category_id) DO UPDATE SET amount_cents = amount_cents + excluded.amount_cents",
        (ym, category_id, cents))


def set_default_budget(conn, category_id: int, cents: int) -> None:
    """Change a category's default and apply it to every open month (like editing
    'Monthly Spending' in the sheet changed the live month)."""
    conn.execute("UPDATE categories SET default_budget_cents=? WHERE id=?", (cents, category_id))
    for ym in open_months(conn):
        set_month_budget(conn, ym, category_id, cents)


def refresh_bill_budgets(conn, force: bool = False) -> None:
    """Recompute categories whose budget comes from their bill list. Open months get their exact
    share of the year (see bill_month_cents). force=True after the bills themselves change."""
    yearly = bill_yearly_by_category(conn)
    for c in conn.execute("SELECT id, default_budget_cents FROM categories WHERE budget_from_bills=1 AND archived=0").fetchall():
        total = yearly.get(c["id"], 0)
        cents = bill_monthly_cents(conn, c["id"], total)
        if cents != c["default_budget_cents"] or force:
            conn.execute("UPDATE categories SET default_budget_cents=? WHERE id=?", (cents, c["id"]))
            for ym in open_months(conn):
                set_month_budget(conn, ym, c["id"], bill_month_cents(conn, c["id"], ym, total))


# ---------------------------------------------------------------- summaries

def month_pace(ym: str, today: dt.date | None = None) -> float:
    """How far through `ym` we are: 0.0 before it starts, 1.0 once it's over."""
    today = today or clock.household_today(None)
    current = ym_of(today)
    if ym < current:
        return 1.0
    if ym > current:
        return 0.0
    days = (dt.date.fromisoformat(next_ym(ym) + "-01") - dt.timedelta(days=1)).day
    return today.day / days


PACE_SLACK = 0.10   # within 10 points of the month's pace counts as "on pace"
BILL_PAID = 0.90    # a bill bucket that has used 90% of its money counts as paid (bills vary a little)


def category_status(*, track: str, available: int, spent: int, left: int, balance: int, pace: float,
                    bills_done: bool = False) -> str:
    """One word for how a bucket stands this month, for the dashboard icons.

    available = budget + money moved in or added; left = available - spent.
    over / over_bank (its bank is negative too) apply to every bucket. Then by track:
    spending -> fast / on / slow against the month's pace; bill -> paid / part / due (part becomes slow,
    "under budget", once the month is over); saving -> saving.
    A bill bucket is paid once 90% of its money is used, or when every bill on the bills list that is
    due this month has been logged or skipped (bills_done), so a bill that came in low still counts.
    none = nothing budgeted and nothing spent.
    """
    if track == "payback":
        # Someone else's money passing through (a partner's card, a parent's fund): a negative bank
        # means they owe you, not that anything went wrong.
        return "owed" if balance < 0 else "holding" if balance > 0 else "settled"
    if left < 0:
        return "over" if balance >= 0 else "over_bank"
    if track == "saving":
        return "saving"
    if available <= 0:
        return "none"
    used = spent / available
    if track == "bill":
        if used >= BILL_PAID or bills_done:
            return "paid"
        if spent > 0:
            # "Partly paid" only means something while the month is running; once it's over,
            # a bill bucket that used less than its budget simply came in under budget.
            return "slow" if pace >= 1 else "part"
        return "due"
    if used > pace + PACE_SLACK:
        return "fast"
    if used < pace - PACE_SLACK:
        return "slow"
    return "on"


def month_summary(conn, ym: str, today: dt.date | None = None, visible: set[int] | None = None) -> dict:
    """Per-category budget / spent / left for `ym`, plus each envelope's running balance
    (the sheet's 'The Bank') as of the end of `ym`.

    spent is purchases only ('spend' entries). Money moved between envelopes ('move') and money
    added ('add': gifts, refunds) are reported separately as moved / added, both positive = money in.
    left = budget + moved + added - spent, and balance sums that over every month up to `ym`.
    prev_spent is the same category's purchases the month before (None if it wasn't in that month),
    for the "last month" marker on the Month bars. Display only: it doesn't feed any total.
    """
    from . import scope
    ccond = scope.literal("c.id", visible)
    rows = conn.execute(
        f"""
        WITH per AS (
            SELECT mb.ym, mb.category_id, mb.amount_cents AS budget,
                   COALESCE(sum(CASE WHEN t.kind = 'spend' THEN t.amount_cents END), 0) AS spent,
                   -COALESCE(sum(CASE WHEN t.kind = 'move' THEN t.amount_cents END), 0) AS moved,
                   -COALESCE(sum(CASE WHEN t.kind = 'add' THEN t.amount_cents END), 0) AS added,
                   COALESCE(sum(t.amount_cents), 0) AS net
            FROM month_budgets mb
            LEFT JOIN transactions t ON t.ym = mb.ym AND t.category_id = mb.category_id
            GROUP BY mb.ym, mb.category_id
        )
        SELECT c.id, c.name, c.grp, c.sort, c.archived, c.budget_from_bills, c.goal_cents, c.goal_ym, c.track,
               COALESCE(cur.budget, 0) AS budget,
               COALESCE(cur.spent, 0)  AS spent,
               COALESCE(cur.moved, 0)  AS moved,
               COALESCE(cur.added, 0)  AS added,
               COALESCE(cur.net, 0)    AS net,
               (SELECT COALESCE(sum(p.budget - p.net), 0) FROM per p
                 WHERE p.category_id = c.id AND p.ym <= :ym) AS balance,
               cur.category_id IS NOT NULL AS in_month,
               prv.spent AS prev_spent
        FROM categories c
        LEFT JOIN per cur ON cur.category_id = c.id AND cur.ym = :ym
        LEFT JOIN per prv ON prv.category_id = c.id AND prv.ym = :prev
        WHERE {ccond}
        ORDER BY c.archived, c.sort, c.name
        """,
        {"ym": ym, "prev": add_months(ym, -1)},
    ).fetchall()
    pace = month_pace(ym, today)
    # Categories whose bills due this month are all logged or skipped.
    per_cat: dict[int, list[bool]] = {}
    for b in bills_due(conn, ym, visible)["due"]:
        if b["category_id"]:
            per_cat.setdefault(b["category_id"], []).append(bool(b["logged"] or b["skipped"]))
    bills_done = {cid for cid, done in per_cat.items() if all(done)}
    cats = []
    for r in rows:
        d = dict(r)
        net = d.pop("net")
        d["left"] = d["budget"] - net
        d["status"] = category_status(track=d["track"], available=d["budget"] + d["moved"] + d["added"],
                                      spent=d["spent"], left=d["left"], balance=d["balance"], pace=pace,
                                      bills_done=d["id"] in bills_done)
        goal_cents, goal_ym = d.pop("goal_cents"), d.pop("goal_ym")
        d["goal"] = goal_progress(balance=d["balance"], budget=d["budget"], goal_cents=goal_cents,
                                  goal_ym=goal_ym, ym=ym) if goal_cents else None
        # Hide archived categories that have nothing going on.
        if d["archived"] and not d["in_month"] and d["balance"] == 0:
            continue
        cats.append(d)
    # One statement for both: /api/state has a statement budget (tests/test_perf_r15.py).
    econd, eextra = scope.condition("category_id", visible)
    income, has_entries = conn.execute(
        f"SELECT COALESCE(sum(amount_cents),0), EXISTS(SELECT 1 FROM transactions WHERE {econd}) FROM income WHERE active=1",
        eextra).fetchone()
    total_budget = sum(c["budget"] for c in cats)
    return {
        "ym": ym,
        "status": month_status(conn, ym),
        "categories": cats,
        "income": income,
        "budgeted": total_budget,
        "spent": sum(c["spent"] for c in cats),
        "moved": sum(c["moved"] for c in cats),
        "added": sum(c["added"] for c in cats),
        "left": sum(c["left"] for c in cats),
        "pace": pace,
        "bank_total": sum(c["balance"] for c in cats),
        "unassigned": income - total_budget,
        # Any entry in any month. The Bank opens its help card only for a household with none yet.
        "has_entries": has_entries == 1,
    }


def bank_history(conn, visible: set[int] | None = None) -> list[tuple[str, int]]:
    """Total of every envelope's bank at the end of each month: [(ym, cents), ...], oldest first.
    Same basis as month_summary's bank_total (budget minus every entry, month by month).
    `visible` limits it to the categories a scoped person may see."""
    from . import scope
    cond, params = scope.condition("mb.category_id", visible)
    rows = conn.execute(
        f"""WITH per AS (
               SELECT mb.ym, mb.amount_cents - COALESCE(sum(t.amount_cents), 0) AS d
               FROM month_budgets mb
               LEFT JOIN transactions t ON t.ym = mb.ym AND t.category_id = mb.category_id
               WHERE {cond}
               GROUP BY mb.ym, mb.category_id)
           SELECT ym, sum(d) FROM per GROUP BY ym ORDER BY ym""", params).fetchall()
    out, running = [], 0
    for ym, d in rows:
        running += d
        out.append((ym, running))
    return out


# ---------------------------------------------------------------- transactions

def _clean_date(value: str | None) -> str | None:
    return valid_date(value) if value else None


def _clean_intent(value: str | None) -> str | None:
    if not value:
        return None
    value = value.lower()
    if value not in INTENTS:
        raise BudgetError(f"Unknown type '{value}'")
    return value


def _set_tags(conn, tx_id: int, tag_ids: list[int] | None) -> None:
    if tag_ids is None:
        return
    if tag_ids:
        known = {r[0] for r in conn.execute(
            f"SELECT id FROM tags WHERE id IN ({','.join('?' * len(set(tag_ids)))})", list(set(tag_ids)))}
        if len(known) != len(set(tag_ids)):
            raise BudgetError("One of those trackers doesn't exist any more; refresh and try again")
    conn.execute("DELETE FROM transaction_tags WHERE transaction_id=?", (tx_id,))
    conn.executemany(
        "INSERT OR IGNORE INTO transaction_tags(transaction_id, tag_id) VALUES (?,?)",
        [(tx_id, t) for t in tag_ids],
    )


def _require_category(conn, category_id: int, *, active: bool = False) -> None:
    """active=True: new money can't go into a retired category (it's hidden everywhere, so the money
    would be counted but out of sight). Money can still be moved out of one."""
    row = conn.execute("SELECT name, archived FROM categories WHERE id=?", (category_id,)).fetchone()
    if row is None:
        raise BudgetError("Pick a category")
    if active and row["archived"]:
        raise BudgetError(f"{row['name']} is retired, so new money can't go into it. "
                          "Pick another category, or restore it in Settings → Categories.")


def _in_month(conn, ym: str, category_id: int) -> None:
    """Make sure the category is part of `ym` (it may have been created, or restored, after that month
    began, and the month reopened since). Without its month row, an entry there would be saved but
    counted nowhere: not in the month, not in the category's bank. It joins with a $0 budget."""
    conn.execute("INSERT OR IGNORE INTO month_budgets(ym, category_id, amount_cents) VALUES (?,?,0)",
                 (ym, category_id))


def add_entry(conn, *, ym: str, category_id: int, amount_cents: int, kind: str = "spend",
              description: str = "", notes: str = "", date: str | None = None,
              intent: str | None = None, tag_ids: list[int] | None = None,
              reimbursed: bool = False, user_id: int | None = None, source: str = "app",
              fund: bool = False) -> int:
    """Add a spend (positive) or an add-money entry (stored negative). fund: the spend went to the
    emergency fund kept outside the budget, or the added money came from it. It never changes the
    budget maths; it only feeds the Emergency fund page and Reports' Saved tile."""
    if kind not in ("spend", "add"):
        raise BudgetError("Use add_move for moves")
    if amount_cents <= 0:
        raise BudgetError("Amount must be more than zero")
    require_open(conn, ym)
    _require_category(conn, category_id, active=source != "sheet")
    _in_month(conn, ym, category_id)
    signed = amount_cents if kind == "spend" else -amount_cents
    cur = conn.execute(
        """INSERT INTO transactions(ym, category_id, amount_cents, kind, description, notes, date,
                                    intent, reimbursed, entered_by, source, fund, sort)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,
                   (SELECT COALESCE(max(sort),0)+1 FROM transactions WHERE ym=?))""",
        (ym, category_id, signed, kind, description.strip(), notes.strip(), _clean_date(date),
         _clean_intent(intent), int(bool(reimbursed)), user_id, source, int(bool(fund)), ym),
    )
    _set_tags(conn, cur.lastrowid, tag_ids)
    return cur.lastrowid


def add_move(conn, *, ym: str, from_id: int, to_id: int, amount_cents: int, notes: str = "",
             date: str | None = None, user_id: int | None = None) -> str:
    """Move money between envelopes: + on the source, - on the destination."""
    if from_id == to_id:
        raise BudgetError("Pick two different categories")
    if amount_cents <= 0:
        raise BudgetError("Amount must be more than zero")
    require_open(conn, ym)
    _require_category(conn, from_id)
    _require_category(conn, to_id, active=True)
    _in_month(conn, ym, from_id); _in_month(conn, ym, to_id)
    move_id = uuid.uuid4().hex
    names = dict(conn.execute("SELECT id, name FROM categories WHERE id IN (?,?)", (from_id, to_id)).fetchall())
    desc = f"Move {names[from_id]} → {names[to_id]}"
    for cat, signed in ((from_id, amount_cents), (to_id, -amount_cents)):
        conn.execute(
            """INSERT INTO transactions(ym, category_id, amount_cents, kind, move_id, description, notes,
                                        date, entered_by, sort)
               VALUES (?,?,?,'move',?,?,?,?,?, (SELECT COALESCE(max(sort),0)+1 FROM transactions WHERE ym=?))""",
            (ym, cat, signed, move_id, desc, notes.strip(), _clean_date(date), user_id, ym),
        )
    return move_id


def add_split_move(conn, *, ym: str, to_id: int, sources: list[tuple[int, int]], notes: str = "",
                   date: str | None = None, user_id: int | None = None) -> list[str]:
    """Move money into one envelope from several: sources = [(from_id, cents), ...].

    Each source is an ordinary move (its own pair of rows), so editing or deleting one works as
    before. Call inside one tx(conn) so the whole thing is saved, or nothing is.
    """
    if not sources:
        raise BudgetError("Pick at least one category to take money from")
    if len(sources) > 10:
        raise BudgetError("Use 10 or fewer categories in one move")
    froms = [f for f, _ in sources]
    if len(set(froms)) != len(froms):
        raise BudgetError("Each category can only appear once in a move")
    return [add_move(conn, ym=ym, from_id=f, to_id=to_id, amount_cents=c, notes=notes, date=date, user_id=user_id)
            for f, c in sources]


def add_record(conn, *, amount_cents: int, description: str = "", notes: str = "",
               date: str | None = None, tag_ids: list[int] | None = None,
               reimbursed: bool = False, user_id: int | None = None, source: str = "app",
               year: int | None = None, today: dt.date | None = None) -> int:
    """A tracking-only record (not part of any envelope), e.g. trip costs paid with points."""
    if amount_cents == 0:
        raise BudgetError("Amount can't be zero")
    if source == "app" and not tag_ids:
        raise BudgetError("Pick at least one tracker. A tracking-only record counts toward its trackers, so without one it would count toward nothing")
    date = _clean_date(date)
    if not date and year is None and source == "app":
        year = (today or clock.household_today(None)).year
    cur = conn.execute(
        """INSERT INTO transactions(ym, category_id, amount_cents, kind, description, notes, date,
                                    reimbursed, entered_by, source, year)
           VALUES (NULL, NULL, ?, 'record', ?, ?, ?, ?, ?, ?, ?)""",
        (amount_cents, description.strip(), notes.strip(), date, int(bool(reimbursed)),
         user_id, source, year),
    )
    _set_tags(conn, cur.lastrowid, tag_ids)
    return cur.lastrowid


def get_tx(conn, tx_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM transactions WHERE id=?", (tx_id,)).fetchone()
    if row is None:
        raise BudgetError("That entry no longer exists")
    return row


def update_entry(conn, tx_id: int, **fields) -> None:
    """Edit an entry. Moves edit both halves together (amount, notes, date)."""
    row = get_tx(conn, tx_id)
    # Trackers and reimbursed never touch the budget (an HSA pays back long after the month closed; at
    # tax time an old repair turns out to belong on a tracker), so they can change on an entry in a
    # closed month. Anything else there needs the month reopened.
    if row["ym"] and not set(fields) <= {"reimbursed", "tag_ids"}:
        require_open(conn, row["ym"])
    if row["kind"] == "move" and fields.get("tag_ids"):
        raise BudgetError("Moves can't be on a tracker")
    if row["kind"] == "record" and "tag_ids" in fields and not fields["tag_ids"]:
        raise BudgetError("Pick at least one tracker. A tracking-only record counts toward its trackers, so without one it would count toward nothing")
    new_ym = fields.get("ym")
    if new_ym and new_ym != row["ym"]:
        if row["kind"] == "record":
            raise BudgetError("Tracking-only records don't belong to a month")
        require_open(conn, new_ym)

    if row["kind"] == "move":
        sets = {}
        if "amount_cents" in fields:
            if fields["amount_cents"] <= 0:
                raise BudgetError("Amount must be more than zero")
            sets["amount_cents"] = fields["amount_cents"]
        for k in ("notes", "date", "ym"):
            if fields.get(k) is not None:
                sets[k] = _clean_date(fields[k]) if k == "date" else fields[k]
        for half in conn.execute("SELECT id, amount_cents, category_id FROM transactions WHERE move_id=?", (row["move_id"],)).fetchall():
            if "ym" in sets:
                _in_month(conn, sets["ym"], half["category_id"])
            vals = dict(sets)
            if "amount_cents" in vals:
                vals["amount_cents"] = vals["amount_cents"] if half["amount_cents"] > 0 else -vals["amount_cents"]
            _apply(conn, half["id"], vals)
        return

    vals = {}
    if "amount_cents" in fields:
        amt = fields["amount_cents"]
        kind = fields.get("kind", row["kind"])
        if row["kind"] != "record":
            if amt <= 0:
                raise BudgetError("Amount must be more than zero")
            amt = amt if kind == "spend" else -amt
            vals["kind"] = kind
        vals["amount_cents"] = amt
    if fields.get("category_id") is not None and row["kind"] != "record":
        _require_category(conn, fields["category_id"], active=fields["category_id"] != row["category_id"])
        vals["category_id"] = fields["category_id"]
    for k in ("description", "notes"):
        if fields.get(k) is not None:
            vals[k] = fields[k].strip()
    if "date" in fields:
        vals["date"] = _clean_date(fields["date"])
    if "intent" in fields:
        vals["intent"] = _clean_intent(fields["intent"])
    if "reimbursed" in fields and fields["reimbursed"] is not None:
        vals["reimbursed"] = int(bool(fields["reimbursed"]))
    # The fund flag means "sent to" on a spend and "came from" on an add, so switching the kind
    # without saying otherwise clears it rather than flipping its meaning. Records never carry it.
    if row["kind"] != "record":
        if fields.get("fund") is not None:
            vals["fund"] = int(bool(fields["fund"]))
        elif vals.get("kind", row["kind"]) != row["kind"]:
            vals["fund"] = 0
    if new_ym:
        vals["ym"] = new_ym
    if row["kind"] != "record" and ("ym" in vals or "category_id" in vals):
        _in_month(conn, vals.get("ym", row["ym"]), vals.get("category_id", row["category_id"]))
    _apply(conn, tx_id, vals)
    _set_tags(conn, tx_id, fields.get("tag_ids"))


def _apply(conn, tx_id: int, vals: dict) -> None:
    if not vals:
        return
    cols = ", ".join(f"{k}=?" for k in vals)
    conn.execute(f"UPDATE transactions SET {cols}, updated_at=datetime('now') WHERE id=?",
                 (*vals.values(), tx_id))


def delete_entry(conn, tx_id: int) -> None:
    row = get_tx(conn, tx_id)
    if row["ym"]:
        require_open(conn, row["ym"])
    if row["move_id"]:
        conn.execute("DELETE FROM transactions WHERE move_id=?", (row["move_id"],))
    else:
        conn.execute("DELETE FROM transactions WHERE id=?", (tx_id,))


# ---------------------------------------------------------------- reports: budget vs actual

UNCATEGORIZED = "Uncategorized"   # old sheet rows that never counted toward an envelope (left out of Reports)


# Reports → Top places counts shopping only: purchases in months ? .. ?, not sent to the emergency fund, in a
# category that isn't a bill, an investment or the old Uncategorized rows (bills like the mortgage would top every
# list). One rule for the card and for a place's own page, so their counts always agree.
SHOP_WHERE = """t.kind = 'spend' AND t.ym BETWEEN ? AND ? AND t.fund = 0
    AND t.category_id IN (SELECT id FROM categories WHERE NOT is_investment AND track != 'bill' AND name != 'Uncategorized')"""


def top_places(conn, start: str, end: str, limit: int = 500, visible: set[int] | None = None) -> dict:
    """Reports → Top places: shopping (SHOP_WHERE) in months start..end grouped by description (case and spaces
    ignored), with how many, how much, the middle amount, and the category used most (with how many went there).
    Entries with no description can't be grouped; they're totalled as `unnamed`. `visible` limits it to
    the categories a scoped person may see."""
    from . import scope
    cond, cparams = scope.condition("t.category_id", visible)
    rows = conn.execute(
        f"""WITH base AS (
                SELECT lower(trim(t.description)) AS k, trim(t.description) AS d, t.category_id, t.amount_cents AS amt,
                       t.ym, t.sort, t.id FROM transactions t WHERE {SHOP_WHERE} AND {cond} AND trim(t.description) != ''),
            agg AS (SELECT k, count(*) AS n, sum(amt) AS spent FROM base GROUP BY k),
            name AS (SELECT k, d, row_number() OVER (PARTITION BY k ORDER BY ym DESC, sort DESC, id DESC) AS rn FROM base),
            cat AS (SELECT k, category_id, count(*) AS cn,
                           row_number() OVER (PARTITION BY k ORDER BY count(*) DESC, sum(amt) DESC) AS urn
                    FROM base GROUP BY k, category_id),
            ord AS (SELECT k, amt, row_number() OVER (PARTITION BY k ORDER BY amt) AS ar,
                           count(*) OVER (PARTITION BY k) AS ac FROM base),
            med AS (SELECT k, CAST(round(avg(CASE WHEN ar IN ((ac + 1) / 2, (ac + 2) / 2) THEN amt END)) AS INTEGER) AS usual
                    FROM ord GROUP BY k)
            SELECT nm.d AS description, a.n, a.spent AS spent_cents, m.usual AS usual_cents,
                   ct.category_id, ct.cn AS category_n
            FROM agg a JOIN name nm ON nm.k = a.k AND nm.rn = 1 JOIN cat ct ON ct.k = a.k AND ct.urn = 1
            JOIN med m ON m.k = a.k
            ORDER BY a.spent DESC, a.n DESC, nm.d LIMIT ?""", (start, end, *cparams, limit)).fetchall()
    tot = conn.execute(f"""SELECT count(*) AS n, COALESCE(sum(t.amount_cents), 0) AS spent,
                                  COALESCE(sum(CASE WHEN trim(t.description) = '' THEN t.amount_cents END), 0) AS unnamed,
                                  count(CASE WHEN trim(t.description) = '' THEN 1 END) AS unnamed_n
                           FROM transactions t WHERE {SHOP_WHERE} AND {cond}""", (start, end, *cparams)).fetchone()
    return {"places": [dict(r) for r in rows], "total_cents": tot["spent"], "n": tot["n"],
            "unnamed_cents": tot["unnamed"], "unnamed_n": tot["unnamed_n"]}


def report_rows(conn, start: str, end: str, visible: set[int] | None = None) -> list[dict]:
    """Per month and category, months start..end: the month's budget, purchases ('spend'), money added
    ('add', positive = in), money moved ('move', positive = in), and the part of spent that went to the
    emergency fund. The numbers behind Reports, Budget check and the AI connector. `visible` limits it
    to the categories a scoped person may see."""
    from . import scope
    cond, cparams = scope.condition("category_id", visible)
    rows = conn.execute(
        f"""SELECT ym, category_id, sum(budget) AS budget, sum(spent) AS spent, sum(added) AS added,
                  sum(moved) AS moved, sum(to_fund) AS to_fund FROM (
             SELECT ym, category_id, amount_cents AS budget, 0 AS spent, 0 AS added, 0 AS moved, 0 AS to_fund
               FROM month_budgets WHERE ym BETWEEN ? AND ? AND {cond}
             UNION ALL
             SELECT ym, category_id, 0,
                    sum(CASE WHEN kind='spend' THEN amount_cents ELSE 0 END),
                    -sum(CASE WHEN kind='add' THEN amount_cents ELSE 0 END),
                    -sum(CASE WHEN kind='move' THEN amount_cents ELSE 0 END),
                    sum(CASE WHEN kind='spend' AND fund=1 THEN amount_cents ELSE 0 END)
               FROM transactions WHERE ym BETWEEN ? AND ? AND kind IN ('spend','add','move') AND {cond}
               GROUP BY ym, category_id)
           GROUP BY ym, category_id ORDER BY ym""", (start, end, *cparams, start, end, *cparams)).fetchall()
    return [dict(r) for r in rows]


def _avg(total: int, n: int) -> int:
    """total / n to the nearest cent, halves away from zero (so the same on every machine)."""
    q, r = divmod(abs(total) * 2 + n, 2 * n)
    return q if total >= 0 else -q


SUGGEST_MIN_CENTS = 1000      # off by at least $10 a month...
SUGGEST_MIN_SHARE = 0.10      # ...and at least 10% of the budget, or off the same way in 3 of every 4 months
SUGGEST_STEADY = 0.75         #    (steady, like a mortgage's extra payment: small but every month)...
SUGGEST_MIN_MONTHS = 3        # ...over at least 3 months, the same way in most of them
SUGGEST_STEP = 500            # suggestions are rounded up to the next $5


def budget_check_range(conn, months: int, today: dt.date | None = None, include_current: bool = False,
                       end: str | None = None) -> tuple[str, str] | None:
    """The last `months` months ending with the last finished one (or `end`), clipped to the months the
    budget has. None if there's nothing to compare yet."""
    have = [r[0] for r in conn.execute("SELECT ym FROM months ORDER BY ym")]
    if not have:
        return None
    this = ym_of(today or clock.household_today(None))
    last = end or (this if include_current else add_months(this, -1))
    last = min(last, have[-1])
    start = max(add_months(last, -(months - 1)), have[0])
    return (start, last) if start <= last else None


def budget_vs_actual(conn, start: str, end: str, visible: set[int] | None = None) -> list[dict]:
    """Each category's budget against what it really spent, month by month, for start..end (cents).
    A month counts for a category when it had a budget or spending then. The suggestion ("typical
    month") is the average spent rounded up to the next $5, offered only for spending and bill
    categories that were off by at least $10 on average and either by 10% or the same way in at least
    3 of every 4 months (always the same way in most months), over at least 3 months; it's compared with the category's current monthly budget (what Settings would change)."""
    from . import scope
    ccond, cparams = scope.condition("id", visible)
    cats = {r["id"]: dict(r) for r in conn.execute(
        f"""SELECT id, name, grp, sort, archived, track, is_investment, budget_from_bills, default_budget_cents
           FROM categories WHERE {ccond}""", cparams)}
    per: dict[int, list[dict]] = {}
    for r in report_rows(conn, start, end, visible):
        c = cats.get(r["category_id"])
        if c is None or c["name"] == UNCATEGORIZED or not (r["budget"] or r["spent"]):
            continue
        per.setdefault(r["category_id"], []).append(r)
    out = []
    for cid, rs in per.items():
        c = cats[cid]
        n = len(rs)
        tb, ts = sum(r["budget"] for r in rs), sum(r["spent"] for r in rs)
        ab, asp = _avg(tb, n), _avg(ts, n)
        over = sum(r["spent"] > r["budget"] for r in rs)
        under = sum(r["spent"] < r["budget"] for r in rs)
        d = {
            "id": cid, "name": c["name"], "grp": c["grp"], "sort": c["sort"], "archived": c["archived"],
            "track": c["track"], "is_investment": c["is_investment"], "budget_from_bills": c["budget_from_bills"],
            "current_budget": c["default_budget_cents"], "months": n,
            "total_budget": tb, "total_spent": ts, "avg_budget": ab, "avg_spent": asp, "avg_diff": asp - ab,
            "over": over, "under": under, "exact": n - over - under,
            "short": sum(r["spent"] > r["budget"] + r["moved"] + r["added"] for r in rs),
            "biggest": max(({"ym": r["ym"], "spent": r["spent"]} for r in rs), key=lambda x: x["spent"]),
            "series": [{"ym": r["ym"], "budget": r["budget"], "spent": r["spent"]} for r in rs],
            "status": "fits", "suggested": None,
        }
        diff = d["avg_diff"]
        if c["archived"]:
            d["status"] = "retired"
        elif c["track"] in ("saving", "payback"):
            d["status"] = c["track"]
        elif n < SUGGEST_MIN_MONTHS:
            d["status"] = "few"
        elif abs(diff) >= SUGGEST_MIN_CENTS and (same := over if diff > 0 else under) * 2 > n \
                and (abs(diff) >= SUGGEST_MIN_SHARE * ab or same >= SUGGEST_STEADY * n):
            sug = -(-asp // SUGGEST_STEP) * SUGGEST_STEP
            if sug != c["default_budget_cents"]:
                d["suggested"] = sug
                d["status"] = "bills" if c["budget_from_bills"] else "suggest"
        out.append(d)
    out.sort(key=lambda x: (x["archived"], x["sort"], x["name"]))
    return out
