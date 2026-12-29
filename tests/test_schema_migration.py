"""Migration test for core._allow_payback_track .

That function rewrites sqlite_master on real household databases, so it gets its own tests:
old schema -> new schema with data intact, idempotent, and clean rollback on failure.
Docs: https://www.sqlite.org/pragma.html#pragma_writable_schema and
https://www.sqlite.org/lang_altertable.html (section "Making Other Kinds Of Table Schema Changes").
"""
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

from app import accounts, core

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tools import demo  # noqa: E402

NEW = "'spending', 'bill', 'saving', 'payback')"
OLD = "'spending', 'bill', 'saving')"


def _raw(path):
    c = sqlite3.connect(path, isolation_level=None)
    c.row_factory = sqlite3.Row
    return c


def _categories_sql(path):
    c = _raw(path)
    try:
        return c.execute("SELECT sql FROM sqlite_master WHERE name='categories'").fetchone()[0]
    finally:
        c.close()


def _snapshot(path):
    """Row counts and the sum of every *_cents column in every table."""
    c = _raw(path)
    try:
        out = {}
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        for t in tables:
            out[(t, "count")] = c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
            for col in c.execute(f'PRAGMA table_info("{t}")'):
                if col["name"].endswith("_cents"):
                    out[(t, col["name"])] = c.execute(f'SELECT SUM("{col["name"]}") FROM "{t}"').fetchone()[0]
        return out
    finally:
        c.close()


@pytest.fixture
def old_db(tmp_path):
    """A demo household database downgraded to the pre-'payback' CHECK constraint."""
    demo.build(tmp_path / "demo", months=3, seed=7)
    src = next((tmp_path / "demo").rglob("household*.db"), None) or next(
        p for p in (tmp_path / "demo").rglob("*.db") if "account" not in p.name)
    path = tmp_path / "old.db"
    shutil.copy(src, path)
    c = _raw(path)
    assert c.execute("SELECT COUNT(*) FROM categories WHERE track='payback'").fetchone()[0] == 0
    c.execute("PRAGMA writable_schema=ON")
    c.execute("UPDATE sqlite_master SET sql=replace(sql, ?, ?) WHERE name='categories'", (NEW, OLD))
    v = c.execute("PRAGMA schema_version").fetchone()[0]
    c.execute(f"PRAGMA schema_version={v + 1}")
    c.execute("PRAGMA writable_schema=OFF")
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.close()
    assert OLD in _categories_sql(path) and "'payback'" not in _categories_sql(path)
    return path


def test_old_database_is_migrated_with_data_intact(old_db):
    before = _snapshot(old_db)
    assert before[("categories", "count")] > 0 and before[("transactions", "count")] > 0
    conn = core.connect(old_db)
    core.init_db(conn)
    assert NEW in conn.execute("SELECT sql FROM sqlite_master WHERE name='categories'").fetchone()[0]
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.execute("INSERT INTO categories(name, track) VALUES ('Owed back', 'payback')")
    conn.execute("DELETE FROM categories WHERE name='Owed back'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO categories(name, track) VALUES ('Bad', 'nonsense')")
    conn.close()
    assert _snapshot(old_db) == before


def test_open_household_migrates(tmp_path, old_db):
    data = tmp_path / "data"
    target = accounts.household_path(data, 1)
    target.parent.mkdir(parents=True)
    shutil.copy(old_db, target)
    accounts.open_household(data, 1).close()
    assert NEW in _categories_sql(target)


def test_running_twice_is_a_noop(old_db):
    conn = core.connect(old_db)
    core.init_db(conn)
    conn.close()
    once_sql, once = _categories_sql(old_db), _snapshot(old_db)
    conn = core.connect(old_db)
    version = conn.execute("PRAGMA schema_version").fetchone()[0]
    core._allow_payback_track(conn)
    assert conn.execute("PRAGMA schema_version").fetchone()[0] == version  # nothing rewritten
    conn.close()
    assert _categories_sql(old_db) == once_sql and _snapshot(old_db) == once


def test_table_missing_is_a_noop(tmp_path):
    conn = core.connect(tmp_path / "empty.db")
    core._allow_payback_track(conn)  # no categories table: must not raise
    conn.close()


def test_failure_mid_rewrite_rolls_back(old_db):
    before, sql_before = _snapshot(old_db), _categories_sql(old_db)
    conn = core.connect(old_db)
    version = conn.execute("PRAGMA schema_version").fetchone()[0]

    real = conn

    class Wrapper:
        """Fails the schema_version bump, i.e. after sqlite_master was already edited."""
        def execute(self, sql, *a):
            if sql.startswith("PRAGMA schema_version=") :
                raise sqlite3.OperationalError("simulated failure")
            return real.execute(sql, *a)

    with pytest.raises(sqlite3.OperationalError, match="simulated"):
        core._allow_payback_track(Wrapper())
    assert real.execute("PRAGMA writable_schema").fetchone()[0] == 0  # switched back off
    assert not real.in_transaction
    assert real.execute("PRAGMA schema_version").fetchone()[0] == version
    real.close()
    assert _categories_sql(old_db) == sql_before and OLD in sql_before
    assert _snapshot(old_db) == before
    c = _raw(old_db)
    assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    c.execute("INSERT INTO categories(name, track) VALUES ('ok', 'saving')")  # still usable
    c.close()
    # and a later normal open still migrates it
    conn = core.connect(old_db)
    core.init_db(conn)
    assert NEW in _categories_sql(old_db)
    conn.close()


def test_failed_integrity_check_is_reported(old_db, monkeypatch):
    conn = core.connect(old_db)

    class Wrapper:
        def execute(self, sql, *a):
            cur = conn.execute(sql, *a)
            if sql == "PRAGMA integrity_check":
                class R:
                    def fetchone(self_inner):
                        return ("row 1 missing from index",)
                return R()
            return cur

    with pytest.raises(RuntimeError, match="integrity check"):
        core._allow_payback_track(Wrapper())
    conn.close()
