"""Activity log screen in Settings → Household (Owners and Partners only).

Runs on its own demo household with an Owner, a Partner, a Member and a Viewer. Rows are written
straight into the household's activity_log table so the screen can be tested before the write
path lands; the API and storage themselves are covered by tests/test_activity_api.py and
tests/test_activity_log.py. Every test fails on a JavaScript error or an uncaught dialog (an XSS
payload running would show up as a dialog).
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest
from playwright.sync_api import expect

from .conftest import CLOCK, build_demo, launch

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = {"width": 1280, "height": 900}
PHONE = {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}
PW = "a long enough passphrase"
URL = "#/settings?tab=household"
SECTION = "section.act-card"
ROW = ".act-row"
EMPTY_TEXT = "Nothing has changed yet. Changes to your budget show up here, newest first."
CHECKS_JS = (ROOT / "tests" / "browser" / "layout_checks.js").read_text(encoding="utf-8")

# Time is always shown in the household's own time zone (Settings → Household). 2026-12-25 23:30
# UTC is 08:30 on Dec 26 in Tokyo and 18:30 on Dec 25 in New York, whatever the browser's zone is.
TOKYO_TIME_UTC = "2026-12-25 23:30:00"
NY_TIME_UTC = "2026-12-25 23:30:00"

CONTRAST_JS = """() => {
  const parse = (c) => {
    if (!c || c === "transparent") return null;
    const m = c.match(/[\\d.]+/g);
    if (!m) return null;
    const p = m.map(Number);
    return (p.length > 3 && p[3] === 0) ? null : p.slice(0, 3);
  };
  const lum = (rgb) => {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; };
    return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2]);
  };
  const bgOf = (el) => {
    for (let e = el; e; e = e.parentElement) {
      const cs = getComputedStyle(e);
      if (cs.backgroundImage && cs.backgroundImage !== "none") continue;
      const c = parse(cs.backgroundColor);
      if (c) return c;
    }
    return [255, 255, 255];
  };
  const out = [];
  const sel = ".act-card .act-intro, .act-card .act-sum, .act-card .act-who, .act-card .act-meta time, .act-card .act-count, .act-card .act-empty, .act-card .act-load, .act-card [role=alert] .grow, .act-card [role=alert] button";
  for (const el of document.querySelectorAll(sel)) {
    if (el.getBoundingClientRect().width === 0) continue;
    const fg = parse(getComputedStyle(el).color);
    if (!fg) continue;
    const [a, b] = [lum(fg), lum(bgOf(el))].sort((x, y) => y - x);
    out.push([el.className || el.tagName, +(((a + 0.05) / (b + 0.05)).toFixed(2))]);
  }
  return out;
}"""


@pytest.fixture(scope="module")
def activity_env(browser, tmp_path_factory):
    """A demo household plus Pat (Partner), Max (Member) and Viv (Viewer), invited through the API."""
    data = tmp_path_factory.mktemp("activity-data")
    password = build_demo(data)
    with launch(data, BANKTAB_NO_PRICES="1") as srv:
        base = srv.base
        owner = browser.new_context()
        r = owner.request.post(base + "api/login", data={"username": "mike", "password": password},
                               headers={"X-Budget": "1"})
        assert r.ok, r.text()
        states = {"owner": owner.storage_state()}
        for key, role, name in (("partner", "partner", "Pat"), ("member", "member", "Max"), ("viewer", "viewer", "Viv")):
            r = owner.request.post(base + "api/household/invites", headers={"X-Budget": "1"},
                                   data={"role": role, "email": "", "password": password})
            assert r.ok, r.text()
            token = re.search(r"token=([\w-]+)", r.json()["link"]).group(1)
            ctx = browser.new_context()
            r = ctx.request.post(base + "api/join", headers={"X-Budget": "1"},
                                 data={"token": token, "name": name, "email": f"{key}@example.com", "password": PW})
            assert r.ok, r.text()
            states[key] = ctx.storage_state()
            ctx.close()
        owner.close()
        acct = sqlite3.connect(data / "accounts.db")
        hid = acct.execute("SELECT id FROM households ORDER BY id LIMIT 1").fetchone()[0]
        acct.close()
        yield {"base": base, "password": password, "states": states,
               "db": data / "households" / f"{hid}.db"}


class Tab:
    """One logged-in browser tab that remembers JavaScript errors and unexpected dialogs."""

    def __init__(self, browser, env, who, **opts):
        self.base = env["base"]
        self.ctx = browser.new_context(storage_state=env["states"][who], **opts)
        self.p = self.ctx.new_page()
        self.errors: list[str] = []
        self.dialogs: list[str] = []
        self.closed = False
        self.p.on("pageerror", lambda e: self.errors.append(str(e)))
        self.p.on("console", lambda m: m.type == "error" and self.errors.append(m.text))
        self.p.on("dialog", lambda d: (self.dialogs.append(d.message), d.accept()))
        self.p.clock.set_fixed_time(CLOCK)

    def go(self, hash_: str = URL):
        self.p.goto(self.base + hash_)
        self.p.wait_for_selector("nav, header.top, main")

    def api(self, method: str, path: str, body=None):
        r = self.p.request.fetch(self.base + path.lstrip("/"), method=method, data=body,
                                 headers={"X-Budget": "1", "Content-Type": "application/json"})
        assert r.ok, f"{method} {path}: {r.status} {r.text()}"
        return r.json()

    def allow_status(self, *codes):
        """Drop Chromium's console line for HTTP errors the test provoked on purpose."""
        pat = re.compile(r"^Failed to load resource: the server responded with a status of (%s) " % "|".join(map(str, codes)))
        self.errors[:] = [e for e in self.errors if not pat.match(e)]

    def allow_offline(self):
        self.errors[:] = [e for e in self.errors if "ERR_INTERNET_DISCONNECTED" not in e and "ERR_FAILED" not in e]

    def close(self, check: bool = True):
        if self.closed:
            return
        self.closed = True
        errors, dialogs = list(self.errors), list(self.dialogs)
        self.ctx.close()
        if check:
            assert errors == [], f"JavaScript errors: {errors}"
            assert dialogs == [], f"JavaScript dialogs (XSS ran?): {dialogs}"


@pytest.fixture
def tab(browser, activity_env):
    opened: list[Tab] = []

    def make(who: str = "owner", **opts):
        t = Tab(browser, activity_env, who, **opts)
        opened.append(t)
        return t

    yield make
    for t in opened:
        t.close(check=False)


@pytest.fixture
def seed(activity_env):
    """Write activity_log rows directly (oldest first, like real recording) and clear them afterwards."""
    conn = sqlite3.connect(activity_env["db"])

    def clear():
        conn.execute("DELETE FROM activity_log")
        conn.commit()

    def add(*rows):
        # Each row: (at UTC, user_name, action, summary). System rows have no user id.
        for at, name, action, summary in rows:
            conn.execute("INSERT INTO activity_log(at, user_id, user_name, action, summary) VALUES (?,?,?,?,?)",
                         (at, None if name == "System" else 1, name, action, summary))
        conn.commit()

    clear()
    yield type("Seed", (), {"clear": staticmethod(clear), "add": staticmethod(add)})()
    clear()
    conn.close()


def many(n: int, prefix: str = "added"):
    """n rows oldest first, one minute apart, each with a distinct summary."""
    return [(f"2026-12-20 {10 + i // 60:02d}:{i % 60:02d}:00", "Mike", "entry.add", f"{prefix} ${i}.00 to Groceries")
            for i in range(1, n + 1)]


# ------------------------------------------------------------------ who sees it

def test_owner_sees_who_changed_what_newest_first_in_the_household_time(tab, seed):
    t = tab("owner", viewport=DESKTOP)
    # The time zone is set before seeding: a real change is recorded in the log too.
    t.api("PATCH", "/api/household", {"timezone": "Asia/Tokyo"})
    seed.clear()                 # drop the row the time-zone change recorded
    seed.add(
        ("2026-12-24 18:00:00", "System", "month.close", "closed November 2026"),
        ("2026-12-25 09:05:00", "Pat", "category.edit", "renamed Dining to Eating out"),
        ("2026-12-25 23:30:00", "Mike", "entry.add", "added $12.50 to Groceries"),
    )
    try:
        t.go()
        sec = t.p.locator(SECTION)
        expect(sec).to_be_visible()
        expect(sec.get_by_role("heading", level=2, name="Activity log")).to_be_visible()
        intro = sec.locator(".act-intro")
        expect(intro).to_contain_text("Who changed what in this budget, newest first")
        expect(intro).to_contain_text("household's time zone")
        expect(intro).to_contain_text("Only the Owner and Partners can see this log")
        expect(intro).to_contain_text("newest 10,000 changes")
        expect(intro).to_contain_text("Passwords, sign-in codes and card numbers are never stored in it")
        rows = sec.locator(ROW)
        expect(rows).to_have_count(3)
        # Newest first (the last recorded change is at the top).
        expect(rows.locator(".act-sum")).to_have_text(["added $12.50 to Groceries", "renamed Dining to Eating out", "closed November 2026"])
        expect(rows.locator(".act-who")).to_have_text(["Mike", "Pat", "System"])
        times = rows.locator("time")
        # 23:30 UTC on Dec 25 is 08:30 on Dec 26 in Tokyo.
        expect(times.nth(0)).to_contain_text("Dec 26")
        expect(times.nth(0)).to_contain_text("8:30")
        expect(times.nth(0)).to_contain_text("AM")
        # 09:05 UTC is 18:05 in Tokyo; 18:00 UTC on Dec 24 is 03:00 on Dec 25.
        expect(times.nth(1)).to_contain_text("Dec 25")
        expect(times.nth(1)).to_contain_text("6:05")
        expect(times.nth(1)).to_contain_text("PM")
        expect(times.nth(2)).to_contain_text("Dec 25")
        expect(times.nth(2)).to_contain_text("3:00")
        expect(times.nth(2)).to_contain_text("AM")
        expect(times.nth(0)).to_have_attribute("datetime", "2026-12-25T23:30:00Z")
        expect(sec.locator(".act-count")).to_have_text("3 changes")
        expect(sec.get_by_role("button", name="Show older changes")).to_have_count(0)
    finally:
        t.api("PATCH", "/api/household", {"timezone": ""})
        t.close()


def test_a_household_in_another_zone_sees_its_own_local_time(tab, seed):
    t = tab("owner", viewport=DESKTOP)
    t.api("PATCH", "/api/household", {"timezone": "America/New_York"})
    seed.clear()
    seed.add((NY_TIME_UTC, "Mike", "entry.add", "added $5.00 to Coffee"))
    try:
        t.go()
        when = t.p.locator(f"{SECTION} time").first
        expect(when).to_contain_text("Dec 25")
        expect(when).to_contain_text("6:30")
        expect(when).to_contain_text("PM")
        expect(when).not_to_contain_text("Dec 26")
    finally:
        t.api("PATCH", "/api/household", {"timezone": ""})
        t.close()


def test_server_time_household_uses_the_device_zone_and_the_intro_says_so(tab, seed):
    """No household zone: times follow this device's clock, and the screen never claims otherwise."""
    seed.add(("2026-12-19 08:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = tab("owner", viewport=DESKTOP, timezone_id="America/New_York")
    try:
        t.go()
        sec = t.p.locator(SECTION)
        expect(sec.locator(".act-intro")).to_contain_text("household's time zone from Settings")
        expect(sec.locator(".act-intro")).to_contain_text("on this device's clock while the household follows the server's time")
        when = sec.locator("time").first
        expect(when).to_have_attribute("datetime", "2026-12-19T08:00:00Z")
        # 08:00 UTC in New York (UTC-5) is 3:00 AM: the device's zone, as the intro says.
        expect(when).to_contain_text("Dec 19")
        expect(when).to_contain_text("3:00")
        expect(when).to_contain_text("AM")
    finally:
        t.close()


def test_dst_change_leap_day_and_year_end_show_the_household_local_time(tab, seed):
    t = tab("owner", viewport=DESKTOP, timezone_id="Asia/Tokyo")
    t.api("PATCH", "/api/household", {"timezone": "America/New_York"})
    seed.clear()
    seed.add(
        ("2026-11-01 05:30:00", "Mike", "entry.add", "fall back before the change"),
        ("2026-11-01 06:30:00", "Mike", "entry.add", "fall back after the change"),
        ("2026-12-31 04:30:00", "Mike", "entry.add", "last evening of the year"),
        ("2027-01-01 04:30:00", "Mike", "entry.add", "year end in New York"),
        ("2027-01-01 05:30:00", "Mike", "entry.add", "new year in New York"),
        ("2028-02-29 12:00:00", "Mike", "entry.add", "leap day"),
    )
    try:
        t.go()
        times = t.p.locator(SECTION).locator("time")
        # Newest first: leap day, New Year 05:30, New Year 04:30, Dec 31 04:30, then the two DST 1:30s.
        expect(times).to_have_count(6)
        expect(times.nth(0)).to_contain_text("Feb 29, 2028")
        expect(times.nth(0)).to_contain_text("7:00")
        expect(times.nth(0)).to_contain_text("AM")
        expect(times.nth(1)).to_contain_text("Jan 1, 2027")
        expect(times.nth(1)).to_contain_text("12:30")
        expect(times.nth(1)).to_contain_text("AM")
        expect(times.nth(2)).to_contain_text("Dec 31, 2026")
        expect(times.nth(2)).to_contain_text("11:30")
        expect(times.nth(2)).to_contain_text("PM")
        expect(times.nth(3)).to_contain_text("Dec 30, 2026")
        expect(times.nth(3)).to_contain_text("11:30")
        expect(times.nth(3)).to_contain_text("PM")
        # Both sides of the daylight-saving change show 1:30 AM, the second one after the clocks fell back.
        for i in (4, 5):
            expect(times.nth(i)).to_contain_text("Nov 1, 2026")
            expect(times.nth(i)).to_contain_text("1:30")
            expect(times.nth(i)).to_contain_text("AM")
    finally:
        t.api("PATCH", "/api/household", {"timezone": ""})
        t.close()


def test_partner_sees_the_log_too(tab, seed):
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = tab("partner", viewport=DESKTOP)
    t.go()
    expect(t.p.locator(SECTION)).to_be_visible()
    expect(t.p.locator(ROW)).to_have_count(1)
    expect(t.p.locator(ROW).locator(".act-sum")).to_have_text("added $8.00 to Books")
    assert t.api("GET", "/api/activity")["total_kept"] == 1
    t.close()


def test_member_and_viewer_see_no_section_and_no_request(tab, seed):
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    for who, label in (("member", "Member"), ("viewer", "Viewer")):
        t = tab(who, viewport=DESKTOP)
        seen: list[str] = []
        t.p.on("request", lambda r: "/api/activity" in r.url and seen.append(r.url))
        t.go()
        expect(t.p.get_by_text(f"You are the {label}.")).to_be_visible()
        expect(t.p.locator(SECTION)).to_have_count(0)
        expect(t.p.get_by_role("heading", name="Activity log")).to_have_count(0)
        expect(t.p.get_by_text("Nothing has changed yet")).to_have_count(0)
        t.p.wait_for_timeout(250)
        assert seen == [], f"{who} asked for the activity log: {seen}"
        # The server refuses them directly too, whatever the screen hides.
        r = t.p.request.fetch(t.base + "api/activity", headers={"X-Budget": "1"})
        assert r.status == 403 and "can't see the activity log" in r.json()["detail"], r.text()
        t.close()


# ------------------------------------------------------------------ states

def test_empty_state_explains_what_will_appear(tab):
    t = tab("owner", viewport=DESKTOP)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(".act-empty")).to_have_text(EMPTY_TEXT)
    expect(sec.locator(ROW)).to_have_count(0)
    expect(sec.get_by_role("button", name="Show older changes")).to_have_count(0)
    expect(sec.locator(".act-err")).to_have_count(0)
    t.close()


def test_single_change_is_counted_in_the_singular(tab, seed):
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = tab("owner", viewport=DESKTOP)
    t.go()
    expect(t.p.locator(f"{SECTION} .act-count")).to_have_text("1 change")
    t.close()


def test_loading_state_is_announced_then_the_rows_arrive(tab, seed):
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = tab("owner", viewport=DESKTOP)
    held = []
    t.p.route("**/api/activity*", lambda route: held.append(route))
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.get_by_role("heading", level=2, name="Activity log")).to_be_visible()
    expect(sec.get_by_role("status")).to_have_text("Loading activity…")
    expect(sec.locator(ROW)).to_have_count(0)
    expect(sec.locator(".act-empty")).to_have_count(0)
    assert held, "the screen never asked for the activity log"
    assert "limit=25" in held[0].request.url and "before=" not in held[0].request.url
    held[0].continue_()
    expect(sec.locator(ROW)).to_have_count(1)
    expect(sec.get_by_role("status")).to_have_count(0)
    t.close()


def test_load_error_shows_the_reason_and_try_again(tab, seed):
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = tab("owner", viewport=DESKTOP)
    n = {"calls": 0}

    def handle(route):
        n["calls"] += 1
        if n["calls"] == 1:
            route.fulfill(status=500, content_type="application/json",
                          body='{"detail":"The activity log is unavailable right now."}')
        else:
            route.continue_()

    t.p.route("**/api/activity*", handle)
    t.go()
    sec = t.p.locator(SECTION)
    alert = sec.get_by_role("alert")
    expect(alert).to_contain_text("The activity log is unavailable right now.")
    # A failed load shows its error, never "nothing has changed yet".
    expect(sec.locator(".act-empty")).to_have_count(0)
    expect(sec.locator(ROW)).to_have_count(0)
    expect(sec.locator(".act-foot")).to_have_count(0)
    retry = alert.get_by_role("button", name="Try again")
    box = retry.bounding_box()
    assert box["width"] >= 24 and box["height"] >= 24, box   # WCAG 2.5.8 target size
    retry.click()
    expect(sec.locator(ROW)).to_have_count(1)
    expect(sec.get_by_role("alert")).to_have_count(0)
    t.allow_status(500)
    t.close()


def _active_is_in_section(t, cls: str) -> bool:
    return t.p.evaluate("""(cls) => {
        const a = document.activeElement;
        return !!a && a.classList.contains(cls) && !!a.closest("section.act-card");
    }""", cls)


def test_first_load_retry_keeps_keyboard_focus_in_the_section(tab, seed):
    """WCAG 2.4.3: pressing Try again with the keyboard never drops focus to the top of the page."""
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = tab("owner", viewport=DESKTOP)
    held = []
    n = {"calls": 0}

    def handle(route):
        n["calls"] += 1
        if n["calls"] == 1:
            route.fulfill(status=500, content_type="application/json",
                          body='{"detail":"The activity log is unavailable right now."}')
        elif n["calls"] == 2:
            held.append(route)          # keep the retry loading until the test looks at focus
        else:
            route.continue_()

    t.p.route("**/api/activity*", handle)
    t.go()
    sec = t.p.locator(SECTION)
    retry = sec.get_by_role("alert").get_by_role("button", name="Try again")
    expect(retry).to_be_visible()
    retry.focus()
    t.p.keyboard.press("Enter")
    # While the retry is loading, focus is on the loading status inside the card, not BODY.
    expect(sec.get_by_role("status")).to_have_text("Loading activity…")
    assert held, "the retry never asked for the log"
    focused = t.p.evaluate("(() => { const a = document.activeElement; return a && a.tagName + '.' + a.className; })()")
    assert focused.startswith("P.") and "act-load" in focused, focused
    assert _active_is_in_section(t, "act-load")
    held[0].continue_()
    expect(sec.locator(ROW)).to_have_count(1)
    expect(sec.get_by_role("alert")).to_have_count(0)
    # Once the rows arrive, focus lands on the list and its ring is visible.
    assert _active_is_in_section(t, "act-list")
    ring = t.p.evaluate("(() => { const s = getComputedStyle(document.activeElement); return [s.outlineStyle, parseFloat(s.outlineWidth)]; })()")
    assert ring[0] != "none" and ring[1] >= 2, f"no visible focus ring on the list: {ring}"
    t.allow_status(500)
    t.close()


def test_first_load_retry_that_fails_again_focuses_the_new_try_again(tab, seed):
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = tab("owner", viewport=DESKTOP)
    n = {"calls": 0}

    def handle(route):
        n["calls"] += 1
        if n["calls"] <= 2:
            route.fulfill(status=500, content_type="application/json",
                          body='{"detail":"The activity log is unavailable right now."}')
        else:
            route.continue_()

    t.p.route("**/api/activity*", handle)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.get_by_role("alert")).to_be_visible()
    sec.get_by_role("button", name="Try again").focus()
    t.p.keyboard.press("Enter")
    # The second failure replaces the button, so focus moves onto the new Try again.
    expect(sec.get_by_role("alert")).to_be_visible()
    expect(sec.get_by_role("button", name="Try again")).to_be_focused()
    assert _active_is_in_section(t, "btn")
    t.p.keyboard.press("Enter")
    expect(sec.locator(ROW)).to_have_count(1)
    expect(sec.get_by_role("alert")).to_have_count(0)
    assert _active_is_in_section(t, "act-list")
    t.allow_status(500)
    t.close()


def test_first_load_offline_shows_an_alert_and_recovers(tab, seed):
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = tab("owner", viewport=DESKTOP)
    held = []

    def handle(route):
        if not held:
            held.append(route)          # hold only the first load until the browser is offline
        else:
            route.continue_()

    t.p.route("**/api/activity*", handle)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.get_by_role("status")).to_have_text("Loading activity…")
    assert held, "the first load never asked for the log"
    t.ctx.set_offline(True)
    try:
        held[0].continue_()             # the first load finishes with no network
        alert = sec.get_by_role("alert")
        expect(alert).to_contain_text("You're offline, so Banktab can't load right now. Try again when you have signal.")
        expect(sec.locator(".act-empty")).to_have_count(0)
        expect(sec.locator(ROW)).to_have_count(0)
        expect(alert.get_by_role("button", name="Try again")).to_be_visible()
    finally:
        t.ctx.set_offline(False)
    sec.get_by_role("button", name="Try again").click()
    expect(sec.locator(ROW)).to_have_count(1)
    expect(sec.get_by_role("alert")).to_have_count(0)
    t.allow_offline()
    t.close()


def test_first_load_expired_session_goes_to_log_in(tab, seed):
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = tab("owner", viewport=DESKTOP)

    def handle(route):
        route.fulfill(status=401, content_type="application/json", body='{"detail":"Please log in"}')

    t.p.route("**/api/activity*", handle)
    t.go()
    expect(t.p.locator("input[autocomplete=username]")).to_be_visible()
    expect(t.p.locator(SECTION)).to_have_count(0)
    expect(t.p.locator(".act-err")).to_have_count(0)
    t.allow_status(401)
    t.close()


# ------------------------------------------------------------------ paging

def test_show_older_pages_with_the_before_cursor_and_stops_at_the_end(tab, seed):
    seed.add(*many(60))
    t = tab("owner", viewport=DESKTOP)
    reqs: list[str] = []
    t.p.on("request", lambda r: "/api/activity" in r.url and reqs.append(r.url))
    t.go()
    sec = t.p.locator(SECTION)
    rows = sec.locator(ROW)
    expect(rows).to_have_count(25)
    expect(rows.locator(".act-sum").first).to_have_text("added $60.00 to Groceries")
    expect(rows.locator(".act-sum").last).to_have_text("added $36.00 to Groceries")
    expect(sec.locator(".act-count")).to_have_text("Showing 25 of 60 changes")
    more = sec.get_by_role("button", name="Show older changes")
    expect(more).to_be_visible()
    box = more.bounding_box()
    assert box["width"] >= 24 and box["height"] >= 24, box

    more.click()
    expect(rows).to_have_count(50)
    expect(rows.locator(".act-sum").last).to_have_text("added $11.00 to Groceries")
    expect(sec.locator(".act-count")).to_have_text("Showing 50 of 60 changes")
    # The second request asks for older rows only: same page size, before cursor set.
    assert len(reqs) == 2 and "before=" in reqs[1] and "limit=25" in reqs[1], reqs
    expect(sec.get_by_role("button", name="Show older changes")).to_be_visible()

    sec.get_by_role("button", name="Show older changes").click()
    expect(rows).to_have_count(60)
    expect(rows.locator(".act-sum").last).to_have_text("added $1.00 to Groceries")
    expect(sec.locator(".act-count")).to_have_text("60 changes")
    expect(sec.get_by_role("button", name="Show older changes")).to_have_count(0)
    # No change appears twice and none is skipped: all 60 summaries are distinct and in order.
    texts = rows.locator(".act-sum").all_text_contents()
    assert texts == [f"added ${i}.00 to Groceries" for i in range(60, 0, -1)]
    assert len(reqs) == 3
    t.close()


def test_exactly_one_full_page_has_no_next_button(tab, seed):
    seed.add(*many(25))
    t = tab("owner", viewport=DESKTOP)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(ROW)).to_have_count(25)
    expect(sec.locator(".act-count")).to_have_text("25 changes")
    expect(sec.get_by_role("button", name="Show older changes")).to_have_count(0)
    t.close()


def test_26_rows_offer_one_more_page_then_the_plain_count(tab, seed):
    seed.add(*many(26))
    t = tab("owner", viewport=DESKTOP)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(ROW)).to_have_count(25)
    expect(sec.locator(".act-count")).to_have_text("Showing 25 of 26 changes")
    sec.get_by_role("button", name="Show older changes").click()
    expect(sec.locator(ROW)).to_have_count(26)
    expect(sec.locator(".act-count")).to_have_text("26 changes")
    expect(sec.get_by_role("button", name="Show older changes")).to_have_count(0)
    t.close()


def test_new_changes_between_pages_never_promise_unreachable_rows(tab, seed):
    """A change recorded while the screen is open raises total_kept, but the last page has no cursor."""
    seed.add(*many(38))
    t = tab("owner", viewport=DESKTOP)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(ROW)).to_have_count(25)
    expect(sec.locator(".act-count")).to_have_text("Showing 25 of 38 changes")
    # Five newer changes arrive from another member while this page is open.
    seed.add(*[("2026-12-21 09:0%d:00" % i, "Pat", "entry.add", f"added ${50 + i}.00 to Coffee") for i in range(5)])
    sec.get_by_role("button", name="Show older changes").click()
    expect(sec.locator(ROW)).to_have_count(38)
    expect(sec.get_by_role("button", name="Show older changes")).to_have_count(0)
    # 43 rows are kept now, but only 38 are loaded and there is no way to load the rest:
    # the footer counts what is on screen instead of saying "Showing 38 of 43".
    expect(sec.locator(".act-count")).to_have_text("38 changes")
    expect(sec).not_to_contain_text("of 43")
    t.close()


def test_double_click_on_show_older_loads_one_page_only(tab, seed):
    seed.add(*many(40))
    t = tab("owner", viewport=DESKTOP)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(ROW)).to_have_count(25)
    paging: list[str] = []
    t.p.on("request", lambda r: "/api/activity" in r.url and "before=" in r.url and paging.append(r.url))
    btn = sec.get_by_role("button", name="Show older changes")
    btn.dblclick()
    expect(sec.locator(ROW)).to_have_count(40)
    t.p.wait_for_timeout(250)
    assert len(paging) == 1, f"double click sent {len(paging)} paging requests: {paging}"
    expect(sec.get_by_role("button", name="Show older changes")).to_have_count(0)
    t.close()


def test_paging_error_keeps_the_rows_and_try_again_loads_the_rest(tab, seed):
    seed.add(*many(30))
    t = tab("owner", viewport=DESKTOP)
    fail = {"done": False}

    def handle(route):
        if "before=" in route.request.url and not fail["done"]:
            fail["done"] = True
            route.fulfill(status=503, content_type="application/json",
                          body='{"detail":"The older changes could not be loaded."}')
        else:
            route.continue_()

    t.p.route("**/api/activity*", handle)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(ROW)).to_have_count(25)
    sec.get_by_role("button", name="Show older changes").click()
    alert = sec.get_by_role("alert")
    expect(alert).to_contain_text("The older changes could not be loaded.")
    expect(sec.locator(ROW)).to_have_count(25)          # rows already on screen stay
    expect(sec.locator(".act-count")).to_have_text("Showing 25 of 30 changes")
    retry = alert.get_by_role("button", name="Try again")
    expect(retry).to_be_focused()                       # focus moves to the way forward
    retry.click()
    expect(sec.locator(ROW)).to_have_count(30)
    expect(sec.get_by_role("alert")).to_have_count(0)
    expect(sec.get_by_role("button", name="Show older changes")).to_have_count(0)
    t.allow_status(503)
    t.close()


def test_paging_retry_keeps_keyboard_focus_in_the_list_while_loading(tab, seed):
    """WCAG 2.4.3: pressing Try again on a failed older page never drops focus to BODY."""
    seed.add(*many(30))
    t = tab("owner", viewport=DESKTOP)
    held = []
    n = {"calls": 0}

    def handle(route):
        if "before=" not in route.request.url:
            route.continue_()
            return
        n["calls"] += 1
        if n["calls"] == 1:
            route.fulfill(status=503, content_type="application/json",
                          body='{"detail":"The older changes could not be loaded."}')
        elif n["calls"] == 2:
            held.append(route)          # keep the retry loading until the test looks at focus
        else:
            route.continue_()

    t.p.route("**/api/activity*", handle)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(ROW)).to_have_count(25)
    sec.get_by_role("button", name="Show older changes").click()
    retry = sec.get_by_role("alert").get_by_role("button", name="Try again")
    expect(retry).to_be_visible()
    retry.focus()
    t.p.keyboard.press("Enter")
    # While the retry is loading, focus stays on the list inside the card, not BODY.
    assert held, "the retry never asked for the older changes"
    assert _active_is_in_section(t, "act-list")
    ring = t.p.evaluate("(() => { const s = getComputedStyle(document.activeElement); return [s.outlineStyle, parseFloat(s.outlineWidth)]; })()")
    assert ring[0] != "none" and ring[1] >= 2, f"no visible focus ring on the list: {ring}"
    held[0].continue_()
    expect(sec.locator(ROW)).to_have_count(30)
    expect(sec.get_by_role("alert")).to_have_count(0)
    assert _active_is_in_section(t, "act-list")
    t.allow_status(503)
    t.close()


def test_paging_retry_that_fails_again_focuses_the_new_try_again(tab, seed):
    seed.add(*many(30))
    t = tab("owner", viewport=DESKTOP)
    n = {"calls": 0}

    def handle(route):
        if "before=" not in route.request.url:
            route.continue_()
            return
        n["calls"] += 1
        if n["calls"] <= 2:
            route.fulfill(status=503, content_type="application/json",
                          body='{"detail":"The older changes could not be loaded."}')
        else:
            route.continue_()

    t.p.route("**/api/activity*", handle)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(ROW)).to_have_count(25)
    sec.get_by_role("button", name="Show older changes").click()
    sec.get_by_role("alert").get_by_role("button", name="Try again").focus()
    t.p.keyboard.press("Enter")
    # The second failure replaces the button, so focus moves onto the new Try again.
    alert = sec.get_by_role("alert")
    expect(alert).to_be_visible()
    expect(alert.get_by_role("button", name="Try again")).to_be_focused()
    assert _active_is_in_section(t, "btn")
    t.p.keyboard.press("Enter")
    expect(sec.locator(ROW)).to_have_count(30)
    expect(sec.get_by_role("alert")).to_have_count(0)
    assert _active_is_in_section(t, "act-list")
    t.allow_status(503)
    t.close()


def test_offline_paging_keeps_rows_and_says_why(tab, seed):
    seed.add(*many(30))
    t = tab("owner", viewport=DESKTOP)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(ROW)).to_have_count(25)
    t.ctx.set_offline(True)
    try:
        sec.get_by_role("button", name="Show older changes").click()
        alert = sec.get_by_role("alert")
        expect(alert).to_contain_text("You're offline, so Banktab can't load right now. Try again when you have signal.")
        expect(sec.locator(ROW)).to_have_count(25)
        expect(sec.locator(".act-empty")).to_have_count(0)
    finally:
        t.ctx.set_offline(False)
    sec.get_by_role("button", name="Try again").click()
    expect(sec.locator(ROW)).to_have_count(30)
    expect(sec.get_by_role("alert")).to_have_count(0)
    t.allow_offline()
    t.close()


def test_expired_session_on_show_older_goes_to_log_in(tab, seed):
    seed.add(*many(30))
    t = tab("owner", viewport=DESKTOP)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(ROW)).to_have_count(25)
    t.ctx.clear_cookies()
    sec.get_by_role("button", name="Show older changes").click()
    expect(t.p.locator("input[autocomplete=username]")).to_be_visible()
    t.allow_status(401)
    t.close()


def test_role_change_mid_session_shows_the_server_refusal(tab, seed, activity_env):
    seed.add(*many(30))
    partner = tab("partner", viewport=DESKTOP)
    owner = tab("owner", viewport=DESKTOP)
    partner.go()
    expect(partner.p.locator(f"{SECTION} {ROW}")).to_have_count(25)
    members = owner.api("GET", "/api/household")["members"]
    pat = next(m for m in members if m["display_name"] == "Pat")
    owner.api("PATCH", f"/api/household/members/{pat['id']}", {"role": "member"})
    try:
        partner.p.locator(SECTION).get_by_role("button", name="Show older changes").click()
        alert = partner.p.locator(f"{SECTION} [role=alert]")
        expect(alert).to_contain_text("Your role (Member) can't see the activity log. Ask the household Owner.")
        expect(partner.p.locator(f"{SECTION} {ROW}")).to_have_count(25)
        partner.allow_status(403)
        # A fresh load hides the section, and the screen agrees with the server again.
        partner.p.reload()
        expect(partner.p.get_by_text("You are the Member.")).to_be_visible()
        expect(partner.p.locator(SECTION)).to_have_count(0)
    finally:
        owner.api("PATCH", f"/api/household/members/{pat['id']}", {"role": "partner", "password": activity_env["password"]})
    owner.close()
    partner.close()


def test_two_tabs_read_the_same_log_and_a_new_change_shows_on_reload(tab, seed):
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    a = tab("owner", viewport=DESKTOP)
    b = tab("owner", **PHONE)
    a.go()
    b.go()
    for t in (a, b):
        expect(t.p.locator(ROW)).to_have_count(1)
        expect(t.p.locator(ROW).locator(".act-sum")).to_have_text("added $8.00 to Books")
    seed.add(("2026-12-25 13:00:00", "Pat", "entry.edit", "changed Books from $8.00 to $9.00"))
    a.p.reload()
    expect(a.p.locator(ROW)).to_have_count(2)
    expect(a.p.locator(ROW).first.locator(".act-sum")).to_have_text("changed Books from $8.00 to $9.00")
    expect(b.p.locator(ROW)).to_have_count(1)          # the other tab is untouched until it reloads
    b.p.reload()
    expect(b.p.locator(SECTION)).to_be_visible()
    expect(b.p.locator(ROW)).to_have_count(2)
    a.close()
    b.close()


# ------------------------------------------------------------------ hostile text

def test_hostile_names_and_summaries_render_as_text_only(tab, seed):
    xss_name = '<img src=x onerror="window.__pwned=1">'
    xss_sum = '"><script>window.__pwned=2</script>'
    rows = [
        ("2026-12-25 10:00:00", xss_name, "entry.add", xss_sum),
        ("2026-12-25 10:01:00", "Mallory", "entry.edit", "' OR 1=1--"),
        ("2026-12-25 10:02:00", "Eve", "entry.delete", "../../etc/passwd"),
        ("2026-12-25 10:03:00", "محمد", "entry.add", "اشتريت قهوة وحلوى من المتجر الكبير " * 3),
        ("2026-12-25 10:04:00", "张伟", "entry.add", "这是一个非常长的描述没有空格" * 4),
        ("2026-12-25 10:05:00", "Zoë", "entry.add", "😀" * 30 + " zero​width​joiner café ́"),
        ("2026-12-25 10:06:00", "W" * 60, "entry.add", "<b>not bold</b> &amp; <iframe src=javascript:alert(1)>"),
    ]
    seed.add(*rows)
    t = tab("owner", viewport=DESKTOP)
    t.go()
    sec = t.p.locator(SECTION)
    got = sec.locator(ROW)
    expect(got).to_have_count(len(rows))
    # Newest row first (the last inserted), each payload shown exactly as stored.
    for i, (_, name, _, summary) in enumerate(reversed(rows)):
        expect(got.nth(i).locator(".act-who")).to_have_text(name)
        expect(got.nth(i).locator(".act-sum")).to_have_text(summary)
    assert sec.locator("img, script, iframe, b").count() == 0
    assert t.p.evaluate("window.__pwned") is None
    expect(t.p.locator(".act-card")).to_contain_text('"><script>window.__pwned=2</script>')
    t.close()


# ------------------------------------------------------------------ keyboard, semantics, accessibility

def test_keyboard_only_can_page_and_focus_is_kept_visible(tab, seed):
    seed.add(*many(30))
    t = tab("owner", viewport=DESKTOP)
    t.go()
    sec = t.p.locator(SECTION)
    expect(sec.locator(ROW)).to_have_count(25)
    more = sec.get_by_role("button", name="Show older changes")
    # Reach the button with the keyboard alone, in reading order after the rest of the household tab.
    found = False
    for _ in range(250):
        t.p.keyboard.press("Tab")
        if t.p.evaluate("(() => { const a = document.activeElement; return a && a.classList.contains('act-more'); })()"):
            found = True
            break
    assert found, "Show older changes was not reachable by Tab"
    ring = t.p.evaluate("(() => { const s = getComputedStyle(document.activeElement); return [s.outlineStyle, parseFloat(s.outlineWidth)]; })()")
    assert ring[0] != "none" and ring[1] >= 2, f"no visible focus ring on the button: {ring}"
    t.p.keyboard.press("Enter")
    expect(sec.locator(ROW)).to_have_count(30)
    expect(sec.get_by_role("button", name="Show older changes")).to_have_count(0)
    # The button is gone, so focus moves to the list (not lost to the top of the page).
    focused = t.p.evaluate("(() => { const a = document.activeElement; return a && a.tagName + '.' + a.className; })()")
    assert "act-list" in focused, focused
    ring = t.p.evaluate("(() => { const s = getComputedStyle(document.activeElement); return [s.outlineStyle, parseFloat(s.outlineWidth)]; })()")
    assert ring[0] != "none" and ring[1] >= 2, f"no visible focus ring on the list: {ring}"
    t.p.keyboard.press("Shift+Tab")
    assert t.p.evaluate("document.activeElement !== document.body && document.activeElement !== document.querySelector('.act-list')")
    t.close()


def test_section_semantics_labels_and_target_sizes(tab, seed):
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = tab("owner", viewport=DESKTOP)
    t.go()
    region = t.p.get_by_role("region", name="Activity log")
    expect(region).to_be_visible()
    expect(region.get_by_role("heading", level=2, name="Activity log")).to_be_visible()
    lst = region.get_by_role("list", name="Changes, newest first")
    expect(lst).to_be_visible()
    expect(lst.get_by_role("listitem")).to_have_count(1)
    expect(lst.locator("time")).to_have_attribute("datetime", "2026-12-25T12:00:00Z")
    # The explanation is a visible paragraph, not a tooltip or placeholder.
    expect(region.locator("p.act-intro")).to_be_visible()
    t.close()


# ------------------------------------------------------------------ layout and contrast at every width

@pytest.mark.parametrize("size", [(320, 640), (390, 844), (640, 400), (768, 1024), (1280, 800), (2560, 1300), (844, 390)])
def test_layout_and_contrast_every_width_and_both_themes(browser, activity_env, seed, size):
    seed.add(*many(30))
    seed.add(("2026-12-25 23:30:00", '<img src=x onerror="window.__pwned=1">', "entry.add",
              "اشتريت قهوة وحلوى من المتجر الكبير " * 4 + "这是一个非常长的描述没有空格" * 5))
    w, h = size
    t = Tab(browser, activity_env, "owner", viewport={"width": w, "height": h})
    try:
        t.go()
        sec = t.p.locator(SECTION)
        expect(sec.locator(ROW)).to_have_count(25)
        for theme in ("bank", "paper"):
            t.p.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
            t.p.wait_for_timeout(100)
            sw = t.p.evaluate("document.documentElement.scrollWidth")
            assert sw <= w + 1, f"{theme} {w}px: page is {sw}px wide"
            checks = t.p.evaluate(CHECKS_JS)
            assert checks == [], f"{theme} {w}px: {checks}"
            ratios = t.p.evaluate(CONTRAST_JS)
            assert ratios, f"{theme} {w}px: no activity text found to check"
            low = [(name, r) for name, r in ratios if r < 4.5]
            assert low == [], f"{theme} {w}px: contrast under 4.5:1: {low}"
            expect(sec.get_by_role("button", name="Show older changes")).to_be_visible()
            for btn in (sec.get_by_role("button", name="Show older changes"),):
                b = btn.bounding_box()
                assert b["width"] >= 24 and b["height"] >= 24, (theme, w, b)
        assert t.p.evaluate("window.__pwned") is None
        t.close()
    finally:
        t.close(check=False)


@pytest.mark.parametrize("w", [320, 390])
@pytest.mark.parametrize("theme", ["bank", "paper"])
def test_error_banner_and_try_again_are_readable_on_phones(browser, activity_env, seed, w, theme):
    """The first-load error banner is the only content in the card: its text and button must meet
    WCAG AA contrast (4.5:1) and target size (24 px) at 320 and 390 px in both themes."""
    seed.add(("2026-12-25 12:00:00", "Mike", "entry.add", "added $8.00 to Books"))
    t = Tab(browser, activity_env, "owner", viewport={"width": w, "height": 720})
    try:
        def handle(route):
            route.fulfill(status=500, content_type="application/json",
                          body='{"detail":"The activity log is unavailable right now."}')

        t.p.route("**/api/activity*", handle)
        t.go()
        sec = t.p.locator(SECTION)
        alert = sec.get_by_role("alert")
        expect(alert).to_be_visible()
        expect(alert).to_contain_text("The activity log is unavailable right now.")
        t.p.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
        t.p.wait_for_timeout(100)
        sw = t.p.evaluate("document.documentElement.scrollWidth")
        assert sw <= w + 1, f"{theme} {w}px: page is {sw}px wide"
        checks = t.p.evaluate(CHECKS_JS)
        assert checks == [], f"{theme} {w}px: {checks}"
        ratios = t.p.evaluate(CONTRAST_JS)
        names = [n for n, _ in ratios]
        assert any("grow" in n for n in names), f"{theme} {w}px: banner text not measured: {ratios}"
        assert any("btn" in n for n in names), f"{theme} {w}px: Try again not measured: {ratios}"
        low = [(n, r) for n, r in ratios if r < 4.5]
        assert low == [], f"{theme} {w}px: contrast under 4.5:1: {low}"
        b = alert.get_by_role("button", name="Try again").bounding_box()
        assert b["width"] >= 24 and b["height"] >= 24, (theme, w, b)
        t.allow_status(500)
        t.close()
    finally:
        t.close(check=False)
