"""The Bank's help card is a one-line <details> disclosure with original wording.

It starts open only for a household with no entries yet, a close is remembered on the device, the
summary has an accessible name and works from the keyboard, and the carry-forward rule is stated
in the Bank caption and tooltips."""
import json

from playwright.sync_api import expect

CARD = "details.intro"
SUMMARY = "details.intro > summary"
CARRY = "Overspending carries forward: a balance below $0 stays until you move money in."


def bank(pg):
    pg.go("#/bank")
    pg.p.locator(SUMMARY).wait_for()


def pretend_no_entries(pg):
    """The demo household has entries. Rewrite /api/state so the app sees a brand-new household."""
    def handle(route):
        r = route.fetch()
        body = r.json()
        if isinstance(body.get("summary"), dict):
            body["summary"]["has_entries"] = False
        route.fulfill(response=r, body=json.dumps(body))
    pg.p.route("**/api/state*", handle)


def test_summary_is_a_named_disclosure(page):
    bank(page)
    s = page.p.locator(SUMMARY)
    expect(s).to_have_text("New here? How Banktab works7 short steps")
    # Ask Chromium's accessibility tree directly: <summary> is a disclosure control with an expanded state,
    # and its name is the text alone (the decorative arrow is left out).
    cdp = page.ctx.new_cdp_session(page.p)
    node = cdp.send("DOM.getDocument")["root"]["nodeId"]
    sid = cdp.send("DOM.querySelector", {"nodeId": node, "selector": SUMMARY})["nodeId"]
    ax = cdp.send("Accessibility.getPartialAXTree", {"nodeId": sid, "fetchRelatives": False})["nodes"][0]
    assert ax["role"]["value"] == "DisclosureTriangle", ax["role"]
    assert ax["name"]["value"] == "New here? How Banktab works 7 short steps", ax["name"]
    props = {p["name"]: p["value"]["value"] for p in ax.get("properties", [])}
    assert props.get("expanded") is False, props
    expect(page.p.locator(f"{CARD} ol.intro-list li")).to_have_count(7)


def test_closed_when_the_household_has_entries(page):
    bank(page)
    expect(page.p.locator(CARD)).not_to_have_attribute("open", "")
    expect(page.p.locator(f"{CARD} ol")).to_be_hidden()


def test_open_for_a_new_household_and_a_close_is_remembered(page):
    pretend_no_entries(page)
    bank(page)
    expect(page.p.locator(CARD)).to_have_attribute("open", "")
    expect(page.p.locator(f"{CARD} li").first).to_have_text(
        "Split your income into categories. Each month, every category gets an amount (Settings → Categories).")
    page.p.locator(SUMMARY).click()
    expect(page.p.locator(CARD)).not_to_have_attribute("open", "")
    assert page.p.evaluate("localStorage.getItem('banktab.introDone')") == "1"
    page.p.reload()
    page.p.locator(SUMMARY).wait_for()
    expect(page.p.locator(CARD)).not_to_have_attribute("open", "")


def test_enter_and_space_toggle_it(page):
    bank(page)
    s = page.p.locator(SUMMARY)
    s.focus()
    page.p.keyboard.press("Enter")
    expect(page.p.locator(CARD)).to_have_attribute("open", "")
    page.p.keyboard.press("Space")
    expect(page.p.locator(CARD)).not_to_have_attribute("open", "")
    # The focus ring is visible, not just the browser default being suppressed.
    s.focus()
    page.p.keyboard.press("Shift+Tab")
    page.p.keyboard.press("Tab")
    style = s.evaluate("e => getComputedStyle(e).outlineStyle + ' ' + getComputedStyle(e).outlineWidth")
    assert style.startswith("solid") and not style.endswith(" 0px"), style


def test_wording_is_original_and_includes_the_new_steps(page):
    bank(page)
    text = page.p.locator(CARD).text_content()
    assert "Give every dollar a job" not in text
    assert "Plan for costs that don't come monthly." in text


def test_carry_forward_rule_in_caption_and_tooltips(page):
    bank(page)
    expect(page.p.locator("main p.small.faint").filter(has_text="The big number")).to_contain_text(CARRY)
    assert CARRY in page.p.locator(".bank-total .num").get_attribute("title")


def test_fits_at_320_open_and_closed(browser, server, logged_in):
    from tests.browser.conftest import _page
    pg = _page(browser, server, logged_in["mike"], viewport={"width": 320, "height": 640})
    try:
        bank(pg)
        for _ in range(2):
            over = pg.p.evaluate("""() => {
              const c = document.querySelector('details.intro'), r = c.getBoundingClientRect();
              const bad = [...c.querySelectorAll('*')].filter(e => { const b = e.getBoundingClientRect();
                return b.width && (b.right > r.right + 0.5 || b.left < r.left - 0.5); }).length;
              return { bad, page: document.documentElement.scrollWidth > innerWidth };
            }""")
            assert over == {"bad": 0, "page": False}, over
            pg.p.locator(SUMMARY).click()
        assert pg.errors == []
    finally:
        pg.ctx.close()


def test_arrow_and_title_share_the_first_line_at_320(browser, server, logged_in):
    """With flex-wrap the whole title dropped below the arrow at 320, leaving "▸" alone on a line
    and the closed card 130 px tall. The title must start on the arrow's line, and the closed card stays short."""
    from tests.browser.conftest import _page
    for width in (320, 360, 390):
        pg = _page(browser, server, logged_in["mike"], viewport={"width": width, "height": 640})
        try:
            bank(pg)
            g = pg.p.evaluate("""() => {
              const s = document.querySelector('details.intro > summary'), t = s.querySelector('strong');
              const a = getComputedStyle(s, '::before');
              return { sTop: s.getBoundingClientRect().top, tTop: t.getClientRects()[0].top,
                       arrowAbs: a.position === 'absolute',
                       card: document.querySelector('details.intro').getBoundingClientRect().height };
            }""")
            assert abs(g["tTop"] - g["sTop"]) < 2, (width, g)
            assert g["arrowAbs"], g
            assert g["card"] < 100, (width, g)
        finally:
            pg.ctx.close()
