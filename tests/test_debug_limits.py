"""Caps on debug recordings: one active per person, three per household, ten starts an hour."""
import concurrent.futures
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import accounts, main
from tests.test_api import H, client, login, make_household  # noqa: F401 (fixture)

PASSWORD = "correct horse battery"


def add_user(username, hid, role="member"):
    acct = accounts.open_accounts(main.DATA_DIR)
    acct.execute("INSERT INTO users(username, display_name, password_hash, household_id, role) VALUES (?,?,?,?,?)",
                 (username, username.title(), accounts.hash_password(PASSWORD), hid, role))
    acct.close()


def login_as(username):
    c = TestClient(main.app)
    r = c.post("/api/login", headers=H, json={"username": username, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def start(c, **body):
    return c.post("/api/debug/start", headers=H, json=body)


def row_count():
    return main._acct.execute("SELECT COUNT(*) FROM debug_sessions").fetchone()[0]


def active_count(user_id=None):
    sql = "SELECT COUNT(*) FROM debug_sessions WHERE ended_at IS NULL AND ends_at > ?"
    args = [main._utc()]
    if user_id is not None:
        sql += " AND user_id=?"
        args.append(user_id)
    return main._acct.execute(sql, args).fetchone()[0]


def restart_server():
    """Drop every open connection and cached handle, as a process restart does."""
    for conn in list(main._households.values()):
        conn.close()
    main._households.clear()
    if main._acct is not None:
        main._acct.close()
    main._acct = None
    main._synced.clear()


# ---------------------------------------------------------------- cap per person (regression)

def test_second_concurrent_start_by_same_user_is_429(client):
    login(client)
    first = start(client, device="First")
    assert first.status_code == 200, first.text
    second = start(client, device="Second")
    assert second.status_code == 429
    assert second.headers["content-type"].startswith("application/json")
    body = second.json()
    assert set(body) == {"detail"} and isinstance(body["detail"], str)
    assert "already have a debug recording" in body["detail"].lower()
    # The first recording keeps running; nothing new was written.
    sessions = client.get("/api/debug").json()["sessions"]
    assert len(sessions) == 1 and sessions[0]["id"] == first.json()["id"] and sessions[0]["active"] is True
    assert row_count() == 1
    assert active_count() == 1


def test_member_role_has_the_same_caps(client):
    add_user("alex", 1)
    c = login_as("alex")
    assert start(c).status_code == 200
    r = start(c)
    assert r.status_code == 429
    assert r.headers["content-type"].startswith("application/json")
    assert set(r.json()) == {"detail"}


# ---------------------------------------------------------------- cap per household

def test_household_cap_is_three_active_and_separate_households_dont_share(client):
    login(client)                                           # sam, owner of household 1
    for name in ("alex", "blake", "casey"):
        add_user(name, 1)
    started = []
    for name in ("sam", "alex", "blake"):
        c = client if name == "sam" else login_as(name)
        r = start(c, device=name)
        assert r.status_code == 200, (name, r.text)
        started.append(r.json()["id"])
    casey = login_as("casey")
    r = start(casey)
    assert r.status_code == 429
    assert set(r.json()) == {"detail"}
    assert "household" in r.json()["detail"].lower()
    assert row_count() == 3 and active_count() == 3

    # Stopping one frees its household place for the next person.
    assert client.post(f"/api/debug/{started[0]}/stop", headers=H).status_code == 200
    assert start(casey).status_code == 200
    assert active_count() == 3

    # Another household has its own three places, and cannot see the first household's sessions.
    other_hid, _ = make_household(main.DATA_DIR, "Other", "pat")
    for name in ("quinn", "rae", "sue"):
        add_user(name, other_hid)
    pat = login_as("pat")
    assert pat.get("/api/debug").json()["sessions"] == []
    for name in ("pat", "quinn", "rae"):
        c = pat if name == "pat" else login_as(name)
        assert start(c, device=name).status_code == 200, name
    assert start(login_as("sue")).status_code == 429
    assert active_count() == 6

    # A body field naming another household changes nothing: the session belongs to the caller's.
    assert pat.post("/api/debug/start", headers=H, json={"device": "x", "household_id": 1}).status_code == 429
    assert main._acct.execute("SELECT DISTINCT household_id FROM debug_sessions").fetchall()
    assert {r[0] for r in main._acct.execute("SELECT household_id FROM debug_sessions")} == {1, other_hid}


def test_household_members_only_act_on_their_own_sessions(client):
    add_user("alex", 1)
    make_household(main.DATA_DIR, "Other", "pat")
    pat = login_as("pat")
    login(client)
    sid = start(client).json()["id"]
    # Same household member cannot see or stop it either: sessions are per person.
    alex = login_as("alex")
    assert alex.get("/api/debug").json()["sessions"] == []
    for method, path, kw in (("post", f"/api/debug/{sid}/events", {"json": {"events": []}}),
                             ("post", f"/api/debug/{sid}/stop", {}),
                             ("post", f"/api/debug/{sid}/extend", {}),
                             ("delete", f"/api/debug/{sid}", {})):
        assert getattr(alex, method)(path, headers=H, **kw).status_code == 404
        assert getattr(pat, method)(path, headers=H, **kw).status_code == 404


# ---------------------------------------------------------------- slots are freed

def test_stop_frees_the_slot(client):
    login(client)
    sid = start(client).json()["id"]
    assert start(client).status_code == 429
    assert client.post(f"/api/debug/{sid}/stop", headers=H).json()["active"] is False
    assert start(client).status_code == 200


def test_delete_frees_the_slot(client):
    login(client)
    sid = start(client).json()["id"]
    assert client.delete(f"/api/debug/{sid}", headers=H).status_code == 200
    assert start(client).status_code == 200


def test_full_recording_frees_the_slot(client, monkeypatch):
    login(client)
    sid = start(client).json()["id"]
    monkeypatch.setattr(main, "DEBUG_MAX_FILE", 2000)
    r = client.post(f"/api/debug/{sid}/events", headers=H, json={"events": [{"k": "toast", "msg": "y" * 3000}]})
    assert r.status_code == 409 and "full" in r.json()["detail"]
    assert start(client).status_code == 200


def test_expiry_frees_the_slot(client):
    login(client)
    sid = start(client).json()["id"]
    assert start(client).status_code == 429
    main._acct.execute("UPDATE debug_sessions SET ends_at=datetime('now', '-1 minute') WHERE id=?", (sid,))
    assert client.get("/api/debug").json()["sessions"][0]["active"] is False
    assert start(client).status_code == 200


def test_orphaned_recording_does_not_hold_a_slot_forever(client):
    login(client)
    sid = start(client).json()["id"]
    # A client that died never sends stop. The row still expires at ends_at by itself.
    main._acct.execute("UPDATE debug_sessions SET ends_at=? WHERE id=?", (main._utc(-1), sid))
    assert start(client).status_code == 200
    sid2 = client.get("/api/debug").json()["sessions"][0]["id"]
    # Even an orphan with a far-off end is removed once it is 7 days old.
    main._acct.execute("UPDATE debug_sessions SET started_at=datetime('now', '-8 days'), ends_at=datetime('now', '+30 days') WHERE id=?",
                       (sid2,))
    assert start(client).status_code == 200


def test_server_restart_leaves_no_phantom_slot(client):
    login(client)
    sid = start(client).json()["id"]
    restart_server()
    # The running recording is in the database, so it still counts after a restart.
    assert start(client).status_code == 429
    assert client.post(f"/api/debug/{sid}/stop", headers=H).status_code == 200
    restart_server()
    # No in-memory counter survived the restart to claim the stopped session's place.
    assert start(client).status_code == 200


def test_server_restart_does_not_keep_an_expired_slot(client):
    login(client)
    sid = start(client).json()["id"]
    main._acct.execute("UPDATE debug_sessions SET ends_at=datetime('now', '-1 minute') WHERE id=?", (sid,))
    restart_server()
    assert start(client).status_code == 200


# ---------------------------------------------------------------- hourly start limit

def test_ten_starts_an_hour_then_429(client, monkeypatch):
    base = time.time()
    clock = [base]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))
    login(client)
    for _ in range(10):
        r = start(client)
        assert r.status_code == 200, r.text
        sid = r.json()["id"]
        assert client.post(f"/api/debug/{sid}/stop", headers=H).status_code == 200
    r = start(client)
    assert r.status_code == 429
    assert set(r.json()) == {"detail"} and "hour" in r.json()["detail"].lower()
    # A rejected start is not itself counted: this one happens half an hour in, and must not still
    # hold a place once the ten starts from `base` have aged out.
    clock[0] = base + 1800
    assert start(client).status_code == 429
    # Exactly one hour after the first start, all ten places are free again.
    clock[0] = base + 3600
    for _ in range(10):
        r = start(client)
        assert r.status_code == 200, r.text
        assert client.post(f"/api/debug/{r.json()['id']}/stop", headers=H).status_code == 200
    assert start(client).status_code == 429


def test_rejected_active_starts_do_not_use_the_hourly_budget(client):
    login(client)
    sid = start(client).json()["id"]
    # Every one of these is turned away by the one-active-recording rule, not the hourly limit.
    for _ in range(20):
        r = start(client)
        assert r.status_code == 429 and "already have" in r.json()["detail"].lower()
    assert row_count() == 1
    assert client.post(f"/api/debug/{sid}/stop", headers=H).status_code == 200
    # The one successful start counts; the twenty rejected ones must not.
    for _ in range(9):
        r = start(client)
        assert r.status_code == 200, r.text
        assert client.post(f"/api/debug/{r.json()['id']}/stop", headers=H).status_code == 200
    r = start(client)
    assert r.status_code == 429 and "hour" in r.json()["detail"].lower()
    assert row_count() == 10


def test_rejected_household_starts_do_not_use_the_hourly_budget(client):
    login(client)
    for name in ("alex", "blake", "casey"):
        add_user(name, 1)
    for name in ("sam", "alex", "blake"):
        c = client if name == "sam" else login_as(name)
        assert start(c).status_code == 200, name
    casey = login_as("casey")
    for _ in range(12):
        r = start(casey)
        assert r.status_code == 429 and "household" in r.json()["detail"].lower()
    # Free one household place, then casey still has all ten starts for the hour.
    sid = client.get("/api/debug").json()["sessions"][0]["id"]
    assert client.post(f"/api/debug/{sid}/stop", headers=H).status_code == 200
    r = start(casey)
    assert r.status_code == 200, r.text
    assert casey.post(f"/api/debug/{r.json()['id']}/stop", headers=H).status_code == 200
    for _ in range(9):
        r = start(casey)
        assert r.status_code == 200, r.text
        assert casey.post(f"/api/debug/{r.json()['id']}/stop", headers=H).status_code == 200
    r = start(casey)
    assert r.status_code == 429 and "hour" in r.json()["detail"].lower()


def test_hourly_window_edge_exactly(client, monkeypatch):
    base = time.time()
    clock = [base]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))
    login(client)
    for _ in range(10):
        r = start(client)
        assert r.status_code == 200
        assert client.post(f"/api/debug/{r.json()['id']}/stop", headers=H).status_code == 200
    clock[0] = base + 3599.999
    assert start(client).status_code == 429
    clock[0] = base + 3600
    assert start(client).status_code == 200


def test_hourly_limit_is_per_person(client, monkeypatch):
    add_user("alex", 1)
    base = time.time()
    clock = [base]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))
    login(client)
    for _ in range(10):
        r = start(client)
        assert r.status_code == 200
        assert client.post(f"/api/debug/{r.json()['id']}/stop", headers=H).status_code == 200
    assert start(client).status_code == 429
    # Someone else in the household still has their own ten starts.
    assert start(login_as("alex")).status_code == 200


# ---------------------------------------------------------------- API matrix

def test_signed_out_and_missing_header(client):
    anon = TestClient(main.app)
    assert anon.post("/api/debug/start", headers=H, json={}).status_code == 401
    assert anon.get("/api/debug").status_code == 401
    login(client)
    assert client.post("/api/debug/start", json={}).status_code == 403           # no X-Budget header
    assert row_count() == 0


@pytest.mark.parametrize("raw", [b"{not json", b"[]", b'"x"', b"1", b"null"])
def test_bad_json_or_wrong_shape_is_422(client, raw):
    login(client)
    r = client.post("/api/debug/start", headers={**H, "Content-Type": "application/json"}, content=raw)
    assert r.status_code == 422, r.text
    assert row_count() == 0


def test_missing_and_wrong_fields_are_422(client):
    login(client)
    # No body at all.
    assert client.post("/api/debug/start", headers=H).status_code == 422
    for body in ({"device": 5}, {"device": None}, {"device": ["a"]}, {"device": {"x": 1}},
                 {"device": "x" * 201}, {"device": "😀" * 201}):
        r = client.post("/api/debug/start", headers=H, json=body)
        assert r.status_code == 422, (body, r.text)
    assert row_count() == 0
    # Bad bodies did not use up the hourly budget.
    assert start(client).status_code == 200


def test_device_boundary_lengths(client):
    login(client)
    assert start(client, device="x" * 200).status_code == 200
    got = client.get("/api/debug").json()["sessions"][0]
    assert got["device"] == "x" * 200


@pytest.mark.parametrize("sent, stored", [
    ("", ""),
    ("   ", ""),
    (" " * 200, ""),
    ("  padded  ", "padded"),
    ("\tPhone\n", "Phone"),
])
def test_device_is_trimmed_and_whitespace_only_is_empty(client, sent, stored):
    login(client)
    r = start(client, device=sent)
    assert r.status_code == 200, r.text
    assert r.json()["device"] == stored
    assert client.get("/api/debug").json()["sessions"][0]["device"] == stored
    assert main._acct.execute("SELECT device FROM debug_sessions").fetchone()[0] == stored


def test_oversized_body_is_413(client):
    login(client)
    body = b'{"device":"' + b"x" * (3 * 1024 * 1024) + b'"}'
    r = client.post("/api/debug/start", headers={**H, "Content-Type": "application/json"}, content=body)
    assert r.status_code == 413
    assert set(r.json()) == {"detail"}
    assert row_count() == 0
    # A big rejected upload doesn't cost a start.
    assert start(client).status_code == 200


@pytest.mark.parametrize("device", [
    "<img src=x onerror=alert(1)>",
    '"><script>',
    "' OR 1=1--",
    "../../etc/passwd",
    "🚀 Café 预算 مرحبا​",
    "<script>alert(1)</script>🚀" * 5,
])
def test_hostile_device_text_is_stored_as_text(client, device):
    login(client)
    r = start(client, device=device)
    assert r.status_code == 200, r.text
    got = client.get("/api/debug").json()["sessions"][0]
    assert got["device"] == device.strip()
    assert row_count() == 1


def test_double_submit_parallel_starts_exactly_one_succeeds(client):
    tab_a, tab_b = login_as("sam"), login_as("sam")
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda c: start(c).status_code, [tab_a, tab_b]))
    assert sorted(results) == [200, 429], results
    assert active_count() == 1 and row_count() == 1


def test_parallel_household_starts_respect_the_cap(client):
    login(client)
    for name in ("alex", "blake", "casey"):
        add_user(name, 1)
    users = [client] + [login_as(n) for n in ("alex", "blake", "casey")]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda c: start(c).status_code, users))
    assert sorted(results) == [200, 200, 200, 429], results
    assert active_count() == 3 and row_count() == 3
