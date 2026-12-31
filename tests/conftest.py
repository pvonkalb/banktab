"""Shared pytest fixtures.

Production password hashing uses scrypt at n=2**15 (about 166 ms per hash or check), and the
tests sign in and create households constantly. The autouse fixture lowers the cost for the
whole test run. Each stored hash records the cost it was made with, so a hash made under the
fast fixture still verifies in a real server process started by a test (proxy and browser
tests), which runs with the production parameters.
"""
import pytest
from app import accounts

# Read before the autouse fixture lowers it: the production cost the app ships with.
REAL_SCRYPT_N = accounts.SCRYPT_N
FAST_SCRYPT_N = 2**4


@pytest.fixture(autouse=True)
def fast_password_hashing(monkeypatch):
    monkeypatch.setattr(accounts, "SCRYPT_N", FAST_SCRYPT_N)


@pytest.fixture
def real_password_hashing(monkeypatch, fast_password_hashing):
    """Run the test with the production scrypt cost (about 166 ms per hash or check)."""
    monkeypatch.setattr(accounts, "SCRYPT_N", REAL_SCRYPT_N)
