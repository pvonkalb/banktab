"""Forged X-Forwarded-For must not dodge rate limits, a global login throttle
backs up the per-IP limits, and slow password hashing must not block the rest of the app.
These start a real uvicorn, because proxy-header handling lives in uvicorn, not in the app."""
import concurrent.futures as cf
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import httpx
import pytest

from tests.test_api import make_household

ROOT = Path(__file__).resolve().parents[1]
H = {"X-Budget": "1"}
BAD = {"username": "sam", "password": "wrong-password-x"}


def start(tmp_path, allow):
    make_household(tmp_path, "Sam & Alex", "sam")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    env = {**os.environ, "BUDGET_DATA_DIR": str(tmp_path), "BUDGET_BACKUP_KEEP": "0"}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port),
                          "--proxy-headers", "--forwarded-allow-ips", allow], cwd=ROOT, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(150):
        try:
            urllib.request.urlopen(base + "/api/health", timeout=1); break
        except OSError:
            time.sleep(0.1)
    return p, base


@pytest.fixture
def untrusting(tmp_path):
    # Peer is 127.0.0.1 but only 10.9.9.9 is trusted: same situation as the Docker default
    # when a stranger connects directly.
    p, base = start(tmp_path, "10.9.9.9")
    yield base
    p.terminate()


@pytest.fixture
def trusting(tmp_path):
    p, base = start(tmp_path, "127.0.0.1")
    yield base
    p.terminate()


def post(base, xff, body=BAD):
    headers = {**H, **({"X-Forwarded-For": xff} if xff is not None else {})}
    return httpx.post(base + "/api/login", headers=headers, json=body).status_code


def test_forged_forwarded_for_cannot_dodge_login_limit(untrusting):
    codes = [post(untrusting, f"10.0.0.{i}") for i in range(7)]
    assert codes[:5] == [401] * 5 and codes[5] == 429, codes


def test_spraying_with_spoofed_ips_hits_global_throttle(untrusting):
    codes = [post(untrusting, f"10.1.{i // 250}.{i % 250}", {"username": f"user{i}", "password": "wrong-password-x"})
             for i in range(60)]
    assert 429 in codes, "global throttle never fired"
    assert codes.index(429) <= 31


def test_trusted_proxy_passes_real_client_ip(trusting):
    # Different real clients behind the proxy don't share a limit...
    for i in range(6):
        assert post(trusting, f"203.0.113.{i}") == 401
    # ...but one client IP repeating itself is limited.
    codes = [post(trusting, "198.51.100.7") for _ in range(6)]
    assert codes[-1] == 429, codes


@pytest.mark.parametrize("xff", ["garbage, ,", "2001:db8::1", "[2001:db8::1]:443", "a" * 20000, "", ",,,"])
def test_odd_forwarded_for_values_never_crash_or_bypass(untrusting, xff):
    codes = []
    try:
        codes = [post(untrusting, xff) for _ in range(7)]
    except httpx.HTTPError:
        pytest.skip("server rejected the header itself (acceptable)")
    assert all(c in (401, 429) for c in codes), codes
    assert codes[5] == 429


def test_health_stays_fast_during_wrong_login_flood(untrusting):
    stop = time.time() + 3
    # One reusable client per thread: a fresh httpx client per call builds an SSL context,
    # and 8 threads doing that fight over this process's GIL and skew the timing we measure.
    def hammer(i):
        n = 0
        with httpx.Client(headers=H) as c:
            while time.time() < stop:
                c.post(untrusting + "/api/login", json={"username": f"flood{i}", "password": "wrong-password-x"})
                n += 1
        return n
    with cf.ThreadPoolExecutor(8) as ex, httpx.Client() as probe:
        futs = [ex.submit(hammer, i) for i in range(8)]
        time.sleep(0.5)
        took = []
        for _ in range(10):
            t = time.perf_counter()
            assert probe.get(untrusting + "/api/health").status_code == 200
            took.append(time.perf_counter() - t)
            time.sleep(0.1)
        [f.result() for f in futs]
    # Before the fix, health queued behind scrypt (~190 ms each, many deep). The typical call
    # must be under 100 ms; the single worst one gets 250 ms of room for CI noise.
    took.sort()
    assert took[len(took) // 2] < 0.1, f"median health took {took[len(took) // 2]:.3f}s"
    assert took[-1] < 0.25, f"worst health took {took[-1]:.3f}s"
