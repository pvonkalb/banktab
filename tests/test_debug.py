"""Debug mode: one person records a flow; only they can see or change their sessions."""
import json

from fastapi.testclient import TestClient

from app import accounts, main
from tests.test_api import H, client, login, make_household  # noqa: F401 (fixture)


def add_user(data_dir, username, hid, password="correct horse battery"):
    acct = accounts.open_accounts(data_dir)
    acct.execute("INSERT INTO users(username, display_name, password_hash, household_id, role) VALUES (?,?,?,?,'member')",
                 (username, username.title(), accounts.hash_password(password), hid))
    acct.close()


def login_as(username):
    c = TestClient(main.app)
    assert c.post("/api/login", headers=H, json={"username": username, "password": "correct horse battery"}).status_code == 200
    return c


def lines(sid):
    return [json.loads(x) for x in (main.DATA_DIR / "debug" / f"{sid}.jsonl").read_text(encoding="utf-8").splitlines()]


def test_debug_session_flow(client):
    login(client)
    assert client.get("/api/debug").json()["sessions"] == []
    assert client.post("/api/debug/start", json={"device": "x"}).status_code == 403          # needs the header
    s = client.post("/api/debug/start", headers=H, json={"device": "Windows · Edge"}).json()
    assert s["active"] and 3500 <= s["left_s"] <= 3600 and s["steps"] == 0
    ev = [{"k": "screen", "t": "2026-12-04T20:00:00Z", "hash": "#/month"},
          {"k": "api", "m": "POST", "p": "/api/entries", "s": 200, "ms": 12, "body": {"amount_cents": 1234, "description": "costco"}},
          {"k": "note", "text": "looks off", "screen": "Groceries $1.00"},
          {"k": "bogus"}, {"k": "start"}]
    r = client.post(f"/api/debug/{s['id']}/events", headers=H, json={"events": ev})
    assert r.json() == {"ok": True, "saved": 3}
    got = client.get("/api/debug").json()["sessions"][0]
    assert (got["steps"], got["notes"]) == (2, 1)
    saved = lines(s["id"])
    assert [e["k"] for e in saved] == ["start", "screen", "api", "note"]
    assert saved[2]["body"] == {"amount_cents": 1234, "description": "costco"} and all("at" in e for e in saved)
    # extend: +1 hour each time, at most 4 hours from the start
    for _ in range(3):
        assert client.post(f"/api/debug/{s['id']}/extend", headers=H).status_code == 200
    assert client.post(f"/api/debug/{s['id']}/extend", headers=H).status_code == 400
    # stop: no more events
    assert client.post(f"/api/debug/{s['id']}/stop", headers=H).json()["active"] is False
    assert lines(s["id"])[-1]["k"] == "stop"
    assert client.post(f"/api/debug/{s['id']}/events", headers=H, json={"events": ev}).status_code == 409
    assert client.post(f"/api/debug/{s['id']}/extend", headers=H).status_code == 409
    # delete removes the row and the file
    assert client.delete(f"/api/debug/{s['id']}", headers=H).json() == {"ok": True}
    assert client.get("/api/debug").json()["sessions"] == []
    assert not (main.DATA_DIR / "debug" / f"{s['id']}.jsonl").exists()


def test_debug_scrubs_secrets(client):
    login(client)
    sid = client.post("/api/debug/start", headers=H, json={}).json()["id"]
    ev = [{"k": "api", "m": "POST", "p": "/api/account/password", "s": 200, "body": {"current": "hunter2hunter2", "new": "x" * 12}},
          {"k": "api", "m": "POST", "p": "/api/login/2fa", "s": 401, "body": {"code": "123456"}},
          {"k": "api", "m": "PATCH", "p": "/api/categories/1", "s": 200,
           "body": {"name": "Food", "password": "p", "nested": [{"totp_secret": "S", "recovery_codes": ["a"], "ok": 1}]}},
          {"k": "toast", "msg": "x" * 50000}]
    client.post(f"/api/debug/{sid}/events", headers=H, json={"events": ev})
    raw = (main.DATA_DIR / "debug" / f"{sid}.jsonl").read_text(encoding="utf-8")
    assert "hunter2" not in raw and "123456" not in raw and '"S"' not in raw
    saved = lines(sid)
    assert "body" not in saved[1] and "body" not in saved[2]                       # private paths: no body at all
    assert saved[3]["body"] == {"name": "Food", "password": "•••", "nested": [{"totp_secret": "•••", "recovery_codes": "•••", "ok": 1}]}
    assert len(saved[4]["msg"]) == 20000


def test_debug_sessions_are_private(client, tmp_path):
    login(client)
    sid = client.post("/api/debug/start", headers=H, json={}).json()["id"]
    add_user(tmp_path, "alex", 1)                                     # same household
    other_hid, _ = make_household(tmp_path, "Other", "pat")           # another household
    for who in ("alex", "pat"):
        c = login_as(who)
        assert c.get("/api/debug").json()["sessions"] == []
        for method, path in (("post", f"/api/debug/{sid}/events"), ("post", f"/api/debug/{sid}/stop"),
                             ("post", f"/api/debug/{sid}/extend"), ("delete", f"/api/debug/{sid}")):
            kw = {"json": {"events": []}} if path.endswith("events") else {}
            assert getattr(c, method)(path, headers=H, **kw).status_code == 404, (who, path)
    assert client.get("/api/debug").json()["sessions"][0]["active"] is True
    assert client.post("/api/debug/..%2Faccounts/stop", headers=H).status_code in (404, 405)
    assert client.post("/api/debug/../stop", headers=H).status_code in (404, 405)
    assert client.delete("/api/debug/x.jsonl", headers=H).status_code == 404
    # logged out: nothing
    c = TestClient(main.app)
    assert c.get("/api/debug").status_code == 401
    assert c.post(f"/api/debug/{sid}/events", headers=H, json={"events": []}).status_code == 401


def test_debug_one_session_at_a_time_and_limits(client, monkeypatch):
    login(client)
    a = client.post("/api/debug/start", headers=H, json={}).json()["id"]
    assert client.post("/api/debug/start", headers=H, json={}).status_code == 429     # one at a time; the first keeps going
    by = {s["id"]: s for s in client.get("/api/debug").json()["sessions"]}
    assert list(by) == [a] and by[a]["active"] is True
    assert client.post(f"/api/debug/{a}/events", headers=H, json={"events": [{"k": "tap"}] * 201}).status_code == 422
    assert client.post("/api/debug/start", headers=H, json={"device": "x" * 201}).status_code == 422
    # a full session turns itself off, and then a new one can start
    monkeypatch.setattr(main, "DEBUG_MAX_FILE", 2000)
    r = client.post(f"/api/debug/{a}/events", headers=H, json={"events": [{"k": "toast", "msg": "y" * 3000}]})
    assert r.status_code == 409 and "full" in r.json()["detail"]
    assert next(s for s in client.get("/api/debug").json()["sessions"] if s["id"] == a)["active"] is False
    assert client.post(f"/api/debug/{a}/events", headers=H, json={"events": []}).status_code == 409
    assert client.post("/api/debug/start", headers=H, json={}).status_code == 200


def test_debug_expires_and_cleans_up(client):
    login(client)
    sid = client.post("/api/debug/start", headers=H, json={}).json()["id"]
    acct = main._acct
    acct.execute("UPDATE debug_sessions SET ends_at=datetime('now', '-1 minute') WHERE id=?", (sid,))
    assert client.post(f"/api/debug/{sid}/events", headers=H, json={"events": [{"k": "tap"}]}).status_code == 409
    assert client.get("/api/debug").json()["sessions"][0]["active"] is False
    # older than 7 days: gone, with its file; a stray file with no session goes too
    stray = main.DATA_DIR / "debug" / "strayfile_abcdefghijk.jsonl"
    stray.write_text("{}\n")
    acct.execute("UPDATE debug_sessions SET started_at=datetime('now', '-8 days') WHERE id=?", (sid,))
    assert client.get("/api/debug").json()["sessions"] == []
    assert not (main.DATA_DIR / "debug" / f"{sid}.jsonl").exists() and not stray.exists()


def test_debug_never_touches_the_budget(client):
    login(client)
    before = client.get("/api/state").json()["summary"]
    sid = client.post("/api/debug/start", headers=H, json={}).json()["id"]
    client.post(f"/api/debug/{sid}/events", headers=H, json={"events": [{"k": "note", "text": "hi"}]})
    client.post(f"/api/debug/{sid}/stop", headers=H)
    assert client.get("/api/state").json()["summary"] == before
