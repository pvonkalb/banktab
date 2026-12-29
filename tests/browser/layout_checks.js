// Controls that are squeezed even though the page itself fits the screen. Shared by the browser tests
// (tests/browser/test_layout_overflow.py) and the screenshot sweep (tools/shots.py), so both judge a screen the same way.
// Returns a list of problems, empty when the screen is fine. Each problem names the control and what is wrong.
() => {
  const SEL = "button, a.btn, .chip, [role=tab], .seg > *, label.check, .badge, .pill";
  const shown = (e) => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.display !== "none" && !e.closest("[hidden], [aria-hidden=true], dialog:not([open])"); };
  const name = (e) => `${e.tagName.toLowerCase()}${e.className && typeof e.className === "string" ? "." + e.className.trim().split(/\s+/).join(".") : ""} "${(e.textContent || "").trim().slice(0, 30)}"`;
  // A cut that is meant to happen: an ellipsis with the full text kept as a tooltip or accessible name (the layout rule).
  const cutOnPurpose = (e) => { const s = getComputedStyle(e), full = (e.textContent || "").trim();
    return s.textOverflow === "ellipsis" && full && [e.title, e.getAttribute("aria-label")].some((t) => t && t.trim() === full); };
  const bad = [];
  const els = [...document.querySelectorAll(SEL)].filter(shown);
  for (const e of els) {
    if (e.querySelector(SEL)) continue;                       // judge the innermost control
    if (e.scrollWidth > e.clientWidth + 1 && !cutOnPurpose(e)) bad.push(`cut: ${name(e)} needs ${e.scrollWidth}px, has ${e.clientWidth}px`);
  }
  // A page title cut while it is short ("Net worth" shown as "N…"): only a long name may end in an ellipsis.
  for (const h of [...document.querySelectorAll("header.top h1, header.top .mp-label")].filter(shown)) {
    const t = (h.textContent || "").trim();
    if (t.length <= 16 && h.scrollWidth > h.clientWidth + 1) bad.push(`title cut: ${name(h)} needs ${h.scrollWidth}px, has ${h.clientWidth}px`);
  }
  // A table wider than its card: its last column hides past the edge with nothing saying it scrolls.
  for (const w of [...document.querySelectorAll(".table-wrap")].filter(shown)) {
    if (w.scrollWidth > w.clientWidth + 1) bad.push(`table hidden past the edge: ${name(w.querySelector("table") || w)} is ${w.scrollWidth}px in ${w.clientWidth}px`);
  }
  // Neighbours drawn over each other: siblings in the same row whose boxes overlap.
  const parents = new Set(els.map((e) => e.parentElement));
  for (const p of parents) {
    const kids = [...p.children].filter((k) => els.includes(k));
    const box = kids.map((k) => k.getBoundingClientRect());
    for (let i = 0; i < kids.length; i++) for (let j = i + 1; j < kids.length; j++) {
      const a = box[i], b = box[j];
      const w = Math.min(a.right, b.right) - Math.max(a.left, b.left), h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (w > 1 && h > 1) bad.push(`overlap: ${name(kids[i])} and ${name(kids[j])}`);
    }
  }
  return bad.slice(0, 12);
}
