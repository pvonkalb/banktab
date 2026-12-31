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
from contextlib import contextmanager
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


class Launched:
    """A Banktab server started by `launch`: its base URL and the file its stdout goes to (emails and the
    first-run setup code are printed there when SMTP isn't set up)."""

    def __init__(self, base: str, log: Path):
        self.base, self.log = base, log

    def output(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")


@contextmanager
def launch(data: Path, today: str | None = None, **env_extra):
    """Start Banktab on `data`. With `today` (YYYY-MM-DD) the server believes that is today's date
    (tests/browser/frozen_server.py); otherwise it uses the real date."""
    port = _free_port()
    log = data.parent / f"{data.name}-server.log"
    env = {**os.environ, "BUDGET_DATA_DIR": str(data), "PYTHONDONTWRITEBYTECODE": "1", **env_extra}
    if today:
        env["BANKTAB_TODAY"] = today
        cmd = [sys.executable, str(ROOT / "tests" / "browser" / "frozen_server.py"), "serve", "--port", str(port)]
    else:
        cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)]
    with open(log, "wb") as out:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
        base = f"http://127.0.0.1:{port}/"
        try:
            for _ in range(150):
                try:
                    urllib.request.urlopen(base + "api/health", timeout=1)
                    break
                except OSError:
                    if proc.poll() is not None:
                        raise RuntimeError("Banktab exited:\n" + log.read_text(errors="replace")[-2000:])
                    time.sleep(0.1)
            else:
                raise RuntimeError("Banktab didn't start")
            yield Launched(base, log)
        finally:
            proc.terminate()
            proc.wait(10)


def build_demo(data: Path, today: str | None = None) -> str:
    """A made-up demo household in `data`, built as if on `today`. Returns the demo password."""
    if today:
        out = subprocess.run([sys.executable, str(ROOT / "tests" / "browser" / "frozen_server.py"), "demo", str(data)],
                             cwd=ROOT, env={**os.environ, "BUDGET_DATA_DIR": str(data), "BANKTAB_TODAY": today,
                                            "PYTHONDONTWRITEBYTECODE": "1"},
                             capture_output=True, text=True, check=True)
        return out.stdout.strip().splitlines()[-1]
    spec = importlib.util.spec_from_file_location("banktab_demo", ROOT / "tools" / "demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    return demo.build(data, months=4, seed=7)[1]


# The shared server and every browser page agree that today is this day, so no test depends on the wall
# clock (the smoke set freezes its browser to the same moment).
TODAY = "2026-12-25"
CLOCK = TODAY + "T12:00:00"


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    """Banktab on a fresh demo household, built and run as if today were TODAY. Yields (base_url, password)."""
    data = tmp_path_factory.mktemp("demo-data")
    password = build_demo(data, TODAY)
    with launch(data, TODAY) as srv:
        yield srv.base, password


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
    pg = Page(ctx, base)
    pg.password = server[1]
    pg.p.clock.set_fixed_time(CLOCK)
    return pg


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


def pytest_configure(config):
    config.addinivalue_line("markers", "smoke: one quick check per screen (run with -m smoke)")
