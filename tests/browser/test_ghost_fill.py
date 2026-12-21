"""Ghost finish on description boxes (Add, the Month page's add row, Add several): typing the start of a
past description shows the rest faintly with its category; Tab or → takes it, a tap on it takes it,
Esc hides it. The browser's own suggestion list (datalist) is gone."""
import pytest
from playwright.sync_api import expect

GHOST = ".ghost:not([hidden])"
REST = ".ghost:not([hidden]) .ghost-rest"


@pytest.fixture(scope="module")
def cats(browser, server, logged_in):
    """Past entries to finish from: "Zephyr Coffee" used 3 times (most), "Zephyr Hardware" once."""
    from .conftest import _page
    pg = _page(browser, server, logged_in["mike"])
    state = pg.api("GET", "/api/state")
    ym = max(m["ym"] for m in state["months"] if m["status"] == "open")
    live = [c for c in state["categories"] if not c.get("archived")]
    coffee, hardware = live[0], live[1]
    for cat, desc, n in [(coffee, "Zephyr Coffee", 3), (hardware, "Zephyr Hardware", 1)]:
        for _ in range(n):
            pg.api("POST", "/api/entries", {"ym": ym, "category_id": cat["id"], "kind": "spend", "amount_cents": 1234, "description": desc})
    pg.ctx.close()
    return {"ym": ym, "coffee": coffee, "hardware": hardware}


def add_form(page):
    page.go("#/add")
    box = page.p.locator(".field .ghostwrap input")
    box.wait_for()
    return box


def test_ghost_shows_rest_and_category(page, cats):
    box = add_form(page)
    box.press_sequentially("zep")
    expect(page.p.locator(REST)).to_have_text("hyr Coffee")          # the most used one
    expect(page.p.locator(".ghost-tag:not([hidden])")).to_have_text(cats["coffee"]["name"])
    for ch in "hyr h":                                                  # steady while typing, no flicker
        box.press_sequentially(ch)
        expect(page.p.locator(".ghost-tag:not([hidden])")).to_have_count(1)
    expect(page.p.locator(REST)).to_have_text("ardware")             # narrows as you type
    expect(page.p.locator(".ghost-tag:not([hidden])")).to_have_text(cats["hardware"]["name"])


def test_tab_takes_it_and_moves_on(page, cats):
    box = add_form(page)
    box.press_sequentially("ZEP")                                      # any case
    expect(page.p.locator(REST)).to_have_text("hyr Coffee")
    box.press("Tab")
    expect(box).to_have_value("Zephyr Coffee")                         # saved spelling
    expect(box).not_to_be_focused()
    expect(page.p.locator(GHOST)).to_have_count(0)


def test_right_arrow_takes_it_and_stays(page, cats):
    box = add_form(page)
    box.press_sequentially("zep")
    box.press("ArrowRight")
    expect(box).to_have_value("Zephyr Coffee")
    expect(box).to_be_focused()


def test_escape_hides_it_and_typing_on_is_untouched(page, cats):
    box = add_form(page)
    box.press_sequentially("zep")
    box.press("Escape")
    expect(page.p.locator(GHOST)).to_have_count(0)
    box.press("Tab")
    expect(box).to_have_value("zep")                                   # Tab after Esc just moves on
    box.fill(""); box.press_sequentially("zepx")                       # no past description: nothing shown
    expect(page.p.locator(GHOST)).to_have_count(0)
    box.press("Tab")
    expect(box).to_have_value("zepx")


def test_ghost_lines_up_with_the_typed_text(page, cats):
    box = add_form(page)
    box.press_sequentially("zep")
    page.p.locator(GHOST).wait_for()
    # The invisible copy of what's typed must end where the real text ends, so the faint rest follows it.
    gap = page.p.evaluate("""() => {
      const i = document.querySelector('.field .ghostwrap input'), t = document.querySelector('.ghost-typed');
      const cs = getComputedStyle(i), c = document.createElement('canvas').getContext('2d');
      c.font = `${cs.fontStyle} ${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
      const textEnd = i.getBoundingClientRect().left + parseFloat(cs.borderLeftWidth) + parseFloat(cs.paddingLeft) + c.measureText(i.value).width;
      return Math.abs(t.getBoundingClientRect().right - textEnd);
    }""")
    assert gap < 2, f"ghost is {gap:.1f}px off the typed text"


def test_month_add_row_tab_fills_category(page, cats):
    page.go(f"#/month/{cats['ym']}")
    box = page.p.locator("tr.add-row .ghostwrap input")
    box.press_sequentially("zep")
    expect(page.p.locator(REST)).to_have_text("hyr Coffee")
    box.press("Tab")
    expect(box).to_have_value("Zephyr Coffee")
    expect(page.p.locator("tr.add-row select[aria-label=Category]")).to_have_value(str(cats["coffee"]["id"]))


def test_add_several_tab_fills_and_enter_still_moves_down(page, cats):
    page.go("#/batch")
    descs = page.p.locator('table.batch input[aria-label="Description"]')
    descs.nth(0).press_sequentially("zep")
    expect(page.p.locator(REST)).to_have_text("hyr Coffee")
    expect(page.p.locator(".ghost-tag:not([hidden])")).to_have_count(0)   # the category column is right there
    descs.nth(0).press("Tab")
    expect(descs.nth(0)).to_have_value("Zephyr Coffee")
    expect(page.p.locator('table.batch select[aria-label="Category"]').nth(0)).to_have_value(str(cats["coffee"]["id"]))
    expect(page.p.locator('table.batch input[aria-label="Amount"]').nth(0)).to_be_focused()
    descs.nth(1).press_sequentially("zep")
    descs.nth(1).press("Enter")                                        # Enter moves down a column, as before
    expect(descs.nth(1)).to_have_value("zep")
    expect(descs.nth(2)).to_be_focused()


def test_browser_suggestion_list_is_gone(page, cats):
    for where in ("#/add", f"#/month/{cats['ym']}", "#/batch"):
        page.go(where)
        page.p.locator(".ghostwrap input").first.wait_for()
        assert page.p.locator("datalist").count() == 0, where
        assert page.p.locator(".ghostwrap input[list]").count() == 0, where


def test_phone_tap_on_the_faint_text_takes_it(phone, cats):
    phone.go("#/add")
    box = phone.p.locator(".field .ghostwrap input")
    box.wait_for()
    box.press_sequentially("zep")
    rest = phone.p.locator(REST)
    expect(rest).to_have_text("hyr Coffee")
    r = rest.bounding_box()
    phone.p.mouse.click(r["x"] + r["width"] / 2, r["y"] + r["height"] / 2)
    expect(box).to_have_value("Zephyr Coffee")
