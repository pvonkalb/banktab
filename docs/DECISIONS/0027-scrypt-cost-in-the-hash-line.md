# 0027: The scrypt cost is stored in each password hash so tests can hash cheaply

Date: 2026-12-31 · Status: accepted

## Context
Passwords are hashed with scrypt at n=2**15, r=8, p=1, about 166 ms per hash or check. Almost
every test signs in or creates a household, so password hashing dominates the unit suite's run
time. The suite needs to hash at a much lower cost, but production must keep its cost, and a hash
written by the test process has to verify in a real server process: the proxy tests and the
browser tests start a uvicorn subprocess that reads the same database.

## Decision
- **Production cost is unchanged and not configurable.** `app/accounts.py` reads module constants
  `SCRYPT_N = 2**15`, `SCRYPT_R = 8`, `SCRYPT_P = 1` at call time. No environment variable can
  change them; tests lower the cost by patching the module attribute in a fixture.
- **Each saved hash records the cost it was made with:** `scrypt$n$r$p$salt$hash`. `check_password`
  uses the parameters stored in the line, not the module's current ones. Lines saved before this
  change (`scrypt$salt$hash`) are read as n=2**15, r=8, p=1, so existing stored hashes keep
  verifying without a migration. A malformed line fails closed.
- **`tests/conftest.py` sets `accounts.SCRYPT_N = 2**4` for the whole test run** through an
  autouse fixture; a `real_password_hashing` fixture restores 2**15 for the tests that pin the
  production cost and format (`tests/test_password_hashing.py`, which also checks a fresh
  interpreter with `SCRYPT_N`-style environment variables set).

## Consequences
- New hashes have a different stored line; old ones verify as before. Nothing in the database
  schema changes. Tests that read a stored hash written earlier (there are none in fixtures) or
  an operator's own hash line still work.
- A verifier uses the cost recorded in the row. Whoever can rewrite `accounts.db` can already
  replace a password hash outright, so this adds no new trust; `SCRYPT_MAXMEM` still bounds the
  memory a line can ask for and a bad value fails closed.
- Test suite: hashing-heavy files drop from tens of seconds to a few seconds.
- To reverse: delete the conftest fixture (the hash line stays self-describing and verifies);
  to return to the three-field line, emit it in `hash_password` and drop the parameter branch in
  `check_password` once no four-field lines remain.
