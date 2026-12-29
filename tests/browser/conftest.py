"""Browser tests: start Banktab on a made-up demo household and click through it in a real browser.

    pip install -r requirements-dev.txt && python -m playwright install chromium
    python -m pytest -q tests/browser

Skipped when Playwright isn't installed (the plain `pytest tests` job). Uses Playwright's own Chromium;
set BANKTAB_BROWSER_CHANNEL=msedge (or chrome) to use an installed browser instead, or
BANKTAB_BROWSER_PATH=/usr/bin/chromium to use a Chromium binary at an exact path (fails fast if the
file is missing; takes priority over the channel). Every test gets a
fresh browser context (empty localStorage) already logged in, and fails on any JavaScript error.
"""
from __future__ import annotations

import importlib.util
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # not installed: skip this folder
    collect_ignore_glob = ["test_*.py"]

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = {"width": 1400, "height": 1000}
PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    """Banktab on a fresh demo household. Yields (base_url, password)."""
    data = tmp_path_factory.mktemp("demo-data")
    spec = importlib.util.spec_from_file_location("banktab_demo", ROOT / "tools" / "demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    _, password = demo.build(data, months=4, seed=7)
    port = _free_port()
    env = {**os.environ, "BUDGET_DATA_DIR": str(data), "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
                            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}/"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "api/health", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("Banktab didn't start")
        yield base, password
    finally:
        proc.terminate()
        proc.wait(10)


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        path = os.environ.get("BANKTAB_BROWSER_PATH")
        if path:
            # Explicit path: never fall back to another browser, so a typo can't hide.
            if not os.path.isfile(path):
                pytest.exit(f"BANKTAB_BROWSER_PATH={path!r} does not exist or is not a file", returncode=2)
            b = p.chromium.launch(executable_path=path)
            yield b
            b.close()
            return
        channel = os.environ.get("BANKTAB_BROWSER_CHANNEL")
        try:
            b = p.chromium.launch(channel=channel) if channel else p.chromium.launch()
        except Exception:
            if channel:
                raise
            b = p.chromium.launch(channel="msedge")  # no bundled Chromium (e.g. on Windows): use Edge
        yield b
        b.close()


def login(page, base: str, user: str, password: str) -> None:
    page.goto(base + "#/login")
    page.fill("input[autocomplete=username]", user)
    page.fill("input[type=password]", password)
    page.keyboard.press("Enter")
    page.wait_for_selector("header.top, .entries-h, nav", timeout=10_000)
    expect(page).not_to_have_url(re.compile(r"#/login"))


@pytest.fixture(scope="session")
def logged_in(server, browser):
    """Log each demo person in once (logins are rate limited) and keep the cookies."""
    base, password = server
    states = {}
    for user in ("mike", "sarah"):
        ctx = browser.new_context()
        page = ctx.new_page()
        login(page, base, user, password)
        states[user] = ctx.storage_state()
        ctx.close()
    return states


class Page:
    """A logged-in page plus the JavaScript errors it raised."""

    def __init__(self, ctx, base):
        self.ctx, self.base = ctx, base
        self.p = ctx.new_page()
        self.errors: list[str] = []
        self.dialogs: list[str] = []
        self.p.on("pageerror", lambda e: self.errors.append(str(e)))
        self.p.on("console", lambda m: m.type == "error" and self.errors.append(m.text))
        self.p.on("dialog", lambda d: (self.dialogs.append(d.type), d.accept()))

    def go(self, hash_: str):
        self.p.goto(self.base + hash_)

    def api(self, method: str, path: str, body=None):
        r = self.p.request.fetch(self.base + path.lstrip("/"), method=method, data=body,
                                 headers={"X-Budget": "1", "Content-Type": "application/json"})
        assert r.ok, f"{method} {path}: {r.status} {r.text()}"
        return r.json()


def _page(browser, server, state, **opts):
    base, _ = server
    ctx = browser.new_context(storage_state=state, **opts)
    # Start every test with nothing kept on the device, like a new phone.
    ctx.add_init_script("if (!sessionStorage.getItem('t')) { sessionStorage.setItem('t', '1');"
                        " Object.keys(localStorage).filter(k => k.startsWith('banktab.batch.')).forEach(k => localStorage.removeItem(k)); }")
    return Page(ctx, base)


@pytest.fixture
def page(browser, server, logged_in):
    pg = _page(browser, server, logged_in["mike"], viewport=DESKTOP)
    yield pg
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


@pytest.fixture
def phone(browser, server, logged_in):
    pg = _page(browser, server, logged_in["mike"], **PHONE)
    yield pg
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"
