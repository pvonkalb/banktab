"""The edges of the app. A dead reset link, the show-password button, a bad address, a tiny window
and a huge monitor.

These run on their own demo server. A good reset link signs that person out everywhere, which would
break the shared logged-in sessions the other browser tests use.
"""
from __future__ import annotations

import importlib.util
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time
import urllib.request

import pytest
from playwright.sync_api import expect

from app.accounts import sha
from tests.browser.conftest import ROOT, _free_port, login

SCREENS = ["#/bank", "#/month", "#/add", "#/batch", "#/reports", "#/cards", "#/networth", "#/fund",
           "#/trackers", "#/settings", "#/settings?tab=household", "#/nope"]


@pytest.fixture(scope="module")
def own():
    """(base_url, password, data_dir) for a demo household nobody else is using."""
    import tempfile
    data = __import__("pathlib").Path(tempfile.mkdtemp(prefix="ui-edges-"))
    spec = importlib.util.spec_from_file_location("banktab_demo_ui_edges", ROOT / "tools" / "demo.py")
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    _, password = demo.build(data, months=3, seed=26)
    port = _free_port()
    env = {**os.environ, "BUDGET_DATA_DIR": str(data), "BANKTAB_NO_PRICES": "1", "PYTHONDONTWRITEBYTECODE": "1"}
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
        yield base, password, data
    finally:
        proc.terminate()
        proc.wait(10)


def make_reset_token(data, username="sarah", minutes=60) -> str:
    raw = secrets.token_urlsafe(32)
    conn = sqlite3.connect(data / "accounts.db")
    uid = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()[0]
    conn.execute("INSERT INTO tokens(token_hash, kind, user_id, expires_at) VALUES (?, 'reset', ?, datetime('now', ?))",
                 (sha(raw), uid, f"{minutes:+d} minutes"))
    conn.commit()
    conn.close()
    return raw


@pytest.fixture
def fresh(browser, own):
    """A logged-out page that records JavaScript errors and dialogs (an alert() would mean XSS ran)."""
    base, _, _ = own
    ctx = browser.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    errors, dialogs = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    page.base, page.errors, page.dialogs = base, errors, dialogs
    yield page
    ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"
    assert dialogs == [], f"a dialog opened: {dialogs}"


@pytest.fixture(scope="module")
def state(browser, own):
    base, password, _ = own
    ctx = browser.new_context()
    page = ctx.new_page()
    login(page, base, "mike", password)
    s = ctx.storage_state()
    ctx.close()
    return s


@pytest.fixture
def mike(browser, own, state):
    base = own[0]
    ctx = browser.new_context(storage_state=state, viewport={"width": 1280, "height": 900})
    page = ctx.new_page()
    errors, dialogs = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    page.base, page.ctx, page.allow_404 = base, ctx, False
    yield page
    ctx.close()
    if page.allow_404:   # the browser logs the API's (correct) 404 for a record that isn't there
        errors = [e for e in errors if "status of 404" not in e]
    assert errors == [], f"JavaScript errors: {errors}"
    assert dialogs == [], f"a dialog opened: {dialogs}"


# ------------------------------------------------------------------ reset links

@pytest.mark.parametrize("token", ["bad", "", "%3Cimg%20src%3Dx%20onerror%3Dalert(1)%3E", "x" * 300])
def test_a_bad_reset_link_says_so_before_asking_for_a_password(fresh, token):
    fresh.goto(fresh.base + f"#/reset?token={token}")
    expect(fresh.get_by_role("heading", name="This link has expired")).to_be_visible()
    expect(fresh.locator("input[type=password]")).to_have_count(0)
    fresh.get_by_role("link", name="Send a new link").click()
    expect(fresh).to_have_url(re.compile(r"#/forgot$"))
    expect(fresh.get_by_role("heading", name="Reset your password")).to_be_visible()


def test_an_expired_reset_link_says_so(fresh, own):
    token = make_reset_token(own[2], minutes=-5)
    fresh.goto(fresh.base + f"#/reset?token={token}")
    expect(fresh.get_by_role("heading", name="This link has expired")).to_be_visible()
    expect(fresh.locator("input[type=password]")).to_have_count(0)


def test_a_good_reset_link_shows_the_form_and_works(fresh, own):
    token = make_reset_token(own[2], username="sarah")
    fresh.goto(fresh.base + f"#/reset?token={token}")
    expect(fresh.get_by_role("heading", name="Choose a new password")).to_be_visible()
    fresh.get_by_label("New password").fill("a fresh passphrase 26")
    fresh.get_by_role("button", name="Save password").click()
    expect(fresh).not_to_have_url(re.compile(r"#/reset"), timeout=10_000)
    # The link worked once; it's dead now.
    fresh.goto(fresh.base + f"#/reset?token={token}")
    expect(fresh.get_by_role("heading", name="This link has expired")).to_be_visible()


# ------------------------------------------------------------------ show / hide password

def test_show_password_by_keyboard_only(fresh, own):
    fresh.goto(fresh.base + "#/login")
    box = fresh.locator("input[autocomplete=current-password]")
    expect(fresh.get_by_role("textbox", name="Email or username")).to_be_focused()
    fresh.keyboard.type("mike")
    fresh.keyboard.press("Tab")
    expect(box).to_be_focused()
    fresh.keyboard.type(own[1])
    fresh.keyboard.press("Tab")
    toggle = fresh.get_by_role("button", name="Show password")
    expect(toggle).to_be_focused()
    expect(toggle).not_to_have_attribute("aria-pressed", re.compile(".*"))   # the name carries the state (ADR 0023)
    assert toggle.get_attribute("aria-controls") == box.get_attribute("id")
    fresh.keyboard.press("Space")
    expect(fresh.get_by_role("button", name="Hide password")).to_be_focused()
    expect(box).to_have_attribute("type", "text")
    expect(fresh.locator(".pw-wrap [aria-live]")).to_have_text("Your password is visible")
    fresh.keyboard.press("Enter")
    expect(fresh.get_by_role("button", name="Show password")).to_be_visible()
    expect(box).to_have_attribute("type", "password")
    # Shown again, then submitted: the box is a password box again by the time the form is sent, so the
    # browser never saves it as text. (A window listener runs after the form's own submit handler.)
    fresh.keyboard.press("Space")
    expect(box).to_have_attribute("type", "text")
    fresh.evaluate("window.addEventListener('submit', () => { window.__sentAs = "
                   "document.querySelector('input[autocomplete=current-password]').type; })")
    box.press("Enter")
    expect(fresh).not_to_have_url(re.compile(r"#/login"), timeout=10_000)
    assert fresh.evaluate("window.__sentAs") == "password"


def test_show_password_target_size_and_pages(fresh, own):
    for hash_, label in [("#/login", "Password"), ("#/signup", "Password"),
                         (f"#/reset?token={make_reset_token(own[2], username='mike')}", "New password")]:
        fresh.goto(fresh.base + hash_)
        if hash_ == "#/signup" and fresh.get_by_role("heading", name="Sign-ups are closed").count():
            continue   # this server is invite-only; the button is the same component
        expect(fresh.get_by_label(label, exact=True)).to_be_visible()
        btn = fresh.get_by_role("button", name="Show password")
        box = btn.bounding_box()
        assert box["width"] >= 24 and box["height"] >= 24, box


# ------------------------------------------------------------------ not found

HOSTILE = ["#/<img src=x onerror=alert(1)>", '#/"><script>alert(1)</script>', "#/../../etc/passwd", "#/nope"]


@pytest.mark.parametrize("hash_", HOSTILE)
def test_unknown_address_shows_a_note_with_a_way_back(mike, hash_):
    mike.goto(mike.base + hash_)
    expect(mike.get_by_role("heading", name="Page not found")).to_be_visible()
    expect(mike.locator(".not-found code")).to_contain_text(hash_[2:][:40])
    expect(mike.locator("main img[src=x], main script")).to_have_count(0)
    mike.get_by_role("link", name="Go to the Bank").click()
    expect(mike).to_have_url(re.compile(r"#/bank$"))


@pytest.mark.parametrize("hash_,title,back", [
    ("#/cat/999999/{ym}", "Category not found", "Go to this month"),
    ("#/cat/abc/{ym}", "Category not found", "Go to this month"),
    ("#/edit/999999", "Entry not found", "Go to Month"),
    ("#/edit/abc", "Entry not found", "Go to Month"),
    ("#/tracker/999999", "Tracker not found", "Go to Trackers"),
    ("#/vault/999999", "Account not found", "Go to Net worth"),
])
def test_a_missing_record_shows_a_note(mike, hash_, title, back):
    mike.goto(mike.base + "#/bank")
    mike.wait_for_selector("header.top")
    ym = time.strftime("%Y-%m")
    mike.allow_404 = hash_ in ("#/edit/999999", "#/vault/999999")
    mike.goto(mike.base + hash_.format(ym=ym))
    expect(mike.get_by_role("heading", name=title)).to_be_visible()
    expect(mike.get_by_role("link", name=back)).to_be_visible()


# ------------------------------------------------------------------ widths

def _overflow(page) -> int:
    return page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")


@pytest.mark.parametrize("width", [195, 320, 2560])
def test_no_sideways_scroll_on_any_screen(browser, own, state, width):
    ctx = browser.new_context(storage_state=state, viewport={"width": width, "height": 900})
    page = ctx.new_page()
    try:
        bad = []
        for hash_ in SCREENS:
            page.goto(own[0] + hash_)
            page.wait_for_selector("main header.top, main h1", timeout=10_000)
            page.wait_for_timeout(300)
            if (o := _overflow(page)) > 0:
                bad.append(f"{hash_}: {o}px")
        assert bad == [], f"scrolls sideways at {width}px: {bad}"
    finally:
        ctx.close()


def test_200_percent_zoom_on_a_laptop(browser, own, state):
    # 200% browser zoom on a 1280px window lays out like a 640px-wide one at 2x pixels.
    ctx = browser.new_context(storage_state=state, viewport={"width": 640, "height": 400}, device_scale_factor=2)
    page = ctx.new_page()
    try:
        for hash_ in SCREENS:
            page.goto(own[0] + hash_)
            page.wait_for_selector("main header.top, main h1", timeout=10_000)
            assert _overflow(page) <= 0, hash_
    finally:
        ctx.close()


def test_no_tile_overlaps_on_the_bank_at_195(browser, own, state):
    ctx = browser.new_context(storage_state=state, viewport={"width": 195, "height": 700})
    page = ctx.new_page()
    try:
        page.goto(own[0] + "#/bank")
        page.wait_for_selector(".slot")
        hits = page.evaluate("""() => {
          const r = [...document.querySelectorAll('.slot .slot-nm, .slot .slot-amt, .slot .slot-mo')]
            .map((e) => [e.textContent.trim(), e.getBoundingClientRect()]);
          const out = [];
          for (let i = 0; i < r.length; i++) for (let j = i + 1; j < r.length; j++) {
            const a = r[i][1], b = r[j][1];
            if (Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1)
              out.push(r[i][0] + ' / ' + r[j][0]);
          }
          return out;
        }""")
        assert hits == []
    finally:
        ctx.close()


@pytest.mark.parametrize("width,zoom", [(1280, "1"), (1799, "1"), (1800, "1.125"), (2560, "1.25")])
def test_big_screens_scale_the_column_and_1280_does_not_change(mike, width, zoom):
    mike.set_viewport_size({"width": width, "height": 1000})
    mike.goto(mike.base + "#/bank")
    mike.wait_for_selector("main header.top")
    assert mike.evaluate("getComputedStyle(document.querySelector('main')).zoom") == zoom


# ------------------------------------------------------------------ misuse

def test_show_password_double_click_ends_where_it_started(fresh):
    fresh.goto(fresh.base + "#/login")
    box = fresh.locator("input[autocomplete=current-password]")
    box.fill("hunter2-hunter2")
    fresh.get_by_role("button", name="Show password").dblclick()
    # Two clicks are two toggles: hidden again, and the name and the box agree.
    expect(fresh.get_by_role("button", name="Show password")).to_be_visible()
    expect(box).to_have_attribute("type", "password")
    expect(box).to_have_value("hunter2-hunter2")


def test_show_password_with_a_pasted_500_character_password(fresh):
    fresh.goto(fresh.base + "#/login")
    box = fresh.locator("input[autocomplete=current-password]")
    box.focus()
    fresh.keyboard.insert_text("p" * 499 + "é")   # like a paste: one input event, no key presses
    fresh.get_by_role("button", name="Show password").click()
    expect(box).to_have_attribute("type", "text")
    assert len(box.input_value()) == 500
    toggle = fresh.get_by_role("button", name="Hide password").bounding_box()
    assert toggle["x"] + toggle["width"] <= 390, toggle   # the long value doesn't push the button off screen
    assert _overflow(fresh) <= 0


def test_back_after_submit_never_shows_the_password(fresh, own):
    fresh.goto(fresh.base + "#/login")
    fresh.get_by_label("Email or username").fill("mike")
    fresh.locator("input[autocomplete=current-password]").fill(own[1])
    fresh.get_by_role("button", name="Show password").click()
    fresh.get_by_role("button", name="Log in").click()
    expect(fresh).not_to_have_url(re.compile(r"#/login"), timeout=10_000)
    fresh.go_back()
    fresh.wait_for_timeout(500)
    # Either the app sends a logged-in person on, or the login page is back. Never a visible password.
    assert fresh.locator("input[type=text][autocomplete*=password]").count() == 0
    for b in fresh.locator("input[autocomplete*=password]").all():
        assert b.input_value() != own[1]


def test_a_2000_character_address_is_plain_text(mike):
    mike.goto(mike.base + "#/" + "<b>x</b>" * 250)
    expect(mike.get_by_role("heading", name="Page not found")).to_be_visible()
    expect(mike.locator("main b")).to_have_count(0)
    assert _overflow(mike) <= 0


def test_phone_landscape_has_no_sideways_scroll(browser, own, state):
    ctx = browser.new_context(storage_state=state, viewport={"width": 844, "height": 390})
    page = ctx.new_page()
    try:
        bad = []
        for hash_ in SCREENS + ["#/login"]:
            page.goto(own[0] + hash_)
            page.wait_for_selector("main header.top, main h1, h1", timeout=10_000)
            if (o := _overflow(page)) > 0:
                bad.append(f"{hash_}: {o}px")
        assert bad == [], bad
    finally:
        ctx.close()
