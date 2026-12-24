"""Suggestion list on description boxes (Add, the Month page's add row, Add several): typing shows a short list
under the box, best matches first, each with its category and what you usually spend, narrowing as you type.
Up/Down + Enter, Tab or a tap takes one; taking one fills the category and, for a bill that's the same every time,
the amount. On the phone Add screen, your most-used places show as buttons under the box instead, narrowing as you
type. The browser's own suggestion list (datalist) is gone."""
import pytest
from playwright.sync_api import expect

LIST = "ul.ac-list:not([hidden])"
OPTS = "ul.ac-list:not([hidden]) li.ac-opt"


@pytest.fixture(scope="module")
def cats(browser, server, logged_in):
    """Past entries: "Zephyr Coffee" 3x at $12.34 (most used, and a bill that's the same every time), "Zephyr
    Hardware" once, "Zephyr Coffee Beans" once at $25.00 (starts with "Zephyr Coffee", so picking that one has to
    keep the list shut)."""
    from .conftest import _page
    pg = _page(browser, server, logged_in["mike"])
    state = pg.api("GET", "/api/state")
    ym = max(m["ym"] for m in state["months"] if m["status"] == "open")
    live = [c for c in state["categories"] if not c.get("archived")]
    coffee, hardware, beans = live[0], live[1], live[2]
    for cat, desc, n, cents in [(coffee, "Zephyr Coffee", 3, 1234), (hardware, "Zephyr Hardware", 1, 1234),
                                (beans, "Zephyr Coffee Beans", 1, 2500)]:
        for _ in range(n):
            pg.api("POST", "/api/entries", {"ym": ym, "category_id": cat["id"], "kind": "spend", "amount_cents": cents, "description": desc})
    pg.ctx.close()
    return {"ym": ym, "coffee": coffee, "hardware": hardware, "beans": beans}


def add_form(page):
    page.go("#/add")
    box = page.p.locator(".field .ac-wrap input")
    box.wait_for()
    return box


def names(page):
    return page.p.locator(f"{OPTS} .ac-n").all_inner_texts()


# ------------------------------------------------------------------ the list itself (Add screen, computer)

def test_list_shows_matches_with_category_and_amount(page, cats):
    box = add_form(page)
    box.press_sequentially("zep")
    expect(page.p.locator(OPTS)).to_have_count(3)
    first = page.p.locator(OPTS).first
    expect(first.locator(".ac-n")).to_have_text("Zephyr Coffee")           # the most used one first
    expect(first.locator(".ac-n mark")).to_have_text("Zep")                 # what you typed, marked
    expect(first.locator(".ac-c")).to_have_text(f"3 entries · all in {cats['coffee']['name']}")
    expect(first.locator(".ac-a")).to_have_text("$12.34")                   # same every time: its amount
    expect(first.locator(".ac-f")).to_have_text("same every time")
    hw = page.p.locator(OPTS).filter(has_text="Zephyr Hardware")
    expect(hw.locator(".ac-a")).to_have_text("usually $12.34")
    expect(hw.locator(".ac-c")).to_have_text(f"1 entry · {cats['hardware']['name']}")
    expect(hw.locator(".ac-f")).to_have_count(0)                            # "same every time" only for fixed bills
    expect(box).to_have_attribute("aria-expanded", "true")


def test_narrows_as_you_type_and_finds_typos(page, cats):
    box = add_form(page)
    box.press_sequentially("zep")
    expect(page.p.locator(OPTS)).to_have_count(3)
    box.press_sequentially("hyr h")
    expect(page.p.locator(OPTS)).to_have_count(1)
    assert names(page) == ["Zephyr Hardware"]
    box.fill(""); box.press_sequentially("zyco")                            # letters in order: a typo still finds it
    expect(page.p.locator(OPTS).first.locator(".ac-n")).to_have_text("Zephyr Coffee")
    assert "Zephyr Hardware" not in names(page)
    box.fill(""); box.press_sequentially("zepx")                            # nothing like it: no list
    expect(page.p.locator(LIST)).to_have_count(0)
    expect(box).to_have_attribute("aria-expanded", "false")


def test_arrows_and_enter_take_one_and_fill_category(page, cats):
    box = add_form(page)
    box.press_sequentially("zephyr ")
    expect(page.p.locator(OPTS)).to_have_count(3)
    box.press("ArrowDown"); box.press("ArrowDown")
    target = page.p.locator(OPTS).nth(1)
    expect(target).to_have_attribute("aria-selected", "true")
    want = target.locator(".ac-n").inner_text()
    box.press("Enter")
    expect(box).to_have_value(want)
    expect(page.p.locator(LIST)).to_have_count(0)
    picked = cats["hardware"] if want == "Zephyr Hardware" else cats["beans"]
    expect(page.p.locator("#add-cat")).to_have_value(str(picked["id"]))
    amount = page.p.locator(".amount-input")
    expect(amount).to_be_focused()                                          # on to the amount
    expect(amount).to_have_value("")                                        # not a fixed bill: only a hint
    expect(amount).to_have_attribute("placeholder", "usually " + ("12.34" if picked is cats["hardware"] else "25.00"))


def test_tab_takes_the_top_one_and_fills_a_fixed_amount(page, cats):
    box = add_form(page)
    box.press_sequentially("ZEP")                                           # any case
    expect(page.p.locator(OPTS)).to_have_count(3)
    box.press("Tab")
    expect(box).to_have_value("Zephyr Coffee")                              # saved spelling
    expect(page.p.locator("#add-cat")).to_have_value(str(cats["coffee"]["id"]))
    amount = page.p.locator(".amount-input")
    expect(amount).to_have_value("12.34")                                   # same every time: filled in
    expect(amount).to_be_focused()


def test_a_typed_amount_is_never_replaced(page, cats):
    box = add_form(page)
    amount = page.p.locator(".amount-input")
    amount.fill("5.00")
    box.press_sequentially("zep"); box.press("Enter")
    expect(box).to_have_value("Zephyr Coffee")
    expect(amount).to_have_value("5.00")


def test_typing_again_drops_the_amount_hint(page, cats):
    box = add_form(page)
    box.press_sequentially("zephyr h"); box.press("Enter")
    amount = page.p.locator(".amount-input")
    expect(amount).to_have_attribute("placeholder", "usually 12.34")
    box.click(); box.press("End"); box.press_sequentially("x")
    expect(amount).to_have_attribute("placeholder", "0.00")


def test_escape_closes_and_tab_then_moves_on_untouched(page, cats):
    box = add_form(page)
    box.press_sequentially("zep")
    expect(page.p.locator(LIST)).to_have_count(1)
    box.press("Escape")
    expect(page.p.locator(LIST)).to_have_count(0)
    box.press("Tab")
    expect(box).to_have_value("zep")                                        # Tab after Esc just moves on
    expect(box).not_to_be_focused()


def test_clicking_an_option_takes_it(page, cats):
    box = add_form(page)
    box.press_sequentially("zep")
    page.p.locator(OPTS).filter(has_text="Zephyr Hardware").click()
    expect(box).to_have_value("Zephyr Hardware")
    expect(page.p.locator("#add-cat")).to_have_value(str(cats["hardware"]["id"]))
    expect(page.p.locator(LIST)).to_have_count(0)


def test_no_quick_picks_on_a_computer(page, cats):
    add_form(page)
    expect(page.p.locator(".quick-picks")).to_be_hidden()


# ------------------------------------------------------------------ Month page add row

def test_month_add_row_enter_fills_category_and_amount(page, cats):
    page.go(f"#/month/{cats['ym']}")
    box = page.p.locator("tr.add-row .ac-wrap input")
    box.press_sequentially("zep")
    expect(page.p.locator(OPTS)).to_have_count(3)
    box.press("Enter")                                                      # takes it; doesn't submit the row
    expect(box).to_have_value("Zephyr Coffee")
    expect(page.p.locator("tr.add-row select[aria-label=Category]")).to_have_value(str(cats["coffee"]["id"]))
    amt = page.p.locator("tr.add-row input[aria-label=Amount]")
    expect(amt).to_have_value("12.34")
    expect(amt).to_be_focused()


# ------------------------------------------------------------------ Add several grid

def test_add_several_tab_fills_and_moves_across(page, cats):
    page.go("#/batch")
    descs = page.p.locator('table.batch input[aria-label="Description"]')
    descs.nth(0).press_sequentially("zep")
    expect(page.p.locator(OPTS)).to_have_count(3)
    descs.nth(0).press("Tab")
    expect(descs.nth(0)).to_have_value("Zephyr Coffee")
    expect(page.p.locator('table.batch select[aria-label="Category"]').nth(0)).to_have_value(str(cats["coffee"]["id"]))
    amt0 = page.p.locator('table.batch input[aria-label="Amount"]').nth(0)
    expect(amt0).to_have_value("12.34")
    expect(amt0).to_be_focused()                                            # Tab still goes across


def test_add_several_enter_takes_then_moves_down(page, cats):
    page.go("#/batch")
    descs = page.p.locator('table.batch input[aria-label="Description"]')
    descs.nth(0).press_sequentially("zephyr cof")
    expect(page.p.locator(OPTS)).to_have_count(2)                           # Coffee and Coffee Beans
    descs.nth(0).press("Enter")                                             # first Enter takes the top one...
    expect(descs.nth(0)).to_have_value("Zephyr Coffee")
    expect(descs.nth(0)).to_be_focused()
    expect(page.p.locator(LIST)).to_have_count(0)                           # ...and Coffee Beans doesn't pop back up
    descs.nth(0).press("Enter")                                             # the next moves down, as before
    expect(descs.nth(1)).to_be_focused()
    descs.nth(1).press_sequentially("zepx")                                 # no match: Enter just moves down
    descs.nth(1).press("Enter")
    expect(descs.nth(1)).to_have_value("zepx")
    expect(descs.nth(2)).to_be_focused()


def test_add_several_list_isnt_clipped_by_the_table(page, cats):
    page.go("#/batch")
    descs = page.p.locator('table.batch input[aria-label="Description"]')
    descs.nth(4).press_sequentially("zep")                                  # a lower row, near the table's edge
    lst = page.p.locator(LIST)
    expect(lst).to_have_count(1)
    b = lst.bounding_box()
    vw = page.p.viewport_size
    assert b["y"] >= 0 and b["y"] + b["height"] <= vw["height"] and b["x"] + b["width"] <= vw["width"]
    # what's drawn at each option's middle is that option, not the table or card on top of it
    hits = page.p.evaluate("""() => [...document.querySelectorAll('ul.ac-list li.ac-opt')].map(li => {
      const r = li.getBoundingClientRect();
      return li.contains(document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)); })""")
    assert hits and all(hits), hits


def test_browser_suggestion_list_is_gone(page, cats):
    for where in ("#/add", f"#/month/{cats['ym']}", "#/batch"):
        page.go(where)
        page.p.locator(".ac-wrap input").first.wait_for()
        assert page.p.locator("datalist").count() == 0, where
        assert page.p.locator(".ac-wrap input[list]").count() == 0, where


# ------------------------------------------------------------------ phone

def test_phone_quick_picks_narrow_as_you_type(phone, cats):
    phone.go("#/add")
    chips = phone.p.locator(".quick-picks:not([hidden]) .chip")
    expect(chips.first).to_be_visible()                                     # most-used places before you type
    assert 1 <= chips.count() <= 8
    box = phone.p.locator(".field .ac-wrap input")
    box.press_sequentially("zep")
    expect(chips).to_have_count(3)                                          # narrowed to the Zephyrs
    assert all(t.startswith("Zephyr") for t in chips.all_inner_texts())
    expect(phone.p.locator(LIST)).to_have_count(0)                          # the chips stand in for the list here
    box.press_sequentially("hyr h")
    expect(chips).to_have_count(1)
    expect(chips.first).to_have_text("Zephyr Hardware")


def test_phone_tapping_a_quick_pick_fills_it_in(phone, cats):
    phone.go("#/add")
    box = phone.p.locator(".field .ac-wrap input")
    box.press_sequentially("zep")
    phone.p.locator(".quick-picks .chip", has_text="Zephyr Coffee").first.tap()
    expect(box).to_have_value("Zephyr Coffee")
    expect(phone.p.locator("#add-cat")).to_have_value(str(cats["coffee"]["id"]))
    amount = phone.p.locator(".amount-input")
    expect(amount).to_have_value("12.34")
    expect(amount).to_be_focused()


def test_phone_quick_picks_hide_for_a_move(phone, cats):
    phone.go("#/add")
    expect(phone.p.locator(".quick-picks:not([hidden]) .chip").first).to_be_visible()
    phone.p.locator(".seg button", has_text="Move money").tap()
    expect(phone.p.locator(".quick-picks")).to_be_hidden()


def test_phone_month_row_still_uses_the_list(phone, cats):
    phone.go(f"#/month/{cats['ym']}")
    box = phone.p.locator(".add-block .ac-wrap input")
    box.press_sequentially("zep")
    opt = phone.p.locator(OPTS).filter(has_text="Zephyr Hardware")
    opt.tap()
    expect(box).to_have_value("Zephyr Hardware")


def test_phone_box_stays_put_while_the_picks_narrow(phone, cats):
    """The picks sit under the box, so narrowing them never moves the box you're typing in."""
    phone.go("#/add")
    box = phone.p.locator(".field .ac-wrap input")
    expect(phone.p.locator(".quick-picks:not([hidden]) .chip").first).to_be_visible()
    y0 = box.bounding_box()["y"]
    for ch in "zephyr h":
        box.press_sequentially(ch)
        assert abs(box.bounding_box()["y"] - y0) < 1, f"box moved after typing {ch!r}"
    expect(phone.p.locator(".quick-picks:not([hidden]) .chip")).to_have_count(1)


def test_phone_list_stays_above_the_tab_bar(phone, cats):
    phone.go(f"#/month/{cats['ym']}")
    box = phone.p.locator(".add-block .ac-wrap input")
    box.scroll_into_view_if_needed()
    box.press_sequentially("zep")
    lst = phone.p.locator(LIST)
    expect(lst).to_have_count(1)
    nav_top = phone.p.locator(".nav").bounding_box()["y"]
    b = lst.bounding_box()
    assert b["y"] >= 0 and b["y"] + b["height"] <= nav_top + 0.5, (b, nav_top)


@pytest.mark.parametrize("where", ["add", "month"])
def test_typing_before_the_suggestions_load_still_shows_them(page, cats, where):
    """On a slow connection you can start typing before the list of past places arrives; it shows when it does."""
    held = []
    page.p.route("**/api/suggestions", lambda route: held.append(route))
    page.go("#/add" if where == "add" else f"#/month/{cats['ym']}")
    box = page.p.locator(".field .ac-wrap input" if where == "add" else "tr.add-row .ac-wrap input")
    box.press_sequentially("zep")
    page.p.wait_for_timeout(200)
    assert held, "the page never asked for suggestions"
    expect(page.p.locator(LIST)).to_have_count(0)                           # nothing yet: still loading
    held[0].continue_()
    expect(page.p.locator(OPTS)).to_have_count(3)                           # appears without another keystroke


def test_odd_descriptions_show_as_plain_text(page, cats):
    """A past description that looks like code is shown as text, never run; regex characters in what you type
    are just letters. (The page fixture also fails the test on any JavaScript error.)"""
    odd = 'Zz <img src=x onerror="window.__pwned=1"> & (co)*'
    page.api("POST", "/api/entries", {"ym": cats["ym"], "category_id": cats["coffee"]["id"], "kind": "spend",
                                      "amount_cents": 100, "description": odd})
    box = add_form(page)
    box.press_sequentially("zz <img")
    opt = page.p.locator(OPTS).first
    expect(opt.locator(".ac-n")).to_have_text(odd)
    assert page.p.locator("ul.ac-list img").count() == 0
    assert page.p.evaluate("window.__pwned") is None
    for q in ["(", "*", "[", "\\", ".*", "(co)*"]:
        box.fill(""); box.press_sequentially(q)
    box.fill(""); box.press_sequentially("(co)*")
    expect(page.p.locator(OPTS).first.locator(".ac-n")).to_have_text(odd)


@pytest.mark.parametrize("device", ["page", "phone"])
def test_month_add_box_keeps_focus_when_the_entries_arrive(request, cats, device):
    """The Month page redraws its list when the entries arrive, just after it opens. Someone who already tapped
    the add box and started typing keeps their place (on a phone, the keyboard would otherwise drop)."""
    pg = request.getfixturevalue(device)
    held = []
    pg.p.route("**/api/transactions?*", lambda route: held.append(route))
    pg.go(f"#/month/{cats['ym']}")
    box = pg.p.locator(".add-block .ac-wrap input" if device == "phone" else "tr.add-row .ac-wrap input")
    box.press_sequentially("zep")
    pg.p.wait_for_timeout(200)
    assert held, "the page never asked for the entries"
    held[0].continue_()
    expect(pg.p.locator(".entries-card tbody tr").first).not_to_have_text("Nothing logged yet this month.")
    expect(box).to_be_focused()
    expect(box).to_have_value("zep")
    box.press_sequentially("hyr h")                                        # carries on where it was
    expect(box).to_have_value("zephyr h")
    expect(pg.p.locator(OPTS)).to_have_count(1)


# ------------------------------------------------------------------ most-used category, everywhere

@pytest.fixture(scope="module")
def mixed(browser, server, logged_in, cats):
    """"Quokka Mix": 3x in the coffee category, then once (most recently) in hardware. "Quokka Old": 3x in a
    category that's since been retired, then once in coffee."""
    from .conftest import _page
    pg = _page(browser, server, logged_in["mike"])
    add = lambda d, cid: pg.api("POST", "/api/entries", {"ym": cats["ym"], "category_id": cid, "kind": "spend", "amount_cents": 700, "description": d})
    for cid in [cats["coffee"]["id"]] * 3 + [cats["hardware"]["id"]]:
        add("Quokka Mix", cid)
    old = pg.api("POST", "/api/categories", {"name": "Quokka Retired"})["id"]
    for cid in [old] * 3 + [cats["coffee"]["id"]]:
        add("Quokka Old", cid)
    pg.api("PATCH", f"/api/categories/{old}", {"archived": True})
    pg.ctx.close()
    return {"old": old}


def test_list_names_the_most_used_category_and_the_count(page, cats, mixed):
    box = add_form(page)
    box.press_sequentially("quokka m")
    expect(page.p.locator(OPTS).first.locator(".ac-c")).to_have_text(f"4 entries · 3 in {cats['coffee']['name']}")


def test_add_screen_fills_the_most_used_not_the_latest(page, cats, mixed):
    box = add_form(page)
    box.press_sequentially("quokka m"); box.press("Enter")
    expect(page.p.locator("#add-cat")).to_have_value(str(cats["coffee"]["id"]))
    page.go("#/add"); box = page.p.locator(".field .ac-wrap input"); box.fill("Quokka Mix")   # typed in full, no list
    expect(page.p.locator("#add-cat")).to_have_value(str(cats["coffee"]["id"]))


def test_month_row_fills_the_most_used(page, cats, mixed):
    page.go(f"#/month/{cats['ym']}")
    box = page.p.locator("tr.add-row .ac-wrap input")
    box.press_sequentially("quokka m"); box.press("Enter")
    expect(page.p.locator("tr.add-row select[aria-label=Category]")).to_have_value(str(cats["coffee"]["id"]))


def test_add_several_fills_the_most_used(page, cats, mixed):
    page.go("#/batch")
    descs = page.p.locator('table.batch input[aria-label="Description"]')
    descs.nth(0).press_sequentially("quokka m"); descs.nth(0).press("Tab")
    expect(page.p.locator('table.batch select[aria-label="Category"]').nth(0)).to_have_value(str(cats["coffee"]["id"]))
    descs.nth(1).fill("quokka mix")                                         # typed in full, any case
    expect(page.p.locator('table.batch select[aria-label="Category"]').nth(1)).to_have_value(str(cats["coffee"]["id"]))


def test_retired_most_used_falls_back_to_a_live_category(page, cats, mixed):
    """The most-used category was retired: it isn't offered in the category box, so the list and the box both
    use the latest category still in use instead of claiming one you can't pick."""
    box = add_form(page)
    box.press_sequentially("quokka o")
    line = page.p.locator(OPTS).first.locator(".ac-c")
    expect(line).to_have_text(f"4 entries · {cats['coffee']['name']}")
    assert "Quokka Retired" not in line.inner_text()
    box.press("Enter")
    expect(page.p.locator("#add-cat")).to_have_value(str(cats["coffee"]["id"]))
    page.go("#/batch")
    d0 = page.p.locator('table.batch input[aria-label="Description"]').nth(0)
    d0.press_sequentially("quokka o"); d0.press("Tab")
    expect(page.p.locator('table.batch select[aria-label="Category"]').nth(0)).to_have_value(str(cats["coffee"]["id"]))
