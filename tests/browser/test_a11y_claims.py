"""Evidence for the five "Supports" claims that ACCESSIBILITY.md says were checked in a browser.

Each test names the WCAG 2.2 success criterion it backs. If one fails, the claim in
ACCESSIBILITY.md is no longer true and the report must change with the code.

Set BANKTAB_A11Y_SHOTS=<folder> to also save the screenshots used in docs/screenshots/a11y/.
"""

import os
from pathlib import Path

import pytest

from .conftest import _page

SHOTS = os.environ.get("BANKTAB_A11Y_SHOTS")
# 200 % browser zoom on a 1280 x 800 window leaves a 640 x 400 CSS-pixel viewport.
ZOOM_200 = {"width": 640, "height": 400}
ROUTES = ["#/bank", "#/month", "#/add", "#/settings", "#/cards", "#/networth"]

# The WCAG 1.4.12 test bookmarklet values: line height 1.5, paragraph spacing 2,
# letter spacing 0.12, word spacing 0.16 (all times the font size).
TEXT_SPACING = """* { line-height: 1.5 !important; letter-spacing: 0.12em !important;
  word-spacing: 0.16em !important; } p { margin-bottom: 2em !important; }"""


def _shot(p, name):
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
        p.screenshot(path=str(Path(SHOTS) / name))


def _settle(pg, route):
    pg.go(route)
    pg.p.wait_for_load_state("networkidle")
    pg.p.wait_for_timeout(150)


def _overflow(p):
    return p.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")


@pytest.fixture
def zoomed(browser, server, logged_in):
    pg = _page(browser, server, logged_in["mike"], viewport=ZOOM_200)
    yield pg
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


@pytest.fixture
def narrow(browser, server, logged_in):
    pg = _page(browser, server, logged_in["mike"], viewport={"width": 320, "height": 640})
    yield pg
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


def test_3_1_1_language_of_page(browser, server):
    base, _ = server
    ctx = browser.new_context()
    p = ctx.new_page()
    p.goto(base + "#/login")
    assert p.evaluate("document.documentElement.lang") == "en"
    ctx.close()


def test_1_3_5_identify_input_purpose(browser, server):
    base, _ = server
    ctx = browser.new_context(viewport=ZOOM_200)
    p = ctx.new_page()
    p.goto(base + "#/login")
    p.wait_for_selector("input[type=password]")
    assert p.locator("input[autocomplete=username]").count() == 1
    assert p.get_attribute("input[type=password]", "autocomplete") == "current-password"
    _shot(p, "login-640-zoom200.png")
    ctx.close()


def test_1_4_4_resize_and_1_4_10_reflow_320_and_200_percent_zoom(narrow, zoomed):
    """1.4.4 is backed by the 200 % run. This only checks for sideways scroll. 1.4.10 is still Partially:
    Cards is 3 px too wide at 320 px on this base (fixed by the layout work; drop the
    skip below when it lands), and text is cut off at 320 px (see test_1_4_10_no_text_cut_off_on_bank_at_320)."""
    for pg, label in ((narrow, "320"), (zoomed, "640-zoom200")):
        for route in ROUTES:
            if label == "320" and route == "#/cards":
                continue
            _settle(pg, route)
            sw, iw = _overflow(pg.p)
            assert sw <= iw, f"{route} at {label}: page is {sw}px wide in a {iw}px window"
        if label == "320":
            _settle(pg, "#/bank")
            # Evidence of the 1.4.10 failure, not of a pass: the month title shows "D...".
            _shot(pg.p, "bank-320-text-cut-off.png")


@pytest.fixture
def spaced(browser, server, logged_in):
    # The app's CSP (style-src 'self') rightly blocks injected styles, so this test
    # context bypasses CSP to apply the WCAG text-spacing override, as a user stylesheet would.
    pg = _page(browser, server, logged_in["mike"], viewport={"width": 390, "height": 844}, bypass_csp=True)
    yield pg
    errors = list(pg.errors)
    pg.ctx.close()
    assert errors == [], f"JavaScript errors: {errors}"


def test_1_4_12_text_spacing_no_page_overflow(spaced):
    phone = spaced
    for route in ROUTES:
        _settle(phone, route)
        phone.p.add_style_tag(content=TEXT_SPACING)
        phone.p.wait_for_timeout(100)
        sw, iw = _overflow(phone.p)
        assert sw <= iw, f"{route} with WCAG text spacing: {sw}px wide in {iw}px"
    _settle(phone, "#/bank")
    phone.p.add_style_tag(content=TEXT_SPACING)
    _shot(phone.p, "bank-390-text-spacing.png")


def test_2_4_7_focus_visible_and_2_1_2_no_trap_keyboard_only_at_200_percent(zoomed):
    """Tab through Add at 200 % zoom with the keyboard only."""
    p = zoomed.p
    _settle(zoomed, "#/add")
    seen, unringed, stuck, last = [], [], 0, None
    for i in range(60):
        p.keyboard.press("Tab")
        info = p.evaluate("""() => {
          const e = document.activeElement;
          if (!e || e === document.body) return null;
          const s = getComputedStyle(e);
          const ring = (s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) > 0)
                       || (s.boxShadow && s.boxShadow !== 'none');
          const r = e.getBoundingClientRect();
          return {id: e.tagName + '|' + (e.getAttribute('aria-label') || e.name || e.textContent || '').trim().slice(0, 40)
                      + '|' + Math.round(r.x) + ',' + Math.round(r.y + scrollY),
                  ring, label: e.tagName + ' ' + (e.textContent || e.name || '').trim().slice(0, 30)};
        }""")
        if info is None:
            continue
        stuck = stuck + 1 if info["id"] == last else 0
        assert stuck < 3, f"focus stuck on {info['label']}"
        last = info["id"]
        seen.append(info["id"])
        if not info["ring"]:
            unringed.append(info["label"])
        if i == 13:
            _shot(p, "add-640-zoom200-keyboard.png")
    assert len(set(seen)) >= 10, f"only {len(set(seen))} distinct Tab stops"
    assert unringed == [], f"focused with no visible ring: {unringed}"


@pytest.mark.xfail(strict=True, reason="A11Y-001: at 200 % zoom the sticky action bar and bottom nav "
                   "cover focused fields on Add (WCAG 2.4.11). Remove this mark when it is fixed.")
def test_2_4_11_focus_not_obscured_at_200_percent(zoomed):
    p = zoomed.p
    _settle(zoomed, "#/add")
    hidden = []
    for i in range(30):
        p.keyboard.press("Tab")
        if i == 2:
            _shot(p, "add-640-zoom200-focus-obscured.png")
        h = p.evaluate("""() => {
          const e = document.activeElement;
          if (!e || e === document.body) return null;
          const r = e.getBoundingClientRect();
          // Entirely hidden = no sample point inside the element shows the element itself.
          const pts = [[.5,.5],[.1,.1],[.9,.1],[.1,.9],[.9,.9]].map(([fx,fy]) =>
            document.elementFromPoint(r.x + r.width*fx, r.y + r.height*fy));
          return pts.some(t => t && (t === e || e.contains(t))) ? null
                 : (e.getAttribute('aria-label') || e.textContent || e.tagName).trim().slice(0, 30);
        }""")
        if h:
            hidden.append(h)
    assert hidden == [], f"focused but entirely covered: {hidden}"


# A11Y-004 at 390 px with WCAG spacing: fixed by the header wrap (the title keeps its full width).
def test_1_4_12_month_title_not_truncated(spaced):
    _settle(spaced, "#/bank")
    spaced.p.add_style_tag(content=TEXT_SPACING)
    spaced.p.wait_for_timeout(100)
    cut = spaced.p.evaluate("""() => [...document.querySelectorAll('.mp-btn, .mp-btn *')]
        .filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.textContent.trim())""")
    assert cut == [], f"text cut off: {cut}"


@pytest.mark.xfail(strict=True, reason="A11Y-004: at 320 px, with no text-spacing override, the Bank month "
                   "title is cut to 'D...' and tile text is cut ('Phone & i...', 'month +$19...') (WCAG 1.4.10). "
                   "Remove this mark when it is fixed.")
def test_1_4_10_no_text_cut_off_on_bank_at_320(narrow):
    p = narrow.p
    _settle(narrow, "#/bank")
    # The first-run hint covers the page; a real user dismisses it before reading.
    got_it = p.get_by_role("button", name="Got it")
    if got_it.count():
        got_it.first.click()
        p.wait_for_timeout(150)
    # A box narrower than its own text has lost content. Ellipsis boxes count too: the month
    # title's text sits in inline child spans, so it has no text node of its own.
    cut = p.evaluate("""() => [...document.querySelectorAll('main *, [aria-label^="Month:"], [aria-label^="Month:"] *')]
        .filter(e => getComputedStyle(e).textOverflow === 'ellipsis'
                     || [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()))
        .filter(e => e.textContent.trim() && e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1)
        .map(e => e.textContent.trim().slice(0, 30))""")
    assert cut == [], f"text cut off at 320 px: {cut}"
