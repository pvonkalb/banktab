"""The household activity log: who changed what, in plain words.

One row per change, stored in the household's own budget database (so it is removed with the
household and can never be read from another one). Rows are append-only: the app never edits
them, and a trigger refuses an UPDATE. The oldest rows are trimmed once there are more than
ACTIVITY_KEEP of them, so the table can't grow without limit.

What is stored is the person's id and display name at the time, a machine action key, a short
plain-words summary and the category it touched, if any. Never a password, token or email: the
caller hands over plain strings and this module copies only the id and display name from the
person dict. Amounts are text inside the summary, formatted by the caller.

Why a plain summary instead of a structured diff: the log is read by people, and the same words
work in the API and on the screen. The action key is enough to filter on later.
"""
from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

# Rows kept per household; the oldest go when a new one arrives past this.
ACTIVITY_KEEP = 10_000
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_SUMMARY = 300      # characters of plain words; the list stays readable and rows stay small
MAX_NAME = 120         # display name kept with the row
MAX_ACTION = 40
ID_MAX = 2**63          # SQLite stores signed 64-bit integers; anything bigger is refused here

SYSTEM_NAME = "System"   # for changes nobody is signed in for (e.g. the month rollover)
UNKNOWN_NAME = "Someone"

# Every action key the app records. One key per kind of change, so the API can refuse a filter
# value it doesn't know and a typo at a write fails loudly instead of storing an unfilterable row.
# The keys are the API's `action` filter values; keep this list in step with the routes.
ACTIONS = frozenset({
    "setup.done",
    "entry.add", "entry.edit", "entry.delete", "entry.move", "entry.import",
    "bill.add", "bill.edit", "bill.delete", "bill.log", "bill.skip",
    "category.add", "category.edit",
    "month.close", "month.reopen", "month.budget", "month.assign",
    "income.add", "income.edit", "income.delete",
    "vault.add", "vault.edit", "vault.delete", "vault.balance", "vault.positions",
    "card.add", "card.edit", "card.delete", "card.import",
    "tag.add", "tag.edit", "tag.delete",
    "category_tag.add", "category_tag.edit", "category_tag.delete",
    "fund.set",
    "household.rename", "household.invite", "household.invite_cancel", "household.role", "household.scope",
    "household.remove", "household.transfer", "household.delete", "household.rollover",
})

_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}")

_COLS = "id, at, user_id, user_name, action, summary, category_id"


def _clean_text(value: Any, what: str) -> str:
    """One line of plain text: control characters become spaces, whitespace runs collapse.

    Lone UTF-16 surrogates become U+FFFD: JSON bodies can carry `\\ud800`, and SQLite refuses
    text that isn't valid UTF-8. Paired surrogates arrive already joined by the JSON decoder."""
    if not isinstance(value, str):
        raise ValueError(f"{what} must be text")
    chars = []
    for ch in value:
        cat = unicodedata.category(ch)
        if cat == "Cc":
            chars.append(" ")
        elif cat == "Cs":
            chars.append("�")
        else:
            chars.append(ch)
    return " ".join("".join(chars).split())


def _cap(text: str, limit: int) -> str:
    """Cut to `limit` characters, ending with an ellipsis when something was dropped."""
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _positive_int(value: Any, what: str) -> int:
    """A row id: a real int (not True/False, which are ints in Python) of 1 or more."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value >= ID_MAX:
        raise ValueError(f"{what} must be a whole number of 1 or more")
    return value


def _check_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError("limit must be a whole number of 0 or more")
    return min(limit, MAX_LIMIT)


def record(conn, user: Mapping[str, Any] | None, action: str, summary: str, *,
           category_id: int | None = None, at: str | None = None) -> int:
    """Add one row and return its id. Runs in the caller's transaction: wrap the change and this
    call in `with core.tx(conn):` so a failed change leaves no row behind.

    `user` is the signed-in person's dict (only `id` and `display_name` are read) or None for a
    change made by the app itself. `summary` must say what changed in plain words."""
    if not isinstance(action, str) or action not in ACTIONS:
        raise ValueError("action must be one of the known actions, like 'entry.add'")
    text = _cap(_clean_text(summary, "summary"), MAX_SUMMARY)
    if not text:
        raise ValueError("summary can't be empty")
    if user is None:
        user_id, user_name = None, SYSTEM_NAME
    elif isinstance(user, Mapping):
        user_id = _positive_int(user.get("id"), "user id")
        raw_name = user.get("display_name")
        user_name = _cap(_clean_text(raw_name, "display name"), MAX_NAME) if raw_name is not None else ""
        user_name = user_name or UNKNOWN_NAME
    else:
        raise ValueError("user must be a mapping or None")
    if category_id is not None:
        category_id = _positive_int(category_id, "category id")
    if at is not None:
        if not isinstance(at, str) or not _TIME_RE.fullmatch(at):
            raise ValueError("at must look like 'YYYY-MM-DD HH:MM:SS' in UTC")
        try:
            dt.datetime.strptime(at, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            raise ValueError("at must be a real date and time") from None
    cur = conn.execute(
        "INSERT INTO activity_log(at, user_id, user_name, action, summary, category_id) "
        "VALUES (COALESCE(?, datetime('now')), ?, ?, ?, ?, ?)",
        (at, user_id, user_name, action, text, category_id))
    rid = cur.lastrowid
    # A cap of 0 still keeps the row just recorded: an empty log right after a change would be wrong.
    trim(conn, keep=max(1, ACTIVITY_KEEP))
    return rid


def trim(conn, keep: int | None = None) -> int:
    """Delete the oldest rows beyond `keep` (default ACTIVITY_KEEP) and return how many went.
    Ids come from AUTOINCREMENT, so id order is the order changes were recorded."""
    if keep is None:
        keep = ACTIVITY_KEEP
    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 0:
        raise ValueError("keep must be a whole number of 0 or more")
    if keep == 0:
        return conn.execute("DELETE FROM activity_log").rowcount
    # The id of the keep-th newest row: everything older than it goes. When there are fewer
    # rows than `keep`, the subquery is NULL and `id < NULL` matches nothing. SQLite binds the
    # OFFSET as a signed 64-bit integer, so a keep past ID_MAX is clamped: it keeps everything
    # anyway (the largest possible id is ID_MAX - 1) and must not raise OverflowError.
    return conn.execute(
        "DELETE FROM activity_log WHERE id < "
        "(SELECT id FROM activity_log ORDER BY id DESC LIMIT 1 OFFSET ?)",
        (min(keep, ID_MAX) - 1,)).rowcount


def count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM activity_log").fetchone()[0]


def _where(before: int | None, category_id: int | None,
           action: str | None = None) -> tuple[str, list]:
    clauses, args = [], []
    if before is not None:
        clauses.append("id < ?")
        args.append(_positive_int(before, "before"))
    if category_id is not None:
        clauses.append("category_id = ?")
        args.append(_positive_int(category_id, "category id"))
    if action is not None:
        if not isinstance(action, str) or action not in ACTIONS:
            raise ValueError("action must be one of the known actions, like 'entry.add'")
        clauses.append("action = ?")
        args.append(action)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", args


def recent(conn, *, before: int | None = None, limit: int = DEFAULT_LIMIT,
           category_id: int | None = None, action: str | None = None) -> list[dict]:
    """Rows newest first. `before` is the id to start below (the cursor from the last page);
    `limit` is capped at MAX_LIMIT; `category_id` and `action` narrow to one category or action."""
    limit = _check_limit(limit)
    where, args = _where(before, category_id, action)
    if limit == 0:
        return []
    rows = conn.execute(f"SELECT {_COLS} FROM activity_log{where} ORDER BY id DESC LIMIT ?",
                        (*args, limit)).fetchall()
    return [dict(r) for r in rows]


def page(conn, *, before: int | None = None, limit: int = DEFAULT_LIMIT,
         category_id: int | None = None, action: str | None = None) -> dict:
    """One page for the API: `items`, `next_before` (the cursor for the next page, or None on the
    last page) and `total_kept` (how many rows the household still has within the cap).

    `total_kept` is always the household's whole kept log, not the size of the filtered or
    remaining pages: `before`, `limit`, `category_id` and `action` never change it."""
    limit = _check_limit(limit)
    where, args = _where(before, category_id, action)
    rows = [] if limit == 0 else [dict(r) for r in conn.execute(
        f"SELECT {_COLS} FROM activity_log{where} ORDER BY id DESC LIMIT ?",
        (*args, limit + 1)).fetchall()]
    more = len(rows) > limit
    items = rows[:limit]
    return {"items": items,
            "next_before": items[-1]["id"] if more and limit else None,
            "total_kept": count(conn)}
