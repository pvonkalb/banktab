"""Calendar edge days: the server and the browser both believe it is Dec 31 23:59 or Feb 29 2028.

The server's date is frozen with tests/browser/frozen_server.py; the browser's with Playwright's
`clock.set_fixed_time`, in UTC so the two agree. Each day gets its own demo household built on that day,
so the newest month in the data is the frozen month.
"""
import re

import pytest
from playwright.sync_api import expect

from .conftest import Page, build_demo, launch

DAYS = {
    # day the server believes, browser clock, Add's date button, newest month's label, the month as YYYY-MM
    "dec31": ("2026-12-31", "2026-12-31T23:59:00Z", "Today · Thu, Dec 31", "December 2026", "2026-12"),
    "leap": ("2028-02-29", "2028-02-29T12:00:00Z", "Today · Tue, Feb 29", "February 2028", "2028-02"),
}


@pytest.fixture(scope="module", params=list(DAYS))
def day_server(request, tmp_path_factory):
    today, clock, add_label, month_label, ym = DAYS[request.param]
    data = tmp_path_factory.mktemp(f"dates-{request.param}")
    password = build_demo(data, today)
    with launch(data, today) as srv:
        yield srv, password, DAYS[request.param]


@pytest.fixture
def day_page(browser, day_server):
    srv, password, (_, clock, *_rest) = day_server
    pg = Page(browser.new_context(timezone_id="UTC", viewport={"width": 1280, "height": 900}), srv.base)
    pg.p.clock.set_fixed_time(clock)
    r = pg.p.request.post(srv.base + "api/login", data={"username": "mike", "password": password},
                          headers={"X-Budget": "1"})
    assert r.ok, r.text()
    yield pg
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


def test_server_and_browser_agree_on_today(day_page, day_server):
    today, _, _, _, ym = day_server[2]
    state = day_page.api("GET", "/api/state")
    assert state["today"] == today
    assert state["months"][-1]["ym"] == ym, "no month was made for a day that hasn't come yet"
    assert day_page.p.evaluate("new Date().toISOString().slice(0, 10)") == today


def test_bank_opens_on_the_frozen_month(day_page, day_server):
    month_label = day_server[2][3]
    day_page.go("#/bank")
    expect(day_page.p.get_by_role("button", name=re.compile(r"^Month: "))).to_have_attribute(
        "aria-label", re.compile(re.escape(month_label)))


def test_add_saves_on_the_frozen_day(day_page, day_server):
    today, _, add_label, _, ym = day_server[2]
    day_page.go("#/add")
    expect(day_page.p.locator(".dp-btn").first).to_have_text(add_label)
    day_page.p.get_by_label("Amount").fill("7.25")
    desc = f"edge day {today}"
    day_page.p.locator(".field .ac-wrap input").fill(desc)
    day_page.p.keyboard.press("Escape")
    cat = day_page.p.locator("#add-cat")
    cat.select_option(index=1)
    day_page.p.get_by_role("button", name="Save entry").click()
    expect(day_page.p.get_by_text("Added $7.25")).to_be_visible()
    rows = day_page.api("GET", f"/api/transactions?q={desc.replace(' ', '%20')}")
    assert [(r["ym"], r["date"]) for r in rows] == [(ym, today)]


@pytest.mark.parametrize("screen", ["#/reports", "#/networth", "#/trackers", "#/cards"])
def test_screens_load_on_the_edge_day(day_page, screen):
    day_page.go(screen)
    expect(day_page.p.locator("main h1, h1").first).to_be_visible()
