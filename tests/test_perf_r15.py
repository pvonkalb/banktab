"""Performance: GET /api/state is read-only, uses few queries, is gzipped, and month
rollover still creates each month exactly once. Money columns must not move."""
import datetime as dt
import sqlite3
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import accounts, core, main
from tests.test_api import H, login, make_household, reset_app

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import demo  # noqa: E402

_RealDate = dt.date

# /api/state statements on a warm connection, measured on 2026-12-26: 16 before this work
# (BEGIN IMMEDIATE + max(ym) + COMMIT on every view), 13 after. Raise only with a reason.
STATE_STATEMENTS = 13


def freeze(monkeypatch, day: _RealDate) -> None:
    """Make date.today() return `day` everywhere (app.core and app.main share the module)."""
    class FakeDate(_RealDate):
        @classmethod
        def today(cls):
            return cls(day.year, day.month, day.day)
    monkeypatch.setattr(dt, "date", FakeDate)


@pytest.fixture
def client(tmp_path, monkeypatch):
    reset_app(monkeypatch, tmp_path)
    monkeypatch.setattr(main, "_rolled", {})
    hid, _ = make_household(tmp_path, "Sam & Alex", "sam")
    c = TestClient(main.app)
    c.hid = hid
    yield c
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()


def data_version(probe: sqlite3.Connection) -> int:
    return probe.execute("PRAGMA data_version").fetchone()[0]


def test_state_makes_no_writes(client, tmp_path):
    login(client)
    assert client.get("/api/state").status_code == 200  # opens the household, rolls months once
    path = accounts.household_path(tmp_path, client.hid)
    # data_version changes when any *other* connection commits to the file.
    probe = sqlite3.connect(path)
    before = data_version(probe)
    for ym in (None, core.ym_of(dt.date.today())):
        r = client.get("/api/state", params={"ym": ym} if ym else None)
        assert r.status_code == 200
    assert data_version(probe) == before
    probe.close()


def test_state_query_count(client):
    login(client)
    client.get("/api/state")
    conn = main._households[client.hid]
    seen = []
    conn.set_trace_callback(seen.append)
    try:
        assert client.get("/api/state").status_code == 200
    finally:
        conn.set_trace_callback(None)
    assert not any(s.lstrip().upper().startswith(("BEGIN", "INSERT", "UPDATE", "DELETE")) for s in seen), seen
    assert len(seen) <= STATE_STATEMENTS, seen


def test_gzip_keeps_security_headers(client):
    login(client)
    r = client.get("/api/state", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "accept-encoding" in r.headers["vary"].lower()
    # Without Accept-Encoding the body is sent as is.
    plain = client.get("/api/state", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
    # Small bodies (under 1000 bytes) are not worth compressing.
    small = client.get("/api/me", headers={"Accept-Encoding": "gzip"})
    assert len(small.content) < 1000 and "content-encoding" not in small.headers


def months_of(c):
    return [m["ym"] for m in c.get("/api/state").json()["months"]]


@pytest.mark.parametrize("first,second,new", [
    (_RealDate(2027, 12, 31), _RealDate(2028, 1, 1), "2028-01"),   # year change
    (_RealDate(2028, 2, 28), _RealDate(2028, 2, 29), None),        # leap day, same month
    (_RealDate(2028, 2, 29), _RealDate(2028, 3, 1), "2028-03"),    # leap day -> March
    (_RealDate(2026, 11, 30), _RealDate(2027, 2, 1), "2027-02"),   # app idle for two months
])
def test_rollover_frozen_clock(client, monkeypatch, first, second, new):
    freeze(monkeypatch, first)
    login(client)
    assert months_of(client)[-1] == core.ym_of(first)
    freeze(monkeypatch, second)
    months = months_of(client)
    assert months[-1] == (new or core.ym_of(first))
    assert len(months) == len(set(months))
    conn = main._households[client.hid]
    # Each month has exactly one budget row per active category.
    dup = conn.execute("SELECT ym, category_id, count(*) n FROM month_budgets GROUP BY 1, 2 HAVING n > 1").fetchall()
    assert dup == []
    if new == "2027-02":
        assert "2027-01" in months  # skipped months are filled in, as before


def test_two_tabs_at_rollover_create_one_month(client, monkeypatch):
    freeze(monkeypatch, _RealDate(2027, 12, 31))
    login(client)
    client.get("/api/state")
    other = TestClient(main.app)
    other.cookies = client.cookies
    freeze(monkeypatch, _RealDate(2028, 1, 1))
    results = []
    tabs = [threading.Thread(target=lambda c=c: results.append(c.get("/api/state").status_code)) for c in (client, other)]
    for t in tabs:
        t.start()
    for t in tabs:
        t.join()
    assert results == [200, 200]
    conn = main._households[client.hid]
    assert conn.execute("SELECT count(*) FROM months WHERE ym='2028-01'").fetchone()[0] == 1
    cats = conn.execute("SELECT count(*) FROM categories WHERE archived=0").fetchone()[0]
    assert conn.execute("SELECT count(*) FROM month_budgets WHERE ym='2028-01'").fetchone()[0] == cats


def test_replaced_database_is_rolled_again(client, monkeypatch):
    """The rollover cache is per connection: a restored or reopened file is checked again."""
    login(client)
    client.get("/api/state")
    main.close_household(client.hid)
    conn = accounts.open_household(main.DATA_DIR, client.hid)
    conn.execute("DELETE FROM month_budgets")
    conn.execute("DELETE FROM months")
    conn.close()
    assert months_of(client) == [core.ym_of(dt.date.today())]


# ---------------------------------------------------------------- money regression on a demo copy

def cents_dump(conn) -> dict:
    out = {}
    for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})") if r[1].endswith("_cents")]
        if cols:
            out[table] = conn.execute(f"SELECT rowid, {', '.join(cols)} FROM {table} ORDER BY rowid").fetchall()
    return out


@pytest.fixture(scope="module")
def demo_db(tmp_path_factory):
    data = tmp_path_factory.mktemp("demo120")
    demo.build(data, 120, 7)
    return data


def test_cents_unchanged_by_page_views(demo_db, tmp_path, monkeypatch):
    import shutil
    copy = tmp_path / "copy"
    shutil.copytree(demo_db, copy)
    reset_app(monkeypatch, copy)
    monkeypatch.setattr(main, "_rolled", {})
    path = accounts.household_path(copy, 1)
    before = cents_dump(sqlite3.connect(path))
    with TestClient(main.app) as c:
        user = sqlite3.connect(accounts.accounts_path(copy)).execute(
            "SELECT username FROM users ORDER BY id").fetchone()[0]
        main._hits.clear()
        # demo passwords are random; log in by minting a session the same way the app does.
        aconn = accounts.open_accounts(copy)
        uid = aconn.execute("SELECT id FROM users WHERE username=?", (user,)).fetchone()[0]
        token = "r15-test-token"
        aconn.execute("INSERT INTO sessions(token_hash, user_id, expires_at) VALUES (?,?,datetime('now','+1 day'))",
                      (accounts.sha(token), uid))
        aconn.commit()
        aconn.close()
        c.cookies.set(main.COOKIE, token)
        for _ in range(3):
            assert c.get("/api/state").status_code == 200
        for conn in list(main._households.values()) + [main._acct]:
            if conn:
                conn.close()
        main._acct, main._households = None, {}
    assert cents_dump(sqlite3.connect(path)) == before


def test_grouped_bill_totals_match_per_category(demo_db):
    conn = accounts.open_household(demo_db, 1)
    grouped = core.bill_yearly_by_category(conn)
    for (cid,) in conn.execute("SELECT id FROM categories"):
        assert grouped.get(cid, 0) == core.bill_yearly_cents(conn, cid)
        for m in range(1, 13):
            ym = f"2027-{m:02d}"
            assert core.bill_month_cents(conn, cid, ym, grouped.get(cid, 0)) == core.bill_month_cents(conn, cid, ym)
    conn.close()
