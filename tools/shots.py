"""Screenshot every Banktab screen at phone, tablet and desktop widths, in both themes, and flag squeezed controls.

Run against a demo server (never real data):

    BUDGET_DATA_DIR=/tmp/bt-demo python tools/demo.py            # prints the demo password
    BUDGET_DATA_DIR=/tmp/bt-demo BANKTAB_NO_PRICES=1 python -m uvicorn app.main:app --port 8000 &
    python tools/shots.py --password <demo password> --out shots/

It writes one full-page PNG per screen, width and theme, plus index.html (a contact sheet to look through) and
problems.txt. A problem is what the browser tests check for: the page scrolls sideways, a button or tab label is
cut without an ellipsis-and-tooltip, two neighbouring controls are drawn over each other, or a JavaScript error.

The automatic checks catch squeezing; they don't catch ugly. Whoever runs this still opens every image for the
screens the change touches. QA's instructions require it for any change to CSS or layout.
Exit status: 0 when there are no problems, 1 when there are (so CI or a reviewer can't miss them).
Uses BANKTAB_BROWSER_PATH for an installed Chrome or Chromium, like the browser tests.
"""
from __future__ import annotations

import argparse
import html
import os
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
CHECKS_JS = (ROOT / "tests" / "browser" / "layout_checks.js").read_text(encoding="utf-8")
ROUTES = ["#/", "#/bank", "#/month/{ym}", "#/add", "#/batch", "#/reports", "#/cards", "#/statement", "#/networth",
          "#/trackers", "#/fund", "#/search/a", "#/cat/{cat}/{ym}",
          "#/settings?tab=categories", "#/settings?tab=bills", "#/settings?tab=income", "#/settings?tab=import",
          "#/settings?tab=household", "#/settings?tab=appearance", "#/settings?tab=account"]
# Logged-out pages, shot in a context with no session (a logged-in visit would redirect).
PUBLIC_ROUTES = ["#/login", "#/signup", "#/forgot", "#/privacy"]
WIDTHS = {320: 640, 390: 844, 768: 1024, 1280: 800}
THEMES = ["bank", "paper"]


def slug(route: str) -> str:
    s = route.lstrip("#/").replace("?tab=", "-").replace("/", "-") or "home"
    return "".join(c for c in s if c.isalnum() or c == "-")[:40]


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows consoles default to cp1252
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://127.0.0.1:8000/")
    ap.add_argument("--user", default="mike")
    ap.add_argument("--password", required=True)
    ap.add_argument("--out", default="shots")
    ap.add_argument("--widths", default=",".join(map(str, WIDTHS)), help="comma list, e.g. 320,390")
    ap.add_argument("--themes", default=",".join(THEMES))
    ap.add_argument("--only", default="", help="only routes containing this text, e.g. settings")
    a = ap.parse_args()
    base = a.url.rstrip("/") + "/"
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    widths = [int(w) for w in a.widths.split(",")]
    themes = a.themes.split(",")
    problems: list[str] = []
    shots: list[tuple[str, int, str, str, list[str]]] = []

    with sync_playwright() as p:
        exe = os.environ.get("BANKTAB_BROWSER_PATH")
        browser = p.chromium.launch(**({"executable_path": exe} if exe else {}))
        ctx = browser.new_context(service_workers="block")
        pg = ctx.new_page()
        pg.goto(base + "#/login")
        pg.fill("input[autocomplete=username]", a.user)
        pg.fill("input[type=password]", a.password)
        pg.keyboard.press("Enter")
        pg.wait_for_selector("header.top, nav", timeout=10_000)
        st = pg.request.get(base + "api/state", headers={"X-Budget": "1"}).json()
        ym = max(m["ym"] for m in st["months"] if m["status"] == "open")
        cat = next(c["id"] for c in st["categories"] if not c.get("archived"))
        state = ctx.storage_state()
        ctx.close()
        routes = [r.format(ym=ym, cat=cat) for r in ROUTES if a.only in r]
        public = [r for r in PUBLIC_ROUTES if a.only in r]

        for w in widths:
            for theme in themes:
                for routes_now, st_now in ((routes, state), (public, None)):
                    if not routes_now:
                        continue
                    c = browser.new_context(storage_state=st_now, viewport={"width": w, "height": WIDTHS.get(w, 900)},
                                            service_workers="block")
                    page = c.new_page()
                    errors: list[str] = []
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
                    for r in routes_now:
                        errors.clear()
                        page.goto(base + r)
                        page.wait_for_timeout(700)
                        page.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
                        page.wait_for_timeout(150)
                        found = list(page.evaluate(CHECKS_JS))
                        sw = page.evaluate("document.documentElement.scrollWidth")
                        if sw > w:
                            found.insert(0, f"page scrolls sideways: {sw}px wide on a {w}px screen")
                        found += [f"JavaScript error: {e}" for e in errors]
                        name = f"{slug(r)}-{w}-{theme}.png"
                        page.screenshot(path=str(out / name), full_page=True)
                        shots.append((r, w, theme, name, found))
                        problems += [f"{r} at {w}px ({theme}): {f}" for f in found]
                    c.close()
        browser.close()

    (out / "problems.txt").write_text("\n".join(problems) + ("\n" if problems else ""), encoding="utf-8")
    cards = "\n".join(
        f'<figure class="{"bad" if f else ""}"><a href="{n}"><img loading="lazy" src="{n}" alt=""></a>'
        f'<figcaption>{html.escape(r)} · {w}px · {t}{"".join(f"<br>⚠ {html.escape(x)}" for x in f)}</figcaption></figure>'
        for r, w, t, n, f in shots)
    (out / "index.html").write_text(
        "<!doctype html><meta charset=utf-8><title>Banktab screens</title><style>"
        "body{font:14px system-ui;margin:16px;background:#f4f4f5}h1{font-size:18px}"
        ".g{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:14px;align-items:start}"
        "figure{margin:0;background:#fff;border-radius:8px;padding:8px}figure.bad{outline:3px solid #dc2626}"
        "img{width:100%;max-height:520px;object-fit:cover;object-position:top;border-radius:4px}"
        "figcaption{margin-top:6px;color:#333}</style>"
        f"<h1>{len(shots)} screens · {len(problems)} problem(s)</h1><div class=g>{cards}</div>",
        encoding="utf-8")
    print(f"{len(shots)} screenshots in {out}/ (open index.html). {len(problems)} problem(s).")
    for x in problems:
        print("  " + x)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
