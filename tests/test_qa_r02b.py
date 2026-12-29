"""Login-limit probes, round 2: password confirms sent in parallel, and a
mixed burst of logins and confirms that must never deadlock on the new stripe locks."""
import concurrent.futures as cf

import httpx

from tests.test_api import H
from tests.test_qa_r02 import GOOD, untrusting  # noqa: F401  (fixture)
from tests.test_proxy import BAD


def _session(base):
    c = httpx.Client(base_url=base, headers=H, timeout=30)
    assert c.post("/api/login", json=GOOD).status_code == 200
    return c


def test_double_submit_of_password_confirm_after_typos_is_not_429(untrusting):
    # Settings > Two-step login > Start: 4 typos, then the right password double-clicked.
    c = _session(untrusting)
    for _ in range(4):
        assert c.post("/api/account/2fa/start", json={"password": "nope nope nope"}).status_code == 400
    with cf.ThreadPoolExecutor(2) as ex:
        codes = list(ex.map(lambda _: c.post("/api/account/2fa/start",
                                             json={"password": GOOD["password"]}).status_code, range(2)))
    assert codes == [200, 200], codes


def test_mixed_burst_of_logins_and_confirms_never_hangs(untrusting):
    # Logins (stripe, then _lock) and confirms (_lock, drop, stripe, _lock) at once. A lock-order
    # bug shows up as a timeout here instead of a hung server in production.
    c = _session(untrusting)

    def one(i):
        if i % 3 == 0:
            return c.post("/api/account/2fa/start", json={"password": GOOD["password"]}).status_code
        body = GOOD if i % 3 == 1 else BAD
        return httpx.post(untrusting + "/api/login", headers=H, json=body, timeout=30).status_code
    with cf.ThreadPoolExecutor(24) as ex:
        codes = list(ex.map(one, range(48)))
    assert set(codes) <= {200, 401, 429}, codes
    assert c.get("/api/me").status_code == 200
