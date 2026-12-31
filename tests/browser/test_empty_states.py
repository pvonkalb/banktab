"""Every empty main screen says why it's empty and offers one link that fills it.

These run against a real brand-new household: one that pressed "Start empty instead" on the setup
screen, so it has no categories, no income, no entries, no trackers and no cards. The shared demo
server can't be used for that, so this module starts its own."""
import datetime as dt
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request

import pytest
from playwright.sync_api import expect

from app import accounts
from tests.browser.conftest import DESKTOP, PHONE, ROOT, Page, _free_port, login

PASSWORD = "empty-household-pw-1"
THIS_MONTH = dt.date.today().strftime("%Y-%m")
_DATA = {}   # the empty household's data folder, so one test can open an older month in it

# screen hash → (heading, link text, link href). The href is checked as written, so a link that only
# "works" through a click handler (and fails in a new tab) is caught.
SCREENS = {
    "#/bank": ("No categories yet", "Add a category", "#/settings?tab=categories"),
    # Month's link names the month on screen, so an entry from an older open month lands in that month.
    "#/month": ("Nothing logged this month yet.", "Add an entry", f"#/add?ym={THIS_MONTH}"),
    "#/reports": ("Nothing to report yet", "Add an entry", "#/add"),
    "#/trackers": ("No trackers yet", "New tracker", "#/trackers?new=1"),
    "#/fund": ("No budgets yet", "Add a category", "#/settings?tab=categories"),
    "#/cards": ("No cards yet", "Add a card", "#/cards?tab=cards"),
    "#/cards?tab=import": ("No cards yet", "Add your cards", "#/cards?tab=cards"),
    "#/cards?tab=wrong": ("No cards yet", "Add your cards", "#/cards?tab=cards"),
    "#/search/coffee": ("Nothing to search yet", "Add an entry", "#/add"),
}
CARD = ".empty-state"


@pytest.fixture(scope="module")
def empty_server(tmp_path_factory):
    data = tmp_path_factory.mktemp("empty-household")
    acct = accounts.open_accounts(data)
    hid = accounts.create_household(acct, data, "Erin's budget")
    for username, name, role in (("erin", "Erin", "owner"), ("max", "Max", "member"), ("viv", "Viv", "viewer")):
        acct.execute("INSERT INTO users(username, display_name, password_hash, household_id, role) VALUES (?,?,?,?,?)",
                     (username, name, accounts.hash_password(PASSWORD), hid, role))
    acct.commit()
    acct.close()
    _DATA["db"] = accounts.household_path(data, hid)
    port = _free_port()
    env = {**os.environ, "BUDGET_DATA_DIR": str(data), "PYTHONDONTWRITEBYTECODE": "1", "BANKTAB_NO_PRICES": "1"}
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
        yield base
    finally:
        proc.terminate()
        proc.wait(10)


@pytest.fixture(scope="module")
def empty_state(browser, empty_server):
    """Log Erin in once and finish setup the way "Start empty instead" does: no categories, no income."""
    ctx = browser.new_context()
    pg = ctx.new_page()
    pg.goto(empty_server + "#/login")
    pg.fill("input[autocomplete=username]", "erin")
    pg.fill("input[type=password]", PASSWORD)
    pg.keyboard.press("Enter")
    pg.get_by_role("button", name="Start empty instead").click()
    expect(pg).to_have_url(empty_server + "#/settings?tab=categories")   # where "Start empty" sends a new household
    state = ctx.storage_state()
    ctx.close()
    return state


def _open(browser, empty_server, empty_state, **opts):
    return Page(browser.new_context(storage_state=empty_state, **opts), empty_server)


@pytest.fixture
def epage(browser, empty_server, empty_state):
    pg = _open(browser, empty_server, empty_state, viewport=DESKTOP)
    yield pg
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


@pytest.fixture
def ephone(browser, empty_server, empty_state):
    pg = _open(browser, empty_server, empty_state, **PHONE)
    yield pg
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


@pytest.mark.parametrize("hash_", list(SCREENS))
def test_each_empty_screen_has_a_heading_and_one_real_link(epage, hash_):
    heading, label, href = SCREENS[hash_]
    epage.go(hash_)
    card = epage.p.locator(CARD)
    expect(card).to_have_count(1)
    expect(card.get_by_role("heading", level=2)).to_have_text(heading)
    expect(card.locator("p")).not_to_be_empty()
    link = card.get_by_role("link")
    expect(link).to_have_count(1)
    expect(link).to_have_text(label)
    expect(link).to_have_attribute("href", href)


def test_bank_hides_the_view_switch_and_tile_legend_when_empty(epage):
    epage.go("#/bank")
    expect(epage.p.locator(CARD)).to_be_visible()
    expect(epage.p.locator(".bank-bar")).to_have_count(0)
    expect(epage.p.get_by_text("The big number is each category's bank")).to_have_count(0)


def test_bank_link_is_reached_by_keyboard_and_opens_categories(epage):
    epage.go("#/bank")
    link = epage.p.locator(f"{CARD} a")
    expect(link).to_be_visible()
    for _ in range(60):
        epage.p.keyboard.press("Tab")
        if link.evaluate("a => a === document.activeElement"):
            break
    else:
        pytest.fail("Tab never reached the empty state's link")
    epage.p.keyboard.press("Enter")
    expect(epage.p).to_have_url(f"{epage.base}#/settings?tab=categories")


def test_month_link_opens_the_add_screen(epage):
    epage.go("#/month")
    epage.p.locator(CARD).get_by_role("link", name="Add an entry").click()
    expect(epage.p).to_have_url(f"{epage.base}#/add?ym={THIS_MONTH}")


def test_month_link_from_an_older_open_month_files_the_entry_there(epage):
    """A bare #/add followed today's date, so an entry for last month (still open) landed in this one."""
    y, m = map(int, THIS_MONTH.split("-"))
    prev = f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"
    db = sqlite3.connect(_DATA["db"])
    try:
        db.execute("INSERT OR IGNORE INTO months(ym) VALUES (?)", (prev,))
        db.commit()
    finally:
        db.close()
    epage.go(f"#/month/{prev}")
    epage.p.locator(CARD).get_by_role("link", name="Add an entry").click()
    expect(epage.p).to_have_url(f"{epage.base}#/add?ym={prev}")
    expect(epage.p.get_by_label("Counts toward month")).to_have_value(prev)


def test_phone_month_hides_the_sort_switch_when_empty(ephone):
    """Nothing to sort: the Date/Amount switch would be a control that does nothing."""
    ephone.go(f"#/month/{THIS_MONTH}")
    expect(ephone.p.locator(CARD)).to_be_visible()
    expect(ephone.p.locator(".sort-phone")).to_be_hidden()


def test_trackers_link_opens_the_new_tracker_dialog(epage):
    epage.go("#/trackers")
    epage.p.locator(CARD).get_by_role("link", name="New tracker").click()
    expect(epage.p.get_by_role("dialog")).to_be_visible()
    expect(epage.p.locator("#tag-name")).to_be_visible()


@pytest.mark.parametrize("who,label", [("max", "Member"), ("viv", "Viewer")])
@pytest.mark.parametrize("device", [{"viewport": DESKTOP}, PHONE], ids=["desktop", "phone"])
def test_trackers_empty_state_has_no_active_new_tracker_for_member_and_viewer(
        browser, empty_server, empty_state, who, label, device):
    """A Member or Viewer can't add trackers, so the empty state offers no link to a form Save would refuse."""
    ctx = browser.new_context(**device)
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
    try:
        login(pg, empty_server, who, PASSWORD)
        pg.goto(empty_server + "#/trackers")
        card = pg.locator(CARD)
        expect(card).to_contain_text("No trackers yet")
        expect(pg.get_by_role("button", name="New tracker")).to_have_count(0)
        expect(pg.get_by_role("link", name="New tracker")).to_have_count(0)
        expect(card.get_by_role("link")).to_have_count(0)
        expect(pg.get_by_text(f"Read-only for {label}: trackers are added by the Owner or a Partner.")).to_be_visible()
        # The new-tracker URL stays closed in a new tab too.
        pg.goto(empty_server + "#/trackers?new=1")
        expect(pg.locator(CARD)).to_be_visible()
        expect(pg.get_by_role("dialog")).to_have_count(0)
        expect(pg.locator("#tag-name")).to_have_count(0)
        # The import tab says why it is read-only before any card exists.
        pg.goto(empty_server + "#/cards?tab=import")
        expect(pg.locator(CARD)).to_contain_text("No cards yet")
        expect(pg.get_by_text(f"Read-only for {label}: card exports are imported by the Owner or a Partner.")).to_be_visible()
    finally:
        ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


def test_cards_link_opens_the_first_card_form_in_place(epage):
    epage.go("#/cards")
    epage.p.locator(CARD).get_by_role("link", name="Add a card").click()
    expect(epage.p.locator(CARD)).to_have_count(0)
    expect(epage.p.locator(".cd-forms input").first).to_be_focused()


def test_search_with_hostile_text_stays_text_and_fits_a_320_phone(browser, empty_server, empty_state):
    pg = _open(browser, empty_server, empty_state, viewport={"width": 320, "height": 640}, is_mobile=True, has_touch=True)
    try:
        q = '"><img src=x onerror=alert(1)>' + "a" * 120
        pg.go("#/search/" + urllib.request.quote(q, safe=""))
        expect(pg.p.locator(f"{CARD} h2")).to_have_text("Nothing to search yet")
        expect(pg.p.locator("img[src=x]")).to_have_count(0)
        assert pg.p.evaluate("document.documentElement.scrollWidth <= innerWidth"), "the page scrolls sideways at 320"
        assert pg.dialogs == []
    finally:
        pg.ctx.close()


@pytest.mark.parametrize("hash_", ["#/bank", "#/month", "#/reports", "#/trackers", "#/fund", "#/cards"])
def test_cards_fit_a_320_phone_and_landscape(browser, empty_server, empty_state, hash_):
    for vp in ({"width": 320, "height": 640}, {"width": 844, "height": 390}):
        pg = _open(browser, empty_server, empty_state, viewport=vp, is_mobile=True, has_touch=True)
        try:
            pg.go(hash_)
            link = pg.p.locator(f"{CARD} a")
            expect(link).to_be_visible()
            box = link.bounding_box()
            assert box["height"] >= 24 and box["width"] >= 24, box   # WCAG 2.5.8 target size
            assert pg.p.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{hash_} scrolls sideways at {vp}"
        finally:
            pg.ctx.close()


def test_200_percent_zoom_keeps_the_card_on_screen(browser, empty_server, empty_state):
    # 640 CSS px is what a 1280 px window shows at 200% zoom.
    pg = _open(browser, empty_server, empty_state, viewport={"width": 640, "height": 450}, device_scale_factor=2)
    try:
        for hash_ in ("#/bank", "#/month", "#/reports"):
            pg.go(hash_)
            expect(pg.p.locator(f"{CARD} a")).to_be_visible()
            assert pg.p.evaluate("document.documentElement.scrollWidth <= innerWidth"), hash_
    finally:
        pg.ctx.close()


@pytest.mark.parametrize("hash_,api", [("#/month", "**/api/transactions?*"), ("#/trackers", "**/api/tags"),
                                      ("#/cards", "**/api/cards"), ("#/search/coffee", "**/api/transactions?*")])
def test_a_failed_load_never_shows_an_empty_state(ephone, hash_, api):
    """Offline: the problem is the network, not an empty household, so "nothing yet" would be a lie."""
    ephone.go("#/bank")
    expect(ephone.p.locator(CARD)).to_be_visible()
    ephone.p.route(api, lambda route: route.abort("internetdisconnected"))
    ephone.p.evaluate(f"location.hash = {hash_!r}")
    expect(ephone.p.locator("#toast.bad")).to_be_visible()
    ephone.p.wait_for_timeout(300)
    assert ephone.p.locator(f"{CARD} h2").all_text_contents() in ([], ["No categories yet"]), \
        f"{hash_}: an empty state showed for a failed load"
    ephone.errors.clear()   # the browser logs the aborted request itself


def test_demo_household_shows_no_empty_states(page):
    """The other side: a household with data never sees these cards."""
    for hash_ in ("#/bank", "#/month", "#/reports", "#/trackers", "#/fund"):
        page.go(hash_)
        page.p.locator("header.top").first.wait_for()
        page.p.wait_for_timeout(200)
        expect(page.p.locator(CARD)).to_have_count(0)


def test_amount_search_with_no_match_does_not_suggest_searching_an_amount(page):
    """Search for an amount that isn't there: "or an amount like 45" would tell them to do what they just did."""
    page.go("#/search/98765.43")
    card = page.p.locator(CARD)
    expect(card.get_by_role("heading", level=2)).to_have_text("No matches")
    expect(card).to_contain_text("No entry has that amount")
    expect(card).not_to_contain_text("an amount like 45")
    page.go("#/search/zzqxv")
    expect(card).to_contain_text("Try fewer letters, or an amount like 45.")
