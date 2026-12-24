"""Reports → Top places: shopping grouped by place, ranked by money or by how often, each with its count, the
category it mostly goes to and the usual amount; bills and saving left out. Tapping a place opens just its
entries for the same period, with the same counts."""
import re

import pytest
from playwright.sync_api import expect

CARD = ".card:has(.places)"


@pytest.fixture(scope="module")
def shop(browser, server, logged_in):
    """"Wombat Mart" 3x ($10, $20, $60) in an everyday category; "Wombat Loan" $9,000 in a bill category (never
    listed); "Wombat Cafe" 4x small, so it leads "Most often" over the Mart but not "Most spent"."""
    from .conftest import _page
    pg = _page(browser, server, logged_in["mike"])
    state = pg.api("GET", "/api/state")
    ym = max(m["ym"] for m in state["months"] if m["status"] == "open")
    live = [c for c in state["categories"] if not c.get("archived") and not c.get("is_investment")]
    everyday = next(c for c in live if c.get("track") == "spending")
    bill = next((c for c in live if c.get("track") == "bill"), None)
    if bill is None:
        bill = pg.api("POST", "/api/categories", {"name": "Wombat Bills"})
        pg.api("PATCH", f"/api/categories/{bill['id']}", {"track": "bill"})
    add = lambda d, c, cid: pg.api("POST", "/api/entries", {"ym": ym, "category_id": cid, "kind": "spend", "amount_cents": c, "description": d})
    for c in (1000, 2000, 6000):
        add("Wombat Mart", c, everyday["id"])
    add("Wombat Loan", 900000, bill["id"])
    for _ in range(40):                       # often enough to lead "Most often" in the demo year
        add("Wombat Cafe", 150, everyday["id"])
    pg.ctx.close()
    return {"ym": ym, "year": ym[:4], "everyday": everyday}


def open_year(page, shop):
    page.go(f"#/reports?by=year&p={shop['year']}")
    card = page.p.locator(CARD)
    card.wait_for()
    return card


def row(card, name):
    return card.locator("a.place").filter(has=card.page.locator(".place-n", has_text=re.compile(f"^{re.escape(name)}$")))


def test_card_shows_places_with_count_category_and_usual(page, shop):
    page.p.add_init_script("localStorage.setItem('banktab.placesSort', 'spent')")
    card = open_year(page, shop)
    card.locator("button", has_text=re.compile(r"^Show all")).click()
    mart = row(card, "Wombat Mart")
    expect(mart.locator(".place-top .num")).to_have_text("$90.00")
    expect(mart.locator(".place-sub")).to_have_text(f"3 entries · all in {shop['everyday']['name']} · usually $20.00")
    expect(row(card, "Wombat Loan")).to_have_count(0)                      # a bill, not shopping


def test_most_often_reranks_and_is_remembered(page, shop):
    page.p.add_init_script("if (!sessionStorage.getItem('ps')) { sessionStorage.setItem('ps', '1'); localStorage.removeItem('banktab.placesSort'); }")
    card = open_year(page, shop)
    expect(card.locator("button.chip.on")).to_have_text("Most often")        # opens on how often
    card.locator("button.chip", has_text="Most spent").click()
    nums = card.locator("a.place .place-top .num").all_inner_texts()
    cents = [int(re.sub(r"[^\d]", "", t)) for t in nums]
    assert cents == sorted(cents, reverse=True), nums
    card.locator("button.chip", has_text="Most often").click()
    expect(card.locator("a.place").first.locator(".place-n")).to_have_text("Wombat Cafe")
    expect(card.locator("a.place").first.locator(".place-top .num")).to_have_text("40 entries")
    counts = [int(t.split()[0]) for t in card.locator("a.place .place-top .num").all_inner_texts()]
    assert counts == sorted(counts, reverse=True), counts
    page.p.reload()                                                         # the choice sticks (this device)
    expect(page.p.locator(CARD).locator("button.chip.on")).to_have_text("Most often")


def test_show_all_and_back_to_ten(page, shop):
    card = open_year(page, shop)
    btn = card.locator("button", has_text=re.compile(r"^Show all \d+$"))
    total = int(btn.inner_text().split()[-1])
    expect(card.locator("a.place")).to_have_count(10)
    btn.click()
    expect(card.locator("a.place")).to_have_count(total)
    expect(card.locator(".section-title .faint")).to_have_text(f"{total} places")
    card.locator("button", has_text="Show the top 10").click()
    expect(card.locator("a.place")).to_have_count(10)


def test_tapping_a_place_lists_exactly_its_entries(page, shop):
    card = open_year(page, shop)
    card.locator("button", has_text=re.compile(r"^Show all")).click()
    row(card, "Wombat Mart").click()
    expect(page.p).to_have_url(re.compile(r"#/place\?d=Wombat%20Mart&by=year&p=\d{4}$"))
    expect(page.p.locator("h1")).to_have_text("Wombat Mart")
    expect(page.p.locator("p.muted.small")).to_have_text("3 entries · $90.00 spent · usually $20.00")
    expect(page.p.locator(".tx-list > *")).to_have_count(3)
    page.p.locator("header.top a.icon-btn[aria-label=Back]").click()        # back to the same report
    expect(page.p).to_have_url(re.compile(rf"#/reports\?by=year&p={shop['year']}$"))
    expect(page.p.locator(CARD)).to_be_visible()


def test_every_row_matches_its_own_page(page, shop):
    """The card and the place page use one rule, so each row's count and total are what its page lists."""
    page.p.add_init_script("localStorage.setItem('banktab.placesSort', 'spent')")
    card = open_year(page, shop)
    for a in card.locator("a.place").all()[:5]:
        name, money = a.locator(".place-n").inner_text(), a.locator(".place-top .num").inner_text()
        n = int(a.locator(".place-sub").inner_text().split()[0])
        href = a.get_attribute("href")
        page.go(href)
        expect(page.p.locator("h1")).to_have_text(name)
        expect(page.p.locator("p.muted.small")).to_contain_text(f"{n} {'entry' if n == 1 else 'entries'} · {money} spent")
        page.go(f"#/reports?by=year&p={shop['year']}"); card = page.p.locator(CARD); card.wait_for()


def test_phone_card_fits(phone, shop):
    phone.go(f"#/reports?by=year&p={shop['year']}")
    card = phone.p.locator(CARD)
    card.wait_for()
    assert phone.p.evaluate("document.documentElement.scrollWidth <= innerWidth"), "page scrolls sideways"
    b = card.bounding_box()
    assert b["x"] >= 0 and b["x"] + b["width"] <= 390


def test_odd_place_names_and_bad_links(page, shop):
    """A name that looks like code is shown as text; a place link with no name goes back to Reports."""
    odd = '<img src=x onerror="window.__pwned=1">'
    page.api("POST", "/api/entries", {"ym": shop["ym"], "category_id": shop["everyday"]["id"], "kind": "spend", "amount_cents": 500, "description": odd})
    page.go(f"#/place?d={odd}&by=year&p={shop['year']}")
    expect(page.p.locator("h1")).to_have_text(odd)
    expect(page.p.locator(".tx-list > *")).to_have_count(1)
    assert page.p.evaluate("window.__pwned") is None
    page.go("#/place?d=&by=year&p=" + shop["year"])
    expect(page.p).to_have_url(re.compile(r"#/reports\?by=year&p=\d{4}$"))
    page.go("#/place?d=Wombat%20Mart&by=nonsense&p=2099-99")                # junk period: falls back, no error
    expect(page.p.locator("h1")).to_have_text("Wombat Mart")
