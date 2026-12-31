"""Password hashing: fast in tests, production cost untouched, saved hashes keep working."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app import accounts

ROOT = Path(__file__).resolve().parents[1]
PW = "correct horse battery"
# Saved by the app before the cost was written into the hash line: n=2**15, r=8, p=1.
LEGACY_STORED = (
    "scrypt$443ecbbab8b5e275da2c8ba4b34e3783$"
    "e73f7ac3939b6cad7375fb6d24d05a277387a82df00247c41bf888221cea75fc"
    "a6c994a712ff313903733c85a7d5c6daa764a6496354e2d86088861f0dbe89a3"
)
FORMAT = re.compile(r"^scrypt\$(\d+)\$(\d+)\$(\d+)\$([0-9a-f]{32})\$([0-9a-f]{128})$")


def test_tests_hash_with_the_cheap_cost_and_record_it(fast_password_hashing):
    assert accounts.SCRYPT_N == 2**4
    stored = accounts.hash_password(PW)
    m = FORMAT.match(stored)
    assert m, stored
    assert [int(m.group(i)) for i in (1, 2, 3)] == [16, 8, 1]
    assert accounts.check_password(PW, stored) is True
    assert accounts.check_password("wrong password here", stored) is False


def test_production_parameters_make_the_production_hash_format(real_password_hashing):
    stored = accounts.hash_password(PW)
    m = FORMAT.match(stored)
    assert m, stored
    assert [int(m.group(i)) for i in (1, 2, 3)] == [32768, 8, 1]
    assert accounts.check_password(PW, stored) is True
    assert accounts.check_password("wrong password here", stored) is False
    # A fresh salt every time: the same password never stores the same line twice.
    assert accounts.hash_password(PW) != stored


def test_a_hash_made_with_production_parameters_verifies_under_the_test_fixture(real_password_hashing):
    # The checker uses the cost stored in the line, not the module's current one, so a hash
    # crosses processes safely (fast test client, production server subprocess).
    stored = accounts.hash_password(PW)
    assert accounts.check_password(PW, stored) is True


def test_a_hash_made_under_the_test_fixture_verifies_with_production_parameters(monkeypatch, fast_password_hashing):
    stored = accounts.hash_password(PW)
    monkeypatch.setattr(accounts, "SCRYPT_N", 2**15)
    assert accounts.check_password(PW, stored) is True


def test_a_hash_saved_before_the_cost_was_stored_still_verifies():
    assert accounts.check_password(PW, LEGACY_STORED) is True
    assert accounts.check_password("wrong password here", LEGACY_STORED) is False


def test_a_fresh_production_process_uses_the_production_cost_and_no_environment_variable_lowers_it():
    script = (
        "from app import accounts;"
        f"stored = accounts.hash_password({PW!r});"
        "print(accounts.SCRYPT_N, accounts.SCRYPT_R, accounts.SCRYPT_P);"
        "print(stored);"
        "print(accounts.check_password('wrong password here', stored));"
        f"print(accounts.check_password({PW!r}, {LEGACY_STORED!r}))"
    )
    env = {"PATH": "/usr/bin:/bin", "SCRYPT_N": "16", "BUDGET_SCRYPT_N": "16",
           "BANKTAB_SCRYPT_N": "16", "PYTHONHASHSEED": "0"}
    out = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=60, check=True).stdout.splitlines()
    assert out[0] == "32768 8 1"
    m = FORMAT.match(out[1])
    assert m and [int(m.group(i)) for i in (1, 2, 3)] == [32768, 8, 1]
    assert out[2] == "False"
    assert out[3] == "True"


@pytest.mark.parametrize("stored", [
    "scrypt$", "scrypt$32768$8$1$00$00$00", "scrypt$32768$8$1$zz$zz", "scrypt$notint$8$1$00$00",
    "scrypt$32768$8$1$00$", "scrypt$0$8$1$00$00", "scrypt$1$8$1$00$00", "scrypt$32768$8$1$" + "0" * 32 + "$",
])
def test_a_malformed_stored_hash_is_false_not_an_error(stored):
    assert accounts.check_password(PW, stored) is False
