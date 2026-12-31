"""Smoke tests: every screen loads, raises no console error or page error, and one key control works.

Each screen runs at a phone width (390) and a desktop width (1280). The `page_at` fixture fails the test on
any `console.error` or uncaught `pageerror` (see conftest.Page). Run only this set with:

    BANKTAB_BROWSER_PATH=/usr/bin/chromium pytest -q tests/browser -m smoke

The browser clock is frozen (Playwright's clock.set_fixed_time) to conftest.CLOCK, and the shared server runs
as if today were conftest.TODAY, so nothing here depends on the wall clock. "One key control works" means the test
clicks something only that screen's body draws and checks its visible effect, so a blank or broken screen fails.
Screens that need a fresh server (first run, setup wizard, signup, 2FA) live in test_flows.py.
"""
import re

import pytest
from playwright.sync_api import expect

from .conftest import CLOCK

pytestmark = pytest.mark.smoke

WIDTHS = {"390": {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True},
          "1280": {"viewport": {"width": 1280, "height": 900}}}
TAG = "smoketest"
MONTH_BTN = re.compile(r"^Month: .+\. Pick another month$")


@pytest.fixture(scope="module")
def ids(browser, server, logged_in):
    """Ids the screens need, plus one entry with a name no demo entry has (for search and place)."""
    from .conftest import _page
    pg = _page(browser, server, logged_in["mike"])
    state = pg.api("GET", "/api/state")
    ym = max(m["ym"] for m in state["months"] if m["status"] == "open")
    # An everyday category: search and place pages leave out bills such as the mortgage.
    cat = next(c for c in state["categories"] if c["name"] == "Groceries" and not c.get("archived"))
    pg.api("POST", "/api/entries", {"ym": ym, "category_id": cat["id"], "kind": "spend", "amount_cents": 4321,
                                    "description": f"{TAG} bakery"})
    nw = pg.api("GET", "/api/networth")
    vault = next(v for v in nw["vaults"] if isinstance(v["id"], int))
    tag = state["tags"][0] if state["tags"] else None
    pg.ctx.close()
    return {"ym": ym, "cat": cat["id"], "cat_name": cat["name"], "vault": vault["id"], "vault_name": vault["name"],
            "tag": tag and tag["id"], "tag_name": tag and tag["name"]}


@pytest.fixture(params=list(WIDTHS), ids=lambda w: f"w{w}")
def page_at(request, browser, server, logged_in):
    from .conftest import _page
    pg = _page(browser, server, logged_in["mike"], **WIDTHS[request.param])
    pg.width = int(request.param)
    yield pg
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


@pytest.fixture(params=list(WIDTHS), ids=lambda w: f"w{w}")
def anon_at(request, browser, server):
    """A logged-out page (no cookies)."""
    from .conftest import Page
    base, _ = server
    pg = Page(browser.new_context(**WIDTHS[request.param]), base)
    pg.p.clock.set_fixed_time(CLOCK)
    yield pg
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


def allow_status(pg, *codes):
    """Drop Chromium's "Failed to load resource" console line for HTTP errors the test expects (a wrong password
    is a 401 on purpose). Any other console error still fails the test."""
    pat = re.compile(r"^Failed to load resource: the server responded with a status of (%s) " % "|".join(map(str, codes)))
    pg.errors[:] = [e for e in pg.errors if not pat.match(e)]


def h1(pg):
    return pg.p.locator("main h1, h1").first


def modal(pg):
    return pg.p.locator(".modal-bg")


# ------------------------------------------------------------------ logged in

def test_bank(page_at):
    page_at.go("#/bank")
    month = page_at.p.get_by_role("button", name=MONTH_BTN)
    before = month.get_attribute("aria-label")
    page_at.p.get_by_role("button", name="Previous month").click()
    expect(month).not_to_have_attribute("aria-label", before)


def test_month_and_find(page_at, ids):
    page_at.go(f"#/month/{ids['ym']}")
    find = page_at.p.locator('input[aria-label="Find in this month"]')
    find.fill(f"{TAG} bakery")
    expect(page_at.p.locator("tr.entry", has_text=f"{TAG} bakery")).to_have_count(1)


def test_category(page_at, ids):
    page_at.go(f"#/cat/{ids['cat']}")
    expect(h1(page_at)).to_have_text(ids["cat_name"])
    expect(page_at.p.get_by_label("Budget this month")).to_be_visible()
    page_at.p.get_by_role("button", name="Set a goal").click()
    expect(modal(page_at)).to_be_visible()


def test_add(page_at):
    page_at.go("#/add")
    expect(h1(page_at)).to_have_text("Add")
    page_at.p.get_by_label("Amount").fill("12.34")
    expect(page_at.p.get_by_label("Amount")).to_have_value("12.34")
    expect(page_at.p.get_by_role("button", name="Save entry")).to_be_enabled()


def test_batch(page_at):
    page_at.go("#/batch")
    expect(h1(page_at)).to_have_text("Add several")
    rows = page_at.p.get_by_role("button", name="Remove row")
    n = rows.count()
    assert n > 1
    rows.first.click()
    expect(rows).to_have_count(n - 1)


def test_statement(page_at, tmp_path):
    page_at.go("#/statement")
    expect(h1(page_at)).to_have_text("Check a statement")
    csv = tmp_path / "statement.csv"
    csv.write_text("Date,Description,Amount\n2026-12-03,Corner bakery,-12.50\n", encoding="utf-8")
    area = page_at.p.locator("main .card.pad + div")
    expect(area).to_be_empty()
    page_at.p.get_by_label("Statement CSV file").set_input_files(str(csv))
    expect(area).not_to_be_empty()


def test_search(page_at):
    page_at.go("#/search/zz")
    page_at.p.get_by_label("Search", exact=True).fill(f"{TAG} bakery")
    page_at.p.get_by_label("Search", exact=True).press("Enter")
    expect(page_at.p.locator("main")).to_contain_text(f"{TAG} bakery")


def test_place(page_at):
    page_at.go(f"#/place?d={TAG}%20bakery")
    expect(h1(page_at)).to_have_text(f"{TAG} bakery")
    page_at.p.get_by_text("Search every month for").click()
    expect(page_at.p).to_have_url(re.compile(r"#/search/"))
    expect(page_at.p.locator("main")).to_contain_text("$43.21")


def test_reports(page_at):
    page_at.go("#/reports")
    page_at.p.get_by_role("button", name="Year", exact=True).click()
    expect(h1(page_at)).to_have_text(re.compile(r"^20\d\d$"))


def test_budget_check(page_at):
    page_at.go("#/reports")
    page_at.p.get_by_role("button", name="Budget check").click()
    expect(h1(page_at)).to_have_text("Budget check")


def test_trackers(page_at):
    page_at.go("#/trackers")
    expect(h1(page_at)).to_have_text("Trackers")
    page_at.p.get_by_role("button", name="New tracker").click()
    expect(modal(page_at)).to_be_visible()


def test_tracker_page(page_at, ids):
    if ids["tag"] is None:
        pytest.skip("demo household has no tracker")
    page_at.go(f"#/tracker/{ids['tag']}")
    expect(h1(page_at)).to_have_text(ids["tag_name"])
    page_at.p.locator("main").get_by_role("button", name="Edit", exact=True).click()
    expect(modal(page_at)).to_be_visible()
    expect(modal(page_at).locator("input").first).to_have_value(ids["tag_name"])


def test_fund(page_at):
    page_at.go("#/fund")
    expect(h1(page_at)).to_have_text("Emergency fund")
    page_at.p.get_by_role("button", name="Update balance").click()
    expect(modal(page_at)).to_be_visible()


def test_net_worth(page_at):
    page_at.go("#/networth")
    expect(h1(page_at)).to_have_text("Net worth")
    who = page_at.p.get_by_role("group", name="Whose net worth")
    mike = who.get_by_role("button", name="Mike")
    big = page_at.p.locator(".nw-big")
    together = big.inner_text()
    expect(mike).to_have_attribute("aria-pressed", "false")
    mike.click()
    # Mike's own share leaves out Sarah's vaults, so the headline figure changes.
    expect(mike).to_have_attribute("aria-pressed", "true")
    expect(page_at.p).to_have_url(re.compile(r"#/networth\?.*who="))
    expect(big).not_to_have_text(together)


def test_vault(page_at, ids):
    page_at.go(f"#/vault/{ids['vault']}")
    expect(h1(page_at)).to_have_text(ids["vault_name"])
    main = page_at.p.locator("main")
    main.get_by_role("button", name=re.compile(r"^(Update|Import)")).click()
    expect(modal(page_at)).to_be_visible()
    page_at.p.keyboard.press("Escape")
    expect(modal(page_at)).to_have_count(0)
    main.get_by_role("button", name="Edit", exact=True).click()
    expect(modal(page_at)).to_be_visible()


def test_cards(page_at):
    page_at.go("#/cards")
    expect(h1(page_at)).to_have_text("Cards")
    page_at.p.get_by_label("Cards").get_by_text("Your cards").click()
    # With no cards yet, the tab shows an empty-state link that opens the first card form in place.
    page_at.p.get_by_role("link", name="Add a card").click()
    expect(page_at.p.get_by_role("button", name="+ Add a card")).to_be_visible()


# Each Settings tab: its body (the div after the tab strip, which never holds the tab labels) shows something only
# that tab draws, and one control in it has a visible effect. Anything a check saves is put back afterwards.

def card(pg, body, title):
    return body.locator(".card", has=pg.p.get_by_role("heading", name=re.compile("^" + title)))


def cancel_modal(pg):
    modal(pg).get_by_role("button", name="Cancel").click()
    expect(modal(pg)).to_have_count(0)


def _categories(pg, body, tmp_path):
    expect(body.get_by_label("New category name")).to_be_visible()
    body.get_by_role("button", name="Retire").first.click()
    expect(modal(pg)).to_contain_text("Retire")
    cancel_modal(pg)


def _bills(pg, body, tmp_path):
    body.get_by_role("button", name="Add bill").click()
    expect(modal(pg)).to_be_visible()
    cancel_modal(pg)


def _income(pg, body, tmp_path):
    name = f"{TAG} pay w{pg.width}"
    total = body.locator("tfoot")
    before = total.inner_text()
    rows = body.locator("tbody tr")
    n = rows.count()
    new = rows.last
    new.locator("input").nth(0).fill(name)
    new.locator("input").nth(1).fill("1.00")
    new.get_by_role("button", name="Add").click()
    expect(total).not_to_have_text(before)
    expect(rows).to_have_count(n + 1)
    for i in pg.api("GET", "/api/income"):
        if i["name"] == name:
            pg.api("DELETE", f"/api/income/{i['id']}")


def _import(pg, body, tmp_path):
    csv = tmp_path / "bank.csv"
    csv.write_text("Date,Description,Amount\n2026-12-03,Corner bakery,-12.50\n", encoding="utf-8")
    expect(body.locator("select, table")).to_have_count(0)
    body.get_by_label("Bank CSV file").set_input_files(str(csv))
    expect(body.locator("select, table").first).to_be_visible()


def _household(pg, body, tmp_path):
    body.get_by_role("button", name="Create invite link").click()
    pg.p.get_by_label("Your password").fill(pg.password)
    pg.p.get_by_role("button", name="Create link").click()
    expect(body.get_by_label("Invite link")).to_have_value(re.compile(r"#/join\?token=\S+"))
    for i in pg.api("GET", "/api/household")["invites"]:
        pg.api("DELETE", f"/api/household/invites/{i['id']}")


def _appearance(pg, body, tmp_path):
    was = {k: v for k, v in pg.api("GET", "/api/state")["user"].items() if k in ("theme", "accent", "style") and v}
    themes = body.locator(".theme-grid").first.locator("button.theme-card")
    other = themes.and_(pg.p.locator(":not(.on)")).first.locator(".theme-name").inner_text()
    pick = themes.filter(has=pg.p.locator(".theme-name", has_text=re.compile(f"^{re.escape(other)}$")))
    pick.click()
    expect(pick).to_have_class(re.compile(r"\bon\b"))
    expect(pg.p.locator("html")).to_have_attribute("data-theme", re.compile("."))
    assert pg.api("GET", "/api/state")["user"]["theme"] != was.get("theme")
    if was:
        pg.api("PATCH", "/api/account", was)


def _account(pg, body, tmp_path):
    card(pg, body, "Two-step login").get_by_role("button", name="Turn on", exact=True).click()
    expect(modal(pg)).to_contain_text("Turn on two-step login")
    cancel_modal(pg)


SETTINGS = {"Categories": _categories, "Bills": _bills, "Income": _income, "Import": _import,
            "Household": _household, "Appearance": _appearance, "Account": _account}


def settings_tab(pg, tab):
    pg.go("#/settings")
    expect(h1(pg)).to_have_text("Settings")
    strip = pg.p.locator("main .seg.tabs")
    strip.get_by_role("button", name=tab, exact=True).click()
    expect(strip.locator("button.on")).to_have_text(tab)
    return pg.p.locator("main .seg.tabs + div")


@pytest.mark.parametrize("tab", list(SETTINGS))
def test_settings_tabs(page_at, tab, tmp_path):
    SETTINGS[tab](page_at, settings_tab(page_at, tab), tmp_path)


def test_settings_account_keys_and_debug(page_at):
    """Settings > Account also holds the AI connector keys and Debug mode."""
    body = settings_tab(page_at, "Account")
    ai = card(page_at, body, "AI connector")
    ai.get_by_role("button", name=re.compile(r"^Create (a|another) key$")).click()
    expect(modal(page_at).get_by_label("Key name")).to_be_visible()
    cancel_modal(page_at)
    debug = card(page_at, body, "Debug mode")
    debug.get_by_role("button", name="Turn on for 1 hour").click()
    expect(debug.get_by_role("heading")).to_have_text(re.compile(r"Debug mode\s*On"))
    debug.get_by_role("button", name="Turn off").click()
    expect(debug.get_by_role("heading")).to_have_text(re.compile(r"Debug mode\s*Off"))


def test_privacy_logged_in(page_at):
    page_at.go("#/bank")
    expect(page_at.p.get_by_role("button", name=MONTH_BTN)).to_be_visible()
    page_at.p.evaluate("location.hash = '#/privacy'")
    expect(h1(page_at)).to_have_text("Privacy")
    page_at.p.get_by_role("link", name="Back to the app").click()
    expect(page_at.p).to_have_url(re.compile(r"#/bank"))


def test_offline_shell(page_at):
    """The service worker caches the shell, so a reload with no network still shows the app frame."""
    page_at.go("#/bank")
    page_at.p.evaluate("navigator.serviceWorker.ready.then(() => true)")
    page_at.p.wait_for_function("navigator.serviceWorker.controller !== null || (location.reload(), false)",
                                timeout=10_000, polling=1000)
    assert page_at.errors == [], f"JavaScript errors before going offline: {page_at.errors}"
    online_errors = len(page_at.errors)
    page_at.ctx.set_offline(True)
    try:
        page_at.p.reload()
        expect(page_at.p.locator("body")).not_to_be_empty()
        expect(page_at.p.locator("script[src*='app.js']")).to_have_count(1)
    finally:
        page_at.ctx.set_offline(False)
        # Offline fetches log console errors by design; they are not app bugs. Only those are dropped:
        # anything from the online load was checked above.
        del page_at.errors[online_errors:]


# ------------------------------------------------------------------ logged out

def test_login_wrong_password(anon_at):
    anon_at.go("#/login")
    anon_at.p.fill("input[autocomplete=username]", "nobody-smoke")
    anon_at.p.fill("input[type=password]", "wrong password")
    anon_at.p.get_by_role("button", name="Log in").click()
    expect(anon_at.p).to_have_url(re.compile(r"#/login"))
    expect(anon_at.p.locator(".toast, [role=alert], .form-error, .error").first).to_be_visible()
    allow_status(anon_at, 401, 429)


def test_signup_closed(anon_at):
    anon_at.go("#/signup")
    expect(h1(anon_at)).to_have_text("Sign-ups are closed")
    anon_at.p.get_by_role("link", name="Back to log in").click()
    expect(anon_at.p).to_have_url(re.compile(r"#/login"))


def test_forgot(anon_at):
    anon_at.go("#/forgot")
    expect(h1(anon_at)).to_have_text("Reset your password")
    anon_at.p.get_by_label("Email").fill("nobody@example.test")
    anon_at.p.get_by_role("button", name="Send link").click()
    expect(h1(anon_at)).to_have_text("Check your email")


def test_reset_bad_token(anon_at):
    """A reset link that doesn't work says so before asking for a new password."""
    anon_at.go("#/reset?token=not-a-token")
    expect(h1(anon_at)).to_have_text("This link has expired")
    expect(anon_at.p.get_by_role("link", name="Send a new link")).to_be_visible()


def test_verify_bad_token(anon_at):
    anon_at.go("#/verify?token=not-a-token")
    expect(h1(anon_at)).to_have_text("That link didn't work")
    allow_status(anon_at, 400)


def test_join_bad_token(anon_at):
    anon_at.go("#/join?token=not-a-token")
    expect(h1(anon_at)).to_have_text("That invite didn't work")
    allow_status(anon_at, 400, 404)


def test_privacy_logged_out(anon_at):
    anon_at.go("#/privacy")
    expect(h1(anon_at)).to_have_text("Privacy")
    anon_at.p.get_by_role("link", name="Back to log in").click()
    expect(anon_at.p).to_have_url(re.compile(r"#/login"))


def test_private_screen_sends_you_to_login(anon_at):
    anon_at.go("#/bank")
    expect(anon_at.p.locator("input[type=password]")).to_be_visible()
    expect(anon_at.p.get_by_role("button", name=MONTH_BTN)).to_have_count(0)
    allow_status(anon_at, 401)


# ------------------------------------------------------------------ known bugs (xfail strict: fix the app, then drop the mark)

@pytest.mark.xfail(strict=True, reason="Opening #/search with an empty box sends a request the server "
                   "rejects with 400, so the console shows an error on a plain page load")
def test_search_empty_has_no_console_error(page_at):
    page_at.go("#/search")
    expect(page_at.p.get_by_label("Search", exact=True)).to_be_visible()
    page_at.p.wait_for_timeout(500)
    errors = list(page_at.errors)
    page_at.errors.clear()   # report the bug once, as this test's failure, not again at teardown
    assert errors == []


@pytest.mark.xfail(strict=True, reason="Opening #/privacy directly while logged in offers "
                   "'Back to log in' instead of 'Back to the app' (state isn't loaded on public screens)")
def test_privacy_deep_link_logged_in(page_at):
    page_at.go("#/privacy")
    expect(page_at.p.get_by_role("link", name="Back to the app")).to_be_visible(timeout=3000)
