"""Add several (the catch-up grid): rows typed there are kept on the device until they're added, and
leaving the page with rows not added yet asks first. Real use and misuse."""
import re

from playwright.sync_api import expect

from .conftest import login

DESC = 'table.batch input[aria-label="Description"]'
AMOUNT = 'table.batch input[aria-label="Amount"]'
CAT = 'table.batch select[aria-label="Category"]'
MODAL = ".modal-bg"
MONTH_NAV = "a[href^='#/month/'][data-tip]:visible"
MONTH_BTN = ".entries-h a[href^='#/batch']"


def open_grid(pg):
    pg.go("#/batch")
    pg.p.wait_for_selector(DESC)


def fill(pg, rows):
    for i, (desc, amount) in enumerate(rows):
        pg.p.locator(DESC).nth(i).fill(desc)
        pg.p.locator(AMOUNT).nth(i).fill(amount)
        pg.p.locator(CAT).nth(i).select_option(index=1)


def typed(pg):
    descs, amounts = pg.p.locator(DESC).all(), pg.p.locator(AMOUNT).all()
    return [(d.input_value(), a.input_value()) for d, a in zip(descs, amounts) if d.input_value() or a.input_value()]


def expect_rows(pg, rows):
    pg.p.locator(DESC).nth(max(len(rows), 1) - 1).wait_for(state="attached")
    assert typed(pg) == rows


ROWS = [("grid kings", "12.34"), ("grid rudys", "5.67"), ("grid 7-11", "1.83")]


def test_leaving_with_rows_asks_and_keep_editing_stays(page):
    open_grid(page); fill(page, ROWS)
    page.p.click(MONTH_NAV)
    expect(page.p.locator(MODAL)).to_contain_text("3 rows aren't added yet")
    expect(page.p.locator(MODAL)).to_contain_text("they stay here on this device")
    page.p.click(f"{MODAL} button:has-text('Keep editing')")
    expect(page.p.locator(MODAL)).to_have_count(0)
    assert "#/batch" in page.p.url
    assert typed(page) == ROWS


def test_back_arrow_asks_too(page):
    page.go("#/bank"); page.p.wait_for_selector("nav")
    open_grid(page); fill(page, ROWS[:1])
    page.p.click("header.top button[aria-label='Back']")
    expect(page.p.locator(MODAL)).to_contain_text("1 row isn't added yet")


def test_rows_come_back_after_leaving(page):
    open_grid(page); fill(page, ROWS)
    page.p.click(MONTH_NAV)
    page.p.click(f"{MODAL} button:has-text('Leave')")
    expect(page.p.locator(MONTH_BTN)).to_have_text("Add several · 3 not added")
    page.p.click(MONTH_BTN)
    expect(page.p.locator("body")).to_contain_text("3 rows from before aren't added yet")
    expect_rows(page, ROWS)


def test_rows_survive_a_reload_and_it_warns(page):
    open_grid(page); fill(page, ROWS)
    page.p.locator(AMOUNT).nth(1).fill("6.00")
    page.p.reload()
    page.p.wait_for_selector(DESC)
    assert "beforeunload" in page.dialogs
    expect_rows(page, [ROWS[0], ("grid rudys", "6.00"), ROWS[2]])


def test_removed_row_stays_removed(page):
    open_grid(page); fill(page, ROWS)
    page.p.locator("table.batch button[aria-label='Remove row']").nth(2).click()
    page.p.reload(); page.p.wait_for_selector(DESC)
    expect_rows(page, ROWS[:2])


def test_clear_asks_then_forgets_them(page):
    open_grid(page); fill(page, ROWS[:2])
    page.p.reload(); page.p.wait_for_selector(DESC)
    page.p.click("button:has-text('Clear')")
    expect(page.p.locator(MODAL)).to_contain_text("Clear these rows?")
    page.p.click(f"{MODAL} button.danger")
    expect(page.p.locator("body")).not_to_contain_text("from before")
    assert typed(page) == []
    page.p.click(MONTH_NAV)
    expect(page.p.locator(MONTH_BTN)).to_have_text("Add several")   # empty grid leaves without asking
    expect(page.p.locator(MODAL)).to_have_count(0)


def test_add_all_saves_and_keeps_nothing(page):
    rows = [("grid added a", "3.21"), ("grid added b", "4.32")]
    open_grid(page); fill(page, rows)
    page.p.click("button:has-text('Add all')")
    expect(page.p.locator(MONTH_BTN)).to_have_text("Add several")
    expect(page.p.locator(MODAL)).to_have_count(0)
    expect(page.p.locator("body")).to_contain_text("grid added a")
    page.p.click(MONTH_BTN); page.p.wait_for_selector(DESC)
    assert typed(page) == []
    # Typing one again: flagged as already logged, while typing and after coming back.
    fill(page, rows[:1])
    expect(page.p.locator("table.batch")).to_contain_text("already logged?")
    page.p.reload(); page.p.wait_for_selector(DESC)
    expect(page.p.locator("table.batch")).to_contain_text("already logged?")


def test_a_row_missing_its_category_is_not_lost(page):
    """The misuse that lost real rows: Add all refused (no category) and the page was left."""
    open_grid(page)
    page.p.locator(DESC).nth(0).fill("grid no category")
    page.p.locator(AMOUNT).nth(0).fill("8.88")
    page.p.click("button:has-text('Add all')")
    expect(page.p.locator("#toast")).to_contain_text("needs a category")
    page.p.click(MONTH_NAV)
    page.p.click(f"{MODAL} button:has-text('Leave')")
    expect(page.p.locator(MONTH_BTN)).to_have_text("Add several · 1 not added")


def test_log_out_forgets_kept_rows(browser, server):
    base, password = server
    ctx = browser.new_context()
    p = ctx.new_page()
    login(p, base, "sarah", password)
    p.goto(base + "#/batch"); p.wait_for_selector(DESC)
    p.locator(DESC).nth(0).fill("grid sarah's"); p.locator(AMOUNT).nth(0).fill("2.22")
    keys = "Object.keys(localStorage).filter(k => k.startsWith('banktab.batch.'))"
    assert len(p.evaluate(keys)) == 1
    p.goto(base + "#/settings?tab=account")
    p.click(f"{MODAL} button:has-text('Leave')")
    p.click("button.btn.danger:has-text('Log out')")
    expect(p).to_have_url(re.compile(r"#/login"))
    assert p.evaluate(keys) == []
    ctx.close()


def test_phone_asks_and_restores(phone):
    phone.go("#/batch"); phone.p.wait_for_selector(DESC)
    phone.p.locator(DESC).nth(0).fill("grid phone")
    phone.p.locator(AMOUNT).nth(0).fill("9.99")
    phone.go("#/bank")
    expect(phone.p.locator(MODAL)).to_contain_text("1 row isn't added yet")
    expect(phone.p.locator(f"{MODAL} button:has-text('Leave')")).to_be_visible()
    phone.p.click(f"{MODAL} button:has-text('Leave')")
    phone.go("#/batch"); phone.p.wait_for_selector(DESC)
    assert typed(phone)[0] == ("grid phone", "9.99")
