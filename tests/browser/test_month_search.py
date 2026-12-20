"""The Month page's find box: names, notes and amounts ("913" finds every $913.xx)."""
import pytest
from playwright.sync_api import expect

FIND = 'input[aria-label="Find in this month"]'
TAG = "findtest"   # every entry made here has this in its name, so demo entries never get in the way


@pytest.fixture(scope="module")
def ym(browser, server, logged_in):
    """Add a few entries with amounts no demo entry has, once for this file."""
    from .conftest import _page
    pg = _page(browser, server, logged_in["mike"])
    state = pg.api("GET", "/api/state")
    ym = max(m["ym"] for m in state["months"] if m["status"] == "open")
    cat = next(c["id"] for c in state["categories"] if not c.get("archived"))
    for kind, cents, desc in [("spend", 91351, "coffee"), ("spend", 91374, "lunch"), ("add", 91320, "refund"),
                              ("spend", 9135, "small"), ("spend", 1200, "store 913")]:
        pg.api("POST", "/api/entries", {"ym": ym, "category_id": cat, "kind": kind, "amount_cents": cents,
                                        "description": f"{TAG} {desc}"})
    pg.ctx.close()
    return ym


def shown(page, q):
    page.p.fill(FIND, q)
    page.p.wait_for_timeout(250)
    return sorted(t.split(TAG + " ")[1].split()[0] for t in page.p.locator("tr.entry").all_inner_texts() if TAG in t)


@pytest.mark.parametrize("q, want", [
    ("913", ["coffee", "lunch", "refund", "store"]),   # every $913.xx, plus the name with 913 in it
    ("913.5", ["coffee"]),
    ("913.74", ["lunch"]),
    ("$913.74", ["lunch"]),
    ("-913.20", ["refund"]),                            # a minus sign is ignored: refunds are found too
    ("91.35", ["small"]),
    ("findtest lunch", ["lunch"]),
    ("zzz-no-such", []),
])
def test_find_box(page, ym, q, want):
    page.go(f"#/month/{ym}")
    expect(page.p.locator(FIND)).to_have_attribute("placeholder", "Find a name, note or amount")
    assert shown(page, q) == want


def test_search_every_month_finds_amounts(page, ym):
    page.go("#/search/913.74")
    expect(page.p.locator("body")).to_contain_text(f"{TAG} lunch")
    expect(page.p.locator("body")).not_to_contain_text(f"{TAG} coffee")
