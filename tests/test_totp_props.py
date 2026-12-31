"""Property and boundary tests for two-step codes and recovery codes (app/totp.py).

The API tests cover turning two-step login on and off; these pin the time window, replay rule
and code parsing so no clock drift or odd input can widen them.
"""
import re
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings, strategies as st

from app import main, totp
from tests.test_api import H, make_household, reset_app

SECRET = "JBSWY3DPEHPK3PXP"     # a fixed valid base32 secret
NOW = 1_800_000_000             # a fixed instant well inside the TOTP epoch
STEP = NOW // 30
CODE_RE = re.compile(r"^[a-z2-9]{4}-[a-z2-9]{4}-[a-z2-9]{4}$")
ARABIC_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
FULLWIDTH_DIGITS = str.maketrans("0123456789", "０１２３４５６７８９")


@pytest.mark.parametrize("step", [2, 1000, 37_000_000, 59_999_999])
def test_the_window_is_exactly_one_step_either_side(step):
    now = step * 30 + 15
    assert totp.verify(SECRET, totp.code_at(SECRET, step), now=now) == step
    assert totp.verify(SECRET, totp.code_at(SECRET, step - 1), now=now) == step - 1
    assert totp.verify(SECRET, totp.code_at(SECRET, step + 1), now=now) == step + 1
    assert totp.verify(SECRET, totp.code_at(SECRET, step - 2), now=now) is None
    assert totp.verify(SECRET, totp.code_at(SECRET, step + 2), now=now) is None


@given(st.integers(min_value=100, max_value=10**8), st.integers(min_value=0, max_value=1))
@settings(max_examples=60, deadline=None)
def test_a_code_is_accepted_at_most_once(step, drift):
    now = (step + drift) * 30 + 15
    code = totp.code_at(SECRET, step)
    got = totp.verify(SECRET, code, now=now)
    assert got == step
    assert totp.verify(SECRET, code, now=now, last_step=got) is None


@given(st.text(max_size=20))
@settings(max_examples=250, deadline=None)
def test_verify_never_raises_on_arbitrary_code_text(code):
    assert totp.verify(SECRET, code, now=NOW) in (None, STEP - 1, STEP, STEP + 1)


def test_a_code_with_spaces_or_dashes_is_read_and_a_mixed_one_is_refused():
    good = totp.code_at(SECRET, NOW // 30)
    assert totp.verify(SECRET, f"{good[:3]} {good[3:]}", now=NOW) == STEP
    assert totp.verify(SECRET, f"{good[:3]}-{good[3:]}", now=NOW) == STEP
    # A code padded with extra digits is not silently trimmed.
    assert totp.verify(SECRET, "9" + good, now=NOW) is None
    assert totp.verify(SECRET, good + "9", now=NOW) is None
    assert totp.verify(SECRET, good[:-1] + "\x10", now=NOW) is None


@pytest.mark.parametrize("table", [ARABIC_DIGITS, FULLWIDTH_DIGITS])
def test_non_ascii_digits_are_a_wrong_code_not_a_crash(table):
    good = totp.code_at(SECRET, STEP)
    assert totp.verify(SECRET, good.translate(table), now=NOW) is None
    assert totp.verify(SECRET, good[:3] + good[3:].translate(table), now=NOW) is None
    assert totp.verify(SECRET, good, now=NOW) == STEP


def test_verify_does_not_crash_at_the_start_of_the_totp_epoch():
    assert totp.verify(SECRET, totp.code_at(SECRET, 0), now=0) == 0
    # The next step is still inside the one-step drift window; nothing before step 0 exists.
    assert totp.verify(SECRET, totp.code_at(SECRET, 1), now=0) == 1
    assert totp.verify(SECRET, totp.code_at(SECRET, 0), now=0, last_step=0) is None


def test_a_unicode_digit_code_gets_a_plain_refusal_not_a_server_error(tmp_path, monkeypatch):
    reset_app(monkeypatch, tmp_path)
    make_household(tmp_path, "Home", "sam", password="correct horse battery")
    c = TestClient(main.app, raise_server_exceptions=False)
    assert c.post("/api/login", headers=H, json={"username": "sam", "password": "correct horse battery"}).status_code == 200
    assert c.post("/api/account/2fa/start", headers=H, json={"password": "correct horse battery"}).status_code == 200
    for table in (ARABIC_DIGITS, FULLWIDTH_DIGITS):
        r = c.post("/api/account/2fa/enable", headers=H, json={"code": "123456".translate(table)})
        assert r.status_code == 400, (r.status_code, r.text[:200])
        assert "isn't right" in r.json()["detail"]
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()


@given(st.text(max_size=40))
@settings(max_examples=250, deadline=None)
def test_normalize_recovery_strips_formatting_and_is_idempotent(text):
    n = totp.normalize_recovery(text)
    assert n == totp.normalize_recovery(n)
    assert n == n.lower()
    assert all(ch.isalnum() for ch in n)


def test_recovery_codes_have_the_expected_shape_and_normalize():
    codes = totp.new_recovery_codes()
    assert len(codes) == 10 and len(set(codes)) == 10
    for code in codes:
        assert CODE_RE.match(code), code
        assert totp.normalize_recovery(code) == code.replace("-", "")
        assert totp.normalize_recovery(code.upper().replace("-", " ")) == code.replace("-", "")


@given(st.text(max_size=40))
@settings(max_examples=100, deadline=None)
def test_the_otpauth_link_keeps_the_secret_and_cannot_break_the_query(account):
    secret = totp.new_secret()
    parsed = urlparse(totp.uri(secret, account))
    assert parsed.scheme == "otpauth" and parsed.netloc == "totp"
    query = parse_qs(parsed.query)
    assert query["secret"] == [secret]
    assert query["issuer"] == ["Banktab"]
    assert query["digits"] == ["6"] and query["period"] == ["30"]
    assert query["algorithm"] == ["SHA1"]


def test_new_secret_is_160_random_base32_bits_and_lowercase_is_accepted():
    s = totp.new_secret()
    assert len(s) == 32 and re.fullmatch(r"[A-Z2-7]+", s)
    assert totp._key(s.lower()) == totp._key(s)
    assert len(totp._key(s)) == 20
