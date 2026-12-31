"""The Date field on Add / Edit opens a calendar instead of the system date box: the month with ‹ ›, today
dotted, the chosen day filled in, Today / Yesterday in one tap and "No date" to clear it. The real date input
stays (hidden) and holds the value, so saving works as before. Keys, Esc and clicking away work; Enter in
the calendar never submits the form; a closed month's entry can't be changed."""
import os
import re
from datetime import date, timedelta

import pytest
from playwright.sync_api import expect

BTN = ".dp-btn"
POP = ".dp-pop"


@pytest.fixture(scope="module")
def entry(browser, server, logged_in):
    """One spend entry in the newest open month, dated the 10th, to edit."""
    from .conftest import _page
    pg = _page(browser, server, logged_in["mike"])
    state = pg.api("GET", "/api/state")
    opens = sorted(m["ym"] for m in state["months"] if m["status"] == "open")
    closed = sorted(m["ym"] for m in state["months"] if m["status"] == "closed")
    cat = next(c for c in state["categories"] if not c.get("archived"))
    ym = opens[-1]
    e = pg.api("POST", "/api/entries", {"ym": ym, "category_id": cat["id"], "kind": "spend", "amount_cents": 4200,
                                        "description": "Numbat Books", "date": f"{ym}-10"})
    locked = None
    if closed:   # an entry in a closed month: reopen it for a moment to add one, then close it again
        c = closed[-1]
        pg.api("POST", f"/api/months/{c}/reopen")
        locked = pg.api("POST", "/api/entries", {"ym": c, "category_id": cat["id"], "kind": "spend", "amount_cents": 100,
                                                 "description": "Numbat Locked", "date": f"{c}-05"})
        pg.api("POST", f"/api/months/{c}/close")
    pg.ctx.close()
    return {"id": e["id"], "ym": ym, "opens": opens, "locked": locked, "today": state.get("today") or date.today().isoformat()}


@pytest.fixture(scope="module")
def bill(browser, server, logged_in):
    """A monthly bill due on the 15th, to log from Reports' "due this month" list."""
    from .conftest import _page
    pg = _page(browser, server, logged_in["mike"])
    cat = next(c for c in pg.api("GET", "/api/state")["categories"] if not c.get("archived"))
    b = pg.api("POST", "/api/bills", {"name": "Numbat Phone", "amount_cents": 4500, "frequency": "monthly", "due_day": 15,
                                      "category_id": cat["id"], "renews": "", "notes": "", "active": True})
    pg.ctx.close()
    return {"id": b["id"], "name": "Numbat Phone"}


def edit(page, entry):
    page.api("PATCH", f"/api/entries/{entry['id']}", {"date": f"{entry['ym']}-10"})   # each test starts on the 10th
    page.go("#/month")                          # Save goes back, like tapping an entry on the Month page
    # Wait for each screen's own finished state, not for a clock. Under load (Dec 29, load average 15) the old
    # helper waited 5 s for the edit button and still read the Month add row's compact "Today" button: the
    # Month page hadn't finished drawing when the hash changed. So: the Month page is done when its title and
    # its add row's compact date button are there; the edit page is done when its "Edit ..." title and the
    # form's own (not compact) date button are there.
    expect(page.p.locator("header.top .month-switch")).to_be_visible(timeout=30_000)
    expect(page.p.locator(f"{BTN}.compact")).to_have_count(1, timeout=30_000)
    page.p.evaluate("id => { location.hash = `#/edit/${id}`; }", entry["id"])
    expect(page.p.locator("header.top h1")).to_have_text(re.compile(r"^Edit\b"), timeout=30_000)
    expect(page.p.locator("header.top .month-switch")).to_have_count(0, timeout=30_000)
    expect(page.p.locator(f"{BTN}.compact")).to_have_count(0, timeout=30_000)
    expect(page.p.locator(f"form.form {BTN}")).to_have_attribute("aria-label", re.compile(r"\b10\b"), timeout=30_000)


def saved_date(page, entry):
    return page.api("GET", f"/api/entries/{entry['id']}").get("date")


def test_add_starts_on_today_and_hides_the_system_box(page, entry):
    page.go("#/add")
    btn = page.p.locator(BTN)
    expect(btn).to_contain_text("Today")
    expect(page.p.locator(".dp input[type=date]")).to_be_hidden()
    btn.click()
    pop = page.p.locator(POP)
    expect(pop).to_be_visible()
    today = page.p.locator(f"{POP} .dp-d.now")
    expect(today).to_have_count(1)
    expect(today).to_have_class(re.compile(r"\bsel\b"))
    expect(today).to_be_focused()
    expect(pop.locator(".dp-pad")).to_have_count(date.fromisoformat(entry["today"]).replace(day=1).isoweekday() % 7)


def test_picking_a_day_and_saving_keeps_it(page, entry):
    edit(page, entry)
    btn = page.p.locator(BTN)
    expect(btn).to_contain_text(re.compile(r"\w{3}, \w{3} 10"))
    btn.click()
    expect(page.p.locator(f"{POP} .dp-d.sel")).to_have_attribute("data-d", f"{entry['ym']}-10")
    page.p.locator(f'{POP} .dp-d[data-d="{entry["ym"]}-17"]').click()
    expect(page.p.locator(POP)).to_be_hidden()
    expect(btn).to_contain_text(re.compile(r"\w{3}, \w{3} 17"))
    page.p.get_by_role("button", name="Save", exact=True).click()
    expect(page.p).not_to_have_url(re.compile(r"#/edit/"))
    assert saved_date(page, entry) == f"{entry['ym']}-17"


def test_today_yesterday_and_no_date(page, entry):
    edit(page, entry)
    btn = page.p.locator(BTN)
    btn.click()
    page.p.locator(POP).get_by_role("button", name="Yesterday", exact=True).click()
    expect(btn).to_contain_text("Yesterday")
    btn.click()
    page.p.locator(POP).get_by_role("button", name="Today", exact=True).click()
    expect(btn).to_contain_text("Today")
    btn.click()
    page.p.locator(POP).get_by_role("button", name="No date", exact=True).click()
    expect(btn).to_have_text("No date")
    expect(btn).to_have_class(re.compile(r"\bempty\b"))
    page.p.get_by_role("button", name="Save", exact=True).click()
    expect(page.p).not_to_have_url(re.compile(r"#/edit/"))
    assert saved_date(page, entry) is None


def test_keys_move_days_and_months_and_enter_does_not_submit(page, entry):
    edit(page, entry)
    ym = entry["ym"]
    page.p.locator(BTN).click()
    page.p.keyboard.press("ArrowRight")
    expect(page.p.locator(f'{POP} [data-d="{ym}-11"]')).to_be_focused()
    page.p.keyboard.press("ArrowDown")
    expect(page.p.locator(f'{POP} [data-d="{ym}-18"]')).to_be_focused()
    page.p.keyboard.press("PageUp")             # same day, a month earlier
    y, m = map(int, ym.split("-"))
    prev = f"{y - (m == 1)}-{(m - 2) % 12 + 1:02d}-18"
    expect(page.p.locator(f'{POP} [data-d="{prev}"]')).to_be_focused()
    page.p.keyboard.press("PageDown")
    page.p.keyboard.press("Enter")
    expect(page.p.locator(POP)).to_be_hidden()
    expect(page.p).to_have_url(re.compile(rf"#/edit/{entry['id']}$"))   # still on the form: not submitted
    expect(page.p.locator(BTN)).to_contain_text(re.compile(r"\w{3}, \w{3} 18"))
    expect(page.p.locator(BTN)).to_be_focused()


def test_arrow_off_the_end_of_the_month_turns_the_page(page, entry):
    edit(page, entry)
    page.p.locator(BTN).click()
    y, m = map(int, entry["ym"].split("-"))
    page.p.locator(f'{POP} [data-d="{entry["ym"]}-03"]').focus()   # not the picked day (the 10th): arrows go from here
    for _ in range(5):
        page.p.keyboard.press("ArrowDown")       # 3 → 10 → 17 → 24 → 31 → next month
    first_next = date(y + (m == 12), m % 12 + 1, 1)
    focused = page.p.evaluate("document.activeElement.dataset.d")
    assert focused == (date(y, m, 3) + timedelta(days=35)).isoformat()
    assert date.fromisoformat(focused) >= first_next
    expect(page.p.locator(".dp-title")).to_have_text(first_next.strftime("%B %Y"))


def test_escape_and_clicking_away_close_without_changing(page, entry):
    edit(page, entry)
    btn = page.p.locator(BTN)
    before = btn.inner_text()
    btn.click()
    page.p.keyboard.press("ArrowLeft")
    page.p.keyboard.press("Escape")
    expect(page.p.locator(POP)).to_be_hidden()
    expect(btn).to_be_focused()
    expect(btn).to_have_text(before)
    btn.click()
    page.p.mouse.click(1300, 900)
    expect(page.p.locator(POP)).to_be_hidden()
    expect(btn).to_have_text(before)


def test_the_label_opens_it_too(page, entry):
    edit(page, entry)
    page.p.locator(".field label", has_text=re.compile(r"^Date$")).click()
    expect(page.p.locator(POP)).to_be_visible()


def test_date_in_another_month_moves_counts_toward_only_if_its_open(page, entry):
    """Same as before: a date in another open month moves "Counts toward month" there; a date in a closed
    month (or one the budget doesn't have) leaves it on an open one, so the entry can still be saved."""
    page.go("#/add")
    counts = page.p.get_by_label("Counts toward month")
    start = counts.input_value()
    y, m = map(int, entry["ym"].split("-"))
    prev = f"{y - (m == 1)}-{(m - 2) % 12 + 1:02d}"
    page.p.locator(BTN).click()
    page.p.get_by_role("button", name="Previous month").click()
    page.p.locator(f'{POP} [data-d="{prev}-15"]').click()
    expect(page.p.locator(".dp input[type=date]")).to_have_value(f"{prev}-15")
    expect(counts).to_have_value(prev if prev in entry["opens"] else start)


def test_closed_month_entry_cannot_change_date(page, entry):
    if not entry["locked"]:
        pytest.skip("demo has no closed month")
    page.go(f"#/edit/{entry['locked']['id']}")
    btn = page.p.locator(BTN)
    expect(btn).to_be_disabled()
    expect(btn).to_contain_text(re.compile(r"\w{3} 5"))


def test_phone_calendar_fits_and_is_in_view(phone, entry):
    phone.go("#/add")
    btn = phone.p.locator(BTN)
    btn.tap()
    pop = phone.p.locator(POP)
    expect(pop).to_be_visible()
    phone.p.wait_for_timeout(500)                # opening animation + scroll into view
    r = pop.evaluate("e => { const r = e.getBoundingClientRect(); return {l: r.left, t: r.top, w: e.offsetWidth, h: e.offsetHeight}; }")
    vh = phone.p.evaluate("visualViewport.height")
    assert r["l"] >= 0 and r["l"] + r["w"] <= 390, r
    # The whole calendar shows: nothing on top of its title, its last day or its Today / No date buttons
    # (the header, Save bar or tab bar would be), and all of it on screen.
    assert r["t"] >= 0 and r["t"] + r["h"] <= vh, (r, vh)
    for sel in (".dp-title", ".dp-d >> nth=-1", ".dp-q >> nth=0", ".dp-clear"):
        pt = phone.p.locator(f"{POP} {sel}").evaluate("e => { const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }")
        assert phone.p.evaluate("([x, y]) => !!document.elementFromPoint(x, y)?.closest('.dp-pop')", pt), sel
    heights = phone.p.locator(f"{POP} .dp-d").evaluate_all("es => es.map(e => e.offsetHeight)")
    assert min(heights) >= 40, heights
    if shots := os.environ.get("BANKTAB_SHOTS"):
        phone.p.screenshot(path=os.path.join(shots, "dp-phone.png"))
    target = phone.p.locator(f"{POP} .dp-d").nth(2)
    d = target.get_attribute("data-d")
    target.tap()
    expect(pop).to_be_hidden()
    expect(phone.p.locator(".dp input[type=date]")).to_have_value(d)


def test_desktop_look(page, entry):
    edit(page, entry)
    page.p.locator(BTN).click()
    page.p.wait_for_timeout(300)
    if shots := os.environ.get("BANKTAB_SHOTS"):
        box = page.p.locator("form").bounding_box()
        page.p.screenshot(path=os.path.join(shots, "dp-desktop.png"),
                          clip={"x": box["x"] - 10, "y": box["y"] + 120, "width": 600, "height": 560})


# ------------------------------------------------------------------ the other date boxes

def test_month_page_add_row_uses_the_calendar(page, entry):
    """Laptop: the add row's date is a small "Today" button in the table; its calendar isn't cut off by the
    table, and Enter in it picks a day without saving the row."""
    page.go(f"#/month/{entry['ym']}")
    btn = page.p.locator("tr.add-row .dp-btn")
    btn.wait_for()
    expect(page.p.locator("tr.add-row input[type=date]")).to_be_hidden()
    if entry["ym"] == entry["today"][:7]:
        expect(btn).to_have_text("Today")
    btn.click()
    pop = page.p.locator(POP)
    expect(pop).to_be_visible()
    # Whole calendar on top: not clipped by the table's scroll box.
    for sel in (".dp-title", ".dp-d >> nth=-1", ".dp-q >> nth=0"):
        pt = page.p.locator(f"{POP} {sel}").evaluate("e => { const r = e.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; }")
        assert page.p.evaluate("([x, y]) => !!document.elementFromPoint(x, y)?.closest('.dp-pop')", pt), sel
    day = f"{entry['ym']}-02"
    page.p.locator(f'{POP} [data-d="{day}"]').focus()
    page.p.keyboard.press("Enter")
    expect(pop).to_be_hidden()
    expect(btn).to_have_text(re.compile(r"^\w{3} 2$"))
    expect(page.p.locator("tr.add-row input[type=date]")).to_have_value(day)
    expect(page.p.locator(".add-hint")).not_to_have_class(re.compile(r"\berr\b"))   # nothing was saved or refused


def test_month_page_add_row_saves_the_picked_date(page, entry):
    page.go(f"#/month/{entry['ym']}")
    row = page.p.locator("tr.add-row")
    row.locator(".dp-btn").click()
    page.p.locator(f'{POP} [data-d="{entry["ym"]}-03"]').click()
    row.get_by_label("Description").fill("Numbat Row")
    row.get_by_label("Category").select_option(index=1)
    row.get_by_label("Amount").fill("3.21")
    row.get_by_label("Amount").press("Enter")
    expect(page.p.locator(".add-hint")).to_contain_text("Added $3.21")
    txs = page.api("GET", f"/api/transactions?ym={entry['ym']}")
    hit = [t for t in txs if t.get("description") == "Numbat Row"]
    assert hit and hit[-1]["date"] == f"{entry['ym']}-03"


def test_phone_month_page_add_form_calendar(phone, entry):
    phone.go(f"#/month/{entry['ym']}")
    btn = phone.p.locator(".add-block .dp-btn")
    btn.wait_for()
    btn.tap()
    pop = phone.p.locator(POP)
    expect(pop).to_be_visible()
    phone.p.wait_for_timeout(400)
    r = pop.evaluate("e => { const r = e.getBoundingClientRect(); return [r.left, r.left + e.offsetWidth, r.top, r.top + e.offsetHeight]; }")
    vh = phone.p.evaluate("visualViewport.height")
    assert r[0] >= 0 and r[1] <= 390 and r[2] >= 0 and r[3] <= vh, (r, vh)
    phone.p.locator(f'{POP} [data-d="{entry["ym"]}-04"]').tap()
    expect(phone.p.locator(".add-block input[type=date]")).to_have_value(f"{entry['ym']}-04")


def test_add_several_dates(page, entry):
    """Add several: each row's date is a calendar button; clearing the only row clears its date too, and the
    date is still saved with the rows."""
    page.go(f"#/batch?ym={entry['ym']}")
    first = page.p.locator("table.batch tbody tr").first
    first.locator(".dp-btn").wait_for()
    expect(first.locator(".dp-btn")).to_have_text("Date")         # blank = today when saved (said on the page)
    first.locator(".dp-btn").click()
    page.p.locator(f'{POP} [data-d="{entry["ym"]}-06"]').click()
    expect(first.locator(".dp-btn")).to_have_text(re.compile(r"^\w{3} 6$"))
    first.get_by_label("Remove row").click()                       # only row: it empties, date included
    expect(first.locator(".dp-btn")).to_have_text("Date")
    expect(first.locator("input[type=date]")).to_have_value("")


def test_bill_log_dialog_keeps_to_its_month(page, entry, bill):
    """Logging a bill: the calendar sits over the dialog, only offers days in that month, and Esc closes the
    calendar but not the dialog."""
    page.go(f"#/reports?by=month&p={entry['today'][:7]}")
    row = page.p.locator(".due-row, .card.due > *", has_text=bill["name"]).first
    row.get_by_role("button", name="Log", exact=True).click()
    dlg = page.p.locator(".modal")
    expect(dlg).to_be_visible()
    btn = dlg.locator(".dp-btn")
    expect(btn).to_contain_text(re.compile(r"\w{3} 15"))
    btn.click()
    pop = page.p.locator(POP)
    expect(pop).to_be_visible()
    expect(page.p.get_by_role("button", name="Previous month")).to_be_disabled()
    expect(page.p.get_by_role("button", name="Next month")).to_be_disabled()
    ym = entry["today"][:7]
    assert pop.locator(".dp-d:not(:disabled)").count() == pop.locator(".dp-d").count()   # every day is in the month
    page.p.locator(f'{POP} [data-d="{ym}-01"]').focus()
    page.p.keyboard.press("ArrowLeft")                            # can't leave the month
    expect(page.p.locator(f'{POP} [data-d="{ym}-01"]')).to_be_focused()
    expect(page.p.locator(".dp-title")).to_have_text(re.compile(rf"\w+ {ym[:4]}"))
    page.p.keyboard.press("Escape")
    expect(pop).to_be_hidden()
    expect(dlg).to_be_visible()                                   # the dialog stays
    btn.click()
    page.p.locator(f'{POP} [data-d="{ym}-12"]').click()
    expect(btn).to_contain_text(re.compile(r"\w{3} 12"))
    dlg.get_by_role("button", name="Cancel").click()
    expect(dlg).to_have_count(0)
