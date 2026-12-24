"""The month name in the Bank/Month header opens a calendar of months instead of the plain system list:
a year with arrows, twelve months, the one on screen filled in, this month dotted, closed months locked,
months the budget doesn't have greyed out. Mouse, keys and touch all work; Esc and clicking away close it."""
import os
import re

from playwright.sync_api import expect

BTN = ".mp-btn"
POP = ".mp-pop"


def months(page):
    return page.api("GET", "/api/state")["months"]


def open_month(page, ym=None):
    page.go(f"#/month/{ym}" if ym else "#/month")
    page.p.locator(BTN).wait_for()


def test_opens_with_the_month_on_screen_picked(page):
    ms = months(page)
    ym = ms[-1]["ym"]
    open_month(page, ym)
    btn = page.p.locator(BTN)
    expect(btn).to_have_attribute("aria-expanded", "false")
    expect(page.p.locator(POP)).to_be_hidden()
    btn.click()
    expect(btn).to_have_attribute("aria-expanded", "true")
    pop = page.p.locator(POP)
    expect(pop).to_be_visible()
    expect(pop.locator(".mp-year")).to_have_text(ym[:4])
    sel = pop.locator(".mp-m.sel")
    expect(sel).to_have_count(1)
    expect(sel).to_be_focused()
    expect(sel).to_have_attribute("data-m", str(int(ym[5:])))
    # The old system list is gone.
    expect(page.p.locator("header.top select")).to_have_count(0)


def test_months_not_in_the_budget_are_disabled_and_closed_ones_locked(page):
    ms = months(page)
    have = {m["ym"]: m["status"] for m in ms}
    year = ms[-1]["ym"][:4]
    open_month(page, ms[-1]["ym"])
    page.p.locator(BTN).click()
    cells = page.p.locator(f"{POP} .mp-m")
    expect(cells).to_have_count(12)
    if page.p.locator(".mp-year").text_content() != year:
        raise AssertionError("wrong year")
    for i in range(12):
        ym = f"{year}-{i + 1:02d}"
        cell = cells.nth(i)
        if ym in have:
            expect(cell).to_be_enabled()
            expect(cell.locator(".mp-lock")).to_have_count(1 if have[ym] == "closed" else 0)
        else:
            expect(cell).to_be_disabled()


def test_clicking_a_month_goes_there(page):
    ms = months(page)
    target, start = ms[0]["ym"], ms[-1]["ym"]
    open_month(page, start)
    page.p.locator(BTN).click()
    if target[:4] != start[:4]:
        page.p.get_by_role("button", name="Previous year").click()
    page.p.locator(f'{POP} .mp-m[data-m="{int(target[5:])}"]').click()
    expect(page.p).to_have_url(re.compile(rf"#/month/{target}$"))
    expect(page.p.locator(".mp-label")).to_contain_text(str(int(target[:4])))
    expect(page.p.locator(POP)).to_be_hidden()


def test_keys_move_and_enter_picks(page):
    ms = months(page)
    if len(ms) < 2:
        return
    a, b = ms[-1]["ym"], ms[-2]["ym"]
    open_month(page, a)
    page.p.locator(BTN).focus()
    page.p.keyboard.press("Enter")
    expect(page.p.locator(POP)).to_be_visible()
    page.p.keyboard.press("ArrowLeft")          # back one month, across the year if needed
    expect(page.p.locator(".mp-year")).to_have_text(b[:4])
    expect(page.p.locator(f'{POP} .mp-m[data-m="{int(b[5:])}"]')).to_be_focused()
    page.p.keyboard.press("Enter")
    expect(page.p).to_have_url(re.compile(rf"#/month/{b}$"))


def test_arrows_stop_at_the_edges(page):
    ms = months(page)
    last = ms[-1]["ym"]
    open_month(page, last)
    page.p.locator(BTN).click()
    page.p.keyboard.press("ArrowRight")         # nothing after the newest month
    page.p.keyboard.press("ArrowDown")
    expect(page.p.locator(f'{POP} .mp-m[data-m="{int(last[5:])}"]')).to_be_focused()
    expect(page.p.get_by_role("button", name="Next year")).to_be_disabled()


def test_escape_and_clicking_away_close_it(page):
    open_month(page)
    btn = page.p.locator(BTN)
    btn.click()
    page.p.keyboard.press("Escape")
    expect(page.p.locator(POP)).to_be_hidden()
    expect(btn).to_be_focused()
    expect(btn).to_have_attribute("aria-expanded", "false")
    btn.click()
    expect(page.p.locator(POP)).to_be_visible()
    page.p.mouse.click(1200, 700)               # somewhere in the page body
    expect(page.p.locator(POP)).to_be_hidden()
    btn.click()                                  # the button toggles too
    btn.click()
    expect(page.p.locator(POP)).to_be_hidden()


def test_same_month_does_nothing_and_stays_put(page):
    ms = months(page)
    ym = ms[-1]["ym"]
    open_month(page, ym)
    page.p.locator(BTN).click()
    page.p.locator(f"{POP} .mp-m.sel").click()
    expect(page.p.locator(POP)).to_be_hidden()
    expect(page.p).to_have_url(re.compile(rf"#/month/{ym}$"))


def test_works_on_the_bank_page_too(page):
    ms = months(page)
    if len(ms) < 2:
        return
    page.go(f"#/bank/{ms[-1]['ym']}")
    page.p.locator(BTN).click()
    target = ms[-2]["ym"]
    if target[:4] != ms[-1]["ym"][:4]:
        page.p.get_by_role("button", name="Previous year").click()
    page.p.locator(f'{POP} .mp-m[data-m="{int(target[5:])}"]').click()
    expect(page.p).to_have_url(re.compile(rf"#/bank/{target}$"))


def test_phone_fits_on_screen_and_taps_work(phone):
    ms = months(phone)
    open_month(phone, ms[-1]["ym"])
    phone.p.locator(BTN).tap()
    pop = phone.p.locator(POP)
    expect(pop).to_be_visible()
    # Layout sizes, not bounding boxes: those catch the opening animation part way.
    left, right = pop.evaluate("e => { const r = e.getBoundingClientRect(); return [r.left, r.left + e.offsetWidth]; }")
    assert left >= 0 and right <= 390, (left, right)
    heights = phone.p.locator(f"{POP} .mp-m:not(:disabled)").evaluate_all("es => es.map(e => e.offsetHeight)")
    assert heights and min(heights) >= 44, heights
    phone.p.wait_for_timeout(250)
    if shots := os.environ.get("BANKTAB_SHOTS"):
        phone.p.screenshot(path=os.path.join(shots, "mp-phone.png"))
    target = ms[0]["ym"]
    if target[:4] != ms[-1]["ym"][:4]:
        phone.p.get_by_role("button", name="Previous year").tap()
    phone.p.locator(f'{POP} .mp-m[data-m="{int(target[5:])}"]').tap()
    expect(phone.p).to_have_url(re.compile(rf"#/month/{target}$"))


def test_picker_sits_above_the_page(page):
    """The calendar isn't hidden behind cards or cut off by the sticky header."""
    open_month(page)
    page.p.locator(BTN).click()
    box = page.p.locator(POP).bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] - 20
    top = page.p.evaluate("([x, y]) => !!document.elementFromPoint(x, y)?.closest('.mp-pop')", [x, y])
    assert top
    page.p.wait_for_timeout(250)
    if shots := os.environ.get("BANKTAB_SHOTS"):
        page.p.screenshot(path=os.path.join(shots, "mp-desktop.png"), clip={"x": 0, "y": 0, "width": 900, "height": 520})


def _label_fits(pg):
    return pg.p.locator(".mp-label").evaluate("e => e.scrollWidth <= e.clientWidth + 1")


def test_month_name_is_never_cut_off(page, phone):
    """Full name with room to spare on a computer; "Dec 2026" on a phone, so the year always shows."""
    open_month(page)
    expect(page.p.locator(".mp-long")).to_be_visible()
    assert _label_fits(page)
    open_month(phone)
    short = phone.p.locator(".mp-short")
    expect(short).to_be_visible()
    expect(short).to_have_text(re.compile(r"^[A-Z][a-z]{2} \d{4}$"))
    assert _label_fits(phone)
