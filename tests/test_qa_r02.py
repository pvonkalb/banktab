"""Probes for the login limits. Tries other ways to fake a client address, races
between parallel logins now that scrypt runs outside the global lock, and accounts that change
while a password is being hashed."""
import concurrent.futures as cf
import time

import httpx
import pytest

from app import accounts, main
from tests.test_api import H, client, login  # noqa: F401  (client is a fixture)
from tests.test_proxy import BAD, start

GOOD = {"username": "sam", "password": "correct horse battery"}


@pytest.fixture
def untrusting(tmp_path):
    p, base = start(tmp_path, "10.9.9.9")
    yield base
    p.terminate()


@pytest.fixture
def trusting(tmp_path):
    p, base = start(tmp_path, "127.0.0.1")
    yield base
    p.terminate()


@pytest.mark.parametrize("header", [
    lambda i: {"Forwarded": f"for=10.0.0.{i}"},
    lambda i: {"Forwarded": f'for="[2001:db8::{i}]"'},
    lambda i: {"X-Real-IP": f"10.0.0.{i}"},
    lambda i: {"X-Client-IP": f"10.0.0.{i}", "True-Client-IP": f"10.0.0.{i}", "CF-Connecting-IP": f"10.0.0.{i}"},
    lambda i: {"X-Forwarded-For": f"2001:db8::{i}"},
    lambda i: {"X-Forwarded-For": f"10.0.0.{i}, 10.9.9.9"},  # ends in a trusted address
])
def test_other_address_headers_cannot_dodge_the_limit(untrusting, header):
    codes = [httpx.post(untrusting + "/api/login", headers={**H, **header(i)}, json=BAD).status_code
             for i in range(7)]
    assert codes[:5] == [401] * 5 and codes[5:] == [429, 429], codes


def test_repeated_forwarded_for_headers_cannot_dodge_the_limit(untrusting):
    codes = []
    for i in range(7):
        hdrs = [("X-Budget", "1"), ("X-Forwarded-For", f"10.0.0.{i}"), ("X-Forwarded-For", f"10.1.0.{i}")]
        codes.append(httpx.post(untrusting + "/api/login", headers=hdrs, json=BAD).status_code)
    assert codes[5:] == [429, 429], codes


def test_parallel_guesses_cannot_overshoot_the_limit(untrusting):
    # Hashing is outside the lock now: 20 at once must still give exactly 5 real guesses.
    with cf.ThreadPoolExecutor(20) as ex:
        codes = list(ex.map(lambda _: httpx.post(untrusting + "/api/login", headers=H, json=BAD,
                                                 timeout=30).status_code, range(20)))
    assert codes.count(401) == 5 and codes.count(429) == 15, sorted(codes)


def test_parallel_good_logins_all_succeed_and_refund(untrusting):
    with cf.ThreadPoolExecutor(8) as ex:
        codes = list(ex.map(lambda _: httpx.post(untrusting + "/api/login", headers=H, json=GOOD,
                                                 timeout=30).status_code, range(8)))
    assert codes == [200] * 8
    # Refunds mean good logins never eat into the bad-guess budget.
    codes = [httpx.post(untrusting + "/api/login", headers=H, json=BAD).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429], codes


def test_ipv6_rotation_inside_one_64_hits_the_per_ip_limit(trusting):
    # A trusted proxy passes real IPv6 clients; one /64 holds 2**64 addresses. The limits bucket
    # IPv6 by /64, so rotating inside it is one "address": 429 on the 6th guess.
    codes = [httpx.post(trusting + "/api/login", headers={**H, "X-Forwarded-For": f"2001:db8::{i:x}"},
                        json=BAD).status_code for i in range(7)]
    assert codes == [401] * 5 + [429] * 2, codes


def test_ipv6_rotation_across_64s_still_hits_account_limit(trusting):
    # Different /64s (say, a botnet) are different buckets; the per-account limit (20/h) holds.
    codes = [httpx.post(trusting + "/api/login", headers={**H, "X-Forwarded-For": f"2001:db8:{i:x}::1"},
                        json=BAD).status_code for i in range(22)]
    assert 429 in codes and codes.index(429) == 20, codes


def _spray(base, n=30):
    # Junk logins from 30 different /64s, so only the global throttle can catch them.
    for i in range(n):
        httpx.post(base + "/api/login", headers={**H, "X-Forwarded-For": f"2001:db8:{i:x}::1"},
                   json={"username": f"nobody{i}", "password": "x" * 12})


def test_global_throttle_does_not_lock_out_the_real_owner(trusting):
    """Flipped when known devices were added. The owner logged in from this browser before, so it holds a signed
    known-device cookie, and a spray from elsewhere no longer stops them logging in."""
    owner = httpx.Client(base_url=trusting, headers={**H, "X-Forwarded-For": "198.51.100.7"})
    assert owner.post("/api/login", json=GOOD).status_code == 200
    assert owner.cookies.get("budget_device")
    owner.cookies.delete("budget_session")  # logged out; the device cookie stays
    _spray(trusting)
    assert owner.post("/api/login", json=GOOD).status_code == 200


def test_global_throttle_still_stops_a_new_browser(trusting):
    # The trade-off that remains: a browser that never logged in waits out the flood.
    _spray(trusting)
    r = httpx.post(trusting + "/api/login", headers={**H, "X-Forwarded-For": "198.51.100.7"}, json=GOOD)
    assert r.status_code == 429


@pytest.mark.parametrize("cookie", [
    lambda real: real[:-1] + ("0" if real[-1] != "0" else "1"),       # tampered signature
    lambda real: "2" + real[real.index("."):],                          # another user's id
    lambda real: "1.0." + real.rsplit(".", 1)[1],                       # issued in 1970
    lambda real: "garbage", lambda real: "", lambda real: "1.2.3.4",
    lambda real: "<img src=x onerror=alert(1)>", lambda real: "' OR 1=1--", lambda real: "9" * 5000,
])
def test_forged_device_cookie_does_not_skip_the_throttle(trusting, cookie):
    real = httpx.post(trusting + "/api/login", headers=H, json=GOOD).cookies["budget_device"]
    _spray(trusting)
    r = httpx.post(trusting + "/api/login", headers={**H, "X-Forwarded-For": "198.51.100.7",
                                                     "Cookie": f"budget_device={cookie(real)}"}, json=GOOD)
    assert r.status_code == 429


def test_known_device_wrong_password_still_limited(trusting):
    # The exemption is not a free pass to guess: per-IP+user still stops at 5.
    owner = httpx.Client(base_url=trusting, headers=H)
    assert owner.post("/api/login", json=GOOD).status_code == 200
    codes = [owner.post("/api/login", json=BAD).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429], codes


def test_changing_the_password_forgets_known_devices(client):
    login(client)
    assert client.cookies.get("budget_device")
    r = client.post("/api/account/password", headers=H,
                    json={"current": GOOD["password"], "new": "another long password"})
    assert r.status_code == 200, r.text
    main._hits["login-global"] = [time.time()] * main.GLOBAL_LOGIN_FAILS
    r = client.post("/api/login", headers=H, json={"username": "sam", "password": "another long password"})
    assert r.status_code == 429


def test_device_cookie_is_scoped_and_httponly(client):
    r = client.post("/api/login", headers=H, json=GOOD)
    dev = [c for c in r.headers.get_list("set-cookie") if c.startswith("budget_device=")]
    assert len(dev) == 1
    low = dev[0].lower()
    assert "httponly" in low and "samesite=strict" in low and "path=/api/login" in low


def test_device_key_file_is_private(client, tmp_path):
    login(client)
    key = tmp_path / "device.key"
    assert key.stat().st_size == 32 and (key.stat().st_mode & 0o077) == 0


class _Req:
    def __init__(self, host):
        self.client = type("C", (), {"host": host})() if host is not None else None


@pytest.mark.parametrize("host,bucket", [
    ("203.0.113.9", "203.0.113.9"),
    ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
    ("2001:db8:1:2:ffff:ffff:ffff:ffff", "2001:db8:1:2::/64"),
    ("::ffff:203.0.113.9", "203.0.113.9"),      # IPv4 seen through an IPv6 socket
    ("::1", "::/64"),
    ("not-an-ip", "not-an-ip"), ("", ""), (None, "?"),
])
def test_ip_buckets(host, bucket):
    assert main._ip(_Req(host)) == bucket


# In-process: change the account while the password is being hashed.

def _during_hash(monkeypatch, action):
    real = main.check_password
    fired = []

    def slow(pw, stored):
        if not fired:
            fired.append(1)
            action(main._acct)
        return real(pw, stored)
    monkeypatch.setattr(main, "check_password", slow)


def test_login_refused_when_password_changes_mid_hash(client, monkeypatch):
    _during_hash(monkeypatch, lambda c: c.execute("UPDATE users SET password_hash=? WHERE username='sam'",
                                                  (accounts.hash_password("a brand new password"),)))
    r = client.post("/api/login", headers=H, json=GOOD)
    assert r.status_code == 401


def test_login_refused_when_account_deleted_mid_hash(client, monkeypatch):
    _during_hash(monkeypatch, lambda c: c.execute("DELETE FROM users WHERE username='sam'"))
    r = client.post("/api/login", headers=H, json=GOOD)
    assert r.status_code == 401


def test_change_password_refused_when_role_changes_mid_hash(client, monkeypatch):
    login(client)
    _during_hash(monkeypatch, lambda c: c.execute("UPDATE users SET role='member' WHERE username='sam'"))
    r = client.post("/api/account/password", headers=H,
                    json={"current": GOOD["password"], "new": "another long password"})
    assert r.status_code == 400, r.text


def test_delete_household_when_user_deleted_mid_hash_is_not_a_500(client, monkeypatch):
    login(client)
    _during_hash(monkeypatch, lambda c: c.execute("DELETE FROM users WHERE username='sam'"))
    r = client.post("/api/household/delete", headers=H, json={"password": GOOD["password"]})
    assert r.status_code == 400, r.text


def test_double_submit_after_typos_does_not_say_too_many_attempts(untrusting):
    # Real user: 4 typos, then the right password and a double-click on Log in.
    for _ in range(4):
        assert httpx.post(untrusting + "/api/login", headers=H, json=BAD).status_code == 401
    with cf.ThreadPoolExecutor(2) as ex:
        codes = list(ex.map(lambda _: httpx.post(untrusting + "/api/login", headers=H, json=GOOD,
                                                 timeout=30).status_code, range(2)))
    assert codes == [200, 200], codes
