"""No screen scrolls sideways, whatever the text or the screen size (WCAG 1.4.10 Reflow)."""
from pathlib import Path
import pytest

from .conftest import _page

LONG = "Very long description " * 9                       # ~200 characters, the most the server accepts
HOSTILE = [LONG, "اشتريت قهوة وحلوى من المتجر الكبير " * 5, "这是一个非常长的描述没有空格" * 14,
           "😀" * 90, "zero​width​joiner" * 25, "W" * 200]
HOSTILE = [t[:200] for t in HOSTILE]
GROUP = "G" * 40
LONG_CAT = "C" * 60
SIZES = {"320": (320, 640), "390": (390, 844), "640": (640, 900), "768": (768, 1024), "1280": (1280, 800),
         "2560": (2560, 1300), "landscape": (844, 390)}
ROUTES = ["#/", "#/bank", "#/month/{ym}", "#/add", "#/batch", "#/reports", "#/cards", "#/settings",
          "#/settings/account", "#/settings/categories", "#/statement", "#/networth", "#/trackers",
          "#/search/Very", "#/fund", "#/cat/{cat}/{ym}", "#/cat/{long_cat}/{ym}"]


@pytest.fixture(scope="module")
def seeded(browser, server, logged_in):
    """Entries and a category with hostile text, added once for this file."""
    pg = _page(browser, server, logged_in["mike"])
    st = pg.api("GET", "/api/state")
    ym = max(m["ym"] for m in st["months"] if m["status"] == "open")
    cat = next(c["id"] for c in st["categories"] if not c.get("archived"))
    # The first text is repeated so it ranks among the most-used places, which is what the Add page's chips show.
    for i, text in enumerate([HOSTILE[0]] * 25 + HOSTILE):
        pg.api("POST", "/api/entries", {"ym": ym, "category_id": cat, "kind": "spend",
                                        "amount_cents": 1234 + i, "description": text})
    # The longest names the API allows: 60 characters with no space to break on, in a 40-character group.
    # pg.api raises on any non-2xx, so a refused seed fails this file loudly instead of testing nothing.
    long_cat = pg.api("POST", "/api/categories", {"name": LONG_CAT, "grp": GROUP, "default_budget_cents": 500000})["id"]
    pg.api("POST", "/api/entries", {"ym": ym, "category_id": long_cat, "kind": "spend",
                                    "amount_cents": 994999, "description": "Long name test"})
    for i in range(55):   # a household with many categories: long lists, long group sections
        pg.api("POST", "/api/categories", {"name": f"Extra {i:02d} " + "é" * 20, "grp": GROUP if i % 2 else None})
    st = pg.api("GET", "/api/state")
    names = {c["name"]: c for c in st["categories"]}
    assert names[LONG_CAT]["grp"] == GROUP and len([c for c in st["categories"] if not c.get("archived")]) >= 56
    pg.ctx.close()
    return ym, cat, long_cat


@pytest.mark.parametrize("size", SIZES)
def test_no_sideways_scroll(browser, server, logged_in, seeded, size):
    ym, cat, long_cat = seeded
    w, h = SIZES[size]
    for theme in ("bank", "paper"):
        pg = _page(browser, server, logged_in["mike"], viewport={"width": w, "height": h})  # not is_mobile: mobile emulation zooms out to fit wide pages and hides the overflow
        bad = []
        for r in ROUTES:
            pg.go(r.format(ym=ym, cat=cat, long_cat=long_cat))
            pg.p.wait_for_timeout(400)
            pg.p.evaluate(f"document.documentElement.setAttribute('data-theme','{theme}')")  # CSS only reads the attribute
            pg.p.wait_for_timeout(100)
            sw, iw, off = pg.p.evaluate("""() => { const vw = innerWidth;
              const clipped = (e) => { for (let a = e.parentElement; a && a !== document.body; a = a.parentElement) { if (getComputedStyle(a).overflowX !== 'visible') return true; } return false; };
              const off = [...document.querySelectorAll('body *')].filter((e) => !clipped(e) && (e.getBoundingClientRect().right > vw + 0.5 || e.scrollWidth > e.clientWidth + 1) && !e.querySelector(':scope > *:not(svg)'))
                .slice(0, 4).map((e) => `${e.tagName}.${e.getAttribute('class') || ''} in ${e.parentElement.tagName}.${e.parentElement.getAttribute('class') || ''}: ${(e.textContent || '').slice(0, 24)}`);
              return [document.documentElement.scrollWidth, vw, off]; }""")
            if sw > iw:
                bad.append(f"{r}: {sw}>{iw} {off}")
        errors = list(pg.errors)
        pg.ctx.close()
        assert bad == [], f"{theme} {size}: {bad}"
        assert errors == []


def test_month_bank_visible_on_phone(phone, seeded):
    """At 390 px the Bank number sits under each category name ("Bank $1,234"): label and value are on screen."""
    ym, _, _ = seeded
    phone.go(f"#/month/{ym}")
    phone.p.wait_for_selector("table.month-quick")
    res = phone.p.evaluate("""() => { const vw = innerWidth, rows = [...document.querySelectorAll('table.month-quick tbody tr:not(.grp)')];
      const inView = (e) => { const r = e.getBoundingClientRect(); return r.width > 0 && r.left >= 0 && r.right <= vw; };
      return { n: rows.length, ok: rows.every((r) => { const b = r.querySelector('.bk-stack'); return b && b.textContent.startsWith('Bank ') && b.textContent.includes('$') && inView(b); }),
               cols: [...document.querySelectorAll('table.month-quick thead th')].filter((th) => th.getBoundingClientRect().width > 0 && !inView(th)).length } }""")
    assert res["n"] > 3 and res["ok"] and res["cols"] == 0, res


def test_long_text_is_cut_and_keeps_full_name(phone, seeded):
    """A quick-pick chip is cut with an ellipsis inside the screen, and its title keeps the full text."""
    phone.go("#/add")
    phone.p.wait_for_selector(".quick-picks .chip")
    chips = phone.p.locator(".quick-picks .chip").all()
    assert any(len(c.inner_text()) > 100 for c in chips), "the seeded long description should be a quick pick"
    for c in chips:
        assert c.get_attribute("title") == c.inner_text().strip()
    assert phone.p.evaluate("document.documentElement.scrollWidth <= innerWidth")


TONES_JS = """(sel) => {
  const rgb = (s) => { const m = s.match(/[\\d.]+/g).map(Number); return s.startsWith('color(') ? m.slice(0, 3).map((v) => v * 255) : m.slice(0, 3); };
  const alpha = (s) => { if (s === 'transparent') return 0; const m = s.match(/[\\d.]+/g).map(Number); return s.startsWith('color(') ? (m[3] ?? 1) : (m[3] ?? 1); };
  const lum = (c) => { const [r, g, b] = c.map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const bg = (e) => { for (let a = e; a; a = a.parentElement) { const c = getComputedStyle(a).backgroundColor; if (alpha(c) >= 1) return rgb(c); } return [255, 255, 255]; };
  const out = {};
  for (const tone of ['gold', 'amber', 'slate']) {
    out[tone] = [...document.querySelectorAll(`${sel}.${tone}, ${sel} .num.${tone}`)].filter((e) => e.getBoundingClientRect().width > 0).map((e) => {
      const fg = rgb(getComputedStyle(e).color), b = bg(e), [l1, l2] = [lum(fg), lum(b)].sort((x, y) => y - x);
      return { color: getComputedStyle(e).color, bg: b.map(Math.round).join(','), size: parseFloat(getComputedStyle(e).fontSize), ratio: (l1 + 0.05) / (l2 + 0.05) }; });
  }
  return out; }"""


@pytest.mark.parametrize("theme", ["bank", "paper"])
def test_phone_month_keeps_bank_tones(browser, server, logged_in, seeded, theme):
    """The phone's "Bank $x" line uses the same gold / amber / slate as the wide Bank column, so the legend stays true,
    and each tone still reads at AA (4.5:1) at its 12 px size."""
    ym = seeded[0]
    seen = {}
    for w, h, sel in ((1280, 800, "table.month-quick .bk-col"), (390, 844, "table.month-quick .bk-stack")):
        pg = _page(browser, server, logged_in["mike"], viewport={"width": w, "height": h})
        pg.go(f"#/month/{ym}")
        pg.p.wait_for_selector("table.month-quick")
        pg.p.evaluate(f"document.documentElement.setAttribute('data-theme','{theme}')")
        pg.p.wait_for_timeout(100)
        seen[w] = pg.p.evaluate(TONES_JS, sel)
        pg.ctx.close()
    wide, phone = seen[1280], seen[390]
    assert phone["gold"] and phone["slate"] or phone["amber"], phone   # the demo month shows at least two tones
    for tone in ("gold", "amber", "slate"):
        assert len(phone[tone]) == len(wide[tone]), (tone, wide[tone], phone[tone])
        assert {x["color"] for x in phone[tone]} <= {x["color"] for x in wide[tone]}, (tone, wide[tone], phone[tone])
    low = [(tone, x) for tone in phone for x in phone[tone] + wide[tone] if x["ratio"] < 4.5]
    assert low == [], low


def test_long_group_is_cut_with_its_full_name_kept(phone, seeded):
    """A 40-character group is one line with an ellipsis on the Bank page, and the full name is its tooltip."""
    phone.go("#/bank")
    phone.p.wait_for_selector(".g-name")
    res = phone.p.evaluate(f"""() => [...document.querySelectorAll('.g-name')].filter((e) => e.textContent === '{GROUP}' && e.getBoundingClientRect().width > 0)
      .map((e) => ({{ cut: e.scrollWidth > e.clientWidth, title: e.title, ell: getComputedStyle(e).textOverflow, inView: e.getBoundingClientRect().right <= innerWidth }}))""")
    assert res and all(r["cut"] and r["title"] == GROUP and r["ell"] == "ellipsis" and r["inView"] for r in res), res


ROW_JS = """(sel) => { const row = document.querySelector(sel); if (!row) return null;
  const r = row.getBoundingClientRect(), bs = [...row.querySelectorAll('button')], box = bs.map((b) => b.getBoundingClientRect());
  const on = row.querySelector('.on'), o = on && on.getBoundingClientRect();
  return { n: bs.length,
    clipped: bs.filter((b) => b.scrollWidth > b.clientWidth + 1).map((b) => b.textContent),
    overlap: box.slice(1).filter((b, i) => b.left < box[i].right - 0.5).length,
    onInView: !!o && o.left >= r.left - 0.5 && o.right <= r.right + 0.5,
    fades: ['more-l', 'more-r'].filter((c) => row.classList.contains(c)),
    scrolls: row.scrollWidth > row.clientWidth, page: document.documentElement.scrollWidth <= innerWidth }; }"""


@pytest.mark.parametrize("w", [320, 390])
@pytest.mark.parametrize("route,sel", [("#/settings?tab=categories", ".seg.tabs"), ("#/settings?tab=household", ".seg.tabs"),
                                       ("#/settings?tab=account", ".seg.tabs"), ("#/networth", ".seg.nw-who")])
def test_phone_tab_rows_scroll_instead_of_squeezing(browser, server, logged_in, w, route, sel):
    """Settings' seven tabs and the net worth picker don't fit a phone. Each label keeps its full width (none cut or
    drawn over its neighbour), the row scrolls inside itself, the open tab is in view, and a fade marks the side with more."""
    pg = _page(browser, server, logged_in["mike"], viewport={"width": w, "height": 844})
    pg.go(route)
    pg.p.wait_for_selector(sel + " button.on")
    pg.p.wait_for_timeout(150)
    res = pg.p.evaluate(ROW_JS, sel)
    errors = list(pg.errors)
    pg.ctx.close()
    assert res and res["n"] >= 3, res
    assert res["clipped"] == [] and res["overlap"] == 0 and res["onInView"] and res["page"], res
    if res["scrolls"]:
        assert res["fades"], res
    if route.endswith("categories") and res["scrolls"]:
        assert res["fades"] == ["more-r"], res   # first tab: nothing hidden to the left
    if route.endswith("account") and res["scrolls"]:
        assert res["fades"] == ["more-l"], res   # last tab: nothing hidden to the right
    assert errors == []


CHECKS_JS = (Path(__file__).parent / "layout_checks.js").read_text(encoding="utf-8")


@pytest.mark.parametrize("w", [320, 390])
def test_no_control_is_squeezed_on_a_phone(browser, server, logged_in, seeded, w):
    """The page fitting the screen isn't enough: an earlier change made it fit by letting the Settings tabs shrink until their labels
    drew over each other, and every other test passed. On every screen, no button, tab or chip is cut (unless it ends
    in an ellipsis and keeps its full text as a tooltip) and no two neighbours overlap. tools/shots.py uses the same check."""
    ym, cat, long_cat = seeded
    routes = ROUTES + [f"#/settings?tab={t}" for t in ("bills", "income", "import", "household", "appearance")]
    bad = []
    for theme in ("bank", "paper"):
        pg = _page(browser, server, logged_in["mike"], viewport={"width": w, "height": 844})
        for r in routes:
            pg.go(r.format(ym=ym, cat=cat, long_cat=long_cat))
            pg.p.wait_for_timeout(400)
            pg.p.evaluate(f"document.documentElement.setAttribute('data-theme','{theme}')")
            pg.p.wait_for_timeout(100)
            bad += [f"{theme} {r}: {x}" for x in pg.p.evaluate(CHECKS_JS)]
        errors = list(pg.errors)
        pg.ctx.close()
        assert errors == []
    assert bad == [], "\n".join(bad)


BIG = 123456789   # $1,234,567.89: a bank and a group tab far bigger than the demo's


@pytest.fixture(scope="module")
def big_amount(browser, server, logged_in, seeded):
    """A category holding $1,234,567.89, so a slot and the group tab that holds it show a 13-character amount."""
    ym = seeded[0]
    pg = _page(browser, server, logged_in["mike"])
    cat = pg.api("POST", "/api/categories", {"name": "Big 💰 نقود 大", "grp": None})["id"]
    pg.api("POST", "/api/entries", {"ym": ym, "category_id": cat, "kind": "add", "amount_cents": BIG,
                                    "description": "Inheritance ‏test​"})
    pg.ctx.close()
    return cat


@pytest.mark.parametrize("w", [320, 390, 768, 1280, 2560])
def test_cards_tabs_and_big_amounts_fit_at_every_width(browser, server, logged_in, seeded, big_amount, w):
    """The Cards tabs cut "Wrong card" even at 1280 (four equal columns in a 420px cap), and the Bank's
    group tabs and slots cut their amounts at 320 in fonts a little wider than Windows'. At every width the
    tabs keep their full labels, and a $1,234,567.89 slot shows every digit (it may wrap at a comma)."""
    ym = seeded[0]
    pg = _page(browser, server, logged_in["mike"], viewport={"width": w, "height": 900})
    bad = []
    for r in ["#/cards?tab=wrong", "#/cards?tab=spend", "#/cards?tab=import", "#/cards?tab=cards", "#/bank",
              f"#/month/{ym}", "#/networth", "#/reports", "#/batch"]:
        pg.go(r)
        pg.p.wait_for_timeout(400)
        bad += [f"{r}: {x}" for x in pg.p.evaluate(CHECKS_JS)]
        if r == "#/bank":
            amt = pg.p.locator(".slot-amt", has_text="$1,234,567.89")
            assert amt.count() == 1, "the big slot is on the Bank page"
            assert amt.evaluate("e => e.scrollWidth <= e.clientWidth + 1"), "no digit of the big amount is hidden"
            tile = pg.p.locator(f".slot[data-cat='{big_amount}']")
            assert "$1,234,567.89" in tile.get_attribute("aria-label"), "a screen reader hears the whole amount"
            tabs = pg.p.locator(".btab")
            for i in range(tabs.count()):   # every tab's amount is whole, even when the rail has to scroll
                assert tabs.nth(i).evaluate("e => e.scrollWidth <= e.clientWidth + 1"), tabs.nth(i).inner_text()
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == []
    assert bad == [], "\n".join(bad)


PASTED_REF = "REF" + "X9" * 98 + "Z"   # 200 characters, no spaces: the longest description the API accepts


@pytest.fixture(scope="module")
def pasted_ref(browser, server, logged_in, seeded, big_amount):
    """An entry whose description is a pasted 200-character reference and whose notes are a long URL."""
    pg = _page(browser, server, logged_in["mike"])
    pg.api("POST", "/api/entries", {"ym": seeded[0], "category_id": big_amount, "kind": "spend", "amount_cents": 1234,
                                    "description": PASTED_REF, "notes": "https://example.com/" + "a" * 150})
    pg.ctx.close()


@pytest.fixture(scope="module")
def huge_group(browser, server, logged_in, seeded):
    """A group budgeted $2,469,135.78 a month and $99,999,999.99 in savings, the largest the API takes.
    The Emergency fund page then shows 15- and 16-character amounts, three to a row on a phone."""
    pg = _page(browser, server, logged_in["mike"])
    ym = pg.api("GET", "/api/state")["summary"]["ym"]   # the fund page reads the current month's budgets
    for name in ["Huge A", "Huge B"]:
        cat = pg.api("POST", "/api/categories", {"name": name, "grp": "Huge budgets"})["id"]
        pg.api("PUT", f"/api/months/{ym}/budgets/{cat}", {"amount_cents": BIG})
    pg.api("PATCH", "/api/household/fund", {"fund_cents": 9_999_999_999})
    pg.ctx.close()


# Every figure on the fund page shows whole, scenario figures never sit on each other, and the group table
# fits its card instead of scrolling (QA saw "$7,424,399.0" over "$14,848,798.02" and "$3,518." at 320).
FUND_JS = """() => {
  const bad = [], doc = document.documentElement;
  if (doc.scrollWidth > innerWidth + 1) bad.push(`page scrolls sideways: ${doc.scrollWidth}px on ${innerWidth}px`);
  for (const e of document.querySelectorAll(".fund-card .num, .fund-scen td, .fund-grp td, .fund-grp th")) {
    if (!e.getClientRects().length) continue;   // the Share and 12 months columns are hidden on phones
    if (e.scrollWidth > e.clientWidth + 1) bad.push(`cut: ${e.className} "${e.textContent}" ${e.scrollWidth}/${e.clientWidth}px`);
    const card = e.closest(".card").getBoundingClientRect(), r = e.getBoundingClientRect();
    if (r.right > card.right + 1 || r.left < card.left - 1) bad.push(`past the card: "${e.textContent}"`);
  }
  for (const w of document.querySelectorAll(".scroll-x"))
    if (w.scrollWidth > w.clientWidth + 1) bad.push(`group table scrolls: ${w.scrollWidth}px in ${w.clientWidth}px`);
  for (const tr of document.querySelectorAll(".fund-scen tbody tr")) {
    const b = [...tr.children].map((c) => { const r = c.getBoundingClientRect(), g = document.createRange();
      g.selectNodeContents(c); const t = g.getBoundingClientRect(); return { l: t.left, r: t.right, t: r.top, b: r.bottom }; });
    for (let i = 0; i < b.length; i++) for (let j = i + 1; j < b.length; j++) {
      const w = Math.min(b[i].r, b[j].r) - Math.max(b[i].l, b[j].l), h = Math.min(b[i].b, b[j].b) - Math.max(b[i].t, b[j].t);
      if (w > 1 && h > 1) bad.push(`overlap: "${tr.children[i].textContent}" and "${tr.children[j].textContent}"`);
    }
  }
  return bad;
}"""


@pytest.mark.parametrize("w", [320, 390, 768, 1280, 2560])
def test_hostile_rows_never_widen_month_or_history_tables(browser, server, logged_in, seeded, big_amount, pasted_ref,
                                                          huge_group, w):
    """A pasted bank reference made the Month entries table 3839px wide at 768-1280, the $1.2M category
    pushed the Month table to 977px, and its history table ran 16px past a 320px card. Each must stay inside
    its card, with the whole text and amount still in the page."""
    ym = seeded[0]
    pg = _page(browser, server, logged_in["mike"], viewport={"width": w, "height": 900})
    bad = []
    for r in [f"#/month/{ym}", f"#/cat/{big_amount}/{ym}", "#/fund"]:
        pg.go(r)
        pg.p.wait_for_timeout(400)
        bad += [f"{r}: {x}" for x in pg.p.evaluate(CHECKS_JS)]
        if r == "#/fund":
            bad += [f"{r}: {x}" for x in pg.p.evaluate(FUND_JS)]
            for amt in ["$99,999,999.99", "$2,469,135.78", "$14,814,814.68"]:   # balance, group a month, 6 months
                assert pg.p.get_by_text(amt, exact=True).count() >= 1, f"{amt} is shown whole"
        if r.startswith("#/month"):
            assert pg.p.locator("table.entries-table", has_text=PASTED_REF).count() == 1, "the reference is shown whole"
            # The pasted entry spent $12.34 of the $1,234,567.89, so the category's Left and Bank are $1,234,555.55.
            assert pg.p.locator("table.month-quick", has_text="$1,234,555.55").count() == 1, "every digit is there"
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == []
    assert bad == [], "\n".join(bad)


@pytest.fixture(scope="module")
def everyday_group(browser, server, logged_in, seeded, huge_group):
    """One group budgeted $3,518.89 a month (3 months: $10,556.67) and one budgeted $1,234,567.89, so the
    fund page shows an everyday figure and a seven-figure one beside the $2.47M hostile group."""
    pg = _page(browser, server, logged_in["mike"])
    ym = pg.api("GET", "/api/state")["summary"]["ym"]
    for name, grp, cents in [("Steady rent", "Steady", 351_889), ("Seven figures", "Seven figures", BIG)]:
        cat = pg.api("POST", "/api/categories", {"name": name, "grp": grp})["id"]
        pg.api("PUT", f"/api/months/{ym}/budgets/{cat}", {"amount_cents": cents})
    pg.ctx.close()


# Every fund figure: how many lines it takes, whether it sits inside its card, and its text. Lines are counted by
# their distinct tops: a figure with a <wbr> after each comma gets one rect per piece even when it's all on one line.
AMOUNTS_JS = """() => [...document.querySelectorAll(".fund-amt")].filter((e) => e.getClientRects().length).map((e) => {
  const r = e.getBoundingClientRect(), card = e.closest(".card").getBoundingClientRect();
  const lines = new Set([...e.getClientRects()].map((q) => Math.round(q.top))).size;
  return { t: e.textContent, lines, inside: r.left >= card.left - 1 && r.right <= card.right + 1 };
})"""


@pytest.mark.parametrize("w", [320, 390, 768])
def test_fund_amounts_stay_on_one_line(browser, server, logged_in, seeded, huge_group, everyday_group, w):
    """At 320 the 3- and 6-month columns showed "$10," on one line and "556.67" on the next, which reads
    as two numbers. On phones every amount up to $99,999,999.99 is now one line, inside its card; only longer
    text (a huge cover like "9,999,999,999.0 mo") may still wrap at a comma. 768 keeps its table as it was,
    where a $2M group's figures may still wrap at a comma to fit, and nothing scrolls."""
    pg = _page(browser, server, logged_in["mike"], viewport={"width": w, "height": 900})
    pg.go("#/fund")
    pg.p.locator("table.fund-grp").wait_for()
    shown = pg.p.evaluate(AMOUNTS_JS)
    texts = {a["t"] for a in shown}
    for amt in ["$10,556.67", "$1,234,567.89", "$3,703,703.67", "$7,407,407.34", "$99,999,999.99"]:
        assert amt in texts, f"{amt} is on the page as one figure"
    if w < 768:
        assert [a for a in shown if a["lines"] != 1] == [], "each figure takes one line"
    assert [a for a in shown if not a["inside"]] == [], "each figure stays inside its card"
    wrapped = pg.p.locator(".wrap-amt:not(.fund-amt)").all_inner_texts()
    assert [t for t in wrapped if len(t.replace("​", "").replace("\n", "")) <= 14] == [], "only huge text wraps"
    assert pg.p.evaluate(FUND_JS) == []
    # Phones get the short lists; 768 and wider keep the table and its headers (this change leaves them alone).
    assert pg.p.locator("table.fund-grp thead").is_visible() == (w >= 768)
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == []


@pytest.mark.parametrize("theme", ["bank", "paper"])
def test_fund_misuse_amounts_stay_in_card_at_320(browser, server, logged_in, seeded, huge_group, everyday_group, theme):
    """Misuse at the narrowest phone: a group budgeted $9,999,999.99 a month and a staging bucket that is
    $9,999,999.99 overdrawn. Every figure, the negative one too, stays inside its card and nothing scrolls."""
    pg = _page(browser, server, logged_in["mike"], viewport={"width": 320, "height": 900})
    ym = pg.api("GET", "/api/state")["summary"]["ym"]
    big = pg.api("POST", "/api/categories", {"name": f"Max budget {theme}", "grp": "Max budget"})["id"]
    pg.api("PUT", f"/api/months/{ym}/budgets/{big}", {"amount_cents": 999_999_999})
    stage = pg.api("POST", "/api/categories", {"name": f"Overdrawn stage {theme}", "grp": "Max budget"})["id"]
    entry = pg.api("POST", "/api/entries", {"ym": ym, "category_id": stage, "kind": "spend",
                                            "amount_cents": 999_999_999, "description": "Overdraw"})
    pg.api("PATCH", "/api/household/fund-category", {"category_id": stage})
    try:
        pg.go("#/fund")
        pg.p.locator("table.fund-grp").wait_for()
        # Both themes share the layout; set it on the page so the check covers each one's fonts and borders.
        pg.p.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
        neg = pg.p.locator(".card b.num", has_text="9,999,999.99").first
        neg.wait_for()
        assert "-" in neg.inner_text() or "−" in neg.inner_text(), "the overdrawn bucket shows as negative"
        outside = pg.p.evaluate("""() => [...document.querySelectorAll('.card .num, .card .fund-amt')]
          .filter((e) => e.getClientRects().length).filter((e) => {
            const r = e.getBoundingClientRect(), c = e.closest('.card').getBoundingClientRect();
            return r.left < c.left - 1 || r.right > c.right + 1; }).map((e) => e.textContent)""")
        assert outside == [], f"figures past their card: {outside}"
        assert pg.p.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert [a for a in pg.p.evaluate(AMOUNTS_JS) if a["lines"] != 1] == [], "each figure takes one line"
        assert pg.p.evaluate(FUND_JS) == []
        errors = list(pg.errors)
    finally:
        # Put the household back so later tests see the page they expect.
        pg.api("PATCH", "/api/household/fund-category", {"category_id": 0})
        pg.api("DELETE", f"/api/entries/{entry['id']}")
        pg.api("PUT", f"/api/months/{ym}/budgets/{big}", {"amount_cents": 0})
        pg.ctx.close()
    assert errors == []
