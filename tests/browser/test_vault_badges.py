"""The tags under a vault's name (account type, owner) and in the net worth table read as tags, not buttons.

They used to share the buttons' bevel, small corners and thin padding, so they looked like squashed, clickable
controls that had been cut off. These tests hold the flat pill look, keep them out of the tab order, and keep the
text at AA contrast in both themes and at every width.
"""

import json
import struct
import zlib
from pathlib import Path

import pytest

from .conftest import _page

WIDTHS = [320, 390, 768, 1280]

# Text contrast against what is actually painted behind the tag: its own see-through tint over its parents,
# over the theme's page color.
BADGES_JS = """() => {
  const px = (c) => { const x = document.createElement('canvas').getContext('2d'); x.fillStyle = c; x.fillRect(0, 0, 1, 1);
    return [...x.getImageData(0, 0, 1, 1).data]; };
  const lum = (c) => { const f = (v) => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; };
    return .2126 * f(c[0]) + .7152 * f(c[1]) + .0722 * f(c[2]); };
  const behind = (el) => { const layers = [];
    for (let e = el; e; e = e.parentElement) { const s = getComputedStyle(e).backgroundColor;
      if (s !== 'rgba(0, 0, 0, 0)') { const c = px(s); layers.push(c); if (c[3] > 250) break; } }
    let c = px(getComputedStyle(document.documentElement).getPropertyValue('--bg').trim());
    for (const l of layers.reverse()) { const a = l[3] / 255; c = [0, 1, 2].map((i) => l[i] * a + c[i] * (1 - a)); }
    return c; };
  return [...document.querySelectorAll('.vb')].filter((e) => e.getBoundingClientRect().width > 0).map((e) => {
    const s = getComputedStyle(e), r = e.getBoundingClientRect(), [a, b] = [lum(px(s.color)), lum(behind(e))].sort((x, y) => y - x);
    return { text: e.textContent.trim(), tag: e.tagName, tabIndex: e.tabIndex, role: e.getAttribute('role'), height: r.height,
      radius: parseFloat(s.borderTopLeftRadius), shadow: s.boxShadow, cursor: s.cursor, ratio: (a + .05) / (b + .05),
      inView: r.left >= 0 && r.right <= innerWidth + 0.5, clipped: e.scrollWidth > e.clientWidth + 1 }; });
}"""


def _vault_routes(browser, server, state):
    pg = _page(browser, server, state, viewport={"width": 1280, "height": 900})
    pg.go("#/networth")
    pg.p.wait_for_selector(".nw-table a[href^='#/vault/']")
    href = pg.p.eval_on_selector(".nw-table a[href^='#/vault/']", "a => a.getAttribute('href')")
    pg.ctx.close()
    return [href, "#/fund"]


def _badges(browser, server, state, route, width, theme, wait):
    pg = _page(browser, server, state, viewport={"width": width, "height": 900})
    pg.go(route)
    pg.p.wait_for_selector(wait)
    pg.p.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
    pg.p.wait_for_timeout(100)
    found = pg.p.evaluate(BADGES_JS)
    return pg, found


@pytest.mark.parametrize("theme", ["bank", "paper"])
@pytest.mark.parametrize("width", WIDTHS)
def test_vault_header_badges_are_flat_readable_tags(browser, server, logged_in, theme, width):
    """Vault and Emergency fund headers: pill-shaped, no bevel or shadow, no pointer, never focusable,
    nothing cut off or past the screen edge, and text at 4.5:1 or better."""
    for route in _vault_routes(browser, server, logged_in["mike"]):
        pg, found = _badges(browser, server, logged_in["mike"], route, width, theme, ".vault-badges .vb")
        errors = list(pg.errors)
        pg.ctx.close()
        assert errors == [], errors
        assert len(found) >= 2, (route, found)
        for b in found:
            where = (route, width, theme, b["text"])
            assert b["tag"] == "SPAN" and b["tabIndex"] < 0 and b["role"] is None, where
            assert b["shadow"] == "none", where
            assert b["cursor"] != "pointer", where
            assert b["radius"] >= b["height"] / 2, where      # a full pill, not a rounded button
            assert 22 <= b["height"] <= 30, where             # tall enough to read as a whole tag
            assert b["inView"] and not b["clipped"], where
            assert b["ratio"] >= 4.5, (where, b["ratio"])


@pytest.mark.parametrize("theme", ["bank", "paper"])
def test_net_worth_table_tags_stay_compact_and_readable(browser, server, logged_in, theme):
    """In the net worth table the "How it's valued" tags keep the rows their usual height."""
    pg, found = _badges(browser, server, logged_in["mike"], "#/networth", 1280, theme, ".nw-table .vb")
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], errors
    assert found
    for b in found:
        assert b["shadow"] == "none" and b["cursor"] != "pointer", b
        assert b["height"] <= 20, b
        assert b["ratio"] >= 4.5, b


def test_vault_badges_do_not_react_to_hover(page):
    """Hovering a tag changes nothing, so it never pretends to be a control."""
    page.go("#/fund")
    tag = page.p.locator(".vault-badges .vb").first
    tag.wait_for()
    style = "e => { const s = getComputedStyle(e); return [s.backgroundColor, s.borderColor, s.color, s.boxShadow, s.cursor]; }"
    before = tag.evaluate(style)
    tag.hover()
    page.p.wait_for_timeout(250)
    assert tag.evaluate(style) == before


ACCENTS = ["gold", "teal", "blue", "violet", "rose", "amber", "green", "graphite"]


def _lum(c):
    f = [v / 255 for v in c[:3]]
    f = [v / 12.92 if v <= .03928 else ((v + .055) / 1.055) ** 2.4 for v in f]
    return .2126 * f[0] + .7152 * f[1] + .0722 * f[2]


def _ratio(a, b):
    x, y = sorted([_lum(a), _lum(b)])
    return (y + .05) / (x + .05)


def _pixel(p, x, y):
    """The colour actually painted at one screen pixel. A 1x1 PNG has no neighbours, so every row filter predicts 0
    and the bytes after the filter byte are the pixel itself."""
    data = p.screenshot(clip={"x": x, "y": y, "width": 1, "height": 1})
    pos, idat, ct = 8, b"", 6
    while pos < len(data):
        (ln,) = struct.unpack(">I", data[pos:pos + 4])
        typ, chunk = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        if typ == b"IHDR":
            ct = chunk[9]
        elif typ == b"IDAT":
            idat += chunk
    raw = zlib.decompress(idat)
    return tuple(raw[1:4]) if ct in (2, 6) else (raw[1],) * 3


TAGS_JS = """() => [...document.querySelectorAll('.vb')].filter((e) => e.getBoundingClientRect().width > 0).length"""
TAG_JS = """(i) => { const e = [...document.querySelectorAll('.vb')].filter((x) => x.getBoundingClientRect().width > 0)[i];
  e.scrollIntoView({ block: 'center' }); const r = e.getBoundingClientRect(), s = getComputedStyle(e);
  const c = document.createElement('canvas').getContext('2d'), rgb = (v) => { c.clearRect(0, 0, 1, 1); c.fillStyle = v;
    c.fillRect(0, 0, 1, 1); return [...c.getImageData(0, 0, 1, 1).data]; };
  return { text: e.textContent.trim(), cls: e.className, left: r.left, top: r.top, h: r.height,
    color: rgb(s.color), border: rgb(s.borderTopColor), bw: parseFloat(s.borderTopWidth) }; }"""


@pytest.mark.parametrize("theme", ["bank", "paper"])
def test_tag_outline_and_text_contrast_in_every_accent_and_stone(browser, server, logged_in, theme):
    """WCAG 1.4.11 and 1.4.3 on what is really painted: each tag's outline is at least 3:1 against both the colour
    beside it (page, card, wood or sandstone row) and its own fill, and its text at least 4.5:1 against the fill,
    for every accent with the stone window on and off. A see-through outline once measured 1.4:1 on Paper."""
    routes = _vault_routes(browser, server, logged_in["mike"]) + ["#/networth"]
    pg = _page(browser, server, logged_in["mike"], viewport={"width": 1280, "height": 900})
    bad, seen = [], 0
    for route in routes:
        pg.go(route)
        pg.p.wait_for_selector(".vb")
        for accent in ACCENTS:
            for stone in (False, True):
                pg.p.evaluate("([t, a, s]) => { const d = document.documentElement; d.setAttribute('data-theme', t);"
                              " d.setAttribute('data-accent', a); d.classList.toggle('stone', s); }", [theme, accent, stone])
                pg.p.wait_for_timeout(60)
                for i in range(pg.p.evaluate(TAGS_JS)):
                    tag = pg.p.evaluate(TAG_JS, i)   # scrolled on screen, so its pixels can be sampled
                    cy = tag["top"] + tag["h"] / 2
                    beside, fill = _pixel(pg.p, tag["left"] - 3, cy), _pixel(pg.p, tag["left"] + 4, cy)
                    a = tag["border"][3] / 255
                    edge = [tag["border"][k] * a + beside[k] * (1 - a) for k in range(3)]
                    where = (route, theme, accent, "stone" if stone else "plain", tag["text"])
                    seen += 1
                    assert tag["bw"] >= 1, where
                    for name, got, need in (("outline vs beside", _ratio(edge, beside), 3),
                                            ("outline vs fill", _ratio(edge, fill), 3),
                                            ("text vs fill", _ratio(tag["color"], fill), 4.5)):
                        if got < need:
                            bad.append(f"{where} {name} {got:.2f}:1")
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], errors
    assert seen >= len(ACCENTS) * 2 * 5, seen
    assert bad == [], "\n".join(bad)


@pytest.mark.parametrize("size", [(2560, 1200), (844, 390)], ids=["2560", "phone-landscape"])
@pytest.mark.parametrize("theme", ["bank", "paper"])
def test_tags_fit_on_very_wide_and_landscape_screens(browser, server, logged_in, theme, size):
    """The header tags and the net worth table tags stay whole and on screen at 2560 px and on a phone turned sideways."""
    w, h = size
    for route, sel in [(r, ".vault-badges .vb") for r in _vault_routes(browser, server, logged_in["mike"])] + [("#/networth", ".nw-table .vb")]:
        pg = _page(browser, server, logged_in["mike"], viewport={"width": w, "height": h})
        pg.go(route)
        pg.p.wait_for_selector(sel)
        pg.p.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
        pg.p.wait_for_timeout(100)
        found = [b for b in pg.p.evaluate(BADGES_JS) if b["height"]]
        errors = list(pg.errors)
        pg.ctx.close()
        assert errors == [], errors
        assert found, route
        for b in found:
            assert b["inView"] and not b["clipped"] and b["ratio"] >= 4.5, (route, w, theme, b)


HOSTILE_NAMES = {
    "xss-img": "<img src=x onerror=alert(1)>",
    "xss-script": '"><script>alert(1)</script>',
    "unbroken-40": "W" * 40,
    "long-200": ("Rainy day money for the whole family " * 6)[:200],
    "unbroken-200": "W" * 200,
    "arabic": "حساب التوفير للعائلة",
    "emoji-cjk": "💰 家庭储蓄 🏦 Ünïcødé",
    "zero-width": "Sa​vi‌ngs‍⁠﻿",
}
CHECKS_JS = (Path(__file__).parent / "layout_checks.js").read_text(encoding="utf-8")
FIT_JS = """() => { const t = document.querySelector('.nw-table'), card = t.closest('.table-wrap');
  return { table: t.scrollWidth, card: card.clientWidth,
    tags: [...t.querySelectorAll('.vb')].filter((e) => e.getBoundingClientRect().width > 0).map((e) => { const r = e.getBoundingClientRect(); return [r.left, r.right]; }),
    vw: innerWidth, xss: !!window.__xss }; }"""


def _rename(pg, vid, name):
    """Serve the vault under a hostile name without touching the shared demo data. The 200-character names are past
    the 40-character limit the API enforces, so they can only arrive from an old or hand-edited database."""
    def swap(obj):
        if isinstance(obj, dict):
            if obj.get("id") == vid and "valued" in obj and "name" in obj:
                obj["name"] = name
            for v in obj.values():
                swap(v)
        elif isinstance(obj, list):
            for v in obj:
                swap(v)

    def handle(route):
        resp = route.fetch()
        body = resp.json()
        swap(body)
        route.fulfill(response=resp, body=json.dumps(body), headers={**resp.headers, "content-type": "application/json"})

    pg.p.route("**/api/networth*", handle)
    pg.p.route(f"**/api/vaults/{vid}", handle)


@pytest.mark.parametrize("width", [320, 768, 1280])
@pytest.mark.parametrize("key", list(HOSTILE_NAMES))
def test_hostile_vault_names_keep_header_and_table_in_shape(browser, server, logged_in, key, width):
    """Markup in a name stays text, and a long or unbroken name wraps: the net worth table fits its card, the
    "How it's valued" tags stay on screen, and nothing on the vault page overlaps. A 40-letter name once
    stretched the table to 760 px inside a 286 px card on a phone."""
    route = _vault_routes(browser, server, logged_in["mike"])[0]
    vid = int(route.rsplit("/", 1)[1])
    for theme in ("bank", "paper"):
        pg = _page(browser, server, logged_in["mike"], viewport={"width": width, "height": 900})
        pg.ctx.add_init_script("window.alert = () => { window.__xss = true; };")
        _rename(pg, vid, HOSTILE_NAMES[key])
        pg.go("#/networth")
        pg.p.wait_for_selector(".nw-table .vb", state="attached")   # on a phone the "How it's valued" column is hidden
        pg.p.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
        pg.p.wait_for_timeout(150)
        fit = pg.p.evaluate(FIT_JS)
        where = (key, width, theme)
        assert HOSTILE_NAMES[key] in pg.p.inner_text(".nw-table"), where
        assert fit["table"] <= fit["card"] + 1, (where, fit)
        assert all(0 <= left and right <= fit["vw"] + 0.5 for left, right in fit["tags"]), (where, fit)
        problems = pg.p.evaluate(CHECKS_JS)
        pg.go(route)
        pg.p.wait_for_selector(".vault-badges .vb")
        pg.p.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
        pg.p.wait_for_timeout(150)
        problems += pg.p.evaluate(CHECKS_JS)
        header = [b for b in pg.p.evaluate(BADGES_JS) if b["height"]]
        xss = pg.p.evaluate("!!window.__xss || !!document.querySelector('#app img[src=\"x\"], #app script')")
        errors = list(pg.errors)
        pg.ctx.close()
        assert errors == [] and not xss and not fit["xss"], (where, errors)
        assert problems == [], (where, problems)
        assert header and all(b["inView"] and not b["clipped"] for b in header), (where, header)
