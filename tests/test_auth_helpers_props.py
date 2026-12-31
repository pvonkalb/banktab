"""Property and boundary tests for the account helpers: email, new passwords and stored hashes.

These run without a server and without hashing, so they are fast. The API tests cover the flows;
these pin the rules underneath them.
"""
import pytest
from hypothesis import given, settings, strategies as st

from app import accounts


@settings(max_examples=250, deadline=None)
@given(st.text(max_size=80))
def test_clean_email_accepts_or_refuses_with_a_clear_error(text):
    try:
        got = accounts.clean_email(text)
    except accounts.AccountError as e:
        assert "email" in str(e).lower()
        return
    assert got == got.strip() and len(got) <= 254
    # Cleaned once, it stays the same.
    assert accounts.clean_email(got) == got


@pytest.mark.parametrize("email", [
    "sam@example.com",
    "sam+bills@example.co.uk",
    "o'brien@example.ie",
    "sam@例え.jp",
    "sam@bücher.de",
    "a@b.c",
    "x" * 64 + "@example.com",
])
def test_emails_real_providers_hand_out_are_accepted(email):
    assert accounts.clean_email(email) == email
    # Surrounding whitespace and a trailing newline from a paste are trimmed.
    assert accounts.clean_email(f"  {email}\n") == email


@pytest.mark.parametrize("email", [
    "", "sam", "sam@example", "sam@example.", "@example.com", "sam@", "sam @example.com",
    "sam@@example.com", "sam@example.123", "a" * 65 + "@example.com", "a" * 255,
    "\"><script>@example.com", '"a b"@example.com', "sam@[127.0.0.1]",
    "sam@example.com\x00", "sam\u200b@example.com", "sam@مثال.123",
])
def test_emails_that_are_not_addresses_are_refused(email):
    with pytest.raises(accounts.AccountError):
        accounts.clean_email(email)


@pytest.mark.parametrize("pw", ["short", "123456789", "password123", "PASSWORD123", "aaaaaaaaaaaa"])
def test_weak_or_short_passwords_are_refused(pw):
    with pytest.raises(accounts.AccountError):
        accounts.check_new_password(pw)


def test_a_password_over_200_characters_is_refused():
    with pytest.raises(accounts.AccountError, match="too long"):
        accounts.check_new_password("Ab3!" * 51)
    accounts.check_new_password("Ab3!" * 50)   # exactly 200 is fine


@pytest.mark.parametrize("pw", [
    "\x00correct horse battery",
    "correct house\x00battery",
    "correct horse battery\x00",
    "correct horse battery\x00\x00",
    "correct\x00horse\x00battery",
    "\x00" * 10 + "abcd",
])
def test_a_new_password_containing_a_nul_character_is_refused(pw):
    with pytest.raises(accounts.AccountError, match="null"):
        accounts.check_new_password(pw)


def test_a_password_without_a_nul_character_is_still_accepted():
    accounts.check_new_password("correct horse battery")
    accounts.check_new_password("Correct Horse Battery!")


@settings(max_examples=100, deadline=None)
@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=40),
       st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=40))
def test_nul_in_a_new_password_is_always_refused_wherever_it_lands(before, after):
    with pytest.raises(accounts.AccountError, match="null"):
        accounts.check_new_password(before + "\x00" + after)


@pytest.mark.parametrize("stored", [
    "", "not-a-hash", "scrypt$nothex$nothex", "scrypt$00$00", "a$b$c", "scrypt$" + "0" * 32 + "$", "$$$",
])
def test_a_malformed_stored_hash_is_false_not_an_error(stored):
    assert accounts.check_password("correct horse battery", stored) is False


@settings(max_examples=150, deadline=None)
@given(st.text(max_size=80))
def test_check_password_never_raises_on_arbitrary_stored_text(stored):
    # Anything that isn't a well-formed scrypt line must simply fail closed.
    if not stored.startswith("scrypt$"):
        assert accounts.check_password("whatever", stored) is False
