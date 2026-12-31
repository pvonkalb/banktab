"""Debug mode limits in the real app: one recording per person across devices, a plain 429 message
when a second one is started, and turning the other device's recording off before recording here."""
from playwright.sync_api import expect
import pytest

from .conftest import DESKTOP, PHONE, _page

START = "Turn on for 1 hour"

SIZES = {
    "320": {"viewport": {"width": 320, "height": 640}, "is_mobile": True, "has_touch": True},
    "390": PHONE,
    "768": {"viewport": {"width": 768, "height": 1024}},
    "1280": {"viewport": {"width": 1280, "height": 800}},
}


def open_debug(pg, btn=START):
    pg.go("#/settings?tab=account")
    b = pg.p.get_by_role("button", name=btn)
    expect(b).to_be_visible()
    return b


def cleanup(pg):
    try:
        for s in pg.api("GET", "/api/debug")["sessions"]:
            if s["active"]:
                pg.api("POST", f"/api/debug/{s['id']}/stop")
    except Exception:
        pass


def active_sessions(pg):
    return [s for s in pg.api("GET", "/api/debug")["sessions"] if s["active"]]


def set_theme(pg, theme):
    # CSS only reads the attribute; this is how the other layout tests pick a theme too.
    pg.p.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
    assert pg.p.evaluate("document.documentElement.dataset.theme") == theme


@pytest.fixture(scope="module")
def new_member(browser, server, logged_in):
    """Make a fresh household member on demand for each switch-flow case.

    Each person gets their own ten debug starts an hour, so the many small flows below do not use
    up one person's hourly budget (or the household's three active places)."""
    base, password = server
    owner = _page(browser, server, logged_in["mike"])
    made = 0

    def make():
        nonlocal made
        made += 1
        link = owner.api("POST", "/api/household/invites", {"password": password})["link"]
        token = link.split("token=")[1]
        ctx = browser.new_context()
        try:
            r = ctx.request.post(base + "api/join", headers={"X-Budget": "1", "Content-Type": "application/json"},
                                 data={"token": token, "name": f"Debug {made}", "email": f"debug{made}@example.com",
                                       "password": "a long enough password"})
            assert r.ok, f"join {made}: {r.status} {r.text()}"
            return ctx.storage_state()
        finally:
            ctx.close()

    yield make
    owner.ctx.close()


def test_second_device_sees_the_cap_then_records_instead(browser, server, logged_in):
    a = _page(browser, server, logged_in["mike"])
    b = _page(browser, server, logged_in["mike"])
    a_resp, b_resp = [], []
    a.p.on("response", lambda r: a_resp.append((r.url, r.status)))
    b.p.on("response", lambda r: b_resp.append((r.url, r.status)))
    try:
        start_a = open_debug(a)
        start_b = open_debug(b)
        # Double-clicking Start must only start one recording and never answer 429.
        start_a.dblclick()
        expect(a.p.locator(".dbar")).to_be_visible()
        expect(a.p.get_by_role("button", name="Turn off")).to_be_visible()
        a_starts = [s for u, s in a_resp if u.endswith("/api/debug/start")]
        assert a_starts == [200], f"start responses: {a_starts}"
        assert all(s != 429 for _, s in a_resp)
        assert len(active_sessions(a)) == 1 and a.p.locator(".dbar").count() == 1

        # b still shows its stale "Turn on" button; pressing it hits the per-person cap.
        start_b.click()
        expect(b.p.locator("#toast")).to_contain_text("already have a debug recording")
        expect(b.p.get_by_role("button", name="Record this device instead")).to_be_visible()
        expect(b.p.locator(".dbar")).to_have_count(0)
        assert [s for u, s in b_resp if u.endswith("/api/debug/start")] == [429]

        # Recording here first turns the other device's recording off. A double-click still makes
        # exactly one session: one start request, no extra 429.
        switch_b = b.p.get_by_role("button", name="Record this device instead")
        switch_b.dblclick()
        expect(b.p.locator(".dbar")).to_be_visible()
        expect(b.p.get_by_role("button", name="Turn off")).to_be_visible()
        assert b.p.locator(".dbar").count() == 1
        b_starts = [s for u, s in b_resp if u.endswith("/api/debug/start")]
        assert b_starts == [429, 200], f"start responses: {b_starts}"
        assert [s for _, s in b_resp].count(429) == 1
        live = active_sessions(b)
        assert len(live) == 1 and live[0]["device"] != ""
        # a learns it was ended when it next looks at Settings.
        a.p.reload()
        expect(a.p.get_by_role("button", name="Record this device instead")).to_be_visible()
        expect(a.p.locator(".dbar")).to_have_count(0)

        b.p.get_by_role("button", name="Turn off").click()
        expect(b.p.locator(".dbar")).to_have_count(0)
        expect(b.p.get_by_role("button", name=START)).to_be_visible()
        assert active_sessions(b) == []
    finally:
        cleanup(a)
        # The 429 is the point of this test; the browser logs every failed response once.
        errors = list(a.errors) + [e for e in b.errors if "429" not in e]
        a.ctx.close()
        b.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


def test_debug_mode_starts_stops_and_switches_with_the_keyboard_on_a_phone(browser, server, logged_in):
    pg = _page(browser, server, logged_in["mike"], **PHONE)
    other = _page(browser, server, logged_in["mike"], viewport=DESKTOP)
    try:
        # Start on the phone with the keyboard.
        btn = open_debug(pg)
        btn.focus()
        pg.p.keyboard.press("Enter")
        expect(pg.p.locator(".dbar")).to_be_visible()

        # The other device sees the phone's recording and takes over with the keyboard.
        switch = open_debug(other, "Record this device instead")
        switch.focus()
        other.p.keyboard.press("Enter")
        expect(other.p.locator(".dbar")).to_be_visible()
        expect(other.p.get_by_role("button", name="Turn off")).to_be_visible()
        assert len(active_sessions(other)) == 1

        # Back on the phone: reload, switch back to this device with the keyboard, then stop.
        pg.p.reload()
        switch = open_debug(pg, "Record this device instead")
        switch.focus()
        pg.p.keyboard.press("Enter")
        expect(pg.p.locator(".dbar")).to_be_visible()
        assert len(active_sessions(pg)) == 1
        off = pg.p.get_by_role("button", name="Turn off")
        off.focus()
        pg.p.keyboard.press("Enter")
        expect(pg.p.locator(".dbar")).to_have_count(0)
        expect(pg.p.get_by_role("button", name=START)).to_be_visible()
        # The debug card stays inside the screen on a phone.
        assert pg.p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    finally:
        cleanup(pg)
        errors = list(pg.errors) + list(other.errors)
        pg.ctx.close()
        other.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


@pytest.mark.parametrize("theme", ["bank", "paper"])
@pytest.mark.parametrize("size", list(SIZES))
def test_switch_flow_at_every_width_and_theme(browser, server, new_member, size, theme):
    state = new_member()
    opts = SIZES[size]
    a = _page(browser, server, state, **opts)
    b = _page(browser, server, state, **opts)
    try:
        open_debug(a)
        set_theme(a, theme)
        a.p.get_by_role("button", name=START).click()
        expect(a.p.locator(".dbar")).to_be_visible()

        switch_b = open_debug(b, "Record this device instead")
        set_theme(b, theme)
        assert b.p.locator(".dbar").count() == 0
        switch_b.click()
        expect(b.p.locator(".dbar")).to_be_visible()
        expect(b.p.get_by_role("button", name="Turn off")).to_be_visible()
        live = active_sessions(b)
        assert len(live) == 1

        # No sideways scroll and the card fits on the narrowest screens.
        assert b.p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        box = b.p.locator(".dbar").bounding_box()
        width = b.p.evaluate("innerWidth")
        assert box and box["x"] >= -0.5 and box["x"] + box["width"] <= width + 0.5, box

        b.p.get_by_role("button", name="Turn off").click()
        expect(b.p.locator(".dbar")).to_have_count(0)
        expect(b.p.get_by_role("button", name=START)).to_be_visible()
        assert active_sessions(b) == []
    finally:
        cleanup(b)
        errors = list(a.errors) + list(b.errors)
        a.ctx.close()
        b.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"
