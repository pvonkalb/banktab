"""Names and household names are kept on one line without control characters.

A newline in a display name or household name used to make Python's email package refuse the
subject of an invite, so the invite went out from a background thread that logged the failure
while the API still answered emailed: true. Every write path now stores a clean single line.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import accounts, core, main
from tests.test_api import H, make_household, reset_app
from tools import manage

PW = "correct horse battery"


@pytest.fixture
def env(tmp_path, monkeypatch):
    reset_app(monkeypatch, tmp_path)
    sent = []
    monkeypatch.setattr(accounts, "send_email", lambda to, subject, body: sent.append((to, subject, body)))
    yield tmp_path, sent
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()


def _login(c, username="sam"):
    r = c.post("/api/login", headers=H, json={"username": username, "password": PW})
    assert r.status_code == 200, r.text
    return c


def _user_name(data, username="sam"):
    conn = sqlite3.connect(data / "accounts.db")
    try:
        return conn.execute("SELECT display_name FROM users WHERE username=?", (username,)).fetchone()[0]
    finally:
        conn.close()


def _household_id(data):
    conn = sqlite3.connect(data / "accounts.db")
    try:
        return conn.execute("SELECT id FROM households ORDER BY id DESC LIMIT 1").fetchone()[0]
    finally:
        conn.close()


def _household_name(data, hid=None):
    conn = sqlite3.connect(data / "accounts.db")
    try:
        if hid is None:
            return conn.execute("SELECT name FROM households ORDER BY id DESC LIMIT 1").fetchone()[0]
        return conn.execute("SELECT name FROM households WHERE id=?", (hid,)).fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------- one_line

@pytest.mark.parametrize("raw,expected", [
    ("Sam\nBcc: evil@example.com", "Sam Bcc: evil@example.com"),
    ("Sam\r\nAlex", "Sam Alex"),
    ("Sam\rAlex", "Sam Alex"),
    ("Sam\tAlex", "Sam Alex"),
    ("Sam\n\nAlex", "Sam Alex"),
    ("Sam \n \t Alex", "Sam Alex"),
    ("Sam\x00Alex", "SamAlex"),
    ("Sam\x07\x1bAlex", "SamAlex"),
    ("Sam\x85Alex", "Sam Alex"),
    ("Sam\u2028Alex\u2029", "Sam Alex"),
    ("  Sam  ", "Sam"),
    ("", ""),
    ("x" * 60 + "\n" * 50, "x" * 60),
    ("\ud800", ""),
    ("Sam\ud800Alex", "SamAlex"),
    ("\ud800\n\udc00", ""),
    ("Sam\n\ud800Alex", "Sam Alex"),
])
def test_one_line_collapses_breaks_and_drops_control_characters(raw, expected):
    assert accounts.one_line(raw) == expected


@pytest.mark.parametrize("name", [
    "Café Zürich", "Lí Wèi", "ضريبة المنزل", "家 tax", "🏠👨‍👩‍👧 home", "a\u200bb\u200d", "\u202eSam",
    "Sam\u00a0Alex", "<img src=x onerror=alert(1)>", '"><script>', "' OR 1=1--", "../../etc/passwd",
])
def test_one_line_keeps_international_and_hostile_text_as_text(name):
    assert accounts.one_line(name) == name


# ---------------------------------------------------------------- display names

@pytest.mark.parametrize("raw,expected", [
    ("Sam\nBcc: evil@example.com", "Sam Bcc: evil@example.com"),
    ("Sam\r\nAlex", "Sam Alex"),
    ("Sam\tAlex", "Sam Alex"),
    ("Sam\x00Alex", "SamAlex"),
    ("Sam\u2028Alex", "Sam Alex"),
])
def test_account_patch_stores_display_name_on_one_line(env, raw, expected):
    data, _ = env
    hid, uid = make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    r = c.patch("/api/account", headers=H, json={"display_name": raw})
    assert r.status_code == 200
    assert _user_name(data) == expected
    assert c.get("/api/state").json()["user"]["display_name"] == expected
    assert [m["display_name"] for m in c.get("/api/household").json()["members"] if m["id"] == uid] == [expected]
    # the copy each household file keeps for "entered by" is cleaned too
    hconn = accounts.open_household(data, hid)
    try:
        assert hconn.execute("SELECT display_name FROM users WHERE id=?", (uid,)).fetchone()[0] == expected
    finally:
        hconn.close()


@pytest.mark.parametrize("raw", [" ", "   ", "\n", "\t\r\n", "\x00"])
def test_account_patch_refuses_a_blank_display_name(env, raw):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    r = c.patch("/api/account", headers=H, json={"display_name": raw})
    assert r.status_code == 400
    assert r.json()["detail"] == "Enter your name."
    assert _user_name(data) == "Sam"


def test_account_patch_keeps_unicode_display_name(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    r = c.patch("/api/account", headers=H, json={"display_name": "Lí Wèi 🏠", "style": "stone"})
    assert r.status_code == 200
    assert _user_name(data) == "Lí Wèi 🏠"
    st = c.get("/api/state").json()["user"]
    assert st["display_name"] == "Lí Wèi 🏠" and st["style"] == "stone"


# ---------------------------------------------------------------- household names

@pytest.mark.parametrize("raw,expected", [
    ("Sam\nX-Test: 1", "Sam X-Test: 1"),
    ("Sam\r\nAlex", "Sam Alex"),
    ("Sam\tAlex", "Sam Alex"),
    ("Sam\x00Alex", "SamAlex"),
    ("Sam\u2028Alex", "Sam Alex"),
])
def test_household_patch_stores_name_on_one_line(env, raw, expected):
    data, _ = env
    hid, _ = make_household(data, "Old", "sam")
    c = _login(TestClient(main.app))
    r = c.patch("/api/household", headers=H, json={"name": raw})
    assert r.status_code == 200
    assert _household_name(data, hid) == expected
    assert c.get("/api/state").json()["household"]["name"] == expected


@pytest.mark.parametrize("raw", [" ", "   ", "\n", "\t\r\n"])
def test_household_patch_refuses_a_blank_name(env, raw):
    data, _ = env
    hid, _ = make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    r = c.patch("/api/household", headers=H, json={"name": raw})
    assert r.status_code == 400
    assert r.json()["detail"] == "Enter a name for the household."
    assert _household_name(data, hid) == "Sam & Alex"


def test_household_patch_cleans_name_even_when_another_field_fails(env):
    data, _ = env
    hid, _ = make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    # A bad currency rejects the whole request: the household keeps the old name.
    r = c.patch("/api/household", headers=H, json={"name": "New\nName", "currency": "usd"})
    assert r.status_code == 422
    assert _household_name(data, hid) == "Sam & Alex"


# ---------------------------------------------------------------- sign-up and first run

def test_signup_cleans_display_name_and_household_name(env, monkeypatch):
    data, sent = env
    monkeypatch.setattr(main, "SIGNUP_OPEN", True)
    c = TestClient(main.app)
    r = c.post("/api/signup", headers=H, json={
        "name": "Sam\nBcc: evil@example.com", "email": "sam@example.com",
        "password": "a long passphrase", "household": "Sam\nX-Test: 1"})
    assert r.json() == {"ok": True, "verify": True}
    assert _user_name(data, "sam@example.com") == "Sam Bcc: evil@example.com"
    assert _household_name(data) == "Sam X-Test: 1"
    assert "\n" not in sent[-1][1]


def test_signup_default_household_uses_the_cleaned_name(env, monkeypatch):
    data, _ = env
    monkeypatch.setattr(main, "SIGNUP_OPEN", True)
    c = TestClient(main.app)
    r = c.post("/api/signup", headers=H, json={
        "name": "Sam\nAlex", "email": "sam@example.com", "password": "a long passphrase"})
    assert r.status_code == 200
    assert _user_name(data, "sam@example.com") == "Sam Alex"
    assert _household_name(data) == "Sam Alex's budget"


def test_signup_refuses_a_blank_name_without_creating_a_household(env, monkeypatch):
    data, _ = env
    monkeypatch.setattr(main, "SIGNUP_OPEN", True)
    c = TestClient(main.app)
    r = c.post("/api/signup", headers=H, json={
        "name": " \t\n ", "email": "sam@example.com", "password": "a long passphrase"})
    assert r.status_code == 400 and r.json()["detail"] == "Enter your name."
    conn = sqlite3.connect(data / "accounts.db")
    try:
        assert conn.execute("SELECT count(*) FROM households").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 0
    finally:
        conn.close()


def test_first_run_cleans_display_name_and_household_name(env):
    data, _ = env
    c = TestClient(main.app)
    c.get("/api/config")
    code = main._setup_code
    r = c.post("/api/first-run", headers=H, json={
        "code": code, "name": "Sam\nBcc: evil@example.com", "login": "sam",
        "password": "sams passphrase", "household": "Home\r\nX-Test: 1"})
    assert r.status_code == 200
    assert _user_name(data) == "Sam Bcc: evil@example.com"
    assert _household_name(data) == "Home X-Test: 1"
    st = c.get("/api/state").json()
    assert st["user"]["display_name"] == "Sam Bcc: evil@example.com"
    assert st["household"]["name"] == "Home X-Test: 1"


def test_first_run_refuses_a_blank_name_and_keeps_the_setup_code(env):
    data, _ = env
    c = TestClient(main.app)
    c.get("/api/config")
    code = main._setup_code
    r = c.post("/api/first-run", headers=H, json={
        "code": code, "name": " \n ", "login": "sam", "password": "sams passphrase"})
    assert r.status_code == 400 and r.json()["detail"] == "Enter your name."
    assert main._setup_code == code
    r = c.post("/api/first-run", headers=H, json={
        "code": code, "name": "Sam", "login": "sam", "password": "sams passphrase"})
    assert r.status_code == 200
    assert _user_name(data) == "Sam"


def test_first_run_default_household_has_no_control_characters(env):
    data, _ = env
    c = TestClient(main.app)
    c.get("/api/config")
    r = c.post("/api/first-run", headers=H, json={
        "code": main._setup_code, "name": "Sam\nAlex", "login": "sam",
        "password": "sams passphrase", "household": " \t\n "})
    assert r.status_code == 200
    assert _household_name(data) == "Our budget"


# ---------------------------------------------------------------- join through an invite

def _invite_token(c, email="alex@example.com"):
    r = c.post("/api/household/invites", headers=H, json={"email": email, "password": PW})
    assert r.status_code == 200
    return r.json()["link"].split("token=", 1)[1]


def test_join_cleans_the_new_members_display_name(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    owner = _login(TestClient(main.app))
    token = _invite_token(owner)
    anon = TestClient(main.app)
    r = anon.post("/api/join", headers=H, json={
        "token": token, "name": "Alex\nBcc: evil@example.com", "email": "alex@example.com",
        "password": "alexs passphrase"})
    assert r.json() == {"ok": True, "verify": False}
    assert _user_name(data, "alex@example.com") == "Alex Bcc: evil@example.com"
    assert anon.get("/api/state").json()["user"]["display_name"] == "Alex Bcc: evil@example.com"


@pytest.mark.parametrize("raw", [" ", "\n\t", "\x00"])
def test_join_refuses_a_blank_name_and_leaves_the_invite_usable(env, raw):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    owner = _login(TestClient(main.app))
    token = _invite_token(owner)
    anon = TestClient(main.app)
    r = anon.post("/api/join", headers=H, json={
        "token": token, "name": raw, "email": "alex@example.com", "password": "alexs passphrase"})
    assert r.status_code == 400 and r.json()["detail"] == "Enter your name."
    # the transaction rolled back, so the same link still works with a real name
    r = anon.post("/api/join", headers=H, json={
        "token": token, "name": "Alex", "email": "alex@example.com", "password": "alexs passphrase"})
    assert r.status_code == 200
    assert _user_name(data, "alex@example.com") == "Alex"


def test_join_keeps_international_and_hostile_names_as_text(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    owner = _login(TestClient(main.app))
    token = _invite_token(owner)
    anon = TestClient(main.app)
    r = anon.post("/api/join", headers=H, json={
        "token": token, "name": "<img src=x onerror=alert(1)> ضريبة", "email": "alex@example.com",
        "password": "alexs passphrase"})
    assert r.status_code == 200
    assert _user_name(data, "alex@example.com") == "<img src=x onerror=alert(1)> ضريبة"


# ---------------------------------------------------------------- length boundaries

def test_name_length_boundaries_are_unchanged(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    # 60 characters passes and is stored; 61 is refused by the schema before any cleaning
    assert c.patch("/api/account", headers=H, json={"display_name": "a" * 60}).status_code == 200
    assert _user_name(data) == "a" * 60
    assert c.patch("/api/account", headers=H, json={"display_name": "a" * 61}).status_code == 422
    assert c.patch("/api/household", headers=H, json={"name": "b" * 60}).status_code == 200
    assert c.patch("/api/household", headers=H, json={"name": "b" * 61}).status_code == 422
    # a newline inside a 60-character name becomes a space, not an extra character
    assert c.patch("/api/account", headers=H, json={"display_name": "a" * 30 + "\n" + "b" * 29}).status_code == 200
    assert _user_name(data) == "a" * 30 + " " + "b" * 29


# ---------------------------------------------------------------- unpaired surrogates

def _raw_json(c, method, path, raw):
    return c.request(method.upper(), path, headers={**H, "content-type": "application/json"}, content=raw)


@pytest.mark.parametrize("raw,expected", [
    ('{"display_name": "\\ud800"}', "blank"),
    ('{"display_name": "Sam\\ud800Alex"}', "SamAlex"),
    ('{"display_name": "Sam\\udc00"}', "Sam"),
])
def test_account_patch_handles_unpaired_surrogates(env, raw, expected):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    r = _raw_json(c, "patch", "/api/account", raw)
    if expected == "blank":
        assert r.status_code == 400 and r.json()["detail"] == "Enter your name."
        assert _user_name(data) == "Sam"
    else:
        assert r.status_code == 200
        assert _user_name(data) == expected


@pytest.mark.parametrize("raw,expected", [
    ('{"name": "\\ud800"}', "blank"),
    ('{"name": "Home\\ud800"}', "Home"),
])
def test_household_patch_handles_unpaired_surrogates(env, raw, expected):
    data, _ = env
    hid, _ = make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    r = _raw_json(c, "patch", "/api/household", raw)
    if expected == "blank":
        assert r.status_code == 400 and r.json()["detail"] == "Enter a name for the household."
        assert _household_name(data, hid) == "Sam & Alex"
    else:
        assert r.status_code == 200
        assert _household_name(data, hid) == expected


def test_signup_handles_unpaired_surrogates(env, monkeypatch):
    data, _ = env
    monkeypatch.setattr(main, "SIGNUP_OPEN", True)
    c = TestClient(main.app)
    r = _raw_json(c, "post", "/api/signup",
                  '{"name": "\\ud800", "email": "sam@example.com", "password": "a long passphrase"}')
    assert r.status_code == 400 and r.json()["detail"] == "Enter your name."
    r = _raw_json(c, "post", "/api/signup",
                  '{"name": "Sam\\ud800", "email": "sam@example.com", "password": "a long passphrase", '
                  '"household": "Home\\ud800"}')
    assert r.status_code == 200
    assert _user_name(data, "sam@example.com") == "Sam"
    assert _household_name(data) == "Home"


def test_first_run_handles_unpaired_surrogates(env):
    data, _ = env
    c = TestClient(main.app)
    c.get("/api/config")
    code = main._setup_code
    r = _raw_json(c, "post", "/api/first-run",
                  f'{{"code": "{code}", "name": "\\ud800", "login": "sam", "password": "sams passphrase"}}')
    assert r.status_code == 400 and r.json()["detail"] == "Enter your name."
    r = _raw_json(c, "post", "/api/first-run",
                  f'{{"code": "{code}", "name": "Sam\\ud800", "login": "sam", "password": "sams passphrase", '
                  '"household": "Home\\ud800"}')
    assert r.status_code == 200
    assert _user_name(data) == "Sam"
    assert _household_name(data) == "Home"


def test_join_handles_unpaired_surrogates(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    owner = _login(TestClient(main.app))
    token = _invite_token(owner)
    anon = TestClient(main.app)
    r = _raw_json(anon, "post", "/api/join",
                  f'{{"token": "{token}", "name": "\\ud800", "email": "alex@example.com", '
                  '"password": "alexs passphrase"}')
    assert r.status_code == 400 and r.json()["detail"] == "Enter your name."
    r = _raw_json(anon, "post", "/api/join",
                  f'{{"token": "{token}", "name": "Alex\\ud800", "email": "alex@example.com", '
                  '"password": "alexs passphrase"}')
    assert r.status_code == 200
    assert _user_name(data, "alex@example.com") == "Alex"


# ---------------------------------------------------------------- rejected account changes save nothing

def test_rejected_account_patch_saves_no_other_field(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    before = c.get("/api/state").json()["user"]
    r = c.patch("/api/account", headers=H,
                json={"theme": "paper", "accent": "violet", "style": "stone", "display_name": " \n "})
    assert r.status_code == 400 and r.json()["detail"] == "Enter your name."
    after = c.get("/api/state").json()["user"]
    for field in ("display_name", "theme", "accent", "style"):
        assert after[field] == before[field], field
    # and the same holds when an email change fails validation alongside them
    r = c.patch("/api/account", headers=H,
                json={"theme": "paper", "email": "not-an-email", "password": PW})
    assert r.status_code == 400
    assert c.get("/api/state").json()["user"]["theme"] == before["theme"]


def test_validation_error_with_a_surrogate_in_another_field_is_a_plain_422(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    r = _raw_json(c, "patch", "/api/account", '{"email": "\\ud800"}')
    assert r.status_code == 422
    body = r.json()
    assert body["detail"][0]["loc"] == ["body", "email"]
    assert body["detail"][0]["input"] == ""


def test_account_patch_duplicate_email_saves_no_other_field(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    make_household(data, "Friends", "friend")
    conn = sqlite3.connect(data / "accounts.db")
    conn.execute("UPDATE users SET email='taken@example.com' WHERE username='friend'")
    conn.commit()
    conn.close()
    c = _login(TestClient(main.app))
    before = c.get("/api/state").json()["user"]
    r = c.patch("/api/account", headers=H,
                json={"theme": "paper", "accent": "violet", "email": "taken@example.com", "password": PW})
    assert r.status_code == 400 and r.json()["detail"] == "Another account already uses that email."
    after = c.get("/api/state").json()["user"]
    for field in ("theme", "accent", "style", "email"):
        assert after[field] == before[field], field


def test_rejected_account_patch_does_not_use_the_resend_limit(env):
    data, _ = env
    make_household(data, "Sam & Alex", "sam")
    c = _login(TestClient(main.app))
    c.get("/api/state")
    for _ in range(3):
        r = c.patch("/api/account", headers=H,
                    json={"theme": "paper", "email": "sam@example.com", "display_name": " ", "password": PW})
        assert r.status_code == 400 and r.json()["detail"] == "Enter your name."
    # the failed attempts did not spend the three resend slots
    for addr in ("sam@example.com", "sam2@example.com", "sam3@example.com"):
        r = c.patch("/api/account", headers=H, json={"email": addr, "password": PW})
        assert r.status_code == 200 and r.json()["verify_sent"] is True
    # the fourth change in an hour is refused
    r = c.patch("/api/account", headers=H, json={"email": "sam4@example.com", "password": PW})
    assert r.status_code == 429


# ---------------------------------------------------------------- management CLI and legacy migration

def test_adduser_cleans_the_display_name(env, monkeypatch):
    data, _ = env
    monkeypatch.setattr(manage, "DATA_DIR", data)
    monkeypatch.setattr(manage, "ask_password", lambda: PW)
    manage.main(["create-household", "Test"])
    hid = _household_id(data)
    manage.main(["adduser", "sam", "Sam\nX-Test: 1", str(hid)])
    assert _user_name(data, "sam") == "Sam X-Test: 1"
    hconn = accounts.open_household(data, hid)
    try:
        assert hconn.execute("SELECT display_name FROM users WHERE username='sam'").fetchone()[0] == "Sam X-Test: 1"
    finally:
        hconn.close()


def test_adduser_refuses_a_blank_or_surrogate_name(env, monkeypatch):
    data, _ = env
    monkeypatch.setattr(manage, "DATA_DIR", data)
    monkeypatch.setattr(manage, "ask_password", lambda: PW)
    manage.main(["create-household", "Test"])
    hid = _household_id(data)
    for bad in (" \n ", "\ud800"):
        with pytest.raises(SystemExit):
            manage.main(["adduser", "sam", bad, str(hid)])
    conn = sqlite3.connect(data / "accounts.db")
    try:
        assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 0
    finally:
        conn.close()


def test_import_household_cleans_its_household_and_member_names(env, monkeypatch):
    data, _ = env
    monkeypatch.setattr(manage, "DATA_DIR", data)
    src = data / "made-elsewhere.db"
    hconn = core.connect(src)
    core.init_db(hconn)
    hconn.execute("INSERT INTO users(username, display_name, password_hash) VALUES ('old', ?, 'hash')",
                  ("Old\nName",))
    hconn.commit()
    hconn.close()
    manage.main(["import-household", str(src), "Imp\nX: 1"])
    hid = _household_id(data)
    assert _household_name(data, hid) == "Imp X: 1"
    hconn = accounts.open_household(data, hid)
    try:
        row = hconn.execute("SELECT display_name, password_hash FROM users WHERE username='old'").fetchone()
        assert row["display_name"] == "Old Name" and row["password_hash"] == ""
    finally:
        hconn.close()


def test_import_household_refuses_a_blank_name(env, monkeypatch):
    data, _ = env
    monkeypatch.setattr(manage, "DATA_DIR", data)
    src = data / "made-elsewhere.db"
    core.connect(src).close()
    with pytest.raises(SystemExit):
        manage.main(["import-household", str(src), " \n "])
    conn = sqlite3.connect(data / "accounts.db")
    try:
        assert conn.execute("SELECT count(*) FROM households").fetchone()[0] == 0
    finally:
        conn.close()


def test_migrate_legacy_cleans_household_and_member_names(env):
    data, _ = env
    legacy = data / "old.db"
    lconn = core.connect(legacy)
    core.init_db(lconn)
    lconn.execute("INSERT INTO users(id, username, display_name, password_hash) VALUES (7, 'sam', ?, ?)",
                  ("Sam\nAlex", accounts.hash_password(PW)))
    lconn.commit()
    lconn.close()
    dest = data / "new"
    hid = accounts.migrate_legacy(legacy, dest, "Sam\n& Alex")
    assert _household_name(dest, hid) == "Sam & Alex"
    assert _user_name(dest) == "Sam Alex"
    hconn = accounts.open_household(dest, hid)
    try:
        assert hconn.execute("SELECT display_name FROM users WHERE id=7").fetchone()[0] == "Sam Alex"
    finally:
        hconn.close()


def test_migrate_legacy_falls_back_for_blank_names(env):
    data, _ = env
    legacy = data / "old.db"
    lconn = core.connect(legacy)
    core.init_db(lconn)
    lconn.execute("INSERT INTO users(id, username, display_name, password_hash) VALUES (7, 'sam', ?, ?)",
                  (" \n ", accounts.hash_password(PW)))
    lconn.commit()
    lconn.close()
    dest = data / "new"
    hid = accounts.migrate_legacy(legacy, dest, " \n ")
    assert _household_name(dest, hid) == "My budget"
    assert _user_name(dest) == "sam"
