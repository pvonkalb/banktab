"""The activity log table arrives on existing household databases without touching their data.

`core.init_db` runs on every household open, so the new table and its trigger are created with
`CREATE TABLE IF NOT EXISTS` on old files. This test copies the demo database, widens it to look
like a file from before the activity log existed, reopens it, and checks every old row survived.
"""
import shutil
import sqlite3
from pathlib import Path

from app import accounts, activity, core

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tools import demo  # noqa: E402

ACTIVITY_COLS = ["id", "at", "user_id", "user_name", "action", "summary", "category_id"]


def _raw(path):
    c = sqlite3.connect(path, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


def _snapshot(path, skip=("activity_log",)):
    """Every column and every row of every other table, in rowid order."""
    c = _raw(path)
    try:
        tables = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        snap = {}
        for t in sorted(tables):
            if t in skip:
                continue
            cols = [r[1] for r in c.execute(f'PRAGMA table_info("{t}")')]
            rows = [tuple(r) for r in c.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            snap[t] = (cols, rows)
        return snap
    finally:
        c.close()


def _demo_db(tmp_path):
    demo.build(tmp_path / "demo", months=3, seed=7)
    return next(p for p in (tmp_path / "demo" / "households").glob("*.db")), tmp_path / "demo"


def _make_old(tmp_path):
    """A copy of the demo household folder with the activity log removed, as before this change."""
    src, demo_dir = _demo_db(tmp_path)
    work = tmp_path / "work"
    shutil.copytree(demo_dir, work)
    path = work / "households" / src.name
    c = _raw(path)
    try:
        c.execute("DROP TABLE activity_log")
        c.execute("DROP INDEX IF EXISTS ix_activity_log_category")
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        c.close()
    c = _raw(path)
    try:
        assert c.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name='activity_log'").fetchone()[0] == 0
    finally:
        c.close()
    return work, int(src.stem), path


def test_an_old_database_gets_the_table_with_every_row_intact(tmp_path):
    work, hid, path = _make_old(tmp_path)
    before = _snapshot(path)
    assert before and sum(len(rows) for _, rows in before.values()) > 0

    conn = accounts.open_household(work, hid)
    conn.close()

    assert _snapshot(path) == before
    c = _raw(path)
    try:
        cols = [r["name"] for r in c.execute("PRAGMA table_info(activity_log)")]
        assert cols == ACTIVITY_COLS
        assert c.execute("SELECT COUNT(*) FROM activity_log").fetchone()[0] == 0
        triggers = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND name='activity_log_append_only'")]
        assert triggers == ["activity_log_append_only"]
        index = c.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name='ix_activity_log_category'")
        assert index.fetchone() is not None
    finally:
        c.close()


def test_reopening_a_migrated_database_is_harmless(tmp_path):
    work, hid, path = _make_old(tmp_path)
    accounts.open_household(work, hid).close()
    after_first = _snapshot(path)
    accounts.open_household(work, hid).close()
    accounts.open_household(work, hid).close()
    assert _snapshot(path) == after_first


def test_the_migrated_database_can_record_changes(tmp_path):
    work, hid, path = _make_old(tmp_path)
    conn = accounts.open_household(work, hid)
    try:
        rid = activity.record(conn, {"id": 1, "display_name": "Mike"}, "entry.add",
                              "added $12.50 to Groceries")
        rows = activity.recent(conn)
        assert [r["id"] for r in rows] == [rid]
        assert rows[0]["summary"] == "added $12.50 to Groceries"
    finally:
        conn.close()


def test_a_fresh_demo_database_has_the_table_from_the_start(tmp_path):
    src, _ = _demo_db(tmp_path)
    c = _raw(src)
    try:
        assert [r["name"] for r in c.execute("PRAGMA table_info(activity_log)")] == ACTIVITY_COLS
        assert c.execute("SELECT COUNT(*) FROM activity_log").fetchone()[0] == 0
    finally:
        c.close()
