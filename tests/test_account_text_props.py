"""Property tests for the text and hash helpers under accounts: one-line names and stored hashes.

The example-driven tests pin real names and malformed lines; these properties make sure no
arbitrary text can get a newline into an email header or make the password checker raise.
"""
import unicodedata
from email.message import EmailMessage

import pytest
from hypothesis import given, settings, strategies as st

from app import accounts

LINE_BREAKS = "\r\n\t\v\f\u0085\u2028\u2029"
PW = "correct horse battery"


@settings(max_examples=250, deadline=None)
@given(st.text(max_size=200))
def test_one_line_is_a_single_clean_line_and_idempotent(text):
    out = accounts.one_line(text)
    assert accounts.one_line(out) == out
    assert not any(ch in out for ch in LINE_BREAKS)
    assert all(unicodedata.category(ch) not in ("Cc", "Cs") for ch in out)
    assert "  " not in out
    assert len(out) <= len(text)
    # Only characters that were already there, plus the single spaces breaks collapse into.
    assert all(ch == " " or ch in text for ch in out)


@settings(max_examples=250, deadline=None)
@given(st.text(max_size=200))
def test_one_line_output_is_accepted_in_an_email_header(text):
    msg = EmailMessage()
    msg["To"] = "alex@example.com"
    msg["Subject"] = accounts.one_line(text)   # raises if a line feed slips through
    msg.as_string()


@settings(max_examples=150, deadline=None)
@given(st.text(alphabet=st.characters(categories=("Zs", "Zl", "Zp", "Cc")), max_size=60))
def test_one_line_of_whitespace_and_controls_is_empty(text):
    assert accounts.one_line(text) == ""


@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=80),
       st.text(max_size=120))
@settings(max_examples=120, deadline=None)
def test_check_password_never_raises_and_returns_a_bool(pw, stored):
    assert accounts.check_password(pw, stored) in (True, False)


@settings(max_examples=40, deadline=None)
@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=60))
def test_a_password_hashes_and_verifies_whatever_its_characters(pw):
    stored = accounts.hash_password(pw)
    assert accounts.check_password(pw, stored) is True
    assert accounts.check_password(pw + "x", stored) is False


def test_tampering_with_any_part_of_a_stored_hash_fails_closed():
    stored = accounts.hash_password(PW)
    assert accounts.check_password(PW, stored) is True
    prefix, n, r, p, salt, digest = stored.split("$")
    for i in (0, len(salt) // 2, -1):
        alt = "0" if salt[i] != "0" else "1"
        forged = "$".join([prefix, n, r, p, salt[:i] + alt + salt[i + 1:], digest])
        assert accounts.check_password(PW, forged) is False
    for i in (0, len(digest) // 2, -1):
        alt = "0" if digest[i] != "0" else "1"
        forged = "$".join([prefix, n, r, p, salt, digest[:i] + alt + digest[i + 1:]])
        assert accounts.check_password(PW, forged) is False
    assert accounts.check_password(PW, stored.upper()) is False


def test_an_oversized_cost_in_a_stored_line_fails_closed_without_hanging():
    # A stored line that asks for far more memory than the checker allows must be refused, not
    # allowed to exhaust the machine.
    stored = "scrypt$1073741824$8$1$" + "00" * 16 + "$" + "00" * 64
    assert accounts.check_password(PW, stored) is False


def test_a_new_password_with_a_nul_byte_is_refused():
    # scrypt drops trailing NUL bytes, so "passphrase\x00" would share a hash with "passphrase".
    with pytest.raises(accounts.AccountError, match="null"):
        accounts.check_new_password("correct horse\x00battery")
    with pytest.raises(accounts.AccountError, match="null"):
        accounts.check_new_password("correct horse battery\x00")
