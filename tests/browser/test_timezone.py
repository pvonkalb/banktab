"""Settings → Household has a time zone picker. Owners and Partners can change it, and every tab
shows the household's "today", whatever zone the browser itself is in."""
import re

from playwright.sync_api import expect

from .conftest import DESKTOP, _page

URL = "#/settings?tab=household"


def _today_text(pg) -> str:
    pg.go(URL)
    help_ = pg.p.locator(".field", has=pg.p.get_by_label("Time zone")).locator(".small")
    expect(help_).to_contain_text("Today here is")
    return re.search(r"Today here is ([^.]+)\.", help_.inner_text()).group(1)


def test_owner_picks_zone_and_can_go_back(page):
    page.go(URL)
    zone = page.p.get_by_label("Time zone")
    expect(zone).to_be_enabled()
    expect(zone.locator("option").first).to_contain_text("Server time")
    try:
        zone.select_option("Pacific/Auckland")
        expect(page.p.get_by_text("Time zone set to Pacific/Auckland")).to_be_visible()
        assert page.api("GET", "/api/state")["household"]["timezone"] == "Pacific/Auckland"
        expect(page.p.get_by_label("Time zone")).to_have_value("Pacific/Auckland")
    finally:
        page.api("PATCH", "/api/household", {"timezone": ""})
    assert page.api("GET", "/api/state")["household"]["timezone"] is None


def test_device_zone_button(browser, server, logged_in):
    pg = _page(browser, server, logged_in["mike"], viewport=DESKTOP, timezone_id="Asia/Tokyo")
    try:
        pg.go(URL)
        btn = pg.p.get_by_role("button", name="Use this device's zone (Asia/Tokyo)")
        expect(btn).to_be_visible()
        btn.click()
        expect(pg.p.get_by_label("Time zone")).to_have_value("Asia/Tokyo")
        assert pg.api("GET", "/api/state")["household"]["timezone"] == "Asia/Tokyo"
        expect(pg.p.get_by_role("button", name=re.compile("Use this device's zone"))).to_have_count(0)
    finally:
        pg.api("PATCH", "/api/household", {"timezone": ""})
        assert pg.errors == []
        pg.ctx.close()


def test_member_sees_zone_but_cannot_change_it(browser, server, logged_in):
    pg = _page(browser, server, logged_in["sarah"], viewport=DESKTOP)
    try:
        pg.go(URL)
        expect(pg.p.get_by_label("Time zone")).to_be_disabled()
        expect(pg.p.get_by_text("Only an Owner or a Partner can change it.")).to_be_visible()
        r = pg.p.request.fetch(pg.base + "api/household", method="PATCH", data={"timezone": "Asia/Tokyo"},
                               headers={"X-Budget": "1", "Content-Type": "application/json"})
        assert r.status == 403
        assert pg.errors == []
    finally:
        pg.ctx.close()


def test_two_tabs_in_different_browser_zones_agree(browser, server, logged_in):
    """New York and Auckland browsers are up to a day apart, but both show the household's date."""
    ny = _page(browser, server, logged_in["mike"], viewport=DESKTOP, timezone_id="America/New_York")
    akl = _page(browser, server, logged_in["sarah"], viewport=DESKTOP, timezone_id="Pacific/Auckland")
    try:
        ny.api("PATCH", "/api/household", {"timezone": "UTC"})
        state_today = ny.api("GET", "/api/state")["today"]
        a, b = _today_text(ny), _today_text(akl)
        assert a == b
        assert akl.api("GET", "/api/state")["today"] == state_today
        assert ny.errors == [] and akl.errors == []
    finally:
        ny.api("PATCH", "/api/household", {"timezone": ""})
        ny.ctx.close(); akl.ctx.close()
