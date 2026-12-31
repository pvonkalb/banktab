"""Probes for the login limits, round 2. Fills the gaps left by test_qa_r02*.py: device
cookies that are correctly signed but expired, from the future, or from another real user, and
the login misuse list (2FA typos, two tabs, hostile usernames)."""
import concurrent.futures as cf
import time

import pytest
from fastapi.testclient import TestClient

from app import accounts, main, totp
from tests.test_api import H, _turn_on_2fa, client, login  # noqa: F401  (client is a fixture)

GOOD = {"username": "sam", "password": "correct horse battery"}


def _flood():
    # As if a spray from many /64s had already filled the global budget.
    main._hits["login-global"] = [time.time()] * main.GLOBAL_LOGIN_FAILS


def _signed(uid, issued):
    conn = main._open_acct()
    ph = conn.execute("SELECT password_hash FROM users WHERE id=?", (uid,)).fetchone()["password_hash"]
    with main._lock:
        return f"{uid}.{issued}.{main._device_mac(uid, issued, ph)}"


def _login_with_device(cookie, body=GOOD):
    c = TestClient(main.app)
    c.cookies.set("budget_device", cookie, path="/api/login")
    return c.post("/api/login", headers=H, json=body)


def test_validly_signed_but_expired_cookie_does_not_skip_the_throttle(client):
    login(client)
    old = int(time.time()) - (main.DEVICE_DAYS * 86400 + 60)
    cookie = _signed(1, old)
    _flood()
    assert _login_with_device(cookie).status_code == 429


def test_validly_signed_future_cookie_does_not_skip_the_throttle(client):
    login(client)
    cookie = _signed(1, int(time.time()) + 3600)
    _flood()
    assert _login_with_device(cookie).status_code == 429


def test_fresh_valid_cookie_does_skip_the_throttle(client):
    # Control for the two tests above: the same signer, a fresh date, does skip it.
    login(client)
    cookie = _signed(1, int(time.time()) - 60)
    _flood()
    assert _login_with_device(cookie).status_code == 200


def test_non_ascii_device_cookie_is_an_unknown_device(client):
    """A high byte in the Cookie header is data a client controls: it must read as an
    unknown device, not raise a server error from the signature comparison."""
    _flood()
    issued = int(time.time()) - 60
    c = TestClient(main.app)
    r = c.post("/api/login", headers={**H, "cookie": f"budget_device=1.{issued}.ÿ".encode("latin-1")},
               json=GOOD)
    assert r.status_code == 429, (r.status_code, r.text[:200])


def test_another_real_users_cookie_does_not_skip_the_throttle(client, tmp_path):
    acct = main._open_acct()
    hid = acct.execute("SELECT household_id FROM users WHERE id=1").fetchone()[0]
    acct.execute("INSERT INTO users(username, display_name, password_hash, household_id, role) "
                 "VALUES ('alex','Alex',?,?,'member')", (accounts.hash_password("alex long password"), hid))
    acct.commit()
    alex = TestClient(main.app)
    r = alex.post("/api/login", headers=H, json={"username": "alex", "password": "alex long password"})
    assert r.status_code == 200, r.text
    alex_cookie = alex.cookies.get("budget_device")
    assert alex_cookie
    _flood()
    assert _login_with_device(alex_cookie).status_code == 429


def test_cookie_from_before_a_password_change_does_not_skip(client):
    login(client)
    before = client.cookies.get("budget_device")
    r = client.post("/api/account/password", headers=H,
                    json={"current": GOOD["password"], "new": "another long password"})
    assert r.status_code == 200, r.text
    _flood()
    r = _login_with_device(before, {"username": "sam", "password": "another long password"})
    assert r.status_code == 429


def test_wrong_2fa_code_after_right_password_starts_no_session(client):
    login(client)
    secret, step, _ = _turn_on_2fa(client)
    fresh = TestClient(main.app)
    r = fresh.post("/api/login", headers=H, json=GOOD).json()
    assert r["twofa"] is True
    assert not fresh.cookies.get("budget_device")  # no device cookie before the code
    codes = [fresh.post("/api/login/2fa", headers=H, json={"ticket": r["ticket"], "code": "000000"}).status_code
             for _ in range(6)]
    assert 200 not in codes and codes[0] == 401, codes
    assert fresh.get("/api/state").status_code == 401


def test_two_tabs_log_in_at_once(client):
    tabs = [TestClient(main.app) for _ in range(2)]
    with cf.ThreadPoolExecutor(2) as ex:
        codes = list(ex.map(lambda t: t.post("/api/login", headers=H, json=GOOD).status_code, tabs))
    assert codes == [200, 200]
    assert all(t.get("/api/state").status_code == 200 for t in tabs)


@pytest.mark.parametrize("who, want", [
    ("", 401), ("   ", 401), ("​", 401), ("' OR 1=1--", 401), ("sam' --", 401),
    ("<img src=x onerror=alert(1)>", 401), ("x" * 10000, 422), ("سام", 401), ("山姆😀", 401),
])
def test_hostile_usernames_never_log_in_or_crash(client, who, want):
    r = client.post("/api/login", headers=H, json={"username": who, "password": GOOD["password"]})
    assert r.status_code == want, r.text
    assert "budget_session" not in client.cookies
    assert "Traceback" not in r.text and "sqlite" not in r.text.lower()


@pytest.mark.parametrize("raw", [
    b"budget_device=\xb2.1700000000.abc",  # 0xB2 latin-1 is '²': isdigit() but not decimal
    b"budget_device=1.\xb3.abc",           # 0xB3 is '³'
    b"budget_device=\xb9.1700000000.abc",  # 0xB9 is '¹'
])
def test_superscript_cookie_digits_are_an_unknown_device(raw):
    """Starlette decodes cookie bytes as latin-1, and str.isdigit() is true for ¹²³ while
    int() rejects them. A hostile cookie must read as an unknown device, never a 500."""
    from starlette.requests import Request
    req = Request({"type": "http", "headers": [(b"cookie", raw)]})
    assert main._known_device(req, {"id": 1, "password_hash": "x"}) is None
