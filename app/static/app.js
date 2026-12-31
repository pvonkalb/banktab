// Budget front end. Plain JS, no build step. All user text goes through el() / textContent,
// never innerHTML, so descriptions and notes can't inject markup.

import { parseMoneyEx, amountRangeOf, symbolsFor, NOT_TWO_DECIMALS } from "/static/money.js?v=1";

const $app = document.getElementById("app");
const $toast = document.getElementById("toast");
const GROUPS = ["Needs", "Fun", "Investing - Long", "Investing - Short"];
// The usual groups first, then any other group name a category was given (so none is ever left out of
// a page or a total), then the extras passed in (e.g. "Retired").
const groupOrder = (groups, last = []) => {
  const known = [...GROUPS, "Other", ...last];
  return [...GROUPS, "Other", ...Object.keys(groups).filter((g) => !known.includes(g)).sort(), ...last].filter((g) => groups[g]);
};
// Month page bank tabs: a symbol and a short name per group.

// 12x12 pixel item icons for groups and side-rail tags (# outline, o accent, h highlight). Original art.
const PIX_ART = {
  coins: ["............", "...######...", "..#hhhhhh#..", "..#oooooo#..", "...######...", "..#hhhhhh#..",
        "..#oooooo#..", "...######...", "..#hhhhhh#..", "..#oooooo#..", "...######...", "............"],
  house: [".....##.....", "....#hh#....", "...#hooo#...", "..#hooooo#..", ".#hooooooo#.", "############",
          ".#oooooooo#.", ".#oo##oooo#.", ".#oo##o##o#.", ".#oo##o##o#.", ".#oo##oooo#.", ".##########."],
  pouch: ["............", "...##..##...", "....####....", ".....##.....", "...######...", "..#hhoooo#..",
        ".#hhoooooo#.", ".#hooooooo#.", ".#oooooooo#.", ".#oooooooo#.", "..#oooooo#..", "...######..."],
  scroll: ["............", "..########..", ".#hhhhhhhh#.", ".##########.", "..#oooooo#..", "..#o####o#..",
        "..#oooooo#..", "..#o###oo#..", "..#oooooo#..", ".##########.", ".#hhhhhhhh#.", "..########.."],
  shield: [".##########.", ".#hhhhoooo#.", ".#hhhhoooo#.", ".#hhhhoooo#.", ".#hhhhoooo#.", ".#oooohhhh#.",
        ".#oooohhhh#.", "..#oohhhh#..", "...#oohh#...", "....#oh#....", ".....##.....", "............"],
  crown: ["............", "............", "#....##....#", "##..#hh#..##", "#h##hhhh##h#", "#hhhhhhhhhh#",
          "#oooooooooo#", "#oooooooooo#", "############", "#hohohohoho#", "############", "............"],
  chest: ["............", "..########..", ".#hhhhhhhh#.", "############", "#hooo##oooo#", "#oooo##oooo#",
          "############", "#oooooooooo#", "#oooooooooo#", "#oooooooooo#", "#oooooooooo#", "############"],
};
const GROUP_ICON = { All: "coins", Needs: "house", Fun: "pouch", "Investing - Long": "scroll", "Investing - Short": "shield", Other: "chest", Retired: "chest" };
// A group's name, shortened on phones where "Investing - Long" would wrap ("Long").
// A group someone typed (an import, the API) can be up to 40 characters: it is cut with an ellipsis and keeps the full name as a tooltip.
const groupName = (g) => GROUP_SHORT[g] ? [el("span.g-full", {}, g), el("span.g-short", {}, GROUP_SHORT[g])] : el("span.g-name", { title: g }, g);
// A group's icon (Retired is drawn gray).
const gIcon = (group) => pixIcon(GROUP_ICON[group] || "chest", group === "Retired");
function pixIcon(name, muted = false) {
  const art = PIX_ART[name] || PIX_ART.chest;
  const s = document.createElementNS(SVG_NS, "svg");
  s.setAttribute("viewBox", "0 0 12 12"); s.setAttribute("class", "pix" + (muted ? " muted" : ""));
  s.setAttribute("aria-hidden", "true"); s.setAttribute("shape-rendering", "crispEdges");
  art.forEach((row, y) => {
    for (let x = 0; x < 12;) {
      const ch = row[x]; let w = 1;
      while (x + w < 12 && row[x + w] === ch) w++;
      if (ch !== ".") {
        const r = document.createElementNS(SVG_NS, "rect");
        r.setAttribute("x", x); r.setAttribute("y", y); r.setAttribute("width", w); r.setAttribute("height", 1);
        r.setAttribute("class", ch === "#" ? "px-o" : ch === "h" ? "px-h" : "px-g");
        s.append(r);
      }
      x += w;
    }
  });
  return s;
}
const GROUP_SHORT = { "Investing - Long": "Long", "Investing - Short": "Short" };
const INTENTS = [["want", "Want"], ["need", "Need"], ["necessity", "Necessity"], ["impulse", "Impulse"]];
const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

let S = null;            // last /api/state response
// The month being looked at, shared by Bank, Month and Reports: pick October on one and the others open on
// October too. Reports also remembers Month / Quarter / Year. Not saved, so opening the app starts on now.
const viewing = { ym: null, kind: "month" };
let suggestionCache = null;

// ------------------------------------------------------------------ helpers

// append() for building a section piece by piece: like el()'s children, lists are flattened and
// null/false (a part that doesn't apply) are skipped. Plain append() would print them as "null".
function fill(parent, ...kids) {
  parent.append(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false));
  return parent;
}

function el(tag, props, ...kids) {
  const [name, ...classes] = tag.split(".");
  const n = document.createElement(name || "div");
  if (classes.length) n.className = classes.join(" ");
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (k === "class") n.className += (n.className ? " " : "") + v;
    else if (k === "style") n.style.cssText = v; // CSSOM is allowed under our strict CSP; a style attribute isn't
    else if (k === "value") n.value = v;
    else if (k === "checked") n.checked = !!v;
    else if (v === true) n.setAttribute(k, "");
    else n.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid === null || kid === undefined || kid === false) continue;
    n.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return n;
}

const SVG_NS = "http://www.w3.org/2000/svg";
const ICONS = {
  month: "M4 5h16v15H4zM4 9h16M9 3v4M15 3v4",
  bank: "M3 10l9-6 9 6M5 10v8M9.5 10v8M14.5 10v8M19 10v8M3 20h18",
  more: "M5 11a1 1 0 1 0 0 2 1 1 0 1 0 0-2zM12 11a1 1 0 1 0 0 2 1 1 0 1 0 0-2zM19 11a1 1 0 1 0 0 2 1 1 0 1 0 0-2z",
  chart: "M4 20V10M10 20V4M16 20v-7M22 20H2",
  plus: "M12 5v14M5 12h14",
  tag: "M3 12V4h8l10 10-8 8L3 12zM7.5 7.5h.01",
  gear: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z",
  left: "M15 18l-6-6 6-6",
  right: "M9 18l6-6-6-6",
  back: "M19 12H5M12 19l-7-7 7-7",
  search: "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM21 21l-4.3-4.3",
  lock: "M6 11h12v10H6zM8 11V7a4 4 0 0 1 8 0v4",
  shield: "M12 3l8 3v6c0 4.6-3.4 8.3-8 9-4.6-.7-8-4.4-8-9V6l8-3z",
  card: "M3 6h18v12H3zM3 10h18M7 15h4",
  worth: "M3 17l6-6 4 4 8-8M15 7h6v6",
};
// The app icon (same as icon.svg: dark wood, a thin gold rim, a gold envelope), drawn inline so it stays crisp.
let logoN = 0;
function logo() {
  const s = document.createElementNS(SVG_NS, "svg"), gid = `logo-wood-${++logoN}`;
  s.setAttribute("viewBox", "0 0 64 64");
  s.setAttribute("class", "logo");
  s.setAttribute("aria-hidden", "true");
  const mk = (tag, attrs, ...kids) => { const n = document.createElementNS(SVG_NS, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); n.append(...kids); return n; };
  s.append(
    mk("defs", {}, mk("linearGradient", { id: gid, x1: 0, y1: 0, x2: 0, y2: 1 },
      mk("stop", { offset: 0, "stop-color": "#3a2c1d" }), mk("stop", { offset: 1, "stop-color": "#1f170f" }))),
    mk("rect", { width: 64, height: 64, rx: 14, fill: `url(#${gid})` }),
    mk("rect", { x: 2.5, y: 2.5, width: 59, height: 59, rx: 12, fill: "none", stroke: "#8a6410", "stroke-width": 1.5 }),
    mk("rect", { x: 12, y: 19, width: 40, height: 28, rx: 4, fill: "none", stroke: "#e8b941", "stroke-width": 4 }),
    mk("path", { d: "M13 21l19 14 19-14", fill: "none", stroke: "#e8b941", "stroke-width": 4, "stroke-linejoin": "round" }));
  return s;
}

function icon(name) {
  const s = document.createElementNS(SVG_NS, "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("fill", "none");
  s.setAttribute("stroke", "currentColor");
  s.setAttribute("stroke-width", "2");
  s.setAttribute("stroke-linecap", "round");
  s.setAttribute("stroke-linejoin", "round");
  s.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(SVG_NS, "path");
  p.setAttribute("d", ICONS[name]);
  s.append(p);
  return s;
}

let fmt = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
function setCurrency(code) {
  moneySymbols = symbolsFor(code || "USD");
  // Always two decimals: CLDR shows a few ISO two-decimal currencies (HUF, COP...) with none, which would round cents away.
  try { fmt = new Intl.NumberFormat(undefined, { style: "currency", currency: code || "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
  catch { fmt = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }); }
}

// Theme: stored on the server per person, cached locally so theme.js can apply it before the page draws.
// Two themes: Bank (dark) and Paper (light). "system" picks one from the device's light/dark setting.
// Accounts saved before the other themes were retired may still say light / dark / noir.
const LEGACY_THEME = { light: "paper", dark: "bank", noir: "bank" };
const darkQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
function resolveTheme(theme) {
  const t = LEGACY_THEME[theme] || theme || "bank";
  return t === "system" ? (darkQuery?.matches ? "bank" : "paper") : t;
}
darkQuery?.addEventListener?.("change", () => { if (S?.user?.theme === "system") applyTheme("system", S.user.accent, S.user.style); });
// Names imported from the old sheet can end in "*" (its "this is a bill" mark). Where the table already shows its
// own bill star, drop the typed one so it doesn't read "Utilities* *".
function starlessName(c) { return c.budget_from_bills ? c.name.replace(/\s*\*+\s*$/, "") || c.name : c.name; }
function applyTheme(theme, accent, style) {
  const d = document.documentElement;
  d.setAttribute("data-theme", resolveTheme(theme));
  d.setAttribute("data-accent", accent || "gold");
  d.classList.toggle("stone", style === "stone");
  try { localStorage.setItem("budget-theme", JSON.stringify({ theme, accent, style })); } catch { /* private mode */ }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", getComputedStyle(d).getPropertyValue("--bg").trim() || "#f6f7f5");
}
function money(cents) { return fmt.format((cents || 0) / 100); }
// "$1,234,567.89" as text with a line-break chance after each thousands comma, for tiles too narrow for a huge
// amount: it wraps whole instead of being cut. The text (and so the accessible name) is unchanged.
const breakAtCommas = (s) => s.split(",").flatMap((part, i, all) => i < all.length - 1 ? [part + ",", el("wbr")] : [part]);
function moneyEl(cents, { signClass = true } = {}) {
  return el("span.num", { class: signClass && cents < 0 ? "neg" : null }, money(cents));
}
// The same, for table cells that must fit a phone however big the amount (category history): it may wrap after
// a thousands comma rather than push the last column past the card's edge.
function moneyWrapEl(cents) {
  const s = moneyEl(cents);
  s.replaceChildren(...breakAtCommas(s.textContent));
  return s;
}
// Strict: a bad amount is refused with a reason, never guessed (see money.js). parseMoney gives cents or
// null; moneyWhy(text, blank) gives the message to show for a null, or `blank` when the box is empty.
let moneySymbols = [];
function parseMoney(s) { const r = parseMoneyEx(s, moneySymbols); return r.error ? null : r.cents; }
function moneyWhy(s, blank = "Enter an amount, like 12.50.") { return String(s ?? "").trim() ? parseMoneyEx(s, moneySymbols).error || blank : blank; }
// Say why next to the box (aria-describedby), clear it as soon as the person types again. Returns msg.
function flagMoney(input, msg) {
  let note = input.nextElementSibling?.classList.contains("money-err") ? input.nextElementSibling : null;
  if (!note) {
    note = el("div.small.money-err", { id: "merr-" + Math.random().toString(36).slice(2, 8), style: "color:var(--bad, #b3261e);margin-top:4px;white-space:normal;font-weight:500" });
    input.after(note);
    input.addEventListener("input", () => { note.textContent = ""; input.removeAttribute("aria-invalid"); input.removeAttribute("aria-describedby"); });
  }
  note.textContent = msg; input.setAttribute("aria-invalid", "true"); input.setAttribute("aria-describedby", note.id);
  return msg;
}
// Show the reason for a bad box: next to it and as a toast. Returns false so callers can `return`.
function badMoney(input, fallback) {
  const msg = flagMoney(input, moneyWhy(input.value, fallback)); toast(msg, true); return false;
}
function centsToInput(c) { return (c / 100).toFixed(2); }
// A search that looks like an amount -> [lo, hi] cents, else null. Same rule as the server's amount_range:
// what you've typed sets the range, so it narrows as you type: "45" = $45.00-45.99, "45.5" = $45.50-45.59,
// "45.57" exactly. $, commas, spaces and a sign are ignored, so refunds and money in match by size.
function amountRange(q) { return amountRangeOf(q, moneySymbols); }
// The server refuses amounts of $100,000,000 or more; anything from $10,000 up asks "are you sure?" first,
// since an extra zero or two is the easiest typo to make and the hardest to spot later.
const MAX_CENTS = 10 ** 10 - 1, BIG_CENTS = 10 ** 6;
// An amount for an input box, with thousands commas so 999,999.00 and 9,999,999.00 don't look alike.
function centsToGrouped(c) { return (c / 100).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }); }
// Tidy a typed amount when the field loses focus ("9999" -> "9,999.00") without changing its value.
function tidyMoneyInput(input) {
  input.addEventListener("blur", () => {
    const c = parseMoney(input.value);
    if (c !== null && Math.abs(c) <= MAX_CENTS) input.value = centsToGrouped(c);
  });
  return input;
}

function ymLabel(ym, short = false) {
  const [y, m] = ym.split("-").map(Number);
  // Short is "Dec 2026", never "Dec 26", which reads as the 26th of December.
  return short ? `${MONTH_NAMES[m - 1].slice(0, 3)} ${y}` : `${MONTH_NAMES[m - 1]} ${y}`;
}
function dateLabel(d) {
  if (!d) return "";
  const [y, m, day] = d.split("-").map(Number);
  return `${MONTH_NAMES[m - 1].slice(0, 3)} ${day}${y !== +todayISO().slice(0, 4) ? ", " + y : ""}`;
}
// "Today" is the household's date from the server (its time zone in Settings → Household), so two
// people in different places, or two tabs, agree on which day and month an entry lands in. Before
// state has loaded, fall back to this device's own local date (toISOString would give UTC's).
function todayISO() {
  if (S?.today) return S.today;
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function deviceZone() { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; } }

function toast(msg, bad = false) {
  dbg.log("toast", { msg, bad });
  $toast.textContent = msg;
  $toast.className = "show" + (bad ? " bad" : "");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => ($toast.className = ""), bad ? 4200 : 2200);
}

// once: a key made when a form opens (newKey()). Saves sent with it can't be added twice: pressing Save
// again after a dropped connection gets the first result back. The key includes a fingerprint of what's
// sent, so a retry with different values (a corrected amount) counts as a new save.
const newKey = () => (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`);
function fingerprint(text) {  // FNV-1a, enough to tell two saves apart
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
  return h.toString(36);
}
async function api(method, path, body, { once, stepUp } = {}) {
  const opts = { method, headers: { "X-Budget": "1" }, credentials: "same-origin" };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  if (once) opts.headers["Idempotency-Key"] = `${once}:${fingerprint(opts.body || "")}`;
  const t0 = performance.now();
  const rec = (status, extra) => {
    if (!dbg.s || path.startsWith("/api/debug")) return;
    const sent = body !== undefined && method !== "GET" && !DBG_PRIVATE.some((p) => path.startsWith(p)) ? { body } : {};
    dbg.log("api", { m: method, p: path, s: status, ms: Math.round(performance.now() - t0), ...sent, ...extra });
  };
  let r;
  try { r = await fetch(path, opts); }
  catch {
    rec(0, { err: navigator.onLine === false ? "offline" : "no answer" });
    // No answer at all (no signal, server down). Say plainly whether anything could have been saved.
    const offline = navigator.onLine === false;
    if (method === "GET") throw new Error(offline ? "You're offline, so Banktab can't load right now. Try again when you have signal."
      : "Couldn't reach Banktab. Check your connection and try again.");
    throw new Error(offline ? "You're offline, so this wasn't saved. Everything you typed is still here: try again when you have signal."
      : "Couldn't reach Banktab, so this may not have saved. Press Save again when you have signal: if it did go through, it won't be added twice.");
  }
  // A "password again" prompt gets a 401 for a wrong password or code: that's an error message in the
  // dialog, not a logout. Only a real "Please log in" answer means the session ended.
  const wrongStepUp = stepUp && r.status === 401 && (await r.clone().json().catch(() => null))?.detail !== "Please log in";
  if (r.status === 401 && !path.startsWith("/api/login") && !wrongStepUp) {  // a wrong password or code is just an error message
    rec(401, { err: "logged out" });
    S = null;
    // The login ended mid-form (expired, or signed out from another device): keep what was typed so it's
    // back on the form after logging in. Only in this browser tab (sessionStorage), and only for a day.
    const kept = method !== "GET" && keepDraft();
    closeAllModals();   // after the draft is kept: a box may hold the form being saved
    if (!isPublicRoute()) renderLogin().then(() => kept && toast("Your login ended, so that wasn't saved. Log in again and what you typed will be back on the form."));
    throw new Error("Please log in");
  }
  const data = r.headers.get("content-type")?.includes("json") ? await r.json() : null;
  if (!r.ok) {
    let msg = data?.detail;
    if (Array.isArray(msg)) msg = msg.map((d) => d.msg).join(", ");
    rec(r.status, { err: msg || null });
    throw new Error(msg || `Something went wrong (${r.status})`);
  }
  rec(r.status, { size: Number(r.headers.get("content-length")) || undefined });
  return data;
}

// ------------------------------------------------------------------ debug mode
// Settings → Account → Debug mode records one flow on this device, to help track down a problem: the
// screens opened, what was tapped, which fields changed (never what was typed in them), what each save
// sent and got back, red messages and browser errors, plus notes left with "Something's wrong". Steps are
// sent to this Banktab server in small batches and kept there 7 days. Secret fields are blanked here and
// again on the server; login, password and two-step screens never send what's on the form.
const DBG_KEY = "banktab.debug";
const DBG_SECRET = /pass|totp|recovery|token|secret|cookie|authori|^(code|key|otp|current|new)$/i;
const DBG_PRIVATE = ["/api/login", "/api/signup", "/api/forgot", "/api/reset", "/api/join", "/api/account/password", "/api/account/2fa", "/api/household/backup"];
const APP_V = new URL(import.meta.url).searchParams.get("v") || "";
function dbgScrub(v, depth = 0) {
  if (depth > 6) return "…";
  if (Array.isArray(v)) return v.slice(0, 200).map((x) => dbgScrub(x, depth + 1));
  if (v && typeof v === "object") return Object.fromEntries(Object.entries(v).slice(0, 60).map(([k, x]) => [k, DBG_SECRET.test(k) ? "•••" : dbgScrub(x, depth + 1)]));
  return typeof v === "string" ? v.slice(0, 20000) : v;
}
const dbg = {
  s: null,        // { id, until } while on
  buf: [],
  timer: 0,
  sending: false,
  load() {
    try {
      const s = JSON.parse(localStorage.getItem(DBG_KEY) || "null");
      if (s && s.until > Date.now()) { this.s = s; this.buf = JSON.parse(sessionStorage.getItem(DBG_KEY) || "[]"); }
      else localStorage.removeItem(DBG_KEY);
    } catch { /* private mode: debug mode just can't be used */ }
  },
  on() { if (this.s && this.s.until <= Date.now()) this.end(); return !!this.s; },
  set(row) {
    this.s = { id: row.id, until: Date.now() + row.left_s * 1000 };
    try { localStorage.setItem(DBG_KEY, JSON.stringify(this.s)); } catch { /* fine */ }
  },
  end() {
    this.s = null; this.buf = []; clearTimeout(this.timer);
    try { localStorage.removeItem(DBG_KEY); sessionStorage.removeItem(DBG_KEY); } catch { /* fine */ }
    document.querySelectorAll(".dbar").forEach((b) => b.remove());
  },
  keep() { try { sessionStorage.setItem(DBG_KEY, JSON.stringify(this.buf)); } catch { /* fine */ } },
  log(k, data = {}) {
    if (!this.on()) return;
    this.buf.push({ k, t: new Date().toISOString(), ...dbgScrub(data) });
    if (this.buf.length > 600) this.buf.splice(0, this.buf.length - 600);
    this.keep();
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.flush(), k === "error" ? 300 : 5000);
  },
  // Its own fetch (not api()), so sending steps isn't itself recorded and never shows an error.
  async flush(keepalive = false) {
    if (!this.on() || !this.buf.length || this.sending) return;
    this.sending = true;
    const batch = [];
    let size = 0;
    for (const e of this.buf) {
      const n = JSON.stringify(e).length;
      if (batch.length && (batch.length >= 200 || size + n > (keepalive ? 60000 : 200000))) break;
      batch.push(e); size += n;
    }
    try {
      const r = await fetch(`/api/debug/${this.s.id}/events`, { method: "POST", keepalive, credentials: "same-origin",
        headers: { "X-Budget": "1", "Content-Type": "application/json" }, body: JSON.stringify({ events: batch }) });
      if (r.ok) { this.buf.splice(0, batch.length); this.keep(); }
      else if (r.status === 404 || r.status === 409) {
        const d = await r.json().catch(() => null);
        this.end();
        if (d?.detail) toast(d.detail);
      }
      // 401 (logged out) or a server hiccup: keep the steps and try again later.
    } catch { /* offline: keep them */ }
    this.sending = false;
    if (this.on() && this.buf.length) { clearTimeout(this.timer); this.timer = setTimeout(() => this.flush(), 5000); }
  },
  async stop(quiet = false) {
    if (!this.s) return;
    await this.flush();
    try { await api("POST", `/api/debug/${this.s.id}/stop`); } catch { /* it ends by itself anyway */ }
    this.end();
    if (!quiet) toast("Debug mode is off");
  },
};
dbg.load();

function dbgDevice() {
  const ua = navigator.userAgent;
  const os = (ua.match(/iPhone|iPad|Android|Windows|Mac OS X|CrOS|Linux/) || ["Other"])[0].replace("Mac OS X", "Mac").replace("CrOS", "ChromeOS");
  const br = /Edg\//.test(ua) ? "Edge" : /Firefox\/|FxiOS/.test(ua) ? "Firefox" : /OPR\//.test(ua) ? "Opera"
    : /Chrome\/|CriOS/.test(ua) ? (/Brave/.test(ua) ? "Brave" : "Chrome") : /Safari\//.test(ua) ? "Safari" : "Browser";
  const theme = document.documentElement.dataset.theme === "paper" ? "Paper" : "Bank";
  return `${os} · ${br} · ${innerWidth}×${innerHeight} · ${theme} theme`;
}
const dbgLeft = () => {
  const m = Math.max(0, Math.ceil(((dbg.s?.until || 0) - Date.now()) / 60000));
  return m >= 60 ? `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ""}` : `${m} min`;
};
const dbgUntil = () => new Date(dbg.s.until).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });

function dbgBar() {
  return el("div.dbar", { role: "status" },
    el("span.dbar-dot", { "aria-hidden": "true" }),
    el("span", { title: "Debug mode is recording this device" }, el("b", {}, "Debug", el("span.dbar-wide", {}, " mode")), " · ", el("span.dbar-left", {}, dbgLeft()), el("span.dbar-wide", {}, " left")),
    el("span.dbar-sp"),
    el("button.btn.sm.primary", { type: "button", "data-dbg": "1", onclick: dbgNote }, "Something's wrong"),
    el("button.btn.sm", { type: "button", "data-dbg": "1", onclick: async () => { await dbg.stop(); if (location.hash.startsWith("#/settings")) render(); } }, "Stop"));
}
setInterval(() => {
  const bars = document.querySelectorAll(".dbar");
  if (!bars.length) return;
  if (!dbg.on()) return;
  bars.forEach((b) => { const l = b.querySelector(".dbar-left"); if (l) l.textContent = dbgLeft(); });
}, 15000);

function dbgNote() {
  // The text of the screen as it is now (not the dialog). Pop-ups that show secrets (two-step setup,
  // recovery codes) are outside #app, so they're never part of it.
  const screen = (($app.querySelector("main") || $app).innerText || "").replace(/\n{3,}/g, "\n\n").slice(0, 20000);
  const text = el("textarea.input", { rows: 4, maxlength: 2000, placeholder: "e.g. I moved $50 to Gas but Gas still shows the old amount", "aria-label": "What went wrong" });
  const inc = el("input", { type: "checkbox", checked: true });
  const close = modal("Something's wrong", el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      if (!text.value.trim()) { text.focus(); return toast("Add a few words about what went wrong", true); }
      dbg.log("note", { text: text.value.trim(), hash: location.hash, ...(inc.checked ? { screen } : {}) });
      await dbg.flush();
      close();
      toast("Noted. Keep going, or press Stop when you're done.");
    },
  },
    el("p.muted", { style: "margin:0" }, "What did you expect to happen? A few words is plenty."),
    text,
    el("label.dbg-check", {}, inc, el("span", {}, "Include the text on this screen",
      el("span.small.faint", { style: "display:block" }, "So the numbers you're looking at can be checked against the saved ones. Never includes passwords or codes."))),
    el("div.actions", {}, el("button.btn", { type: "button", onclick: () => close() }, "Cancel"), el("button.btn.primary", { type: "submit" }, "Save note"))));
}

// What was tapped and which fields changed. Labels only: never what was typed.
const dbgLabel = (n) => (n.getAttribute("aria-label") || n.title || n.innerText || n.value && n.type === "submit" && n.value || n.name || n.id || n.tagName.toLowerCase()).trim().replace(/\s+/g, " ").slice(0, 80);
document.addEventListener("click", (e) => {
  if (!dbg.s || !(e.target instanceof Element) || e.target.closest("[data-dbg]")) return;
  let n = e.target.closest("button,a,summary,label,select,input,textarea,[role=button],[role=menuitem],[role=tab]");
  if (!n) {  // a tappable row or tile; a tap on empty space isn't recorded
    n = e.target;
    while (n && n !== document.body && getComputedStyle(n).cursor !== "pointer") n = n.parentElement;
    if (!n || n === document.body) return;
  }
  dbg.log("tap", { what: dbgLabel(n), tag: n.tagName.toLowerCase(), ...(n.tagName === "A" && n.getAttribute("href") ? { href: n.getAttribute("href") } : {}) });
}, true);
document.addEventListener("change", (e) => {
  const n = e.target;
  if (!dbg.s || !(n instanceof Element) || n.closest("[data-dbg]")) return;
  const field = n.getAttribute("aria-label") || n.closest(".field")?.querySelector("label")?.innerText || n.name || n.placeholder || n.id || n.type;
  const extra = n.type === "checkbox" || n.type === "radio" ? { checked: n.checked }
    : n.tagName === "SELECT" ? { picked: n.selectedOptions[0]?.textContent?.slice(0, 80) } : {};
  dbg.log("change", { field: String(field).trim().slice(0, 80), type: n.type || n.tagName.toLowerCase(), ...extra });
}, true);
window.addEventListener("error", (e) => dbg.log("error", { msg: e.message, src: `${e.filename}:${e.lineno}:${e.colno}`, stack: e.error?.stack?.slice(0, 4000) }));
window.addEventListener("unhandledrejection", (e) => dbg.log("error", { msg: String(e.reason?.message || e.reason), stack: e.reason?.stack?.slice(0, 4000) }));
document.addEventListener("visibilitychange", () => { if (document.hidden) dbg.flush(true); });
window.addEventListener("pagehide", () => dbg.flush(true));

async function dbgStart() {
  const r = await api("POST", "/api/debug/start", { device: dbgDevice() });
  dbg.buf = [];
  dbg.set(r);
  dbg.log("info", { ua: navigator.userAgent, screen: `${screen.width}×${screen.height}`, window: `${innerWidth}×${innerHeight}`,
    tz: Intl.DateTimeFormat().resolvedOptions().timeZone, offset: -new Date().getTimezoneOffset(),
    theme: document.documentElement.dataset.theme, accent: document.documentElement.dataset.accent, app: APP_V,
    standalone: matchMedia("(display-mode: standalone)").matches, online: navigator.onLine });
}

const utcDate = (s) => new Date(s.replace(" ", "T") + "Z");
function debugCard() {
  const card = el("div.card.pad.form", { style: "max-width:520px;margin-bottom:14px" }, el("h2.card-title", {}, "Debug mode"), el("p.faint.small", {}, "Loading…"));
  const act = (fn) => async (e) => { e.currentTarget.disabled = true; try { await fn(); } catch (x) { toast(x.message, true); } render(); };
  api("GET", "/api/debug").then(({ sessions, keep_days }) => {
    const live = sessions.find((s) => s.active);
    if (dbg.s && (!live || live.id !== dbg.s.id)) dbg.end();          // ended elsewhere or ran out
    if (live && dbg.s?.id === live.id) dbg.set(live);                   // keep the timer in step with the server
    const what = el("ul.small.muted", { style: "margin:4px 0 0;padding-left:18px" },
      el("li", {}, "Records the screens you open, the buttons you press, what each save sent and got back, and any errors. Not what you type, until you save it."),
      el("li", {}, "Only for you, on this device. It turns itself off after an hour."),
      el("li", {}, `Kept on your Banktab server only, never sent anywhere else, and deleted after ${keep_days} days.`),
      el("li", {}, "Never records passwords, two-step codes or recovery codes."));
    const head = (on) => el("h2.card-title", {}, "Debug mode ", el("span.pill", { class: on ? "open" : null }, on ? "On" : "Off"));
    if (dbg.on()) {
      card.replaceChildren(head(true),
        el("p.muted", { style: "margin:0" }, `Recording on this device until ${dbgUntil()} (${dbgLeft()} left). Go through the steps that went wrong, and tap `,
          el("b", {}, "Something's wrong"), " in the bar at the top when you see it."),
        el("p.small.faint", { style: "margin:0" }, `${live.steps + dbg.buf.length} steps · ${live.notes} note${live.notes === 1 ? "" : "s"} so far. When you're done, turn it off and ask whoever runs your Banktab server to check your debug session.`),
        el("div.actions", {},
          el("button.btn.primary", { type: "button", "data-dbg": "1", onclick: act(() => dbg.stop()) }, "Turn off"),
          el("button.btn", { type: "button", "data-dbg": "1", onclick: act(async () => { dbg.set(await api("POST", `/api/debug/${dbg.s.id}/extend`)); toast(`Debug mode now runs until ${dbgUntil()}`); }) }, "Add an hour")));
    } else if (live) {
      card.replaceChildren(head(true),
        el("p.muted", { style: "margin:0" }, `On for another device (${live.device || "another browser"}) until ${utcDate(live.ends_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}. This device isn't being recorded.`),
        el("div.actions", {},
          el("button.btn", { type: "button", onclick: act(() => api("POST", `/api/debug/${live.id}/stop`)) }, "Turn it off there"),
          el("button.btn.primary", { type: "button", onclick: act(async () => { await api("POST", `/api/debug/${live.id}/stop`); await dbgStart(); }) }, "Record this device instead")));
    } else {
      card.replaceChildren(head(false),
        el("p.muted", { style: "margin:0" }, "Found something that looks wrong or doesn't work? Turn this on, do the thing again, and tap ",
          el("b", {}, "Something's wrong"), " where it happens. Banktab writes down each step so the problem can be traced and fixed."),
        what,
        el("div.actions", {}, el("button.btn.primary", { type: "button", onclick: act(dbgStart) }, "Turn on for 1 hour")));
    }
    const past = sessions.map((s) => el("div.dbg-sess", {},
      el("div", {}, el("b", {}, utcDate(s.started_at).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })),
        s.active ? " · on now" : ` · ${Math.max(1, Math.round((utcDate(s.ended_at || s.ends_at) - utcDate(s.started_at)) / 60000))} min`,
        el("div.small.faint", {}, `${s.steps} steps · ${s.notes} note${s.notes === 1 ? "" : "s"}${s.device ? " · " + s.device : ""}`)),
      el("button.btn.sm", { type: "button", "data-dbg": "1", onclick: () => confirmBox("Delete this debug session?", "Its recorded steps and notes are deleted from the server now, instead of after a week.", "Delete",
        async () => { await api("DELETE", `/api/debug/${s.id}`); if (dbg.s?.id === s.id) dbg.end(); toast("Deleted"); render(); }, true) }, "Delete")));
    if (past.length) card.append(el("div", { style: "margin-top:6px" }, el("div.small.faint", {}, `Recent sessions (each is deleted ${keep_days} days after it starts)`), past));
  }).catch((x) => card.replaceChildren(el("h2.card-title", {}, "Debug mode"), el("p.err", {}, x.message)));
  return card;
}

async function loadState(ym) {
  S = await api("GET", "/api/state" + (ym ? `?ym=${ym}` : ""));
  setCurrency(S.household.currency);
  if (S.user.theme !== loadState.theme || S.user.accent !== loadState.accent || S.user.style !== loadState.style) {
    applyTheme(S.user.theme, S.user.accent, S.user.style);
    loadState.theme = S.user.theme; loadState.accent = S.user.accent; loadState.style = S.user.style;
  }
  return S;
}
// Household roles (docs/DECISIONS/0021-household-roles.md). S.me comes from the server's one
// permission map; the server checks every request again, so hiding a control is a courtesy, not the lock.
const can = (action) => !!S?.me?.can?.includes(action);
const myRole = () => S?.me?.role || S?.user?.role;
const roleName = () => S?.me?.label || "";
// Owner and Partner change any entry. A Member changes only spending they added, never a move.
const mayEditTx = (t) => can("spend") && (myRole() !== "member" || (t.kind !== "move" && t.entered_by === S.user.id));
// Says why a screen is read-only for this person (empty for Owner and Partner).
const readOnlyWhy = () => myRole() === "viewer" ? "Your role (Viewer) can see the budget and balances but can't change anything. Ask the household Owner if you need something changed."
  : myRole() === "member" ? "Your role (Member) can see the budget and add spending, and can change only the entries you added. Ask the household Owner for anything else."
  : "";
// One line explaining a read-only screen or a hidden control.
const roleNote = (text) => el("div.banner.info", { role: "status" }, el("div.grow", {}, text));
// Deleting a vault, card or tracker asks a Partner for their password again (password step-up); the Owner goes straight through.
function deleteBox({ title, text, okLabel = "Delete" }, send) {
  if (S?.me?.step_up?.includes("delete"))
    return stepUpBox({ title, okLabel, why: text + " As a Partner, Banktab asks for your password before deleting.",
      run: (creds) => send(creds) });
  return confirmBox(title, text, okLabel, () => send({}), true);
}

const catById = (id) => S.categories.find((c) => c.id === id);
const tagById = (id) => S.tags.find((t) => t.id === id);
const openMonths = () => S.months.filter((m) => m.status === "open").map((m) => m.ym);
const latestOpen = () => openMonths().slice(-1)[0];
const monthStatus = (ym) => S.months.find((m) => m.ym === ym)?.status;

function go(hash) { if (location.hash === hash) render(); else location.hash = hash; }

// "This month": the month holding today if the household has it yet, otherwise the latest open one.
function currentYm() {
  const t = todayISO().slice(0, 7);
  return monthStatus(t) ? t : (latestOpen() || S.months.at(-1)?.ym || t);
}
const viewYm = () => (viewing.ym && monthStatus(viewing.ym) ? viewing.ym : currentYm());
const reportsHref = () => `#/reports?by=${viewing.kind}&p=${periodOf(viewing.kind, viewing.ym || currentYm())}`;

// ------------------------------------------------------------------ chrome

// Navigation: a left sidebar on a laptop; on a phone a bottom bar of Bank, Month, the round + Add in the
// middle, Reports, and More (Trackers, Emergency fund, Cards and Settings, in a small pop-up menu).

// Side-rail tags: a named set of categories (Monthly bills, Upcoming trip, a person...) that filters the
// Bank and Month pages. Saved for the whole household; which one is picked is remembered per device.
// A category can be in any number of tags, and picking one never moves money or changes a total's maths.
const TAG_ON_KEY = "banktab.railTag", RAIL_WIDE_KEY = "banktab.railWide";
const TAG_ICONS = [["letter", "First letter"], ["coins", "Coins"], ["house", "House"], ["pouch", "Pouch"], ["scroll", "Scroll"], ["shield", "Shield"], ["chest", "Chest"]];
const railTags = () => S?.category_tags || [];
function activeTag() {
  let id = null;
  try { id = +localStorage.getItem(TAG_ON_KEY) || null; } catch { /* private mode */ }
  return railTags().find((t) => t.id === id) || null;
}
const tagFilterPage = () => /^#\/(bank|month)(\/|$)/.test(location.hash || "#/bank");
const inTag = (c) => { const t = activeTag(); return !t || t.category_ids.includes(c.id); };
function pickTag(id) {
  try { id ? localStorage.setItem(TAG_ON_KEY, String(id)) : localStorage.removeItem(TAG_ON_KEY); } catch { /* fine */ }
  if (tagFilterPage()) render(); else go(`#/bank/${viewYm()}`);
}
function tagBadge(t) {
  return t.icon && t.icon !== "letter" ? pixIcon(t.icon) : el("span.pt-letter", { "aria-hidden": "true" }, (t.name.trim()[0] || "?").toUpperCase());
}
// Make or change a tag: its name, icon, and which categories it shows.
function tagEditor(tag) {
  const isNew = !tag, t = tag || { name: "", icon: "letter", category_ids: [] };
  const err = el("p.err", { role: "alert" });
  const name = el("input.input", { id: "tag-name", value: t.name, maxlength: 40, placeholder: "e.g. Upcoming trip, Paintball, Rachel", autocomplete: "off" });
  let icon = t.icon;
  const iconBtns = TAG_ICONS.map(([k, label]) => el("button.tag-ic", { type: "button", title: label, "aria-label": label, "aria-pressed": String(k === icon),
    class: k === icon ? "on" : null, onclick: () => { icon = k; iconBtns.forEach((b, i) => { const on = TAG_ICONS[i][0] === k; b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); }); } },
    k === "letter" ? el("span.pt-letter", {}, "A") : pixIcon(k)));
  const groups = {};
  for (const c of S.categories.filter((c) => !c.archived || t.category_ids.includes(c.id))) (groups[c.archived ? "Retired" : c.grp || "Other"] ||= []).push(c);
  const boxes = [];
  const picks = groupOrder(groups, ["Retired"]).map((g) => el("fieldset.tag-grp", {}, el("legend", {}, gIcon(g), " ", g),
    groups[g].map((c) => { const b = el("input", { type: "checkbox", checked: t.category_ids.includes(c.id) }); b.dataset.id = c.id; boxes.push(b);
      return el("label.check", {}, b, el("span", {}, c.name)); })));
  const count = el("span.small.faint", {});
  const recount = () => { const n = boxes.filter((b) => b.checked).length; count.textContent = n ? `${n} categor${n === 1 ? "y" : "ies"} picked` : "Pick at least one category"; };
  boxes.forEach((b) => b.addEventListener("change", recount)); recount();
  const saveBtn = el("button.btn.primary", { type: "submit" }, isNew ? "Make tag" : "Save");
  const close = modal(isNew ? "New tag" : `Edit “${t.name}”`, el("form.form.tag-form", {
    onsubmit: async (e) => {
      e.preventDefault(); err.textContent = "";
      const ids = boxes.filter((b) => b.checked).map((b) => +b.dataset.id);
      if (!name.value.trim()) { err.textContent = "Give the tag a name."; name.focus(); return; }
      if (!ids.length) { err.textContent = "Pick at least one category for the tag to show."; return; }
      saveBtn.disabled = true;
      try {
        const body = { name: name.value, icon, category_ids: ids };
        const r = isNew ? await api("POST", "/api/category-tags", body) : await api("PUT", `/api/category-tags/${t.id}`, body);
        await loadState(S.summary.ym); close(); pickTag(isNew ? r.id : t.id);
        toast(isNew ? `Made the ${name.value.trim()} tag` : "Tag saved");
      } catch (x) { err.textContent = x.message; saveBtn.disabled = false; }
    } },
    el("p.small.muted", { style: "margin:0" }, "A tag is a quick filter for the Bank and Month pages. Pick the categories it shows: a category can be in any number of tags, and no money moves. Everyone in the household sees the same tags."),
    el("div.field", {}, el("label", { for: "tag-name" }, "Name"), name),
    el("div.field", {}, el("span.label-row", {}, "Icon"), el("div.tag-icons", { role: "group", "aria-label": "Icon" }, iconBtns)),
    el("div.field", {}, el("span.label-row", {}, "Categories ", count), el("div.tag-picks", {}, picks)),
    err,
    el("div.actions", {},
      isNew ? null : el("button.btn.danger", { type: "button", onclick: () => confirmBox(`Delete the ${t.name} tag?`,
        "Only the tag goes. Its categories, their money and every entry stay exactly as they are.", "Delete tag",
        async () => { const wasOn = activeTag()?.id === t.id; await api("DELETE", `/api/category-tags/${t.id}`); close();
          await loadState(S.summary.ym); if (wasOn) pickTag(null); else render(); toast("Tag deleted"); }, true) }, "Delete tag"),
      el("span.grow", {}),
      el("button.btn", { type: "button", onclick: () => close() }, "Cancel"), saveBtn)));
  name.focus();
}
// The rail's middle shows one list at a time: tags normally, the vaults on the Net worth pages
// ("← Tags" switches back for that visit). Net worth and the Emergency fund are always pinned at the bottom.
// A Tags | Vaults switch sits on top: it follows the page (Vaults on the Net worth pages, Tags elsewhere)
// and can be flipped on any page without leaving it. Moving to another screen goes back to the page's default.
let railPick = null, railPickScreen = null;
function tagRail(active) {
  if (active !== railPickScreen) { railPick = null; railPickScreen = active; }
  const mode = railPick || (active === "networth" || active === "fund" ? "vaults" : "tags");
  const flip = (m) => {
    railPick = m;
    document.querySelector(".nav .pt-rail")?.replaceWith(tagRail(active));
    fitRail();
    document.querySelector(`.pt-tabs [data-m="${m}"]`)?.focus();
  };
  const tab = (m, label, ic) => el("button.pt-tab", { type: "button", role: "tab", "data-m": m, "aria-selected": String(mode === m),
    class: mode === m ? "on" : null, title: label, "data-tip": label, onclick: () => { if (mode !== m) flip(m); } },
    icon(ic), el("span", {}, label));
  return el("div.pt-rail", {},
    el("div.pt-tabs", { role: "tablist", "aria-label": "Side list" }, tab("tags", "Tags", "tag"), tab("vaults", "Vaults", "worth")),
    ...(mode === "vaults" ? vaultList() : tagList()), railAnchor(), userBadge());
}
function tagList() {
  const on = activeTag(), here = tagFilterPage(), tags = railTags();
  const list = el("div.pt-list", {}, tags.map((t) => {
    const picked = on && on.id === t.id;
    return el("button.pt-slot", { type: "button", class: picked ? (here ? "on" : "on-dim") : null,
      title: `${t.name}: shows ${t.category_ids.length} categor${t.category_ids.length === 1 ? "y" : "ies"}` + (picked ? (here ? " (showing now; click to show everything)" : " (picked; filters Bank and Month)") : ""),
      "data-tip": t.name, "aria-pressed": String(!!picked), onclick: () => pickTag(picked && here ? null : t.id),
      oncontextmenu: (e) => { e.preventDefault(); tagEditor(t); } },
      tagBadge(t), el("span.pt-nm", {}, t.name));
  }));
  return [
    el("button.pt-arrow", { type: "button", "aria-label": "Scroll tags up", "data-d": "-1" }, "▲"),
    list,
    el("button.pt-arrow", { type: "button", "aria-label": "Scroll tags down", "data-d": "1" }, "▼"),
    el("button.pt-slot.pt-add", { type: "button", title: tags.length ? "New tag" : "New tag: a quick filter for a set of categories, like Monthly bills or Upcoming trip",
      "data-tip": tags.length ? "New tag" : "New tag (a quick filter for a set of categories)", onclick: () => tagEditor(null) },
      el("span.pt-letter", {}, "+"), el("span.pt-nm", {}, "New tag"))];
}
// Phones have no side rail: the same tags sit as a row of chips above the group tabs.
function tagChips() {
  const on = activeTag(), tags = railTags();
  return el("div.tag-chips", { role: "group", "aria-label": "Tags" },
    tags.map((t) => el("button.chip", { type: "button", class: on && on.id === t.id ? "on" : null, "aria-pressed": String(!!on && on.id === t.id),
      onclick: () => pickTag(on && on.id === t.id ? null : t.id) }, tagBadge(t), " ", t.name)),
    el("button.chip.tag-new", { type: "button", onclick: () => tagEditor(null) }, "+ Tag"));
}
// Off-budget accounts get their own rail section, so they never read as part of the Bank.
const VAULT_ICON = { cash: "shield", invest: "coins", retire: "scroll", property: "house", debt: "chest", other: "pouch" };
const VAULT_KIND = { cash: "Cash & savings", invest: "Investments", retire: "Retirement", property: "Property", debt: "Debts", other: "Other" };
const VAULT_ORDER = ["cash", "invest", "retire", "property", "other", "debt"];
// Net worth for the rail, kept a minute so moving between pages doesn't refetch every time.
let NW = null, nwAt = 0;
async function loadNetWorth(force = false) {
  if (!force && NW && Date.now() - nwAt < 60_000) return NW;
  NW = await api("GET", "/api/networth"); nwAt = Date.now();
  return NW;
}
const vaultHref = (v) => v.builtin ? "#/fund" : `#/vault/${v.id}`;
const ownerName = (nw, id) => id ? (nw.members.find((m) => m.id === id)?.name || "Someone") : "Joint";
function vaultSlot(v, nw) {
  const here = location.hash.split("?")[0] === vaultHref(v);
  const who = v.owner_id ? ownerName(nw, v.owner_id) : "";
  return el("a.pt-slot.pt-vault", { href: vaultHref(v), class: [v.kind === "debt" ? "pt-debt" : "", here ? "on" : ""].join(" ").trim() || null,
    title: `${v.name}${who ? ` (${who})` : ""}: ${v.value_cents == null ? "no balance yet" : money(v.value_cents)}`, "data-tip": `${v.name} · ${v.value_cents == null ? "no balance yet" : money(v.value_cents)}` },
    pixIcon(VAULT_ICON[v.kind] || "pouch"),
    el("span.pt-nm2", {}, el("span.pt-nm", {}, v.name), el("span.pt-bal.num", {}, v.value_cents == null ? (v.builtin ? "set it up" : "no balance yet") : money(v.value_cents))),
    who ? el("span.pt-own", { "aria-hidden": "true" }, who[0].toUpperCase()) : null);
}
// The Vaults side of the switch: every vault that makes up net worth.
function vaultList() {
  const list = el("div.pt-list.pt-vlist", {});
  if (matchMedia("(min-width: 860px)").matches) loadNetWorth().then((nw) => {
    const ef = nw.vaults.find((v) => v.builtin) || { id: "fund", builtin: true, name: "Emergency fund", kind: "cash", owner_id: null, value_cents: null };
    const rest = VAULT_ORDER.flatMap((k) => nw.vaults.filter((v) => v.kind === k && !v.builtin));
    list.replaceChildren(...[ef, ...rest].map((v) => vaultSlot(v, nw)));
    fitRail();
  }).catch(() => {});
  return [
    el("button.pt-arrow", { type: "button", "aria-label": "Scroll vaults up", "data-d": "-1" }, "▲"),
    list,
    el("button.pt-arrow", { type: "button", "aria-label": "Scroll vaults down", "data-d": "1" }, "▼"),
    el("button.pt-slot.pt-add", { type: "button", title: "Add a vault: savings, a brokerage or 401(k), your home, a loan", "data-tip": "Add vault",
      onclick: () => vaultEditor(null) }, el("span.pt-letter", {}, "+"), el("span.pt-nm", {}, "Add vault"))];
}
// Pinned above the signed-in pill: Net worth. Clicking it lists the vaults that make it up (the Emergency fund among them).
function railAnchor() {
  const bal = el("span.pt-bal.num", {});
  const a = el("a.pt-slot.pt-vault.pt-nw", { href: "#/networth", class: location.hash.split("?")[0] === "#/networth" ? "on" : null,
    title: "Net worth: everything in your vaults, minus what you owe (not the budget)", "data-tip": "Net worth",
    onclick: () => {   // always shows the vaults, even when already on the page with Tags picked
      railPick = "vaults"; railPickScreen = "networth";
      if (location.hash.split("?")[0] === "#/networth") { document.querySelector(".nav .pt-rail")?.replaceWith(tagRail("networth")); fitRail(); }
    } },
    pixIcon("crown"), el("span.pt-nm2", {}, el("span.pt-nm", {}, "Net worth"), bal));
  if (matchMedia("(min-width: 860px)").matches) loadNetWorth().then((nw) => {
    bal.textContent = money(nw.total_cents);
    a.dataset.tip = `Net worth · ${money(nw.total_cents)}`;
  }).catch(() => {});
  return el("div.pt-vaults", {}, a);
}
// The rail's list (tags, or vaults on the Net worth pages) gets the space left under the pages: whole rows (a slot is
// never cut in half) and scrolls with its ▲▼ arrows; no scroll bar is drawn. Arrows only show when needed.
function fitRail() {
  const nav = document.querySelector(".nav"), rail = nav?.querySelector(".pt-rail");
  if (!rail || !matchMedia("(min-width: 860px)").matches) return;
  const lists = [...rail.querySelectorAll(".pt-list")];
  const arrowsOf = (l) => [l.previousElementSibling, l.nextElementSibling].filter((a) => a?.classList.contains("pt-arrow"));
  const slotH = (l) => l.firstElementChild?.offsetHeight || 40;
  nav.classList.add("pt-measure");
  // Arrows go only on a list that can't show every row; they cost space, so lay out again with them.
  const lay = (arrowed) => {
    lists.forEach((l, i) => { l.style.height = "0px"; arrowsOf(l).forEach((a) => { a.style.display = arrowed.has(i) ? "" : "none"; }); });
    let free = rail.getBoundingClientRect().bottom - rail.lastElementChild.getBoundingClientRect().bottom;
    const rows = lists.map(() => 0), need = lists.map((l) => l.children.length);
    for (let more = true; more;) {
      more = false;
      lists.forEach((l, i) => {
        const cost = slotH(l) + (rows[i] ? 4 : 0);
        if (rows[i] < need[i] && free >= cost) { rows[i]++; free -= cost; more = true; }
      });
    }
    lists.forEach((l, i) => { l.style.height = rows[i] ? `${rows[i] * slotH(l) + (rows[i] - 1) * 4}px` : "0px"; l.style.maxHeight = "none"; });
    return rows;
  };
  const arrowed = new Set();
  for (let pass = 0; pass < 3; pass++) {
    const rows = lay(arrowed), short = lists.map((_, i) => i).filter((i) => rows[i] < lists[i].children.length && !arrowed.has(i));
    if (!short.length) {
      rows.forEach((r, i) => { if (!r) arrowsOf(lists[i]).forEach((a) => { a.style.display = "none"; }); });   // nothing to scroll
      break;
    }
    short.forEach((i) => arrowed.add(i));
  }
  nav.classList.remove("pt-measure");
  for (const l of lists) {
    const [up, down] = arrowsOf(l);
    const sync = () => {
      const more = l.scrollHeight > l.clientHeight + 1;
      if (up) up.style.visibility = more && l.scrollTop > 1 ? "visible" : "hidden";
      if (down) down.style.visibility = more && l.scrollTop + l.clientHeight < l.scrollHeight - 1 ? "visible" : "hidden";
      if (!more) arrowsOf(l).forEach((a) => { a.style.display = "none"; });
    };
    for (const a of arrowsOf(l)) a.onclick = () => l.scrollBy({ top: +a.dataset.d * (slotH(l) + 4), behavior: "smooth" });
    l.onscroll = sync;
    l.querySelector(".on")?.scrollIntoView({ block: "nearest" });
    sync();
  }
}
window.addEventListener("resize", () => fitRail());
// Who is signed in, pinned at the bottom of the rail (the household's name stays at the top).
function userBadge() {
  const full = S.user.display_name || S.user.username, first = full.split(/\s+/)[0] || full;
  const logout = async () => { forgetDrafts(); await dbg.stop(true); await api("POST", "/api/logout"); S = null; location.hash = "#/login"; };
  const menu = el("div.ub-menu", { role: "menu", hidden: true },
    el("div.ub-who", {}, el("b", {}, full), el("span.small.faint", {}, S.user.email || S.user.username)),
    el("a", { href: "#/settings?tab=account", role: "menuitem" }, "Account settings"),
    el("button", { type: "button", role: "menuitem", title: "Logs you out so someone else in the household can log in", onclick: logout }, "Switch user"),
    el("button.danger", { type: "button", role: "menuitem", onclick: logout }, "Log out"));
  const close = (e) => {
    if (e.type === "keydown" ? e.key === "Escape" : !wrap.contains(e.target)) setOpen(false);
  };
  const setOpen = (open) => {
    menu.hidden = !open; btn.setAttribute("aria-expanded", String(open));
    if (open) setTimeout(() => { document.addEventListener("click", close); document.addEventListener("keydown", close); });
    else { document.removeEventListener("click", close); document.removeEventListener("keydown", close); }
  };
  const btn = el("button.ub-pill", { type: "button", "aria-haspopup": "menu", "aria-expanded": "false", "data-tip": `${full} (signed in)`,
    title: `Signed in as ${full}`, onclick: () => setOpen(menu.hidden) },
    el("span.pt-letter", { "aria-hidden": "true" }, first[0].toUpperCase()),
    el("span.ub-txt", {}, el("b", {}, first), el("small", {}, "Signed in")),
    el("span.ub-chev", { "aria-hidden": "true" }, "▴"));
  const wrap = el("div.ub", {}, menu, btn);
  return wrap;
}
// Shown above the Bank and Month pages while a tag is filtering them.
function tagBanner() {
  const t = activeTag();
  return t ? el("div.pt-banner", {}, tagBadge(t),
    el("span.pt-banner-txt", {}, "Showing the ", el("b", {}, t.name), ` tag: ${t.category_ids.length} categor${t.category_ids.length === 1 ? "y" : "ies"}. Totals here are for just these.`),
    el("span.grow", {}),
    el("button.link-btn", { type: "button", onclick: () => tagEditor(t) }, "Edit tag"),
    el("button.btn.sm", { type: "button", onclick: () => pickTag(null) }, "Show everything")) : null;
}
function railToggle() {
  let wide = false;
  try { wide = localStorage.getItem(RAIL_WIDE_KEY) === "1"; } catch { /* fine */ }
  document.documentElement.classList.toggle("rail-wide", wide);
  return el("button.pt-toggle", { type: "button", title: wide ? "Shrink the sidebar to icons" : "Show the sidebar's labels",
    "aria-label": wide ? "Shrink sidebar" : "Expand sidebar", "aria-expanded": String(wide),
    onclick: () => { try { localStorage.setItem(RAIL_WIDE_KEY, wide ? "0" : "1"); } catch { /* fine */ } render(); } }, wide ? "«" : "»");
}
// The budget category that holds money waiting to go to the emergency fund ("staging bucket").
// Picked on the Emergency fund page; until then, a category named "Emergency fund".
const isStage = (c) => !!S?.household?.fund_category_id && c.id === S.household.fund_category_id && !c.archived;
function stageNote(c, ym) {
  if (!isStage(c)) return null;
  return el("span.stage-note", { title: "Staging bucket: money here is waiting to go to your emergency fund savings account. Sweep it there when you transfer." },
    "↗ ", el("span.sn-long", {}, "Staged for savings"),
    c.balance > 0 && monthStatus(ym) !== "closed" ? el("a.sweep", { href: `#/add?cat=${c.id}&fund=1&desc=${encodeURIComponent("Sweep to emergency fund")}&amount=${c.balance}&ym=${ym}`,
      title: "Log the transfer: it's spent from this category and added to the emergency fund's balance", "aria-label": "Sweep to savings", onclick: (e) => e.stopPropagation() }, el("span.sn-long", {}, " · "), el("span.sn-word", {}, "Sweep ›")) : el("span.sn-short", {}, "Staged"));
}
// Hover labels for the collapsed rail (one floating label, so the scrolling tag list can't clip it).
(() => {
  const tip = document.createElement("div"); tip.className = "rail-tip"; tip.hidden = true;
  const show = (e) => {
    const t = e.target.closest?.(".nav [data-tip]");
    if (!t || document.documentElement.classList.contains("rail-wide") || innerWidth < 860) { tip.hidden = true; return; }
    if (!tip.isConnected) document.body.append(tip);
    const r = t.getBoundingClientRect();
    tip.textContent = t.dataset.tip; tip.style.left = `${r.right + 10}px`; tip.style.top = `${r.top + r.height / 2}px`; tip.hidden = false;
  };
  document.addEventListener("mouseover", show); document.addEventListener("focusin", show);
  document.addEventListener("scroll", () => { tip.hidden = true; }, true);
})();
// Quick actions above every page on a laptop: Add, search, Trackers. (Phones keep the bottom bar.)
function quickBar(active) {
  const q = el("input.input.qb-find", { type: "search", placeholder: "Search names or amounts", "aria-label": "Search all entries",
    title: "Search every month by name, note or amount (45 finds every $45.xx). Press Enter.",
    onkeydown: (e) => { if (e.key === "Enter" && q.value.trim()) go(`#/search/${encodeURIComponent(q.value.trim())}`); } });
  return el("div.quickbar", {},
    can("spend") ? el("a.qb-add", { href: "#/add" }, icon("plus"), "Add") : null,
    q,
    el("span.grow", {}),
    el("a.qb-link", { href: "#/trackers", class: active === "trackers" ? "on" : null }, icon("tag"), "Trackers"));
}
function shell(active, ...content) {
  const link = (href, name, label, key, extra) =>
    el("a", { href, title: label, "data-tip": label, class: (active === key ? "on " : "") + (extra || "") },
      (extra || "").includes("add-btn") ? el("span.plus", {}, icon(name)) : icon(name), el("span", {}, label));
  const menu = el("div.more-menu", { role: "menu", hidden: true },
    el("a", { href: "#/trackers", role: "menuitem", class: active === "trackers" ? "on" : null }, icon("tag"), "Trackers"),
    el("a", { href: "#/networth", role: "menuitem", class: active === "networth" ? "on" : null }, icon("worth"), "Net worth"),
    el("a", { href: "#/fund", role: "menuitem", class: active === "fund" ? "on" : null }, icon("shield"), "Emergency fund"),
    el("a", { href: "#/cards", role: "menuitem", class: active === "cards" ? "on" : null }, icon("card"), "Cards"),
    el("a", { href: "#/settings", role: "menuitem", class: active === "settings" ? "on" : null }, icon("gear"), "Settings"));
  const closeMenu = (e) => { if (e.type === "keydown" && e.key !== "Escape") return; setMenu(false); };
  const setMenu = (show) => {
    menu.hidden = !show;
    moreBtn.setAttribute("aria-expanded", String(show));
    if (show) { setTimeout(() => { document.addEventListener("click", closeMenu); document.addEventListener("keydown", closeMenu); }); menu.querySelector("a").focus(); }
    else { document.removeEventListener("click", closeMenu); document.removeEventListener("keydown", closeMenu); }
  };
  const moreBtn = el("button.more-btn", { type: "button", "aria-haspopup": "menu", "aria-expanded": "false",
    class: ["trackers", "networth", "fund", "cards", "settings"].includes(active) ? "on" : null, onclick: () => setMenu(menu.hidden) },
    icon("more"), el("span", {}, "More"));
  const toTop = (e) => {
    const a = e.target.closest("a[href]");
    if (!a) return;
    if (location.hash === a.getAttribute("href")) { e.preventDefault(); setMenu(false); window.scrollTo(0, 0); }
    else toTopNext = true;
  };
  requestAnimationFrame(() => fitRail());   // once the new screen is on the page
  return el("div.shell", {},
    el("nav.nav", { "aria-label": "Main", onclick: toTop },
      railToggle(),
      el("a.brand", { href: "#/bank", "aria-label": "Banktab home: the Bank, showing every category",
        onclick: (e) => {   // home means everything: clear a picked tag
          e.preventDefault();
          try { localStorage.removeItem(TAG_ON_KEY); } catch { /* fine */ }
          go("#/bank");
        } },
        logo(),
        el("span", {}, el("b", {}, S.household.name), el("small", {}, "Banktab"))),
      link(`#/bank/${viewYm()}`, "bank", "Bank", "bank"),
      link(`#/month/${viewYm()}`, "month", "Month", "month"),
      can("spend") ? link("#/add", "plus", "Add", "add", "add-btn rail-off") : null,
      link(reportsHref(), "chart", "Reports", "reports"),

      link("#/cards", "card", "Cards", "cards", "wide-only"),
      link("#/settings", "gear", "Settings", "settings", "wide-only"),
      tagRail(active),
      moreBtn, menu,
    ),
    el("main", {}, quickBar(active), ...dbgWrap(content)),
  );
}

// While debug mode is on, its bar goes in the screen's sticky header so it stays in view.
function dbgWrap(content) {
  if (!dbg.on()) return content;
  const head = content.find((c) => c instanceof Element && c.matches("header.top"));
  if (head) { head.classList.add("has-dbar"); head.prepend(dbgBar()); return content; }
  return [dbgBar(), ...content];
}

// A short, calm note for a link that leads nowhere (a typo, an old bookmark, something deleted), with a way
// back, in place of a silent jump to another screen. The address is shown as plain text, never as HTML.
// decodeURIComponent throws URIError on broken %-encoding ("%FF", "%E0%A4%A"); a typed or pasted address
// must never turn into a raw "URI malformed" toast, so fall back to the text exactly as it was written.
function safeDecode(s) {
  try { return decodeURIComponent(s.replace(/%(?![0-9a-f]{2})/gi, "%25")); } catch { return s; }
}
function notFound(title, text, back = "#/bank", backLabel = "Go to the Bank", active = null) {
  const shown = safeDecode(location.hash).slice(0, 120);
  $app.replaceChildren(shell(active, topBar(title),
    el("section.card.not-found", {},
      el("p", {}, text),
      shown ? el("p.small.faint", {}, "Address: ", el("code.nf-addr", {}, shown)) : null,
      el("a.btn.primary", { href: back }, backLabel))));
}

function topBar(title, backHref, ...right) {
  return el("header.top", {},
    typeof backHref === "function" ? el("button.icon-btn", { type: "button", onclick: backHref, "aria-label": "Back" }, icon("back"))
      : backHref ? el("a.icon-btn", { href: backHref, "aria-label": "Back" }, icon("back")) : null,
    el("h1", {}, title),
    ...right);
}

// Every open box, so a logout can close them: a "Please log in" answer must show the login page, not a
// box left on top of it (holding a typed password).
const openModals = new Set();
function closeAllModals() { for (const c of [...openModals]) c(); }

function modal(title, body, { onClose } = {}) {
  const bg = el("div.modal-bg", {
    onclick: (e) => { if (e.target === bg) close(); },
  });
  const box = el("div.modal", { role: "dialog", "aria-modal": "true", "aria-label": title }, el("h2", {}, title), body);
  bg.append(box);
  const opener = document.activeElement;   // focus goes back here when the box closes
  function close() {
    if (!openModals.delete(close)) return;   // already closed (e.g. by a logout, then Cancel)
    bg.remove(); document.removeEventListener("keydown", esc); onClose?.(); if (opener?.isConnected) opener.focus();
  }
  function esc(e) {
    if (e.key === "Escape") return close();
    if (e.key !== "Tab") return;
    // Keep Tab inside the box: wrap from the last control to the first and back.
    const items = [...box.querySelectorAll("input,select,textarea,button,a[href]")].filter((n) => !n.disabled && n.offsetParent !== null);
    if (!items.length) return;
    const [first, last] = [items[0], items[items.length - 1]];
    if (e.shiftKey && (document.activeElement === first || !box.contains(document.activeElement))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && (document.activeElement === last || !box.contains(document.activeElement))) { e.preventDefault(); first.focus(); }
  }
  document.addEventListener("keydown", esc);
  openModals.add(close);
  document.body.append(bg);
  box.querySelector("input,select,textarea,button")?.focus();
  return close;
}

// "Enter your password again" before a risky action (change email, make an AI key, download a backup).
// A stolen login cookie alone can't do these. `run({ password, code })` does the action and throws on a
// wrong answer, which is shown in the box (the box stays open so they can try again).
function stepUpBox({ title, why, okLabel, run, lead = null, onClose }) {
  const pw = el("input.input", { id: "su-pw", type: "password", autocomplete: "current-password", required: true, maxlength: 200, "aria-describedby": "su-why" });
  const code = S?.user?.twofa ? el("input.input", { id: "su-code", type: "text", inputmode: "numeric", autocomplete: "one-time-code", required: true, maxlength: 40, "aria-describedby": "su-why" }) : null;
  const err = el("p.err", { role: "alert", id: "su-err" });
  const ok = el("button.btn.primary", { type: "submit" }, okLabel);
  let busy = false;   // a double click or Enter twice must not send twice
  const body = el("div", {});
  const close = modal(title, body, { onClose });
  fill(body, el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      if (busy) return;
      busy = true; ok.disabled = true; err.textContent = "";
      try {
        const out = await run({ password: pw.value, ...(code ? { code: code.value } : {}) });
        if (out?.show) out.show(body, close);   // e.g. the new AI key replaces the form, and is shown once
        else close();
      }
      catch (x) {
        err.textContent = x.message;
        const bad = code && /code/i.test(x.message) && !/password/i.test(x.message) ? code : pw;
        bad.setAttribute("aria-invalid", "true"); bad.setAttribute("aria-describedby", "su-why su-err"); bad.focus(); bad.select();
        busy = false; ok.disabled = false;
      }
    },
  },
    lead,
    el("p.muted", { id: "su-why", style: "margin:0" }, why),
    el("div.field", {}, el("label", { for: "su-pw" }, "Your password"), pw),
    code ? el("div.field", {}, el("label", { for: "su-code" }, "Code from your authenticator app"), code,
      el("div.small.faint", {}, "Or one of your recovery codes.")) : null,
    err,
    el("div.actions", {}, el("button.btn", { type: "button", onclick: () => close() }, "Cancel"), ok)));
  pw.focus();
  return close;
}

// onCancel runs when the box is closed without OK (Cancel, Escape or a tap outside).
function confirmBox(title, text, okLabel, onOk, danger = false, onCancel = null, cancelLabel = "Cancel") {
  let ok = false;
  const close = modal(title, el("div.form", {},
    el("p.muted", { style: "margin:0" }, text),
    el("div.actions", {},
      el("button.btn", { onclick: () => close() }, cancelLabel),
      el("button.btn.primary", {
        class: danger ? "danger" : null, onclick: async (e) => {
          e.target.disabled = true;
          try { ok = true; await onOk(); close(); } catch (err) { ok = false; toast(err.message, true); e.target.disabled = false; }
        },
      }, okLabel))), { onClose: () => { if (!ok) onCancel?.(); } });
}

// ------------------------------------------------------------------ logged-out screens
// Log in, sign up, confirm email, forgot / reset password, join by invite, privacy.

let CONFIG = null;
async function getConfig() {
  if (!CONFIG) CONFIG = await api("GET", "/api/config").catch(() => ({ signup: false, email: false }));
  return CONFIG;
}

function authPage(title, sub, ...content) {
  $app.replaceChildren(el("div.login", {},
    el("div.login-brand", {}, logo(), el("span", {}, "Banktab")),
    el("h1", {}, title),
    sub ? el("p.muted", {}, sub) : null,
    ...content,
    el("p.small.faint.login-foot", {}, el("a", { href: "#/privacy" }, "Privacy"))));
  $app.querySelector("input")?.focus();
}

function authForm(fields, label, onSubmit) {
  const err = el("p.err", { role: "alert" });
  const btn = el("button.btn.primary.block", { type: "submit" }, label);
  return el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      hidePasswords(e.currentTarget);
      btn.disabled = true; err.textContent = "";
      try { await onSubmit(); } catch (x) { err.textContent = x.message; } finally { btn.disabled = false; }
    },
  }, ...fields, err, btn);
}

const field = (label, input, hint) => el("div.field", {}, el("label", { for: input.id }, label), input._wrap || input, hint ? el("div.small.faint", {}, hint) : null);
let _fid = 0;
const input = (props) => el("input.input", { id: `f${++_fid}`, required: true, ...props });

// A password box with a Show / Hide button (GOV.UK password input pattern; see docs/DECISIONS/0023-show-password-toggle.md).
// The button's name says what it will do ("Show password" / "Hide password"), so per the W3C APG it has
// no aria-pressed; a polite live line says the new state. It's hidden again before every submit and when
// the page comes back from the back/forward cache, so the browser never saves or restores it as text.
function passwordInput(props) {
  const box = input({ type: "password", spellcheck: "false", autocapitalize: "none", ...props });
  const said = el("span.vh", { "aria-live": "polite" });
  const btn = el("button.pw-toggle", { type: "button", "aria-controls": box.id, "aria-label": "Show password",
    onclick: () => setShown(box.type === "password", true) }, "Show");
  function setShown(show, announce) {
    box.type = show ? "text" : "password";
    btn.textContent = show ? "Hide" : "Show";
    btn.setAttribute("aria-label", show ? "Hide password" : "Show password");
    if (announce) said.textContent = show ? "Your password is visible" : "Your password is hidden";
  }
  // Quietly reset the live line too, so a screen reader never reads a stale "visible" after submit.
  box._hide = () => { setShown(false, false); said.textContent = ""; };
  box._wrap = el("div.pw-wrap", {}, box, btn, said);
  return box;
}
const hidePasswords = (root) => root.querySelectorAll("input.input").forEach((i) => i._hide?.());
window.addEventListener("pageshow", (e) => { if (e.persisted) hidePasswords(document); });

function afterLogin() {
  CONFIG = null;
  const h = location.hash;
  if (!h || h === "#/" || /^#\/(login|signup|verify|forgot|reset|join)/.test(h)) location.hash = "#/bank";
  else render();
}

// Drafts: a form registers draftSaver while it's on screen; render() clears it on every page change.
let draftSaver = null;
const DRAFT = "banktab.draft";
function keepDraft() {
  if (!draftSaver) return false;
  try { sessionStorage.setItem(DRAFT, JSON.stringify({ ...draftSaver(), hash: location.hash, at: Date.now() })); return true; }
  catch { return false; }
}
function takeDraft() {  // the draft for this page, if there is one (used once)
  try {
    const d = JSON.parse(sessionStorage.getItem(DRAFT) || "null");
    if (!d || d.hash !== location.hash || Date.now() - d.at > 86_400_000) return null;
    sessionStorage.removeItem(DRAFT);
    return d;
  } catch { return null; }
}
// Add several keeps its rows on this device as you type, until they're added or cleared, so leaving the
// page, closing the tab or a dead battery doesn't lose them. Kept per household and person; log out clears it.
const batchDraftKey = () => (S ? `banktab.batch.${S.household.id}.${S.user.id}` : null);
function batchDraft() {
  try { const d = JSON.parse(localStorage.getItem(batchDraftKey()) || "null"); return d?.rows?.length ? d : null; }
  catch { return null; }
}
function setBatchDraft(d) {
  try { if (d?.rows?.length) localStorage.setItem(batchDraftKey(), JSON.stringify(d)); else localStorage.removeItem(batchDraftKey()); }
  catch { /* private mode: rows just aren't kept */ }
}
const batchLabel = () => { const n = batchDraft()?.rows.length; return n ? `Add several · ${n} not added` : "Add several"; };
// A screen with unsaved typing sets leaveGuard: () => { title, text } to ask before leaving it, or null.
// render() clears it on every page change.
let leaveGuard = null, shownHash = null, leaving = false;
function forgetDrafts() { leaveGuard = null; setBatchDraft(null); }  // on log out
window.addEventListener("beforeunload", (e) => { if (leaveGuard?.()) { e.preventDefault(); e.returnValue = ""; } });

// The category a past description fills in: the one used most with it (what the list says, "255 in Food/Drink"),
// or if that's retired, the latest one still in use. The same everywhere, so the list and the category box agree.
function sugCat(s) {
  const live = (id) => id != null && S.categories.some((c) => c.id === id && !c.archived);
  return live(s.usual_category_id) ? s.usual_category_id : live(s.category_id) ? s.category_id : null;
}

// Ranking for the suggestion list: a place whose name starts with what you typed beats one where only a word
// starts with it, which beats one that merely contains it, which beats one the letters only run through in order
// (a typo like "cstco" -> "costco"). Ties go to the one used most.
function acScore(d, q) {
  if (!q) return 1;
  if (d.startsWith(q)) return 4;
  if (d.split(/[\s&/-]+/).some((w) => w.startsWith(q))) return 3;
  if (d.includes(q)) return 2;
  let i = 0; for (const ch of d) if (ch === q[i]) i++;
  return i === q.length && q.length >= 3 ? 1 : 0;
}
function acMatches(list, q, k = 6) {
  const ql = (q || "").toLowerCase().trim();
  return list.map((p) => [acScore(p.description.toLowerCase(), ql), p]).filter(([s]) => s > 0)
    .sort((a, b) => b[0] - a[0] || b[1].n - a[1].n).slice(0, k).map(([, p]) => p);
}
// The matched letters of a name, marked, for the list (handles both a run and a scattered typo match).
function acHighlight(name, q) {
  q = (q || "").trim(); if (!q) return [name];
  const i = name.toLowerCase().indexOf(q.toLowerCase());
  if (i >= 0) return [name.slice(0, i), el("mark", {}, name.slice(i, i + q.length)), name.slice(i + q.length)].filter(Boolean);
  let j = 0; const out = [];
  for (const ch of name) { if (j < q.length && ch.toLowerCase() === q[j].toLowerCase()) { out.push(el("mark", {}, ch)); j++; } else out.push(ch); }
  return out;
}

// Suggestion list for the description boxes. A short list drops under the box as you type: the best matches first,
// each with its category and what you usually spend; a bill that's the same every time offers its amount. It
// narrows as you type. Up/Down move the highlight, Enter or Tab take the highlighted one (Tab then moves to the
// next box), Esc closes, a tap takes one. Taking one fires "input", so whatever fills the category from an exact
// description still runs; for a fixed bill with an empty amount box it fills the amount too. The list hangs off
// <body>, so a table cell or card can't clip it. Replaces the browser's own dropdown, which looked different
// on every device and buried the likely pick in a long list.
//   input    the description box.   sugs  () => the /api/suggestions list (most used first).
//   amount   (optional) the amount box, to fill for a fixed bill and to hint the usual spend.
//   advance  (default false) move focus to the amount box after taking one — the Add screen and Month row; the
//            grid leaves focus so its own Enter (down) and Tab (across) still behave as a grid should.
//   skip     () => true while something else is already showing the same suggestions (the phone Add screen's
//            quick picks), so the same places aren't listed twice.
// Returns the wrapper to place on the page; wrapper.refresh() redraws once the suggestions arrive (for someone who
// started typing before they'd loaded).
function autoComplete(input, sugs, { amount = null, advance = false, skip = () => false } = {}) {
  input.autocomplete = "off";
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-expanded", "false");
  const list = el("ul.ac-list", { role: "listbox", hidden: true });
  const wrap = el("span.ac-wrap", {}, input);
  let items = [], at = -1, open = false, quiet = false;
  const amtPh = amount?.placeholder ?? "";
  const catName = (x) => catById(sugCat(x))?.name || "";
  // "285 entries · 255 in Food/Drink": how often you've logged it, and how many went to the category it'll fill.
  const countLine = (p) => {
    const cat = catName(p), un = p.usual_category_n;
    if (!cat) return p.n === 1 ? "1 entry" : `${p.n} entries`;
    if (p.n === 1) return `1 entry · ${cat}`;
    if (un == null || sugCat(p) !== p.usual_category_id) return `${p.n} entries · ${cat}`;   // retired usual: no count to give
    return `${p.n} entries · ${un === p.n ? "all" : un} in ${cat}`;
  };
  const amtHint = (p) => p.fixed_amount_cents != null ? money(p.fixed_amount_cents)
    : p.usual_amount_cents ? "usually " + money(p.usual_amount_cents) : "";
  // What's actually visible, in the same coordinates as getBoundingClientRect: a phone's on-screen keyboard and
  // the browser panning to the box shrink/shift the visual viewport, and the tab bar covers the bottom.
  function visible() {
    const vv = window.visualViewport;
    const top = vv ? vv.offsetTop : 0;
    let bottom = vv ? vv.offsetTop + vv.height : window.innerHeight;
    const bar = document.querySelector(".nav")?.getBoundingClientRect();
    if (bar && bar.width > bar.height && bar.top > bottom / 2) bottom = Math.min(bottom, bar.top);   // a bottom bar, not the side rail
    return { top, bottom };
  }
  // Placed in page coordinates (absolute on <body>), so it scrolls with its box however the page or phone pans; a
  // fixed list can end up off-screen when a phone pans to a box near the bottom.
  function place() {
    const r = input.getBoundingClientRect(), v = visible();
    const below = v.bottom - r.bottom, above = r.top - v.top;
    const up = below < 180 && above > below;   // not much room below: open upward instead
    const w = Math.min(Math.max(r.width, 240), document.documentElement.clientWidth - 8);   // never wider than a tiny screen
    list.style.width = `${w}px`;
    list.style.left = `${Math.max(4, Math.min(r.left, document.documentElement.clientWidth - w - 4)) + scrollX}px`;
    list.style.maxHeight = `${Math.max(120, (up ? above : below) - 12)}px`;
    list.style.top = up ? `${r.top + scrollY - list.offsetHeight - 4}px` : `${r.bottom + scrollY + 4}px`;
  }
  const reposition = () => { if (open) place(); };
  function syncActive() {
    [...list.children].forEach((li, i) => li.setAttribute("aria-selected", String(i === at)));
    if (at >= 0 && input.id) input.setAttribute("aria-activedescendant", `${input.id}-o${at}`);
    else input.removeAttribute("aria-activedescendant");
    if (at >= 0) list.children[at]?.scrollIntoView({ block: "nearest" });
  }
  function close() {
    if (!open) return;
    window.removeEventListener("scroll", reposition, true);
    window.removeEventListener("resize", reposition);
    window.visualViewport?.removeEventListener("resize", reposition);
    window.visualViewport?.removeEventListener("scroll", reposition);
    list.remove(); list.hidden = true; open = false; at = -1;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
  }
  function draw() {
    const q = input.value;
    items = document.activeElement === input && !skip() ? acMatches(sugs() || [], q) : [];
    if (items.length === 1 && items[0].description.toLowerCase() === q.trim().toLowerCase()) items = [];
    if (!items.length) return close();
    if (at >= items.length) at = -1;
    list.replaceChildren(...items.map((p, i) => {
      const hint = amtHint(p), fixed = p.fixed_amount_cents != null;
      return el("li.ac-opt", { class: fixed ? "fixed" : null, role: "option", id: input.id ? `${input.id}-o${i}` : null, "aria-selected": String(i === at), "data-i": i },
        el("span.ac-n", {}, acHighlight(p.description, q)),
        el("span.ac-a", {}, hint),
        el("span.ac-c", {}, countLine(p)),
        fixed ? el("span.ac-f", {}, "same every time") : null);
    }));
    if (!open) {
      document.body.append(list); open = true;
      window.addEventListener("scroll", reposition, true);
      window.addEventListener("resize", reposition);
      window.visualViewport?.addEventListener("resize", reposition);   // the keyboard opening or closing
      window.visualViewport?.addEventListener("scroll", reposition);   // the phone panning (room above/below changes)
    }
    list.hidden = false; input.setAttribute("aria-expanded", "true");
    place(); syncActive();
  }
  function choose(p, { refocus = true } = {}) {
    input.value = p.description;
    close();
    // Fills the category from the exact description. Quiet, so the list doesn't reopen on the other matches.
    quiet = true; input.dispatchEvent(new Event("input", { bubbles: true })); quiet = false;
    if (amount) {
      if (p.fixed_amount_cents != null && !amount.value.trim()) amount.value = centsToInput(p.fixed_amount_cents);
      if (p.fixed_amount_cents != null) amount.placeholder = centsToInput(p.fixed_amount_cents);
      else if (p.usual_amount_cents) amount.placeholder = `usually ${centsToInput(p.usual_amount_cents)}`;
    }
    if (advance && amount) amount.focus(); else if (refocus) input.focus();
  }
  // Typing again: back to the amount box's own placeholder (the hint was for the place you'd picked).
  input.addEventListener("input", () => { if (amount) amount.placeholder = amtPh; at = -1; if (!quiet) draw(); });
  input.addEventListener("focus", draw);
  // Close a moment after leaving, so a tap on an option lands first; not if focus came straight back (the page
  // moved the box while redrawing and put you back in it).
  input.addEventListener("blur", () => setTimeout(() => { if (document.activeElement !== input) close(); }, 150));
  input.addEventListener("keydown", (e) => {
    if (!open || e.isComposing) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault(); e.stopImmediatePropagation();
      at = (at + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length; syncActive();
    } else if (e.key === "Enter") {
      e.preventDefault(); e.stopImmediatePropagation(); choose(items[Math.max(at, 0)]);
    } else if (e.key === "Tab" && !e.shiftKey) {
      // take the highlighted one; when we don't advance (the grid) let Tab carry on to the next cell
      if (advance) { e.preventDefault(); e.stopImmediatePropagation(); choose(items[Math.max(at, 0)]); }
      else choose(items[Math.max(at, 0)], { refocus: false });
    } else if (e.key === "Escape") {
      e.preventDefault(); e.stopImmediatePropagation(); close();
    }
  });
  list.addEventListener("pointerdown", (e) => {
    const o = e.target.closest(".ac-opt"); if (!o) return;
    e.preventDefault(); choose(items[+o.dataset.i]);   // preventDefault keeps focus off the list (no blur race)
  });
  wrap.refresh = () => { if (document.activeElement === input) draw(); };
  return wrap;
}

// Phone Add screen only: your most-used places as buttons under the description box, narrowing as you type. One
// tap fills the place and its category (and a fixed bill's amount). active() keeps it to the phone, and off the
// Move screen where there's no description. The wider screens lean on the list under the box instead.
function quickPicks(input, sugs, { amount = null, active = () => true } = {}) {
  const box = el("div.chips.quick-picks", {});
  function pick(p) {
    input.value = p.description;
    if (amount && p.fixed_amount_cents != null && !amount.value.trim()) amount.value = centsToInput(p.fixed_amount_cents);
    input.dispatchEvent(new Event("input", { bubbles: true }));
    draw(); (amount || input).focus();
  }
  function draw() {
    if (!active()) { box.replaceChildren(); box.hidden = true; return; }
    const src = sugs() || [], q = input.value.trim();
    const list = q ? acMatches(src, q, 8) : [...src].sort((a, b) => b.n - a.n).slice(0, 8);
    box.replaceChildren(...list.map((p) => el("button.chip", { type: "button", title: p.description, onclick: () => pick(p) }, p.description)));
    box.hidden = !list.length;
  }
  input.addEventListener("input", draw);
  return { box, draw };
}

const draftBanner = () => el("div.banner.info", { style: "margin:0 0 12px" }, el("div.grow", {},
  el("strong", {}, "Your login ended before this was saved. "), "Here's what you typed: check it, then save."));

async function renderLogin() {
  S = null;
  const cfg = await getConfig();
  if (cfg.first_run) return renderFirstRun();
  const user = input({ autocomplete: "username", autocapitalize: "none" });
  const pass = passwordInput({ autocomplete: "current-password" });
  authPage("Log in", null,
    authForm([field("Email or username", user), field("Password", pass)], "Log in", async () => {
      let r;
      try { r = await api("POST", "/api/login", { username: user.value, password: pass.value }); }
      catch (x) { pass.select(); throw x; }
      if (r.twofa) return renderSecondStep(r.ticket);
      afterLogin();
    }),
    el("div.login-links", {},
      el("a", { href: "#/forgot" }, "Forgot password?"),
      cfg.signup ? el("a", { href: "#/signup" }, "Create an account") : null));
}

// Second step of logging in: the 6-digit code from the authenticator app, or a recovery code.
function renderSecondStep(ticket) {
  const code = input({ autocomplete: "one-time-code", inputmode: "numeric", autocapitalize: "none", maxlength: 40, placeholder: "123456" });
  authPage("Enter your code", "Open your authenticator app and type the 6-digit code for Banktab.",
    authForm([field("Code", code, "Lost your phone? Type one of your recovery codes instead.")], "Continue", async () => {
      let r;
      try { r = await api("POST", "/api/login/2fa", { ticket, code: code.value }); }
      catch (x) {
        if (/Log in again|too long/.test(x.message)) { toast(x.message, true); return renderLogin(); }
        code.select(); throw x;
      }
      if (r.recovery_left !== undefined) toast(`Recovery code used. ${r.recovery_left} left. Make new ones in Settings → Account.`, r.recovery_left < 3);
      afterLogin();
    }),
    el("div.login-links", {}, el("a", { href: "#/login", onclick: (e) => { e.preventDefault(); renderLogin(); } }, "Back to log in")));
}

function renderFirstRun() {
  const code = input({ autocomplete: "off", autocapitalize: "characters", placeholder: "XXXX-XXXX", maxlength: 20 });
  const name = input({ autocomplete: "name", maxlength: 60 });
  const login = input({ autocomplete: "username", autocapitalize: "none", maxlength: 254 });
  const household = el("input.input", { id: `f${++_fid}`, maxlength: 60, placeholder: "e.g. The Smiths" });
  const pass = passwordInput({ autocomplete: "new-password", minlength: 10 });
  authPage("Welcome! Create the first account", "This server is new. The first account becomes the owner of the first household.",
    authForm([
      field("Setup code", code, "Printed in the server's log when it started (for Docker: docker logs budget)."),
      field("Your name", name), field("Email or username", login, "Used to log in. An email also lets you reset your password later."),
      field("Household name", household, "Optional. You can change it later."),
      field("Password", pass, "At least 10 characters.")], "Create account", async () => {
      await api("POST", "/api/first-run", { code: code.value, name: name.value, login: login.value, password: pass.value, household: household.value });
      afterLogin();
    }));
}

async function renderSignup() {
  const cfg = await getConfig();
  if (!cfg.signup) {
    return authPage("Sign-ups are closed", "This budget app is invite-only right now. Ask someone who uses it to send you an invite link.",
      el("a.btn.block", { href: "#/login" }, "Back to log in"));
  }
  const name = input({ autocomplete: "name", maxlength: 60 });
  const email = input({ type: "email", autocomplete: "email", maxlength: 254 });
  const household = el("input.input", { id: `f${++_fid}`, maxlength: 60, placeholder: "e.g. Sam & Alex" });
  const pass = passwordInput({ autocomplete: "new-password", minlength: 10 });
  // Hidden from people (and screen readers); bots fill it in.
  const trap = el("input", { name: "website", tabindex: "-1", autocomplete: "off", "aria-hidden": "true", class: "trap" });
  authPage("Create your budget", "Free, private, and just for your household.",
    authForm([field("Your name", name), field("Email", email), field("Household name", household, "Optional. You can change it later."),
      field("Password", pass, "At least 10 characters. A short phrase works well."), trap], "Create account", async () => {
      await api("POST", "/api/signup", { name: name.value, email: email.value, household: household.value, password: pass.value, website: trap.value, timezone: deviceZone() });
      checkEmailPage(email.value, "Click the link in it to confirm your address, then you're in.");
    }),
    el("p.small.faint", {}, "By signing up you agree to how your data is handled on the ", el("a", { href: "#/privacy" }, "privacy page"), "."),
    el("div.login-links", {}, el("a", { href: "#/login" }, "Already have an account? Log in")));
}

function checkEmailPage(email, what) {
  authPage("Check your email", null,
    el("p", {}, "We sent a link to ", el("strong", {}, email), ". ", what),
    el("p.small.faint", {}, "No email after a few minutes? Check spam, or log in again to get a new link."),
    el("a.btn.block", { href: "#/login" }, "Back to log in"));
}

async function renderVerify(params) {
  authPage("Confirming your email…", null);
  try {
    const r = await api("POST", "/api/verify", { token: params.get("token") || "" });
    toast(r.login ? "Email confirmed. Log in to continue." : "Email confirmed");
    location.hash = r.login ? "#/login" : "#/bank";
  } catch (x) {
    authPage("That link didn't work", x.message, el("a.btn.block", { href: "#/login" }, "Log in to get a new link"));
  }
}

function renderForgot() {
  const email = input({ type: "email", autocomplete: "email" });
  authPage("Reset your password", "Enter the email on your account and we'll send you a link to choose a new password.",
    authForm([field("Email", email)], "Send link", async () => {
      await api("POST", "/api/forgot", { email: email.value });
      checkEmailPage(email.value, "If there's an account with that address, the link is in there. It works for 1 hour.");
    }),
    el("div.login-links", {}, el("a", { href: "#/login" }, "Back to log in")));
}

async function renderReset(params) {
  const token = params.get("token") || "";
  // Check the link before asking for a password, so nobody types one only to hear it was dead.
  authPage("Checking your link…", null);
  let live = false;   // empty or longer than any real token: dead, no need to ask
  try { if (token && token.length <= 200) live = (await api("POST", "/api/reset/check", { token })).ok; }
  catch (x) {   // offline or rate limited: say so, and offer a retry
    return authPage("We couldn't check your link", x.message,
      el("button.btn.primary.block", { type: "button", onclick: () => renderReset(params) }, "Try again"),
      el("div.login-links", {}, el("a", { href: "#/login" }, "Back to log in")));
  }
  if (!live) {
    return authPage("This link has expired", "Reset links work once, for 1 hour. Ask for a new one and use the newest email.",
      el("a.btn.primary.block", { href: "#/forgot" }, "Send a new link"),
      el("div.login-links", {}, el("a", { href: "#/login" }, "Back to log in")));
  }
  const pass = passwordInput({ autocomplete: "new-password", minlength: 10 });
  authPage("Choose a new password", "This signs you out everywhere else.",
    authForm([field("New password", pass, "At least 10 characters.")], "Save password", async () => {
      const r = await api("POST", "/api/reset", { token, password: pass.value });
      toast(r.login ? "Password changed. Log in with it and your code." : "Password changed");
      location.hash = r.login ? "#/login" : "#/bank";
    }));
}

async function renderJoin(params) {
  const token = params.get("token") || "";
  let info;
  try { info = await api("GET", `/api/invite?token=${encodeURIComponent(token)}`); }
  catch (x) { return authPage("That invite didn't work", x.message, el("a.btn.block", { href: "#/login" }, "Go to log in")); }
  const name = input({ autocomplete: "name", maxlength: 60 });
  const email = input({ type: "email", autocomplete: "email", value: info.email });
  const pass = passwordInput({ autocomplete: "new-password", minlength: 10 });
  authPage(`Join ${info.household}`, `${info.invited_by || "Someone"} invited you to share their budget.`,
    authForm([field("Your name", name), field("Email", email), field("Password", pass, "At least 10 characters.")], "Join", async () => {
      const r = await api("POST", "/api/join", { token, name: name.value, email: email.value, password: pass.value });
      if (r.verify) checkEmailPage(email.value, "Click the link in it to confirm your address, then you're in.");
      else afterLogin();
    }),
    el("div.login-links", {}, el("a", { href: "#/login" }, "Already have an account? Log in")));
}

function renderPrivacy() {
  const p = (...t) => el("p", {}, ...t);
  authPage("Privacy", null,
    el("div.prose", {},
      p("Banktab is a small, self-hosted budget app, run here by one person for friends and family. It isn't a company and there are no ads."),
      el("h2", {}, "What's stored"),
      p("Your name, email, a scrambled (hashed) version of your password, and whatever you put in your budget: categories, entries, notes, bills and income. ",
        "Each household's budget is kept in its own separate file, so households can't see each other's data."),
      p("Only if you turn on Debug mode (Settings → Account): the screens you open, what you tap and what each save sends, kept on this server for 7 days to help fix a problem, then deleted. ",
        "It never records passwords or codes, turns itself off after an hour, and isn't in backups."),
      p("Two cookies, both only for logging in: one keeps you logged in, and one remembers that this browser has logged in before. ",
        "The second lets you log in even while someone elsewhere is trying lots of wrong passwords. It holds no name, email or password, and is forgotten when you change your password."),
      p("Only if you make an AI connector key (Settings → Account): an AI app you connect can read your household's budget, never change it, and each lookup is listed in Settings for 30 days. ",
        "With a cloud AI (Claude, Codex, Gemini), what it looks up is sent to that company to answer you; with a local one (Ollama) it stays on your network."),
      el("h2", {}, "Who can see it"),
      p("Everyone in your household, and the person who runs the server. They can technically open the files, the same as anyone hosting a website, ",
        "and only do so to fix problems or restore a backup."),
      el("h2", {}, "What's never done"),
      p("No selling or sharing your data, no tracking or analytics, no third-party scripts. The app doesn't connect to your bank. If you import a bank file, only the rows you choose are saved."),
      el("h2", {}, "Backups and deleting"),
      p("The server keeps daily rolling backups, 14 days by default (whoever runs the server can change that). A household owner can delete the whole household in Settings → Household; it's removed right away and drops out of backups as they roll over. ",
        "You can download everything as a CSV file at any time from Settings → Account. Banktab asks for your password first, so someone who only has your login can't download the whole file in one go.")),
    el("a.btn.block", { href: S ? "#/bank" : "#/login" }, S ? "Back to the app" : "Back to log in"));
}

const PUBLIC_ROUTES = ["login", "signup", "verify", "forgot", "reset", "join", "privacy"];
function isPublicRoute() { return PUBLIC_ROUTES.includes(location.hash.replace(/^#\//, "").split(/[/?]/)[0]); }

// ------------------------------------------------------------------ first-run setup

const STARTER = [
  ["Needs", [["Rent / mortgage", 150000], ["Utilities", 25000], ["Groceries", 60000], ["Gas / transit", 20000], ["Insurance", 20000], ["Phone & internet", 12000], ["Subscriptions", 4000]]],
  ["Fun", [["Eating out", 20000], ["Fun money", 15000], ["Gifts", 5000]]],
  ["Investing - Short", [["Car maintenance", 10000], ["Home repairs", 10000], ["Medical", 5000]]],
  ["Investing - Long", [["Emergency fund", 20000], ["Retirement (IRA)", 25000, true]]],
];

async function renderSetup() {
  const rows = [];
  const body = el("div", {});
  for (const [grp, cats] of STARTER) {
    fill(body, el("div.group-h", {}, el("span", {}, grp)));
    const card = el("div.card.setup-list", {});
    for (const [name, cents, invest] of cats) {
      const on = el("input", { type: "checkbox", checked: true, "aria-label": `Use ${name}` });
      const nm = el("input.input", { value: name, maxlength: 60, "aria-label": "Category name" });
      const amt = el("input.input.num", { value: centsToInput(cents), inputmode: "decimal", "aria-label": `${name} monthly budget` });
      rows.push({ on, nm, amt, grp, invest: !!invest });
      card.append(el("div.setup-row", {}, on, nm, amt));
    }
    fill(body, card);
  }
  const income = el("input.input.num", { inputmode: "decimal", placeholder: "e.g. 5000", style: "max-width:180px" });
  const total = el("strong.num", {});
  const update = () => total.replaceChildren(money(rows.filter((r) => r.on.checked).reduce((a, r) => a + (parseMoney(r.amt.value) || 0), 0)));
  body.addEventListener("input", update); update();

  const submit = async (useRows) => {
    // A mistyped amount must stop the save, never quietly become $0.
    for (const r of useRows ? rows.filter((x) => x.on.checked && x.nm.value.trim()) : []) {
      if (r.amt.value.trim() && parseMoney(r.amt.value) === null) { r.amt.focus(); return badMoney(r.amt, ""); }
    }
    if (income.value.trim() && parseMoney(income.value) === null) { income.focus(); return badMoney(income, ""); }
    const cats = useRows ? rows.filter((r) => r.on.checked && r.nm.value.trim()).map((r) => ({
      name: r.nm.value.trim(), grp: r.grp, budget_cents: parseMoney(r.amt.value) || 0, is_investment: r.invest })) : [];
    try {
      await api("POST", "/api/setup", { categories: cats, income_cents: parseMoney(income.value || "0") || 0 });
      toast("You're all set"); location.hash = useRows ? "#/bank" : "#/settings?tab=categories"; render();
    } catch (x) { toast(x.message, true); }
  };
  const maySetup = can("manage");
  if (!maySetup) for (const x of body.querySelectorAll("input")) x.disabled = true;
  $app.replaceChildren(el("main.setup", {},
    el("div.login-brand", {}, logo(), el("span", {}, S.household.name)),
    el("h1", {}, "Set up your budget"),
    maySetup ? null : roleNote(`Your role (${roleName()}) can see the budget, but the first-time setup is done by the household Owner or a Partner.`),
    el("p.muted", {}, "This is envelope budgeting: each category gets money every month, and whatever you don't spend rolls over so you can save up. ",
      "Start from these and change anything. You can rename, add or remove categories any time in Settings."),
    el("div.card.pad", { style: "margin-bottom:6px" }, el("div.field", {}, el("label", {}, "Monthly take-home income (optional)"), income),
      el("p.small.faint", { style: "margin:6px 0 0" }, "Used to show how much is left to assign. Budgeted: ", total)),
    body,
    maySetup ? el("div.actions", { style: "margin:18px 0 40px" },
      el("button.btn.primary", { onclick: () => submit(true) }, "Start budgeting"),
      el("button.btn", { onclick: () => submit(false) }, "Start empty instead")) : null));
}

// Over this month's budget: amber if the category's savings (bank) still cover it, red if the bank is negative too.
function leftClass(left, bank) { return left >= 0 ? null : bank < 0 ? "neg" : "warn-text"; }
// A "Paid back" category holds someone else's money: below $0 they owe you, above $0 it's theirs. Never "over".
const payback = (c) => c.track === "payback";
// Paid back: the Bank figure says it all (red = they owe you, gold = you're holding their money), so Left stays plain.
const catLeftClass = (c) => payback(c) ? null : leftClass(c.left, c.balance);
const bankClass = (c) => c.balance < 0 ? "neg" : payback(c) && c.balance > 0 ? "gold" : null;
const owedNote = (c) => !payback(c) ? null : c.balance < 0 ? `owed to you` : c.balance > 0 ? "theirs, not yours" : "settled";
const leftTitle = (left, bank) => left < 0 && bank >= 0 ? "Over this month's budget, covered by money saved in this category" : null;

// ------------------------------------------------------------------ bucket status (status icons)
// core.category_status() picks the word; this gives it an icon and a label. Every status has its own
// glyph so it doesn't rely on color alone.
const STATUS = {
  on:        ["●", "On pace", "s-on"],
  slow:      ["↓", "Under pace", "s-good"],
  fast:      ["▲", "Spending fast", "s-warn"],
  over:      ["!", "Over, covered by its bank", "s-warn"],
  over_bank: ["✖", "Over, and its bank is negative", "s-bad"],
  paid:      ["✓", "Paid", "s-muted"],
  part:      ["◐", "Partly paid", "s-muted"],
  due:       ["○", "Not paid yet", "s-muted"],
  saving:    ["↑", "Saving", "s-good"],
  owed:      ["←", "Owed to you", "s-bad"],
  holding:   ["→", "Holding their money", "s-gold"],
  settled:   ["=", "Paid back, settled", "s-muted"],
};
const TRACKS = [["spending", "Spending"], ["bill", "Bill"], ["saving", "Saving"], ["payback", "Paid back"]];
function statusLabel(st, pace) {
  if (pace >= 1 && st === "slow") return "Under budget";   // a finished month has no "pace"
  if (pace >= 1 && st === "on") return "On budget";
  if (pace >= 1 && st === "due") return "Not paid";
  return STATUS[st]?.[1] || "";
}
// Drawn as small SVGs (24-unit grid) so they stay crisp and centered at any size.
// Each entry: [path, filled?]. A zero-length path with a round cap draws a dot.
const STATUS_SVG = {
  on:        [["M12 12h0", false, 11]],
  slow:      [["M12 5v14M6.5 13.5 12 19l5.5-5.5", false]],
  saving:    [["M12 19V5M6.5 10.5 12 5l5.5 5.5", false]],
  fast:      [["M12 4.5 20.5 19h-17z", true]],
  over:      [["M12 5v8.5", false], ["M12 18.5h0", false, 4]],
  over_bank: [["M6.5 6.5l11 11M17.5 6.5l-11 11", false]],
  paid:      [["M5 12.5l4.5 4.5L19 7.5", false]],
  part:      [["M12 4.5a7.5 7.5 0 1 0 0 15a7.5 7.5 0 1 0 0-15z", false], ["M12 4.5v15a7.5 7.5 0 0 0 0-15z", true]],
  due:       [["M12 4.5a7.5 7.5 0 1 0 0 15a7.5 7.5 0 1 0 0-15z", false]],
  owed:      [["M19 12H5M10.5 6.5 5 12l5.5 5.5", false]],
  holding:   [["M5 12h14M13.5 6.5 19 12l-5.5 5.5", false]],
  settled:   [["M6 9.5h12M6 14.5h12", false]],
};
function statusGlyph(key) {
  const s = document.createElementNS(SVG_NS, "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("aria-hidden", "true");
  for (const [d, filled, width] of STATUS_SVG[key]) {
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", d);
    p.setAttribute("fill", filled ? "currentColor" : "none");
    p.setAttribute("stroke", "currentColor");
    p.setAttribute("stroke-width", String(width || 2.8));
    p.setAttribute("stroke-linecap", "round");
    p.setAttribute("stroke-linejoin", "round");
    s.append(p);
  }
  return s;
}
function statusIcon(c, pace) {
  const s = STATUS[c.status];
  if (!s) return el("span.st.s-none", { "aria-hidden": "true" });
  const label = statusLabel(c.status, pace);
  return el("span.st." + s[2], { title: label, role: "img", "aria-label": label }, statusGlyph(c.status));
}
// Money moved in/out or added this month, as a short note: "+$50.00 moved in".
// Money moved in/out or added this month, written as the rest of a sum that starts with the budget:
// "+ $450.00 moved in + $100.00 added", so "$190.00 budget + $450.00 moved in + $100.00 added" = what it had.
function inNote(c) {
  const bits = [];
  if (c.moved) bits.push(`${c.moved > 0 ? "+" : "−"} ${money(Math.abs(c.moved))} moved ${c.moved > 0 ? "in" : "out"}`);
  if (c.added) bits.push(`${c.added > 0 ? "+" : "−"} ${money(Math.abs(c.added))} ${c.added > 0 ? "added" : "taken out"}`);
  return bits.join(" ");
}
// "$190.00 budget + $450.00 moved in + $100.00 added" (or just "" when nothing was moved or added).
function availSum(c) {
  const note = inNote(c);
  return note ? `${money(c.budget)} budget ${note}` : "";
}
// "Cover" link for a category whose bank is below $0 (in the hole): opens Move money with exactly enough
// filled in to bring the bank back to $0. Going over this month while the bank still covers it is fine,
// so that gets no Cover. Paid back categories hold someone else's money and never get one.
function coverLink(c, ym) {
  if (c.balance >= 0 || payback(c) || monthStatus(ym) !== "open") return null;
  return el("a.cover", { href: `#/add?kind=move&to=${c.id}&ym=${ym}&amount=${-c.balance}&cover=1`,
    onclick: (e) => e.stopPropagation(), title: `Move ${money(-c.balance)} into ${c.name}, back to $0` }, "Cover ›");
}
// Progress bar: share of this month's money (budget + moved/added) spent, with today's marker on spending buckets.
function prevYm(ym) {
  const [y, m] = ym.split("-").map(Number);
  return m === 1 ? `${y - 1}-12` : `${y}-${String(m - 1).padStart(2, "0")}`;
}
// ------------------------------------------------------------------ savings goals
// A goal is a target for a category's bank balance, with an optional month to reach it by.

function goalText(g, budget) {  // -> [sentence, css class]
  if (g.status === "done") return ["Goal reached", "good-text"];
  const by = g.goal_ym ? ymLabel(g.goal_ym) : null;
  if (g.status === "due") return [`${money(g.need)} short of the goal for ${by}`, "neg"];
  if (g.status === "on_track") return [`On track for ${by}: needs ${money(g.per_month)}/mo, budget is ${money(budget)}`, "good-text"];
  if (g.status === "behind") return [`Needs ${money(g.per_month)}/mo to reach it by ${by}; budget is ${money(budget)}`, "warn-text"];
  return g.eta_ym ? [`${money(g.need)} to go, about ${ymLabel(g.eta_ym)} at ${money(budget)}/mo`, null]
    : [`${money(g.need)} to go. Give it a monthly budget to start saving`, null];
}

function goalBlock(c, title = c.name) {
  const g = c.goal, [text, cls] = goalText(g, c.budget);
  return el("div.goal", {},
    el("div.name", {}, title),
    el("div.amt.num", {}, money(Math.max(g.saved, 0)), el("span.faint", {}, " of " + money(g.goal_cents))),
    el("div.bar", { class: g.status === "done" ? "done" : null, role: "progressbar", "aria-valuenow": Math.round(g.pct * 100), "aria-valuemin": 0, "aria-valuemax": 100, "aria-label": `${c.name} goal progress` },
      el("i", { style: `width:${(g.pct * 100).toFixed(1)}%` })),
    el("div.sub", { class: cls }, text));
}

function goalDialog(cat) {
  const amount = el("input.input.num", { value: cat.goal_cents ? centsToInput(cat.goal_cents) : "", inputmode: "decimal", placeholder: "e.g. 3000", required: true });
  // The earliest month allowed is this one, or the goal's own month if that has already passed, so an overdue
  // goal can still be edited (the browser would otherwise refuse to save it).
  const thisYm = todayISO().slice(0, 7);
  const minYm = cat.goal_ym && cat.goal_ym < thisYm ? cat.goal_ym : thisYm;
  const month = el("input.input", { type: "month", value: cat.goal_ym || "", min: minYm, "aria-label": "Reach it by (optional)" });
  const close = modal(cat.goal_cents ? `Goal for ${cat.name}` : `Set a goal for ${cat.name}`, el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      const v = parseMoney(amount.value);
      if (v === null) return badMoney(amount, "Enter the amount you want saved");
      if (v <= 0) return toast("Enter the amount you want saved", true);
      if (v > MAX_CENTS) return toast(`A goal can be at most ${money(MAX_CENTS)}`, true);
      if (month.value && !/^\d{4}-\d{2}$/.test(month.value)) return toast("Pick a month like 2027-06", true);
      if (month.value && month.value < thisYm && month.value !== cat.goal_ym) return toast(`Pick ${ymLabel(thisYm)} or later. That month has already gone by.`, true);
      try { await api("PATCH", `/api/categories/${cat.id}`, { goal_cents: v, goal_ym: month.value || null }); close(); toast("Goal saved"); render(); }
      catch (x) { toast(x.message, true); }
    },
  },
    el("p.muted", { style: "margin:0" }, `Progress is this category's bank balance: everything budgeted into ${cat.name} and not spent.`),
    el("div.row2", {}, el("div.field", {}, el("label", {}, "Save up to"), amount), el("div.field", {}, el("label", {}, "By (optional)"), month)),
    el("div.actions", {},
      cat.goal_cents ? el("button.btn.danger", { type: "button", onclick: async () => {
        try { await api("PATCH", `/api/categories/${cat.id}`, { goal_cents: null }); close(); toast("Goal removed"); render(); }
        catch (x) { toast(x.message, true); }
      } }, "Remove goal") : null,
      el("button.btn", { type: "button", onclick: () => close() }, "Cancel"),
      el("button.btn.primary", { type: "submit" }, "Save goal"))));
}

// Close / reopen button for the month being viewed, shown in the header.
// The oldest open month can be closed, including the current one (early close, e.g. on the 29th);
// only the latest closed month can be reopened.
function monthAction() {
  if (!can("manage")) return null;
  const m = S.summary, thisMonth = todayISO().slice(0, 7);
  if (m.status === "open" && m.ym <= thisMonth && openMonths()[0] === m.ym)
    return el("button.btn.sm" + (m.ym < thisMonth ? ".primary" : ""), { onclick: () => closeMonthDialog(m.ym), title: m.ym < thisMonth ? null : "Close this month before it ends" },
      m.ym < thisMonth ? "Close month" : "Close early");
  if (m.status === "closed" && S.months.filter((x) => x.status === "closed").slice(-1)[0]?.ym === m.ym)
    return el("button.btn.sm", { onclick: () => confirmBox(`Reopen ${ymLabel(m.ym)}?`, "You'll be able to edit its entries and budgets again. Close it again when you're done.", "Reopen",
      async () => { await api("POST", `/api/months/${m.ym}/reopen`); toast("Reopened"); render(); }) }, "Reopen");
  return null;
}

// A date field that opens a calendar instead of the system one. The real <input type=date> stays (hidden)
// and holds the value, so saving, drafts and its "change" listeners work as before; picking a day sets it
// and fires "change". Today / Yesterday are one tap; "No date" clears it when the field allows that.
// Keys in the calendar: arrows move a day/week, Page Up/Down a month, Enter picks, Esc closes.
const isoOf = (y, m, d) => `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
const isoParts = (iso) => iso.split("-").map(Number);
const daysIn = (y, m) => new Date(Date.UTC(y, m, 0)).getUTCDate();
const isoAdd = (iso, n) => { const [y, m, d] = isoParts(iso); return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10); };
const weekday = (iso) => { const [y, m, d] = isoParts(iso); return new Date(Date.UTC(y, m - 1, d)).getUTCDay(); };
const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
function dayLabel(iso) {
  if (!iso) return "No date";
  const today = todayISO(), wd = WEEKDAYS[weekday(iso)].slice(0, 3);
  if (iso === today) return `Today · ${wd}, ${dateLabel(iso)}`;
  if (iso === isoAdd(today, -1)) return `Yesterday · ${wd}, ${dateLabel(iso)}`;
  return `${wd}, ${dateLabel(iso)}`;
}
function datePicker(input, { allowBlank = true, compact = false, min = null, max = null } = {}) {
  input.hidden = true;
  input.tabIndex = -1;
  const label = el("span.dp-text");
  const btn = el("button.input.dp-btn", { type: "button", "aria-haspopup": "dialog", "aria-expanded": "false", class: compact ? "compact" : null },
    el("span.dp-ico", { "aria-hidden": "true" }, icon("month")), label);
  const title = el("b.dp-title", { "aria-live": "polite" });
  const prev = el("button.icon-btn.dp-nav", { type: "button", "aria-label": "Previous month", onclick: () => { shift(-1); focusDay(); } }, icon("left"));
  const next = el("button.icon-btn.dp-nav", { type: "button", "aria-label": "Next month", onclick: () => { shift(1); focusDay(); } }, icon("right"));
  const grid = el("div.dp-grid", { role: "grid", "aria-label": "Days" });
  const inRange = (iso) => (!min || iso >= min) && (!max || iso <= max);
  const clamp = (iso) => (min && iso < min ? min : max && iso > max ? max : iso);
  const quicks = [["Today", () => todayISO()], ["Yesterday", () => isoAdd(todayISO(), -1)]]
    .map(([text, iso]) => { const b = el("button.chip.dp-q", { type: "button", onclick: () => pick(iso()) }, text); b.iso = iso; return b; });
  const pop = el("div.dp-pop", { role: "dialog", "aria-label": "Pick a date" },
    el("div.dp-head", {}, prev, title, next),
    el("div.dp-week", { "aria-hidden": "true" }, ...WEEKDAYS.map((w) => el("span", {}, w[0]))),
    grid,
    el("div.dp-foot", {}, ...quicks,
      allowBlank ? el("button.dp-clear", { type: "button", onclick: () => pick("") }, "No date") : null));
  const wrap = el("div.dp", { class: compact ? "compact" : null }, input, btn);
  let view = { y: 0, m: 0 }, focus = "", isOpen = false;

  // Code elsewhere sets .value / .disabled on the input directly (clearing a row, restoring a draft,
  // locking a closed month), and focuses it to point at a mistake: keep the button in step with all of that.
  const proto = HTMLInputElement.prototype;
  const desc = (k) => Object.getOwnPropertyDescriptor(proto, k);
  for (const k of ["value", "disabled"]) {
    const d = desc(k);
    Object.defineProperty(input, k, { configurable: true, get() { return d.get.call(this); }, set(v) { d.set.call(this, v); sync(); } });
  }
  input.focus = (o) => btn.focus(o);

  function sync() {
    const v = input.value;
    label.textContent = !v ? (compact ? "Date" : "No date")
      : compact ? (v === todayISO() ? "Today" : dateLabel(v)) : dayLabel(v);
    btn.classList.toggle("empty", !v);
    btn.disabled = input.disabled;
    btn.setAttribute("aria-label", `${input.getAttribute("aria-label") || "Date"}: ${v ? dayLabel(v) : "none"}. Pick a date`);
  }
  function pick(iso) {
    if (iso && !inRange(iso)) return;
    close();
    if (iso === input.value) return;
    input.value = iso;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }
  function draw() {
    const { y, m } = view, today = todayISO(), sel = input.value;
    title.textContent = `${MONTH_NAMES[m - 1]} ${y}`;
    prev.disabled = !!min && isoOf(y, m, 1) <= min;
    next.disabled = !!max && isoOf(y, m, daysIn(y, m)) >= max;
    for (const q of quicks) q.disabled = !inRange(q.iso());
    const lead = weekday(isoOf(y, m, 1)), n = daysIn(y, m);
    const cells = [];
    for (let i = 0; i < lead; i++) cells.push(el("span.dp-pad", { "aria-hidden": "true" }));
    for (let d = 1; d <= n; d++) {
      const iso = isoOf(y, m, d);
      cells.push(el("button.dp-d", {
        type: "button", "data-d": iso, tabindex: iso === focus ? "0" : "-1", disabled: !inRange(iso),
        class: [iso === sel ? "sel" : "", iso === today ? "now" : ""].filter(Boolean).join(" ") || null,
        "aria-current": iso === today ? "date" : null, "aria-pressed": iso === sel ? "true" : "false",
        "aria-label": `${WEEKDAYS[weekday(iso)]}, ${MONTH_NAMES[m - 1]} ${d}, ${y}${iso === today ? ", today" : ""}`,
        onclick: () => pick(iso),
      }, String(d)));
    }
    grid.replaceChildren(...cells);
  }
  function show(iso) {          // move the calendar (and the keyboard spot) to this day
    const [y, m] = isoParts(iso);
    focus = iso;
    view = { y, m };
    draw();
  }
  function shift(dm) {
    let { y, m } = view; m += dm;
    if (m < 1) { m = 12; y--; } else if (m > 12) { m = 1; y++; }
    const [, , fd] = isoParts(focus);
    show(clamp(isoOf(y, m, Math.min(fd, daysIn(y, m)))));
  }
  const focusDay = () => grid.querySelector(`[data-d="${focus}"]`)?.focus({ preventScroll: true });

  // The calendar lives on <body> while open, so a scrolling table or a dialog can't cut it off. It goes under
  // the field if it fits above the phone tab bar, over it if there's more room there, else under it, scrolled to.
  function place() {
    const r = btn.getBoundingClientRect(), h = pop.offsetHeight, w = pop.offsetWidth;
    const vh = window.visualViewport?.height || innerHeight, vw = document.documentElement.clientWidth || innerWidth;
    const bar = document.querySelector(".nav")?.getBoundingClientRect();
    const floor = bar && bar.top > vh / 2 ? Math.min(vh, bar.top) : vh;   // the tab bar, when it's along the bottom
    const head = document.querySelector("header.top")?.getBoundingClientRect().bottom || 0;
    const below = floor - r.bottom - 6, above = r.top - Math.max(0, head) - 6;
    const up = below < h && above >= h;
    pop.classList.toggle("up", up);
    const top = up ? r.top - h - 6 : r.bottom + 6;
    const left = Math.max(12, Math.min(r.left, vw - w - 12));
    pop.style.top = `${top + scrollY}px`;
    pop.style.left = `${left + scrollX}px`;
    return !up && below < h;
  }
  const outside = (e) => { if (!wrap.contains(e.target) && !pop.contains(e.target)) close(false); };
  const follow = () => { if (isOpen) place(); };
  function open() {
    if (input.disabled || isOpen) return;
    isOpen = true;
    show(clamp(input.value || todayISO()));
    document.body.append(pop);
    btn.setAttribute("aria-expanded", "true");
    document.addEventListener("pointerdown", outside, true);
    addEventListener("scroll", follow, true); addEventListener("resize", follow);
    window.visualViewport?.addEventListener("resize", follow);
    if (place()) requestAnimationFrame(() => { pop.scrollIntoView({ block: "nearest" }); place(); });
    focusDay();
  }
  function close(refocus = true) {
    if (!isOpen) return;
    isOpen = false;
    pop.remove(); btn.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", outside, true);
    removeEventListener("scroll", follow, true); removeEventListener("resize", follow);
    window.visualViewport?.removeEventListener("resize", follow);
    if (refocus) btn.focus({ preventScroll: true });
  }
  btn.addEventListener("click", () => (isOpen ? close() : open()));
  // The page went away (another screen, the row was removed): take the calendar with it.
  new MutationObserver(() => { if (isOpen && !btn.isConnected) close(false); }).observe(document.body, { childList: true, subtree: true });
  pop.addEventListener("keydown", (e) => {
    // Esc closes just the calendar, not a dialog it's in; Enter picks a day without submitting the form.
    e.stopPropagation();
    if (e.key === "Escape") { e.preventDefault(); close(); return; }
    if (e.key === "Tab" && !e.shiftKey && e.target === pop.querySelector(".dp-foot > :last-child")) { e.preventDefault(); close(); return; }
    if (e.key === "PageUp" || e.key === "PageDown") { e.preventDefault(); shift(e.key === "PageUp" ? -1 : 1); focusDay(); return; }
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
    if (!step || !e.target.classList.contains("dp-d")) return;
    e.preventDefault();
    const to = isoAdd(e.target.dataset.d, step);   // from the day that has focus, however it got it
    if (!inRange(to)) return;
    show(to); focusDay();
  });
  pop.addEventListener("focusout", (e) => { if (e.relatedTarget && !pop.contains(e.relatedTarget) && e.relatedTarget !== btn) close(false); });
  sync();
  wrap.sync = sync;
  wrap.button = btn;
  return wrap;
}

// The month name in the header opens a small calendar of months: a year with ‹ › and its twelve months.
// Months the budget doesn't have yet are greyed out; closed months get a small lock; this month has a dot.
// Keys: arrows move, Enter picks, Page Up/Down change year, Esc closes.
function monthPicker(cur, base, narrow) {
  const have = new Map(S.months.map((x) => [x.ym, x]));
  const years = S.months.map((x) => +x.ym.slice(0, 4));
  const minY = Math.min(...years), maxY = Math.max(...years);
  const now = currentYm();
  let year = +cur.slice(0, 4), focusM = +cur.slice(5, 7);
  const btn = el("button.mp-btn", { type: "button", "aria-haspopup": "dialog", "aria-expanded": "false", "aria-label": `Month: ${ymLabel(cur)}. Pick another month` },
    el("span.mp-label", {}, el("span.mp-long", {}, ymLabel(cur, narrow)), el("span.mp-short", {}, ymLabel(cur, true))),
    el("span.mp-chev", { "aria-hidden": "true" }));
  const yearLabel = el("b.mp-year", { "aria-live": "polite" });
  const prevY = el("button.icon-btn.mp-yb", { type: "button", "aria-label": "Previous year", onclick: () => setYear(year - 1) }, icon("left"));
  const nextY = el("button.icon-btn.mp-yb", { type: "button", "aria-label": "Next year", onclick: () => setYear(year + 1) }, icon("right"));
  const grid = el("div.mp-grid", { role: "grid", "aria-label": "Months" });
  const pop = el("div.mp-pop", { role: "dialog", "aria-label": "Pick a month", hidden: true },
    el("div.mp-head", {}, prevY, yearLabel, nextY), grid,
    now !== cur && have.has(now) ? el("button.btn.sm.mp-now", { type: "button", onclick: () => pick(now) }, "Jump to this month") : null);
  const wrap = el("div.mp", {}, btn, pop);
  const ymOf = (y, mo) => `${y}-${String(mo).padStart(2, "0")}`;
  function pick(ym) { close(false); if (ym !== cur) go(`${base}/${ym}`); }
  function draw() {
    yearLabel.textContent = String(year);
    prevY.disabled = year <= minY; nextY.disabled = year >= maxY;
    grid.replaceChildren(...MONTH_NAMES.map((name, i) => {
      const ym = ymOf(year, i + 1), info = have.get(ym);
      return el("button.mp-m", {
        type: "button", "data-m": i + 1, disabled: !info, tabindex: i + 1 === focusM ? "0" : "-1",
        class: [ym === cur ? "sel" : "", ym === now ? "now" : "", info?.status === "closed" ? "closed" : ""].filter(Boolean).join(" ") || null,
        "aria-current": ym === cur ? "true" : null,
        "aria-label": `${name} ${year}${info ? (info.status === "closed" ? ", closed" : ", open") : ", not in your budget yet"}${ym === now ? ", this month" : ""}`,
        onclick: () => pick(ym),
      }, name.slice(0, 3), info?.status === "closed" ? el("span.mp-lock", { "aria-hidden": "true" }, icon("lock")) : null);
    }));
  }
  function setYear(y) {
    year = Math.max(minY, Math.min(maxY, y));
    // Keep the focus on a month this year has, nearest to the one it was on.
    const ok = (mo) => have.has(ymOf(year, mo));
    if (!ok(focusM)) { for (let d = 1; d < 12; d++) { if (ok(focusM - d)) { focusM -= d; break; } if (ok(focusM + d)) { focusM += d; break; } } }
    draw();
  }
  function focusCell() { grid.querySelector(`[data-m="${focusM}"]`)?.focus({ preventScroll: true }); }
  const outside = (e) => { if (!wrap.contains(e.target)) close(false); };
  function open() {
    year = +cur.slice(0, 4); focusM = +cur.slice(5, 7); draw();
    pop.hidden = false; btn.setAttribute("aria-expanded", "true");
    document.addEventListener("pointerdown", outside, true);
    focusCell();
  }
  function close(refocus = true) {
    if (pop.hidden) return;
    pop.hidden = true; btn.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", outside, true);
    if (refocus) btn.focus();
  }
  btn.addEventListener("click", () => (pop.hidden ? open() : close()));
  pop.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); return; }
    if (e.key === "PageUp" || e.key === "PageDown") { e.preventDefault(); setYear(year + (e.key === "PageUp" ? -1 : 1)); focusCell(); return; }
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -3, ArrowDown: 3 }[e.key];
    if (!step || !e.target.classList.contains("mp-m")) return;
    e.preventDefault();
    // Walk to the next month the budget has, crossing into the next/previous year when needed.
    let y = year, mo = focusM;
    for (let i = 0; i < 24; i++) {
      mo += step;
      if (mo < 1) { mo += 12; y--; } else if (mo > 12) { mo -= 12; y++; }
      if (y < minY || y > maxY) return;
      if (have.has(ymOf(y, mo))) break;
    }
    if (!have.has(ymOf(y, mo))) return;
    focusM = mo; if (y !== year) { year = y; draw(); } else draw();
    focusCell();
  });
  pop.addEventListener("focusout", (e) => { if (!wrap.contains(e.relatedTarget) && e.relatedTarget) close(false); });
  return wrap;
}

// Month picker with prev/next arrows; `base` is the route to navigate to (e.g. "#/month").
function monthHeader(base, ...right) {
  const m = S.summary, isOpen = m.status === "open";
  const months = S.months.map((x) => x.ym);
  const idx = months.indexOf(m.ym);
  const narrow = matchMedia("(max-width: 380px)").matches;  // small phones: "Dec 2026" so it isn't cut to "December 2…"
  const select = monthPicker(m.ym, base, narrow);
  return el("header.top", { class: right.some(Boolean) ? "has-action" : null },
    el("div.month-switch", {},
      el("button.icon-btn", { "aria-label": "Previous month", disabled: idx <= 0, onclick: () => go(`${base}/${months[idx - 1]}`) }, icon("left")),
      select,
      el("button.icon-btn", { "aria-label": "Next month", disabled: idx >= months.length - 1, onclick: () => go(`${base}/${months[idx + 1]}`) }, icon("right")),
      m.ym !== currentYm() ? el("a.btn.sm.now-btn", { href: `${base}/${currentYm()}` }, "This month") : null),
    el("span.pill", { class: isOpen ? "open" : null }, isOpen ? "Open" : "Closed"),
    el("a.pill.lta", { href: "#/settings?tab=categories", title: "Income not yet given to a category. Only below $0 is a problem.",
      class: m.unassigned < 0 ? "neg" : m.unassigned > 0 ? "pos" : "zero" },
      el("span", {}, "Left to assign "), el("b.num", {}, money(m.unassigned))),
    ...right);
}

// ------------------------------------------------------------------ the Bank
// The sheet's "The Bank" column comes first: what every category has saved up, as tiles (the default)
// or a list, with the same group tabs as the Month page. Tapping a category opens its breakdown right
// under it (carried in + this month − spent = bank), with a link to its full page.

// Corner mark (tiles), dot (list rows, tabs): red = the bank is below $0, so spending more digs deeper
// even if the month still shows money left; amber = over this month but the bank covers it, or spending
// fast. Paid back categories hold someone else's money and never get one.
const markOf = (c) => payback(c) ? null : c.balance < 0 || c.status === "over_bank" ? "bad"
  : c.status === "over" || c.status === "fast" ? "warn" : null;
function markText(c) {
  if (payback(c)) return c.balance < 0 ? "Paid back: someone owes this back to you." : c.balance > 0 ? "Paid back: this is someone else's money you're holding." : null;
  if (c.balance < 0) return "The bank is below $0, so this category is in the hole. Spending more here digs deeper, even if this month still shows money left.";
  if (c.status === "over") return "Over this month's budget, but its bank still covers it.";
  if (c.status === "fast") return "Spending faster than the month is passing.";
  return null;
}
const bankTone = (cents) => cents < 0 ? "neg" : cents > 0 ? "gold" : "slate";
// A category's bank number: gold = has money, gray = $0, red = below $0, amber = over this month but the bank covers it.
const catTone = (c) => payback(c) ? bankTone(c.balance) : c.balance < 0 ? "neg" : c.status === "over" ? "amber" : bankTone(c.balance);

// Shown wherever budgets are summed up: only a negative Left to assign is a problem.
function overIncomeBanner(m) {
  return m.status === "open" && m.unassigned < 0
    ? el("div.banner.warn", {}, el("div.grow", {},
        el("strong", {}, `Budgets add up to ${money(-m.unassigned)} more than income. `),
        "Lower a category's monthly budget, or add the income, so every dollar you budget is one you have."),
        el("a.btn.sm", { href: "#/settings?tab=categories" }, "Fix in Settings")) : null;
}

// Group tabs along the top, like a bank's tabs. Used by the Bank page (tabs show each group's bank) and
// the Month page (tabs show what's left). A tab only hides other groups; no total changes.
// Each device remembers the last tab per page.
function groupTabs({ order, groups, storageKey, amount, dot, title, onPick }) {
  let tab = "All";
  try { tab = localStorage.getItem(storageKey) || "All"; } catch { /* private mode etc. */ }
  if (tab !== "All" && !groups[tab]) tab = "All";
  const btns = {};
  const def = (name, cats) => {
    const [cents, cls] = amount(cats), d = dot(cats);
    return (btns[name] = el("button.btab", { type: "button", role: "tab", title: title(name, cats, d), onclick: () => pick(name) },
      el("span.btab-ic", { "aria-hidden": "true" }, gIcon(name)),
      el("span.btab-nm", {}, GROUP_SHORT[name] || name),
      el("span.btab-lf.num", { class: cls }, money(cents)),
      d ? el("span.btab-dot", { class: d }) : null));
  };
  const bar = order.length > 1 ? el("div.btabs", { role: "tablist", "aria-label": "Category groups" },
    def("All", order.flatMap((g) => groups[g])), order.map((g) => def(g, groups[g]))) : null;
  if (bar) scrollRow(bar);   // on a small phone the tabs keep their full amounts and scroll; fade the edge that has more
  function pick(name, save = true) {
    tab = name;
    if (save) try { localStorage.setItem(storageKey, name); } catch { /* fine */ }
    for (const [n, b] of Object.entries(btns)) { b.classList.toggle("on", n === name); b.setAttribute("aria-selected", String(n === name)); }
    onPick(name);
  }
  return { bar, pick, get tab() { return tab; } };
}

async function renderBank(ym) {
  await loadState(ym);
  viewing.ym = S.summary.ym;
  const m = S.summary;
  const thisMonth = todayISO().slice(0, 7);
  const pending = openMonths().filter((x) => x < thisMonth);
  const banner = pending.length ? el("div.banner.info", {},
    el("div.grow", {}, el("strong", {}, `${ymLabel(pending[0])} is still open. `),
      el("span.muted", {}, "Close it once everything has posted.")),
    el("a.btn.sm", { href: `#/month/${pending[0]}` }, "Go to month")) : null;

  // Retired categories only show up while they still hold money or had activity this month.
  const cats = m.categories.filter((c) => (!c.archived || c.balance || c.spent) && inTag(c));
  const groups = {};
  for (const c of cats) (groups[c.archived ? "Retired" : c.grp || "Other"] ||= []).push(c);
  const order = groupOrder(groups, ["Retired"]);
  const groupOf = (c) => c.archived ? "Retired" : c.grp || "Other";
  const bankOf = (arr) => arr.reduce((a, c) => a + c.balance, 0);
  const worst = (arr) => arr.some((c) => markOf(c) === "bad") ? "bad" : arr.some((c) => markOf(c) === "warn") ? "warn" : null;
  const prevShort = ymLabel(prevYm(m.ym), true), short = ymLabel(m.ym, true);
  const monthLine = (c) => payback(c) ? (c.balance < 0 ? "owed to you" : c.balance > 0 ? "theirs, not yours" : "settled")
    : `month ${c.left > 0 ? "+" : ""}${money(c.left)}`;

  let open = null;
  let view = "tiles";
  try { view = localStorage.getItem("banktab.bankView") === "list" ? "list" : "tiles"; } catch { /* fine */ }
  const content = el("div.bank-body", {});

  const toggle = (id) => {
    open = open === id ? null : id;
    draw();
    content.querySelector(`[data-cat="${id}"]`)?.focus({ preventScroll: true });
  };

  // The breakdown: carried in + this month's money − spent = bank, to the cent.
  function detail(c) {
    const carried = c.balance - c.left;
    const line = (label, cents, cls) => [el("dt", {}, label), el("dd.num", { class: cls }, money(cents))];
    const text = markText(c) || (c.balance > 0 ? `${c.name} can spend up to ${money(c.balance)} without going below $0.` : "Nothing saved up here yet.");
    return el("div.slot-det", { role: "region", "aria-label": `${c.name} breakdown` },
      el("div.slot-det-h", {}, el("strong", {}, [gIcon(groupOf(c)), " ", c.name, " "]),
        el("button.icon-btn", { type: "button", "aria-label": "Close", onclick: () => toggle(c.id) }, "×")),
      el("dl.slot-sum", {},
        line(`Carried in from ${prevShort}`, carried, carried < 0 ? "neg" : null),
        line(`+ Budget for ${short}`, c.budget),
        c.moved ? line(c.moved > 0 ? "+ Moved in" : "− Moved out", Math.abs(c.moved)) : null,
        c.added ? line(c.added > 0 ? "+ Added" : "− Taken out", Math.abs(c.added)) : null,
        c.spent >= 0 ? line(`− Spent in ${short}`, c.spent) : line(`+ Refunded in ${short}`, -c.spent),
        el("dt.eq", {}, m.ym === thisMonth ? "= Bank now" : `= Bank at the end of ${short}`),
        el("dd.eq.num", { class: bankTone(c.balance) }, money(c.balance))),
      el("div.slot-det-txt", {}, el("p.small", {}, text),
        el("div.actions", { style: "gap:14px;align-items:center" },
          el("a.slot-go", { href: `#/cat/${c.id}/${m.ym}` }, `Open ${c.name} ›`), coverLink(c, m.ym))));
  }

  function tile(c) {
    const mk = markOf(c), on = open === c.id, amt = money(c.balance), line = monthLine(c);
    return [el("button.slot", { type: "button", "data-cat": c.id, "aria-expanded": String(on),
      class: [on && "sel", !c.balance && !mk && "zero"].filter(Boolean).join(" ") || null,
      title: [c.name, markText(c)].filter(Boolean).join(" · "), "aria-label": `${c.name}, bank ${amt}, ${line}` + (markText(c) ? `. ${markText(c)}` : ""),
      onclick: () => toggle(c.id) },
      mk ? el("span.slot-mark", { class: mk, "aria-hidden": "true" }) : null,
      el("span.slot-ic", { "aria-hidden": "true" }, gIcon(groupOf(c))),
      el("span.slot-amt.num", { class: [catTone(c), amt.length > 10 && "long"].filter(Boolean).join(" ") }, breakAtCommas(amt)),
      el("span.slot-nm", {}, c.name), isStage(c) ? el("span.stage-note.tile", {}, "↗ Staged for savings") : null,
      el("span.slot-mo.num", { class: payback(c) ? null : catLeftClass(c) }, line)),
      on ? detail(c) : null];
  }

  function listView(gs, all) {
    const rows = [];
    for (const g of gs) {
      const gc = groups[g];
      if (all) rows.push(el("tr.grp", {}, el("td", {}, [gIcon(g), " ", groupName(g)]), el("td", {}),
        el("td.r.num", { class: bankTone(bankOf(gc)) }, money(bankOf(gc)))));
      for (const c of gc) {
        const mk = markOf(c), on = open === c.id;
        rows.push(el("tr.click", { "data-cat": c.id, tabindex: "0", "aria-expanded": String(on), class: on ? "sel" : null,
          title: markText(c), onclick: () => toggle(c.id),
          onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(c.id); } } },
          el("td", {}, el("span.lm", { class: mk, "aria-hidden": "true" }), starlessName(c), stageNote(c, m.ym), c.budget_from_bills ? el("sup.bill-star", { title: "Budget comes from your Bills list" }, "*") : null, payback(c) ? el("span.cell-note.inline", {}, " Paid back") : null),
          el("td.r.num", { class: payback(c) ? "faint" : catLeftClass(c) }, payback(c) ? "–" : money(c.left)),
          el("td.r.num.b", { class: catTone(c) }, money(c.balance))));
        if (on) rows.push(el("tr.det", {}, el("td", { colspan: "3" }, detail(c))));
      }
    }
    const shown = gs.flatMap((g) => groups[g]);
    return el("div.card.table-wrap", {}, el("table.t.bank-list", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Category"), el("th.r", {}, "This month"), el("th.r", {}, "Bank"))),
      el("tbody", {}, rows),
      el("tfoot", {}, el("tr", {}, el("td", {}, "Total"),
        el("td.r.num", { class: leftClass(shown.reduce((a, c) => a + c.left, 0), bankOf(shown)) }, money(shown.reduce((a, c) => a + c.left, 0))),
        el("td.r.num", { class: bankTone(bankOf(shown)) }, money(bankOf(shown)))))), el("p.table-legend", {}, el("b", {}, "*"), " Budget set from your Bills list · ", el("span.gold", {}, "gold"), " funded · ", el("span.slate", {}, "gray"), " $0 · ", el("span.amber", {}, "amber"), " over this month (bank covers it) · ", el("span.neg", {}, "red"), " below $0"));
  }

  function draw() {
    const name = tabs.tab, all = name === "All", gs = all ? order : [name];
    if (!order.length) return content.replaceChildren(emptyState("No categories yet",
      "A category holds money for one kind of spending, like Groceries or Rent. Add one to start your budget.",
      "Add a category", "#/settings?tab=categories"));
    content.replaceChildren(...(view === "list" ? [listView(gs, all)] : gs.flatMap((g) => [
      all ? el("div.bank-sep", {}, [gIcon(g), " ", groupName(g), " "], el("span.num", { class: bankTone(bankOf(groups[g])) }, money(bankOf(groups[g])))) : null,
      el("div.slots", {}, groups[g].map(tile))]).filter(Boolean)));
  }

  const tabs = groupTabs({ order, groups, storageKey: "banktab.bankTab",
    amount: (arr) => [bankOf(arr), bankTone(bankOf(arr))],
    dot: worst,
    title: (name, arr, d) => `${name}: ${money(bankOf(arr))} in the bank` + (d === "bad" ? " · something's bank is below $0" : d ? " · something is over or spending fast" : ""),
    onPick: () => { open = null; draw(); } });

  const viewBtns = [["tiles", "Tiles"], ["list", "List"]].map(([k, l]) => el("button", { type: "button", "data-v": k,
    class: view === k ? "on" : null, "aria-pressed": String(view === k), onclick: () => {
      view = k;
      try { localStorage.setItem("banktab.bankView", k); } catch { /* fine */ }
      for (const b of viewBtns) { b.classList.toggle("on", b.dataset.v === k); b.setAttribute("aria-pressed", String(b.dataset.v === k)); }
      draw();
    } }, l));

  $app.replaceChildren(shell("bank",
    monthHeader("#/bank", monthAction()),
    tagBanner(), tagChips(), howItWorks(m), banner, overIncomeBanner(m),
    el("div.bank-total", {}, el("span.lbl", {}, "The Bank"),
      el("span.num", { class: bankTone(m.bank_total), title: "Everything your categories have saved up, over all months. Overspending carries forward: a balance below $0 stays until you move money in." }, money(m.bank_total))),
    tabs.bar,
    // With no categories there are no tiles: the Tiles/List switch and the tile legend would explain nothing.
    order.length ? el("div.bank-bar", {}, el("div.seg.mini", { role: "group", "aria-label": "View" }, viewBtns)) : null,
    content,
    order.length ? el("p.small.faint", {}, "The big number is each category's bank: everything saved up in it so far (gold, or red below $0). ",
      "The small line is what's left of this month's budget. A red corner means the bank is below $0; amber means over this month ",
      "(the bank still covers it) or spending fast. Tap a category to see how its bank adds up. ",
      el("b", {}, "Overspending carries forward:"), " a balance below $0 stays until you move money in.") : null));
  tabs.pick(tabs.tab, false);
}

// Savings goals, the ones that need attention (past due, or behind) first; on Reports.
function savingsGoals(m) {
  const goalRank = { due: 0, behind: 1 };
  const withGoals = m.categories.filter((c) => c.goal && !c.archived)
    .map((c, i) => [c, i]).sort(([a, i], [b, j]) => (goalRank[a.goal.status] ?? 2) - (goalRank[b.goal.status] ?? 2) || i - j).map(([c]) => c);
  return withGoals.length ? el("div", {},
    el("div.section-h", {}, el("h2", {}, "Savings goals")),
    el("div.card.goals", {}, withGoals.map((c) => el("a.goal-link", { href: `#/cat/${c.id}/${m.ym}` }, goalBlock(c))))) : null;
}

// ------------------------------------------------------------------ bills due this month (tap to log)

const ordinal = (n) => n + (n % 100 >= 11 && n % 100 <= 13 ? "th" : ["th", "st", "nd", "rd"][n % 10] || "th");

async function fillDueCard(wrap, ym) {
  const d = await api("GET", `/api/bills/due?ym=${ym}`);
  const todo = d.due.filter((b) => !b.logged && !b.skipped), done = d.due.filter((b) => b.logged || b.skipped);
  if (!d.due.length && !d.needs_month.length) return;
  const today = todayISO();
  const row = (b) => {
    const late = !b.logged && !b.skipped && b.due_day && b.due_date < today;
    const when = b.due_day ? `due ${dateLabel(b.due_date)}` : "due this month";
    const status = b.logged ? "logged" : b.skipped ? "skipped" : late ? `${when}, not logged yet` : when;
    return el("div.due-row", { class: b.logged || b.skipped ? "done" : null },
      el("div.name", {}, b.name, el("div.sub", { class: late ? "warn-text" : null }, [status, b.category].filter(Boolean).join(" · "))),
      el("div.amt.num", {}, money(b.logged ? b.logged.logged_cents : b.amount_cents)),
      el("div.actions", { style: "flex-wrap:nowrap;gap:6px" },
        b.logged ? el("button.btn.sm", { type: "button", onclick: () => go(`#/edit/${b.logged.tx_id}`) }, "View")
          : b.skipped ? (can("manage") ? el("button.btn.sm", { type: "button", onclick: () => skipBill(b, ym, false) }, "Undo skip") : null)
            : [can("manage") ? el("button.btn.sm", { type: "button", onclick: () => skipBill(b, ym, true), title: "Not paying it this month" }, "Skip") : null,
              can("spend") ? el("button.btn.sm.primary", { type: "button", onclick: () => logBillDialog(b, ym) }, "Log") : null].filter(Boolean)));
  };
  // Keep the card short: show a few, the rest on request.
  const SHOW = 3;
  const moreList = el("div", { hidden: true }, todo.slice(SHOW).map(row));
  const more = todo.length > SHOW ? el("button.link-btn", { type: "button" }, `Show ${todo.length - SHOW} more`) : null;
  if (more) more.addEventListener("click", () => { moreList.hidden = !moreList.hidden; more.textContent = moreList.hidden ? `Show ${todo.length - SHOW} more` : "Show fewer"; });
  const doneList = el("div", { hidden: true }, done.map(row));
  const toggle = done.length ? el("button.link-btn", { type: "button" }, `Show ${done.length} done`) : null;
  if (toggle) toggle.addEventListener("click", () => { doneList.hidden = !doneList.hidden; toggle.textContent = doneList.hidden ? `Show ${done.length} done` : "Hide done"; });
  const needs = d.needs_month.length ? el("a.small", { href: "#/settings?tab=bills" },
    `${d.needs_month.length} quarterly/yearly bill${d.needs_month.length > 1 ? "s need" : " needs"} a due month to show up here`) : null;
  wrap.replaceChildren(
    el("div.section-h", {}, el("h2", {}, "Due this month"),
      el("span.small.faint", {}, todo.length ? `${todo.length} to log · ${money(todo.reduce((a, b) => a + b.amount_cents, 0))}` : d.due.length ? "All logged" : "")),
    el("div.card.due", {},
      todo.length ? todo.slice(0, SHOW).map(row) : d.due.length ? el("div.empty", {}, "Every bill due this month is logged or skipped.") : null,
      moreList, doneList,
      more || toggle || needs ? el("div.due-foot", {}, el("div.actions", { style: "gap:14px" }, more, toggle), needs) : null));
}

async function skipBill(b, ym, skip) {
  try { await api("POST", `/api/bills/${b.id}/skip`, { ym, skip }); toast(skip ? `${b.name} skipped this month` : "Back on the list"); render(); }
  catch (x) { toast(x.message, true); }
}

function logBillDialog(b, ym) {
  const amount = el("input.input.num", { value: centsToInput(b.amount_cents), inputmode: "decimal", required: true });
  const lastDay = new Date(Date.UTC(+ym.slice(0, 4), +ym.slice(5, 7), 0)).getUTCDate();  // 30 for November, 28/29 for February
  const date = el("input.input", { type: "date", value: b.due_date, min: `${ym}-01`, max: `${ym}-${lastDay}`, "aria-label": "Date" });
  const dateBox = datePicker(date, { min: `${ym}-01`, max: `${ym}-${lastDay}` });
  const cat = el("select.input", { required: true }, el("option", { value: "" }, "Pick a category"),
    S.categories.filter((c) => !c.archived).map((c) => el("option", { value: c.id }, c.name)));
  cat.value = b.category_id ?? "";
  const btn = el("button.btn.primary", { type: "submit" }, "Log it"), saveKey = newKey();
  const close = modal(`Log ${b.name}`, el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      const v = parseMoney(amount.value);
      if (v === null) return badMoney(amount, "Enter the amount you paid");
      if (v <= 0) return toast("Enter the amount you paid", true);
      if (v > MAX_CENTS) return toast(`Amounts can be at most ${money(MAX_CENTS)}`, true);
      if (!cat.value) return toast("Pick a category", true);
      if (date.value && date.value.slice(0, 7) !== ym) return toast(`Pick a date in ${ymLabel(ym)}`, true);
      const send = async () => {
        btn.disabled = true;
        try {
          await api("POST", `/api/bills/${b.id}/log`, { ym, amount_cents: v, date: date.value || null, category_id: +cat.value }, { once: saveKey });
          close(); toast(`${b.name} logged`); render();
        } catch (x) { toast(x.message, true); btn.disabled = false; }
      };
      if (v >= BIG_CENTS && v !== b.amount_cents) return confirmBox(`Log ${money(v)}?`, `That's a lot more than usual for ${b.name}. Check the zeros and the decimal point.`, "Yes, log it", send);
      send();
    },
  },
    el("p.muted", { style: "margin:0" }, "Adds it as spending in ", el("strong", {}, ymLabel(ym)), ". Change the amount if this month's bill was different."),
    el("div.row2", {}, el("div.field", {}, el("label", {}, "Amount"), amount), el("div.field", {}, el("label", { onclick: () => dateBox.button.click() }, "Date"), dateBox)),
    el("div.field", {}, el("label", {}, "Category"), cat),
    el("div.actions", {}, el("button.btn", { type: "button", onclick: () => close() }, "Cancel"), btn)));
  amount.select();
}

// ------------------------------------------------------------------ month view
// Built around the entries, for checking the month against the bank's site: a compact table of every
// category (Spent | Left in budget | Bank) that folds away, then the month's entries one line each,
// oldest first like a statement, with an add row at the bottom like the sheet's next empty row.

async function renderMonth(ym) {
  await loadState(ym);
  viewing.ym = S.summary.ym;
  let m = S.summary;
  const isOpen = m.status === "open";
  const thisMonth = todayISO().slice(0, 7);
  const narrow = matchMedia("(max-width: 639px)");

  // Banner: an earlier month still waiting to be closed.
  const pending = openMonths().filter((x) => x < thisMonth);
  const banner = pending.length ? el("div.banner.info", {},
    el("div.grow", {}, el("strong", {}, `${ymLabel(pending[0])} is still open. `),
      el("span.muted", {}, "Close it once everything has posted to lock in its leftovers.")),
    can("manage") ? el("button.btn.sm", { onclick: () => closeMonthDialog(pending[0]) }, `Review & close ${ymLabel(pending[0], true)}`)
      : el("a.btn.sm", { href: `#/month/${pending[0]}` }, "Go to month")) : null;

  let groups = {}, order = [], tabs = null, txs = [], txsLoaded = false;   // loaded: an empty list is real, not "still coming"
  const sortHint = el("p.small.faint", {}, "Oldest first, like a statement. Click Date or Amount to sort; click an entry to change or delete it.",
    isOpen ? "" : ` ${ymLabel(m.ym)} is closed; reopen it to add or change entries. You can still tap an entry to change its trackers or reimbursed.`);
  const stored = (k, d) => { try { return localStorage.getItem(k) ?? d; } catch { return d; } };
  const store = (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } };
  let quickHidden = stored("banktab.monthQuickHidden", "0") === "1";
  let [sortKey, sortDir] = stored("banktab.entrySort", "date:1").split(":");
  sortDir = sortDir === "-1" ? -1 : 1;
  if (sortKey !== "amt") sortKey = "date";

  const tabsHolder = el("div", {}), quickHolder = el("div", {}), listHolder = el("div", {});
  const countEl = el("span.small.faint.entries-count", {});
  const entriesH = el("h2", {}, "Entries");
  const find = el("input.input", { type: "search", placeholder: "Find a name, note or amount", "aria-label": "Find in this month",
    title: "Type words to match names, notes, categories and tags, or an amount: 45 finds every $45.xx, 45.57 finds exactly $45.57.",
    style: "max-width:240px" });
  const allMonths = el("a.small", { hidden: true });
  find.addEventListener("input", () => drawEntries());
  find.addEventListener("keydown", (e) => { if (e.key === "Escape") { find.value = ""; drawEntries(); } });

  const catsIn = (tab) => tab === "All" ? order.flatMap((g) => groups[g]) : groups[tab] || [];
  const sumOf = (arr, k) => arr.reduce((a, c) => a + c[k], 0);
  const worst = (arr) => arr.some((c) => markOf(c) === "bad") ? "bad" : arr.some((c) => markOf(c) === "warn") ? "warn" : null;

  function build() {
    m = S.summary;
    groups = {};
    for (const c of m.categories.filter(inTag)) (groups[c.archived ? "Retired" : c.grp || "Other"] ||= []).push(c);
    order = groupOrder(groups, ["Retired"]);
    const prev = tabs ? tabs.tab : null;
    // Group tabs (shared with the Bank page): here each shows what its group has left this month.
    tabs = groupTabs({ order, groups, storageKey: "banktab.monthTab",
      amount: (cats) => { const l = sumOf(cats, "left"); return [l, l < 0 ? "neg" : null]; },
      dot: worst,
      title: (name, cats, d) => `${name}: ${money(sumOf(cats, "left"))} left` + (d === "bad" ? " · something's bank is below $0" : d ? " · something is over or spending fast" : ""),
      onPick: () => { drawQuick(); drawEntries(); } });
    tabsHolder.replaceChildren(tabs.bar || "");
    tabs.pick(prev && (prev === "All" || groups[prev]) ? prev : tabs.tab, false);
  }

  // Phones (see .bk-stack in styles.css): the Bank column is hidden and its number is shown under the name instead,
  // so all four numbers fit without sideways scrolling. Wider screens keep the plain column and hide this.
  // A $1,234,567.89 may wrap after a thousands comma on a phone (styles.css); ordinary amounts never do.
  const bigAmt = (s) => s.length > 10 ? el("span.wrap-amt", {}, breakAtCommas(s)) : s;
  const bkStack = (cents, tone, cover) => el("span.bk-stack", {}, "Bank ", el("b.num", { class: tone || null }, bigAmt(money(cents))), cover ? " " : null, cover);
  // The quick table: one tight line per category, like the sheet's Category | spent | Left in Budget | The Bank.
  function drawQuick() {
    const tab = tabs.tab, all = tab === "All", shown = catsIn(tab);
    const toggle = el("button.link-btn", { type: "button", "aria-expanded": String(!quickHidden),
      onclick: () => { quickHidden = !quickHidden; store("banktab.monthQuickHidden", quickHidden ? "1" : "0"); drawQuick(); } },
      quickHidden ? "Show" : "Hide");
    const head = el("div.section-h", {}, el("h2", {}, "Categories"), toggle);
    if (quickHidden) return quickHolder.replaceChildren(head);
    const rows = [];
    for (const g of all ? order : [tab]) {
      const gc = groups[g];
      if (all) rows.push(el("tr.grp", {}, el("td", {}, [gIcon(g), " ", groupName(g)], bkStack(sumOf(gc, "balance"), bankTone(sumOf(gc, "balance")))), el("td.r.num", {}, bigAmt(money(sumOf(gc, "spent")))),
        el("td.r.num", {}, bigAmt(money(sumOf(gc, "left")))), el("td.r.num.bk-col", { class: bankTone(sumOf(gc, "balance")) }, bigAmt(money(sumOf(gc, "balance"))))));
      for (const c of gc) {
        const mk = markOf(c);
        rows.push(el("tr.click", { onclick: () => go(`#/cat/${c.id}/${m.ym}`), title: markText(c) },
          el("td", {}, el("span.lm", { class: mk, "aria-hidden": "true" }), el("a", { href: `#/cat/${c.id}/${m.ym}` }, starlessName(c)), stageNote(c, m.ym), c.budget_from_bills ? el("sup.bill-star", { title: "Budget comes from your Bills list" }, "*") : null,
            payback(c) ? el("span.cell-note.inline", {}, " Paid back") : null, bkStack(c.balance, catTone(c), coverLink(c, m.ym))),
          el("td.r.num", {}, bigAmt(money(c.spent))),
          el("td.r.num", { class: catLeftClass(c), title: payback(c) ? null : leftTitle(c.left, c.balance) }, bigAmt(money(c.left))),
          el("td.r.num.bk-col", { class: catTone(c) }, coverLink(c, m.ym), coverLink(c, m.ym) ? " " : null, bigAmt(money(c.balance)))));
      }
    }
    quickHolder.replaceChildren(head, el("div.card.table-wrap", {}, el("table.t.month-quick", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Category"), el("th.r", {}, "Spent"), el("th.r", {}, "Left in budget"), el("th.r.bk-col", {}, "Bank"))),
      el("tbody", {}, rows),
      el("tfoot", {}, el("tr", {}, el("td", {}, "Total", bkStack(sumOf(shown, "balance"), bankTone(sumOf(shown, "balance")))), el("td.r.num", {}, bigAmt(money(sumOf(shown, "spent")))),
        el("td.r.num", { class: leftClass(sumOf(shown, "left"), sumOf(shown, "balance")) }, bigAmt(money(sumOf(shown, "left")))),
        el("td.r.num.bk-col", { class: bankTone(sumOf(shown, "balance")) }, bigAmt(money(sumOf(shown, "balance"))))))), el("p.table-legend", {}, el("b", {}, "*"), " Budget set from your Bills list · ", el("span.gold", {}, "gold"), " funded · ", el("span.slate", {}, "gray"), " $0 · ", el("span.amber", {}, "amber"), " over this month (bank covers it) · ", el("span.neg", {}, "red"), " below $0")));
  }

  // One entry, sheet style. Spending shows as a plain cost; money coming in shows as +, with a label.
  const kindLabel = (t) => t.kind === "move" ? (t.amount_cents < 0 ? "moved in" : "moved out")
    : t.kind === "add" ? (t.amount_cents < 0 ? "added" : "taken out") : t.amount_cents < 0 ? "refund" : null;
  const descOf = (t) => t.description || (t.kind === "move" ? (t.amount_cents < 0 ? `Moved from ${t.move_other || "?"}` : `Moved to ${t.move_other || "?"}`)
    : t.kind === "add" ? "Added money" : "(no description)");
  const catOf = (t) => t.kind === "move" && t.move_other ? `${t.category} ${t.amount_cents < 0 ? "←" : "→"} ${t.move_other}` : t.category || "";
  const textOf = (t) => [descOf(t), t.notes, catOf(t), ...t.tag_ids.map((id) => tagById(id)?.name || "")].join(" ").toLowerCase();
  // A number in the box finds amounts by value (see amountRange), as well as that text in names/notes.
  const matches = (t, q, rng) => textOf(t).includes(q) || (rng && Math.abs(t.amount_cents) >= rng[0] && Math.abs(t.amount_cents) <= rng[1]);

  function entryRow(t) {
    const label = kindLabel(t), money_in = t.amount_cents < 0;
    const open = () => isOpen ? go(`#/edit/${t.id}`) : closedEntrySheet(t);
    return el("tr.click.entry", { tabindex: "0", "data-id": t.id, class: [t.id === justAdded && "flash", t.kind === "move" && "move-row"].filter(Boolean).join(" ") || null, onclick: open,
      onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } } },
      el("td.e-date", {}, t.date ? dateLabel(t.date) : el("span.faint", { title: "No date" }, "—")),
      el("td.e-desc", {}, descOf(t), fundTag(t), t.tag_ids.map((id) => tagById(id) ? el("span.tag-chip", {}, tagById(id).name) : null)),
      el("td.e-cat", {}, catOf(t)),
      el("td.e-amt.r.num", {}, el("span", { class: money_in ? "pos" : null }, (money_in ? "+" : "") + money(Math.abs(t.amount_cents))),
        label ? el("span.kind-tag", {}, label) : null),
      el("td.e-notes", {}, [t.notes, t.entered_by_name && S.users?.length > 1 ? t.entered_by_name : null].filter(Boolean).join(" · ")));
  }

  // Oldest date first, like a statement; entries without a date after the dated ones, in the order
  // they were entered. Or by amount. Clicking a column header switches, and it's remembered.
  const entered = (a, b) => (a.sort - b.sort) || (a.id - b.id);
  function sorted(list) {
    return list.slice().sort((a, b) => {
      if (sortKey === "amt") return (a.amount_cents - b.amount_cents) * sortDir || entered(a, b);
      if (!a.date !== !b.date) return a.date ? -1 : 1;
      return (a.date < b.date ? -1 : a.date > b.date ? 1 : 0) * sortDir || entered(a, b);
    });
  }
  const sortBy = (key) => {
    if (sortKey === key) sortDir = -sortDir; else { sortKey = key; sortDir = 1; }
    store("banktab.entrySort", `${sortKey}:${sortDir}`); drawEntries();
  };
  const arrow = (key) => sortKey === key ? (sortDir > 0 ? " ▲" : " ▼") : "";
  const sortHead = (key, label, cls) => el("th." + cls, { "aria-sort": sortKey === key ? (sortDir > 0 ? "ascending" : "descending") : "none" },
    el("button.th-sort", { type: "button", onclick: () => sortBy(key) }, label, arrow(key)));
  // Phones have no column headers, so the same two sorts sit above the list.
  const phoneSort = el("div.seg.mini.sort-phone", { role: "group", "aria-label": "Sort entries" });
  const drawPhoneSort = () => phoneSort.replaceChildren(...[["date", "Date"], ["amt", "Amount"]].map(([k, l]) =>
    el("button", { type: "button", class: sortKey === k ? "on" : null, "aria-pressed": String(sortKey === k), onclick: () => sortBy(k) }, l + arrow(k))));

  let justAdded = null;
  function drawEntries() {
    // Redrawing moves the add row into the new table. It redraws as the entries arrive just after the page opens
    // (and as you search or sort), so if you'd already started typing in it, you're put back where you were
    // instead of the box losing focus mid-word (on a phone, the keyboard dropping).
    const was = document.activeElement, inAdd = !!was && was !== document.body && (addRow.row.contains(was) || addRow.block.contains(was));
    const sel = inAdd && typeof was.selectionStart === "number" ? [was.selectionStart, was.selectionEnd] : null;
    const tab = tabs.tab, ids = tab === "All" && !activeTag() ? null : new Set(catsIn(tab).map((c) => c.id));
    const q = find.value.trim().toLowerCase();
    let shown = ids ? txs.filter((t) => ids.has(t.category_id)) : txs;
    const rng = amountRange(q);
    if (q) shown = shown.filter((t) => matches(t, q, rng));
    shown = sorted(shown);
    const spent = shown.filter((t) => t.kind === "spend").reduce((a, t) => a + t.amount_cents, 0);
    entriesH.replaceChildren("Entries", tab === "All" ? "" : el("span.entries-tab", {}, ` · ${tab}`));
    drawPhoneSort();
    countEl.textContent = `${shown.length} ${shown.length === 1 ? "entry" : "entries"} · ${money(spent)} spent`;
    allMonths.hidden = !q;
    allMonths.href = `#/search/${encodeURIComponent(find.value.trim())}`;
    allMonths.textContent = `Search every month for “${find.value.trim()}” ›`;
    // Before the entries arrive (or if they never do, offline) the row says so, not "nothing logged".
    const empty = !txsLoaded ? "Loading…" : q ? `Nothing in ${ymLabel(m.ym)} matches “${find.value.trim()}”.` : ids ? `Nothing logged in ${tab} yet this month.` : isOpen ? "Nothing logged yet this month." : `Nothing was logged in ${ymLabel(m.ym)}.`;
    const canAdd = isOpen && can("spend");
    const table = el("table.t.entries-table", {},
      el("thead", {}, el("tr", {}, sortHead("date", "Date", "e-date"), el("th.e-desc", {}, "Description"), el("th.e-cat", {}, "Category"),
        sortHead("amt", "Amount", "e-amt.r"), el("th.e-notes", {}, "Notes"))),
      el("tbody", {}, shown.length ? shown.map(entryRow) : el("tr", {}, el("td.empty", { colspan: "5" }, empty))),
      canAdd && !narrow.matches ? el("tfoot", {}, addRow.row) : null);
    // A month with nothing in it yet gets the empty card instead of a table of headings over one
    // "nothing" row. A closed month can't take new entries, so it keeps the plain line.
    const blank = txsLoaded && isOpen && !q && !ids && !txs.length;
    sortHint.hidden = blank;   // "click Date to sort, click an entry" means nothing with no entries
    phoneSort.hidden = blank;  // nor does the phone's Date/Amount switch
    const rest = blank ? [emptyState("Nothing logged this month yet.",
      "Log what you spend and what comes in, and each entry shows up here.", "Add an entry", `#/add?ym=${m.ym}`)]
      : [el("div.card.table-wrap.entries-card", {}, table), canAdd ? addRow.hint : null].filter(Boolean);
    if (canAdd && narrow.matches && listHolder.firstChild === addRow.block) {   // phone: leave the add form in place
      while (addRow.block.nextSibling) addRow.block.nextSibling.remove();
      addRow.block.after(...rest);
    } else listHolder.replaceChildren(canAdd && narrow.matches ? addRow.block : "", ...rest);
    if (inAdd && was.isConnected && document.activeElement !== was) {
      was.focus({ preventScroll: true });
      if (sel) try { was.setSelectionRange(...sel); } catch { /* not a text box */ }
    }
  }

  // The add row: the "I see it on the bank's site but not here" path, without leaving the page.
  const addRow = makeAddRow();
  function makeAddRow() {
    const inMonth = thisMonth === m.ym;
    const date = el("input.input", { type: "date", "aria-label": "Date", value: inMonth ? todayISO() : "" });
    const dateBox = datePicker(date, { compact: true });
    const desc = el("input.input", { placeholder: "Add a charge…", "aria-label": "Description", autocomplete: "off", maxlength: "200" });
    const cat = el("select.input", { "aria-label": "Category" });
    const amt = el("input.input.num", { placeholder: "0.00", inputmode: "decimal", "aria-label": "Amount", autocomplete: "off" });
    const notes = el("input.input", { placeholder: "Notes", "aria-label": "Notes", maxlength: "1000" });
    const btn = el("button.btn.primary.sm", { type: "submit" }, "Add");
    const hint = el("p.small.faint.add-hint", {}, "Saw a charge on the bank's site that isn't here? Type it in the last row; Enter saves it and starts a new one.");
    const fill = () => {
      const keep = cat.value;
      const usable = S.categories.filter((c) => !c.archived);
      const byGrp = {};
      for (const c of usable) (byGrp[c.grp || "Other"] ||= []).push(c);
      cat.replaceChildren(el("option", { value: "" }, "Category…"),
        ...groupOrder(byGrp).map((g) => el("optgroup", { label: g }, byGrp[g].map((c) => el("option", { value: c.id }, c.name)))));
      cat.value = keep;
    };
    fill();
    let sug = [], autoCat = false, key = newKey(), busy = false;
    const descBox = autoComplete(desc, () => sug, { amount: amt, advance: true });
    getSuggestions().then((x) => { sug = x; descBox.refresh(); });
    desc.addEventListener("input", () => {
      const hit = sug.find((s) => s.description.toLowerCase() === desc.value.trim().toLowerCase());
      if (hit && sugCat(hit) != null && (!cat.value || autoCat)) {
        const id = String(sugCat(hit));
        if ([...cat.options].some((o) => o.value === id)) { cat.value = id; autoCat = true; }
      }
    });
    cat.addEventListener("change", () => (autoCat = false));
    const say = (msg, bad) => { hint.textContent = msg; hint.classList.toggle("err", !!bad); };
    async function save(e) {
      e?.preventDefault();
      if (busy) return;
      const cents = parseMoney(amt.value);
      if (!cat.value) { say("Pick a category for it.", true); return cat.focus(); }
      if (cents === null) { flagMoney(amt, moneyWhy(amt.value, "Enter the amount, like 42.17.")); say(moneyWhy(amt.value, "Enter the amount, like 42.17."), true); return amt.focus(); }
      if (cents <= 0) { say("Enter the amount, like 42.17.", true); return amt.focus(); }
      if (cents > MAX_CENTS) { say(`Amounts can be at most ${money(MAX_CENTS)}.`, true); return amt.focus(); }
      if (date.value && !/^\d{4}-\d{2}-\d{2}$/.test(date.value)) { say("That date doesn't look right.", true); return date.focus(); }
      const body = { kind: "spend", ym: m.ym, category_id: +cat.value, amount_cents: cents, description: desc.value.trim(), notes: notes.value.trim(), date: date.value || null };
      const send = async () => {
        busy = true; btn.disabled = true;
        try {
          const r = await api("POST", "/api/entries", body, { once: key });
          key = newKey(); justAdded = r.id;
          suggestionCache = null; frequentCache = null;
          desc.value = ""; amt.value = ""; notes.value = ""; cat.value = ""; autoCat = false; amt.placeholder = "0.00";
          say(`Added ${money(cents)}${body.description ? ` for ${body.description}` : ""} to ${catById(body.category_id)?.name}.`);
          await refresh();
          desc.focus();
          setTimeout(() => (justAdded = null), 1600);
        } catch (x) { say(x.message, true); }
        finally { busy = false; btn.disabled = false; }
      };
      // Same checks as the Add form: a big amount, or a date in another month, asks first.
      if (cents >= BIG_CENTS) return confirmBox(`Add ${money(cents)}?`, "That's a lot. Check the zeros and the decimal point.", "Yes, add it", send);
      if (date.value && date.value.slice(0, 7) !== m.ym) return confirmBox(`Dated ${dateLabel(date.value)}, in ${ymLabel(m.ym)}?`,
        `It will count toward ${ymLabel(m.ym)} even though it's dated ${dateLabel(date.value)}. That's right for a charge that posted late; otherwise fix the date.`, "Yes, add it", send);
      send();
    }
    const form = (...kids) => el("form.add-form", { onsubmit: save }, ...kids);
    // Laptop: a table row inside the entries table. Phone: a small form above the list.
    const row = el("tr.add-row", {}, el("td.e-date", {}, dateBox), el("td.e-desc", {}, descBox), el("td.e-cat", {}, cat),
      el("td.e-amt", {}, amt), el("td.e-notes", {}, el("div.add-last", {}, notes, btn)));
    // Enter in any box of the row saves it (a table row can't be a <form>).
    row.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.tagName !== "BUTTON") save(e); });
    btn.addEventListener("click", (e) => { if (!btn.closest("form")) save(e); });  // in the phone form, submit handles it
    const block = el("div.card.add-block", {}, form());
    // The same inputs move between the two layouts, so what's typed survives a resize.
    const place = () => {
      if (narrow.matches) block.firstChild.replaceChildren(descBox, el("div.add-pair", {}, cat, amt), el("div.add-pair", {}, dateBox, notes), btn);
      else { row.children[0].replaceChildren(dateBox); row.children[1].replaceChildren(descBox); row.children[2].replaceChildren(cat);
        row.children[3].replaceChildren(amt); row.children[4].firstChild.replaceChildren(notes, btn); }
    };
    place();
    return { row, block, hint, place, fill };
  }
  narrow.addEventListener?.("change", () => { addRow.place(); drawEntries(); });

  async function refresh() {
    const [st, list] = await Promise.all([api("GET", `/api/state?ym=${m.ym}`), api("GET", `/api/transactions?ym=${m.ym}`)]);
    S = st; txs = list; txsLoaded = true;
    addRow.fill(); build();
  }

  $app.replaceChildren(shell("month",
    monthHeader("#/month", monthAction()), tagBanner(), tagChips(), banner, overIncomeBanner(m),
    myRole() === "viewer" ? roleNote(readOnlyWhy()) : myRole() === "member" ? roleNote("As a Member you can add spending here and change only the entries you added.") : null,
    tabsHolder, quickHolder,
    el("div.section-h.entries-h", {}, entriesH, countEl,
      el("div.actions", {}, find, phoneSort,
        isOpen && can("spend") ? el("a.btn.sm", { href: `#/batch?ym=${m.ym}` }, batchLabel()) : null,
        isOpen && can("spend") ? el("a.btn.sm", { href: "#/statement" }, "Check a statement") : null)),
    allMonths, listHolder, sortHint));
  build();
  txs = await api("GET", `/api/transactions?ym=${m.ym}`);
  txsLoaded = true;
  drawEntries();
}

// Settings → Categories: income minus what the categories get = Left to assign, right where the
// budgets are set. A small buffer is fine; above the household's buffer it's pointed out, and
// "Give it a job" adds some of it to one category for this month only.
function assignSummary() {
  const m = S.summary, buffer = S.household.buffer_cents || 0, extra = m.unassigned - buffer;
  const defaults = S.categories.filter((c) => !c.archived).reduce((a, c) => a + c.default_budget_cents, 0);
  const tone = m.unassigned < 0 ? "neg" : null;
  return el("div.card.pad.assign-sum", { class: m.unassigned >= 0 && buffer && extra > 0 ? "stat-nudge" : null },
    el("div.assign-eq", {},
      el("span", {}, el("span.small.faint", {}, "Income"), el("b.num", {}, money(m.income))),
      el("span.op", {}, "−"),
      el("span", {}, el("span.small.faint", {}, `Budgets (${ymLabel(m.ym)})`), el("b.num", {}, money(m.budgeted))),
      el("span.assign-result", {}, el("span.op", {}, "="),
        el("span", {}, el("span.small.faint", {}, "Left to assign"), el("b.num.big", { class: tone }, money(m.unassigned))))),
    el("p.small", { class: tone || "faint", style: "margin:8px 0 0" },
      m.unassigned < 0 ? `Budgets add up to ${money(-m.unassigned)} more than income. Lower a budget below, or add income in Settings → Income.`
        : buffer && extra > 0 ? `${money(extra)} more than your ${money(buffer)} buffer. Raise a category's budget below, or give it a job for this month only.`
        : buffer ? `Within your ${money(buffer)} buffer. A little unassigned money covers mistakes; only below $0 is a problem.`
        : "Income not given to a category yet. A small buffer for mistakes is fine; only below $0 is a problem. Set your usual buffer in Settings → Household."),
    defaults !== m.budgeted ? el("p.small.faint", { style: "margin:4px 0 0" },
      `The monthly budgets below add up to ${money(defaults)}; ${ymLabel(m.ym)} has ${money(m.budgeted)} because some categories were changed for that month only.`) : null,
    m.status === "open" && m.unassigned > 0 && can("move") ? el("button.link-btn.job-btn", { type: "button", onclick: () => assignDialog(m) }, "Give it a job (this month only) ›") : null);
}

// "Give it a job": raise one category's budget for this month out of Left to assign.
function assignDialog(m) {
  const buffer = S.household.buffer_cents || 0, extra = m.unassigned - buffer;
  const amount = el("input.input.num", { inputmode: "decimal", placeholder: "0.00", autocomplete: "off",
    value: buffer && extra > 0 ? centsToInput(extra) : "" });
  const cats = S.categories.filter((c) => !c.archived && !c.budget_from_bills);
  const left = Object.fromEntries(m.categories.map((c) => [c.id, c.left]));
  const cat = el("select.input", { required: true, "aria-label": "Category" }, el("option", { value: "" }, "Pick a category"),
    cats.map((c) => el("option", { value: c.id }, `${c.name} · ${money(left[c.id] ?? 0)} left`)));
  const close = modal("Give it a job", el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      const v = parseMoney(amount.value);
      if (v === null) return badMoney(amount, "Enter an amount");
      if (!v || v <= 0) return toast("Enter an amount", true);
      if (v > m.unassigned) return toast(`Only ${money(m.unassigned)} is left to assign`, true);
      if (!cat.value) return toast("Pick a category", true);
      try {
        await api("POST", `/api/months/${m.ym}/assign`, { category_id: +cat.value, amount_cents: v });
        close(); toast(`${money(v)} added to ${catById(+cat.value)?.name}'s ${ymLabel(m.ym)} budget`); render();
      } catch (x) { toast(x.message, true); }
    },
  },
    el("p.muted", { style: "margin:0" }, `${money(m.unassigned)} of this month's income isn't in any category yet. ` +
      `Adding some to a category raises its budget for ${ymLabel(m.ym)} only; other months and the default budget stay the same.`),
    el("div.row2", {}, el("div.field", {}, el("label", {}, "Amount"), amount), el("div.field", {}, el("label", {}, "Add it to"), cat)),
    buffer ? el("p.small.faint", { style: "margin:0" }, `Your buffer is ${money(buffer)}; the amount is filled in so that much stays unassigned.`) : null,
    el("div.actions", {},
      el("button.btn", { type: "button", onclick: () => close() }, "Cancel"),
      el("button.btn.primary", { type: "submit" }, "Add to budget"))));
}

// An empty screen says why it's empty and offers one step that fills it (the Net worth card is the
// model). The step is a link with a real href because it goes somewhere: it opens in a new tab, and a screen
// reader calls it a link. `onclick` lets a screen do the step in place instead (Cards adds a form there).
// Only call this after the screen's data has loaded: a failed load shows its own error, never "nothing yet".
function emptyState(title, line, label, href, onclick) {
  return el("div.card.pad.empty-state", {},
    el("h2", {}, title), el("p.muted", {}, line),
    label ? el("a.btn.primary", { href, onclick }, label) : null);
}

// "New here? How Banktab works": the method in seven short steps, as a disclosure above the Bank so the
// tiles stay above the fold on a phone. It starts open only for a household with no entries yet (that's when
// it helps), and a close is remembered per device so it doesn't reopen on every visit.
function howItWorks(m) {
  let done = false;
  try { done = localStorage.getItem("banktab.introDone") === "1"; } catch { /* private mode */ }
  return el("details.card.pad.intro", {
    open: !done && !m.has_entries,
    // Fires for opening too; only a close counts as "seen it".
    ontoggle: (e) => { if (!e.currentTarget.open) { try { localStorage.setItem("banktab.introDone", "1"); } catch { /* fine */ } } },
  },
    el("summary", {}, el("strong", {}, "New here? How Banktab works"), el("span.small.faint", {}, "7 short steps")),
    el("ol.intro-list", {},
      el("li", {}, el("b", {}, "Split your income into categories. "), "Each month, every category gets an amount (Settings → Categories)."),
      el("li", {}, el("b", {}, "Spend from a category. "), "Log purchases with ", el("b", {}, "Add"), ". Each row shows what that category has left."),
      el("li", {}, el("b", {}, "Check your statement each week. "), "On Month, ", el("b", {}, "Check a statement"), " compares your card's CSV with what you logged."),
      el("li", {}, el("b", {}, "Leftovers stay in the category. "), "Unspent money adds to its balance for later, like a trip or a repair."),
      el("li", {}, el("b", {}, "Plan for costs that don't come monthly. "), "Car repairs, gifts, a yearly bill: give each a category and a little every month."),
      el("li", {}, el("b", {}, "Overspent? "), "The category's balance can go below $0 and stays there until you ", el("b", {}, "move money in"), " from another category."),
      el("li", {}, el("b", {}, "Close the month "), "once everything has posted. Its numbers are then locked.")),
    el("p.small.faint", { style: "margin:8px 0 0" }, "Tap any number's label (Spent, Bank…) to see what it means."));
}

// What each of the top numbers means, in one plain sentence. Tapping a label shows it (phones have no hover).
const STAT_HELP = {
  "Left this month": "What all your categories still have this month: their budgets, plus money moved in or added, minus what was spent. Below $0 means more was spent than budgeted; each category's bank may still cover it.",
  "Spent": "Purchases this month. Moving money between categories isn't spending, so it doesn't count here.",
  "Bank": "Everything your categories have saved up over all months. Whatever a category doesn't spend rolls in here and stays for later. Overspending carries forward: a balance below $0 stays until you move money in.",
  "Left to assign": "Income that isn't in any category yet. Keeping a small buffer for mistakes is fine; only below $0 is a problem (that means budgets add up to more than income).",
  "Budgeted": "Everything given to categories this month. What's left of your income after that (Left to assign) is shown in Settings → Categories, where budgets are set.",
};
function statHead(label, help = STAT_HELP[label]) {
  if (!help) return [el("div.label", {}, label), null];
  const tip = el("div.stat-help", { hidden: true }, help);
  const btn = el("button.label.stat-q", { type: "button", "aria-expanded": "false", title: help,
    onclick: () => { tip.hidden = !tip.hidden; btn.setAttribute("aria-expanded", String(!tip.hidden)); } },
    label, el("span.q", { "aria-hidden": "true" }, "?"));
  return [btn, tip];
}
function stat(label, cents, sub, help) {
  const [head, tip] = statHead(label, help);
  return el("div.card.stat", {},
    head,
    el("div.value", {}, moneyEl(cents)),
    sub ? el("div.small.faint", {}, sub) : null, tip);
}

// A small tag on entries sent to / brought back from the emergency fund kept outside the budget.
function fundTag(t) {
  if (!t.fund || (t.kind !== "spend" && t.kind !== "add")) return null;
  const to = t.kind === "spend";
  return el("span.fund-tag", { title: to ? "Sent to the emergency fund" : "Came from the emergency fund" }, to ? "→ EF" : "EF →");
}

// asCost: show amounts the way a tracker totals them (spending and records as costs, a refund as minus),
// instead of the Month page's money-in/money-out signs. hideTag: the tracker whose page this is.
function txRow(t, { showCategory = false, showMonth = false, asCost = false, hideTag = null } = {}) {
  const locked = t.ym && monthStatus(t.ym) === "closed";
  let desc = t.description || (t.kind === "add" ? "Added money" : "(no description)");
  const metaBits = [];
  if (showMonth && t.ym) metaBits.push(ymLabel(t.ym, true));
  if (t.date) metaBits.push(dateLabel(t.date));
  if (showCategory && t.category) metaBits.push(t.category);
  if (t.notes) metaBits.push(t.notes);
  const amt = t.kind === "record" || asCost ? t.amount_cents : -t.amount_cents; // spending shows as negative
  return el("div.tx", {
    class: locked ? "locked" : null,
    role: "button", tabindex: "0",
    onclick: () => locked ? closedEntrySheet(t) : go(`#/edit/${t.id}`),
    onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.currentTarget.click(); } },
  },
    el("div.d", {}, desc, fundTag(t), t.tag_ids.map((id) => id !== hideTag && tagById(id) ? el("span.tag-chip", {}, tagById(id).name) : null)),
    el("div.a.num", { class: t.kind === "record" || asCost ? null : amt > 0 ? "pos" : null }, (amt > 0 && t.kind !== "record" && !asCost ? "+" : "") + money(amt)),
    el("div.m", {}, metaBits.join(" · ")),
    el("div.m2", {}, [t.kind === "move" ? "move" : t.kind === "add" ? "added" : null, t.intent, t.entered_by_name, locked ? "🔒" : null].filter(Boolean).join(" · ")));
}

// Tapping an entry in a closed month: its details, read-only, plus the two things that never touch the
// budget and so can still change: its trackers (an old repair found at tax time) and reimbursed (an HSA
// paying back after the month closed). Anything else needs the month reopened. Moves have neither.
function closedEntrySheet(t) {
  const month = ymLabel(t.ym);
  if (t.kind === "move") return toast(`${month} is closed. Reopen it from its Month page to change this move.`);
  const tags = new Set(t.tag_ids);
  const canChange = mayEditTx(t);
  const chips = el("div.chips", {});
  const drawChips = () => {
    const list = S.tags.filter((g) => !g.archived || tags.has(g.id));
    chips.replaceChildren(...(list.length ? list.map((g) => el("button.chip", {
      type: "button", class: tags.has(g.id) ? "on" : null, "aria-pressed": String(tags.has(g.id)),
      onclick: () => { tags.has(g.id) ? tags.delete(g.id) : tags.add(g.id); drawChips(); },
    }, g.name, g.archived ? " (closed)" : "")) : [el("span.small.muted", {}, "No trackers yet. Make one under Trackers.")]));
    if (!canChange) for (const b of chips.querySelectorAll("button")) b.disabled = true;
  };
  drawChips();
  const reimbursed = el("input", { type: "checkbox", checked: t.reimbursed, disabled: !canChange });
  const err = el("p.small", { class: "neg", style: "margin:0;min-height:1.2em", role: "alert" });
  const saveBtn = el("button.btn.primary", { type: "submit" }, "Save");
  const same = (a, b) => a.size === b.length && b.every((x) => a.has(x));
  const amt = t.kind === "add" ? `+${money(-t.amount_cents)} added` : money(t.amount_cents);
  const close = modal(`${month} is closed`, el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      if (saveBtn.disabled) return;
      if (!canChange) return close();
      const body = {};
      if (!same(tags, t.tag_ids)) body.tag_ids = [...tags];
      if (reimbursed.checked !== !!t.reimbursed) body.reimbursed = reimbursed.checked;
      if (!Object.keys(body).length) return close();
      saveBtn.disabled = true; err.textContent = "";
      try { await api("PATCH", `/api/entries/${t.id}`, body); close(); toast("Saved"); render(); }
      catch (x) { err.textContent = x.message; saveBtn.disabled = false; }
    },
  },
    el("div.closed-entry", {},
      el("div.ce-top", {}, el("strong", {}, t.description || (t.kind === "add" ? "Added money" : "(no description)")), el("span.num", {}, amt)),
      el("div.small.muted", {}, [t.date ? dateLabel(t.date) : null, t.category, t.notes, t.entered_by_name].filter(Boolean).join(" · "))),
    el("div.field", {}, el("span.label-row", {}, "Trackers (for taxes or projects)"), chips),
    el("label.check", {}, reimbursed, "Reimbursed (your HSA or insurance paid you back)"),
    el("p.small.muted", { style: "margin:0" }, canChange
      ? [`Trackers and reimbursed never change the budget, so they can change here. `, `To change the amount, category, description or date, reopen ${month} from its Month page.`]
      : `Your role (${roleName()}) can see this entry but can't change it.`),
    err,
    el("div.actions", {}, el("button.btn", { type: "button", onclick: () => close() }, canChange ? "Cancel" : "Close"), canChange ? saveBtn : null)));
}

function closeMonthDialog(ym) {
  loadState(ym).then((st) => {
    const s = st.summary;
    const rows = s.categories.filter((c) => c.budget || c.spent);
    const early = ym >= todayISO().slice(0, 7);
    const theirs = s.categories.filter((c) => c.track === "payback" && c.left);
    const mine = s.left - theirs.reduce((a, c) => a + c.left, 0);
    const body = el("div.form", {},
      early ? el("div.banner.info", { style: "margin:0" }, el("div.grow", {}, el("strong", {}, `${ymLabel(ym)} isn't over yet. `),
        `Closing now opens ${ymLabel(ymAdd(ym, 1))}, and anything you add from now on counts toward it. Late charges for ${ymLabel(ym, true)} can still go in if you reopen it.`)) : null,
      s.left > 0 ? el("p.close-sum.good-text", {}, el("strong", {}, `${money(s.left)} left over`), ` in ${ymLabel(ym)}, kept in your categories' banks.`)
        : s.left < 0 ? el("p.close-sum.warn-text", {}, el("strong", {}, `${money(-s.left)} over budget`), ` in ${ymLabel(ym)}, taken from your categories' banks.`) : null,
      // Paid back money is in that total (it matches the sheet), but it isn't yours: say how much of it is theirs.
      theirs.length ? el("p.small.muted", { style: "margin:0" }, "That includes Paid back money, which is someone else's: ",
        theirs.map((c, i) => [i ? "; " : "", el("strong", {}, c.name), ` ${money(c.left)} this month (${c.left < 0 ? "spent for them, owed to you" : "sent by them, not yours"})`]).flat(),
        `. Without it, your own categories ${mine >= 0 ? "have " + money(mine) + " left over" : "are " + money(-mine) + " over budget"}.`) : null,
      el("p.muted", { style: "margin:0" }, `Closing locks ${ymLabel(ym)}: its entries and budgets can't be changed (you can reopen it if needed). These leftovers are already counted in each envelope's bank balance.`),
      el("div.table-wrap", {}, el("table.t", {},
        el("thead", {}, el("tr", {}, el("th", {}, "Category"), el("th.r", {}, "Leftover"), el("th.r", {}, "Bank after"))),
        el("tbody", {}, rows.map((c) => el("tr", {}, el("td", {}, c.name), el("td.r", {}, moneyEl(c.left)), el("td.r", {}, moneyEl(c.balance))))),
        el("tfoot", {}, el("tr", {}, el("td", {}, el("strong", {}, "Total")), el("td.r", {}, moneyEl(s.left)), el("td.r", {}, moneyEl(s.bank_total)))))),
      el("div.actions", {},
        el("button.btn", { onclick: () => close() }, "Not yet"),
        el("button.btn.primary", {
          onclick: async (e) => {
            e.target.disabled = true;
            try { await api("POST", `/api/months/${ym}/close`); close(); toast(`${ymLabel(ym)} closed`); await loadState(); go(`#/month/${latestOpen() || ym}`); }
            catch (x) { toast(x.message, true); e.target.disabled = false; }
          },
        }, `Close ${ymLabel(ym, true)}`)));
    const close = modal(`Close ${ymLabel(ym)}`, body);
  }).catch((x) => toast(x.message, true));
}

// ------------------------------------------------------------------ category view

async function renderCategory(id, ym) {
  if (!/^\d{4}-\d{2}$/.test(ym || "")) { await loadState(); return go(`#/cat/${id}/${S.summary.ym}`); }   // no month in the link: use this one
  await loadState(ym);
  const c = S.summary.categories.find((x) => x.id === id);
  if (!c) return notFound("Category not found", "That category isn't in this month. It may have been retired or deleted; its old months still show it.", `#/month/${S.summary.ym}`, "Go to this month", "month");
  const isOpen = S.summary.status === "open";
  const mayBudget = isOpen && can("move");
  const budgetInput = el("input.input.num", { value: centsToInput(c.budget), inputmode: "decimal", style: "max-width:140px", disabled: !mayBudget, "aria-label": "Budget this month" });
  const saveBudget = async () => {
    const v = parseMoney(budgetInput.value);
    if (v === null) { badMoney(budgetInput, "Enter an amount like 250.00"); return; }
    if (v < 0) { toast("Enter an amount like 250.00", true); return; }
    if (v === c.budget) return;
    try { await api("PUT", `/api/months/${ym}/budgets/${id}`, { amount_cents: v }); toast("Budget updated for " + ymLabel(ym, true)); render(); }
    catch (x) { toast(x.message, true); }
  };
  budgetInput.addEventListener("change", saveBudget);

  const histWrap = el("div.card.pad", {}, el("div.faint.small", {}, "Loading history…"));
  const txWrap = el("div.card.tx-list", {}, el("div.empty", {}, "Loading…"));

  $app.replaceChildren(shell("month",
    topBar(c.name, `#/month/${ym}`, el("span.pill", { class: isOpen ? "open" : null }, ymLabel(ym, true))),
    el("div.stats", {},
      el("div.card.stat", {}, el("div.label", {}, "Budget this month"), mayBudget ? budgetInput : el("div.value", {}, moneyEl(c.budget)),
        c.budget_from_bills ? el("div.small.faint", {}, "Set from your bills list") : null),
      stat("Spent", c.spent, null, `What ${c.name} bought this month. Money moved in or out isn't spending.`),
      stat("Left this month", c.left, inNote(c) ? `${availSum(c)} − ${money(c.spent)} spent` : null,
        `What ${c.name} still has this month: its budget, plus money moved in or added, minus what it spent.`),
      stat("Bank", c.balance, null, `Everything ${c.name} has saved up over all months. If this month goes over, the bank covers it as long as it stays above $0.`)),
    c.goal ? el("div.card.goals", { style: "margin-bottom:12px" }, goalBlock(c, "Savings goal")) : null,
    el("div.actions", { style: "margin-bottom:14px" },
      isOpen && can("spend") ? el("a.btn.primary", { href: `#/add?cat=${id}&ym=${ym}` }, "Add entry") : null,
      isOpen && can("move") ? el("a.btn", {
        href: `#/add?kind=move&to=${id}&ym=${ym}` + (c.balance < 0 && !payback(c) ? `&amount=${-c.balance}&cover=1` : "") }, c.balance < 0 && !payback(c) ? "Cover it" : "Move money in") : null,
      isOpen && can("move") ? el("a.btn", { href: `#/add?kind=move&from=${id}&ym=${ym}` }, "Move money out") : null,
      c.archived || !can("manage") ? null : el("button.btn", { type: "button", onclick: () => goalDialog(catById(id)) }, c.goal ? "Edit goal" : "Set a goal")),
    el("div.section-h", {}, el("h2", {}, "Last 12 months")), histWrap,
    el("div.section-h", {}, el("h2", {}, `Entries in ${ymLabel(ym)}`)), txWrap));

  const [hist, txs] = await Promise.all([api("GET", `/api/history/${id}`), api("GET", `/api/transactions?ym=${ym}&category_id=${id}`)]);
  txWrap.replaceChildren(...(txs.length ? txs.map((t) => txRow(t)) : [el("div.empty", {}, "No entries.")]));

  const last = hist.filter((h) => h.ym <= ym).slice(-12);
  if (!last.length) { histWrap.replaceChildren(el("div.faint", {}, "No history.")); return; }
  const avail = (h) => Math.max(0, h.budget + h.money_in);
  const anyIn = last.some((h) => h.money_in);  // the month's money: budget plus moved in / added
  const max = Math.max(1, ...last.map((h) => Math.max(h.spent, avail(h))));
  histWrap.replaceChildren(
    el("div.hist", { role: "img", "aria-label": "Spending vs money available (budget plus moved in or added), last 12 months" },
      last.map((h) => el("div.col", { title: `${ymLabel(h.ym)}: spent ${money(h.spent)} of ${money(h.budget + h.money_in)}${h.money_in ? ` (budget ${money(h.budget)}, ${money(h.money_in)} moved in or added)` : ""}` },
        el("b", { style: `bottom:${(avail(h) / max) * 100}%` }),
        el("i", { class: h.spent > h.budget + h.money_in ? "over" : null, style: `height:${(Math.max(0, h.spent) / max) * 100}%` })))),
    el("div.hist-x", {}, last.map((h) => el("span", {}, ymLabel(h.ym, true).split(" ")[0]))),
    el("div.table-wrap", { style: "margin-top:10px" }, el("table.t.hist-table", {},
      // The "Moved in" column only when some month had money moved in or added (it's usually empty).
      el("thead", {}, el("tr", {}, el("th", {}, "Month"), el("th.r", {}, "Budget"), anyIn ? el("th.r", {}, "Moved in") : null, el("th.r", {}, "Spent"), el("th.r", {}, "Bank"))),
      el("tbody", {}, [...last].reverse().map((h) => el("tr.click", { onclick: () => go(`#/cat/${id}/${h.ym}`) },
        el("td", {}, ymLabel(h.ym, true)), el("td.r", {}, moneyWrapEl(h.budget)), anyIn ? el("td.r", {}, h.money_in ? moneyWrapEl(h.money_in) : "") : null, el("td.r", {}, moneyWrapEl(h.spent)), el("td.r", {}, moneyWrapEl(h.balance))))))));
}

// ------------------------------------------------------------------ add / edit

// Categories used most lately ({spend: [ids], add: [ids]}), shown first in the Add form.
let frequentCache = null;
async function getFrequent() {
  if (!frequentCache) frequentCache = await api("GET", "/api/categories/frequent").catch(() => null);
  return frequentCache || { spend: [], add: [] };
}
async function getSuggestions() {
  if (!suggestionCache) suggestionCache = await api("GET", "/api/suggestions").catch(() => null);
  return suggestionCache || [];
}

async function renderEntryForm(params, editId) {
  await loadState(params.get("ym") || undefined);
  let existing = null;
  if (editId !== undefined) {
    existing = Number.isInteger(editId) && editId > 0 ? await fetchTx(editId) : null;
    if (!existing) return notFound("Entry not found", "That entry isn't here any more. Someone in your household may have deleted it.", "#/month", "Go to Month", "month");
  }
  const opens = openMonths();
  if (!existing && !can("spend")) {   // a Viewer can open Add from a link: say why there is no form
    $app.replaceChildren(shell("add", topBar("Add", () => (history.length > 1 ? history.back() : go("#/bank"))),
      el("div.card.pad", { style: "max-width:560px" }, el("h2.card-title", {}, "Adding entries"),
        el("p.muted", { style: "margin:0" }, readOnlyWhy()))));
    return;
  }
  if (!opens.length && !existing) { toast("No open month", true); return go("#/month"); }

  const st = {
    kind: existing ? existing.kind : (params.get("kind") || "spend"),
    cat: existing?.category_id ?? (params.get("cat") ? +params.get("cat") : null),
    from: params.get("from") ? +params.get("from") : null,
    to: params.get("to") ? +params.get("to") : null,
    intent: existing?.intent || null,
    tags: new Set(existing?.tag_ids || (params.get("tag") ? [+params.get("tag")] : [])),
    monthTouched: !!params.get("ym") || !!existing,
  };
  const draft = takeDraft();
  if (draft) Object.assign(st, { kind: draft.kind, cat: draft.cat, from: draft.from, to: draft.to, intent: draft.intent, tags: new Set(draft.tags || []) });
  if (!existing && st.kind === "move" && !can("move")) st.kind = "spend";   // Members and Viewers can't move money
  if (existing?.kind === "move") {
    const other = await fetchMoveOther(existing);
    if (existing.amount_cents > 0) { st.from = existing.category_id; st.to = other?.category_id; }
    else { st.to = existing.category_id; st.from = other?.category_id; }
  }
  const isRecord = st.kind === "record";
  const lockedKind = !!existing;

  const amount = el("input.input.amount-input", {
    inputmode: "decimal", placeholder: "0.00", "aria-label": "Amount", autocomplete: "off",
    value: existing ? centsToInput(Math.abs(existing.amount_cents)) : params.get("amount") > 0 ? centsToInput(+params.get("amount")) : "",
  });
  const desc = el("input.input", { placeholder: "e.g. costco", value: existing?.description || params.get("desc") || "", autocomplete: "off", maxlength: 200 });
  const notes = el("textarea.input", { placeholder: "Optional", maxlength: 1000 }, existing?.notes || "");
  const date = el("input.input", { type: "date", value: existing ? (existing.date || "") : todayISO(), "aria-label": "Date" });
  const defaultYm = () => {
    const want = (date.value || todayISO()).slice(0, 7);
    return opens.includes(want) ? want : (opens.includes(params.get("ym")) ? params.get("ym") : opens[opens.length - 1]);
  };
  const monthChoices = existing?.ym && !opens.includes(existing.ym) ? [existing.ym, ...opens] : opens;
  const month = el("select.input", { "aria-label": "Counts toward month" },
    monthChoices.map((ym) => el("option", { value: ym }, ymLabel(ym))));
  month.value = existing?.ym || (params.get("ym") && opens.includes(params.get("ym")) ? params.get("ym") : defaultYm());
  month.addEventListener("change", () => (st.monthTouched = true));
  date.addEventListener("change", () => { if (!st.monthTouched) month.value = defaultYm(); });
  const dateBox = datePicker(date);
  const reimbursed = el("input", { type: "checkbox", checked: existing?.reimbursed });
  // Sent to / came from the emergency fund kept outside the budget. The budget maths is the same
  // either way; it only feeds the Emergency fund page's estimate and Reports' Saved & invested tile.
  const fundBox = el("input", { type: "checkbox", id: "fund-flag", checked: !!existing?.fund || params.get("fund") === "1" });
  const fundTitle = el("span", {});
  const err = el("p.err", { role: "alert" });

  // Pick the category this description is used with most, unless the user already chose one.
  let sug = [], redrawQuick = () => {}, refreshList = () => {};
  const autoPick = () => {
    const hit = sug.find((s) => s.description.toLowerCase() === desc.value.trim().toLowerCase());
    const want = hit ? sugCat(hit) : null;
    if (want != null && (st.cat === null || st.autoCat) && st.kind !== "move" && want !== st.cat) {
      st.cat = want; st.autoCat = true; drawCats();
    }
  };
  desc.addEventListener("input", autoPick);
  desc.addEventListener("change", autoPick);
  getSuggestions().then((list) => {
    sug = list;
    if (!existing) autoPick(); // in case they typed before the list arrived
    redrawQuick(); refreshList();
  });

  const balances = Object.fromEntries(S.summary.categories.map((c) => [c.id, c.left]));
  const activeCats = S.categories.filter((c) => !c.archived || c.id === st.cat || c.id === st.from || c.id === st.to);

  // The ones used most in the last 90 days come first (for this kind of entry), as their own group, then
  // everything else in the usual order. Fewer than 3 frequent ones isn't worth reordering.
  let frequent = { spend: [], add: [] };
  getFrequent().then((f) => { frequent = f; if (st.kind !== "move" && !existing) drawCats(); });
  // A dropdown: the frequent ones in their own group at the top, each option showing what's left this month.
  function catPicker(selected, onPick) {
    const opt = (c) => el("option", { value: c.id }, catLabel(c));
    const top = existing ? [] : (frequent[st.kind] || []).map((id) => activeCats.find((c) => c.id === id)).filter(Boolean);
    const sel = el("select.input", { id: "add-cat", onchange: (e) => onPick(e.target.value ? +e.target.value : null) },
      el("option", { value: "" }, "Pick a category"),
      top.length < 3 ? activeCats.map(opt)
        : [el("optgroup", { label: "Used most lately" }, top.map(opt)),
           el("optgroup", { label: "Everything else" }, activeCats.filter((c) => !top.includes(c)).map(opt))]);
    sel.value = selected ?? "";
    return sel;
  }

  // Move money: one "To" and one or more "From" rows. With one row the whole amount comes from it;
  // with several, each row has its own amount and they must add up to the total before it saves.
  // Everything is saved together (/api/moves/split), so a move can't end up half done.
  st.sources = [{ from: st.from, cents: null }];
  st.saveKey = newKey();
  const coverCat = params.get("cover") && st.to ? S.summary.categories.find((c) => c.id === st.to) : null;
  // The Cover link carries the amount from the screen it was tapped on, which may be stale (the other
  // person may have logged or covered something since). Use the bank as it is now: enough to reach $0.
  if (coverCat && !existing) amount.value = coverCat.balance < 0 ? centsToInput(-coverCat.balance) : "";
  // Order for picking a source: everyday spending first, bills next, saving buckets last (so covering an
  // overspend doesn't quietly raid savings), and within each, most money left this month first. Paid back
  // categories hold someone else's money, so they come last and are never suggested.
  const trackRank = { spending: 0, bill: 1, saving: 2, payback: 3 };
  const bySpare = (a, b) => (trackRank[a.track] ?? 0) - (trackRank[b.track] ?? 0) || (balances[b.id] ?? 0) - (balances[a.id] ?? 0);
  if (coverCat && !st.from) {  // covering an overspend: suggest the spending category with the most left
    const best = activeCats.filter((c) => !c.archived && c.id !== st.to && c.track !== "saving" && c.track !== "payback" && (balances[c.id] ?? 0) > 0)
      .sort(bySpare)[0];
    if (best) st.sources[0].from = best.id;
  }
  const moveCheck = el("div.move-check", { "aria-live": "polite" });
  // Dropdowns show each category's bank (everything it has saved up), not just what's left of this month.
  const bank = Object.fromEntries(S.summary.categories.map((c) => [c.id, c.balance]));
  const catLabel = (c) => `${c.name} · ${money(bank[c.id] ?? 0)} in bank${c.track === "saving" ? " (saving)" : c.track === "payback" ? " (someone else's)" : ""}`;
  function catSelect(value, choices, onPick, label) {
    const sel = el("select.input", { "aria-label": label, onchange: (e) => onPick(e.target.value ? +e.target.value : null) },
      el("option", { value: "" }, "Pick a category"), choices.map((c) => el("option", { value: c.id }, catLabel(c))));
    sel.value = value ?? "";
    return sel;
  }
  const sourcesTotal = () => st.sources.reduce((a, x) => a + (x.cents || 0), 0);
  // Live check under the From rows. Each line has a color and icon that say what it means:
  //   red ✕  = can't save yet, fix this (and the field at fault gets a red outline)
  //   amber ! = it will save, but heads-up (a category drops below zero this month)
  //   green ✓ = the amounts add up
  function drawCheck() {
    for (const x of st.sources) { x.sel?.classList.remove("is-bad", "is-warn"); x.amt?.classList.remove("is-bad"); }
    amount.classList.remove("is-bad");
    if (st.kind !== "move" || existing) { moveCheck.replaceChildren(); return; }
    const total = parseMoney(amount.value) || 0, many = st.sources.length > 1;
    const bad = [], warn = [], good = [];
    const flag = (node, cls = "is-bad") => node?.classList.add(cls);
    const tooBig = st.sources.filter((x) => many && (x.cents || 0) > MAX_CENTS);
    if (total > MAX_CENTS || tooBig.length) {
      bad.push(`Too big: amounts can be at most ${money(MAX_CENTS)}.`);
      if (total > MAX_CENTS) flag(amount);
      tooBig.forEach((x) => flag(x.amt));
    }
    const unpicked = st.sources.filter((x) => !x.from);
    if (unpicked.length && (total > 0 || many)) {  // a blank form shouldn't open already in red
      bad.push(unpicked.length === 1 && !many ? "Pick a category to take the money from."
        : `${unpicked.length} row${unpicked.length > 1 ? "s" : ""} still need${unpicked.length > 1 ? "" : "s"} a category.`);
      unpicked.forEach((x) => flag(x.sel));
    }
    if (many) {
      const diff = total - sourcesTotal(), head = `${money(sourcesTotal())} of ${money(total)} covered · `;
      // Show the sum itself, so the total can be checked by eye: "Dining out $5.00 + Travel $3.00 = $8.00".
      const parts = st.sources.filter((x) => x.cents).map((x) => `${catById(x.from)?.name ?? "No category"} ${money(x.cents)}`);
      const sum = parts.length > 1 ? el("div.chk-sum", {}, `${parts.join(" + ")} = ${money(sourcesTotal())}`) : null;
      // One tap to fix it: put the difference on the first row with no amount, or else on the last row.
      const target = st.sources.find((x) => !x.cents) || st.sources[st.sources.length - 1];
      const fixed = (target.cents || 0) + diff;
      const where = catById(target.from)?.name ?? (target.cents ? "the last row" : "the empty row");
      const fix = total > 0 && total <= MAX_CENTS && diff !== 0 && fixed > 0 && fixed <= MAX_CENTS
        ? el("button.link-btn.chk-fix", { type: "button", onclick: () => { target.cents = fixed; drawCats(); } },
          diff > 0 ? `Put the rest on ${where}` : `Take it off ${where}`)
        : null;
      if (diff === 0 && total > 0) good.push([head + "adds up", sum]);
      else if (diff > 0) { bad.unshift([head + `${money(diff)} still to pick`, sum, fix]); st.sources.filter((x) => !x.cents).forEach((x) => flag(x.amt)); }
      else { bad.unshift([head + `${money(-diff)} too much`, sum, fix]); st.sources.forEach((x) => flag(x.amt)); }
    }
    if (total > 0 && total <= MAX_CENTS) for (const x of st.sources) {
      const amt = many ? x.cents || 0 : total, left = balances[x.from];
      if (x.from && amt > 0 && amt <= MAX_CENTS && left !== undefined && amt > left) {
        warn.push(`${catById(x.from)?.name} goes to ${money(left - amt)} left this month.`);
        if (!x.sel?.classList.contains("is-bad")) flag(x.sel, "is-warn");
      }
    }
    for (const x of st.sources) if (x.from && x.from !== st.to && catById(x.from)?.track === "payback") {
      warn.push(`${catById(x.from).name} is someone else's money (Paid back). Only move it out for something you bought for them.`);
      if (!x.sel?.classList.contains("is-bad")) flag(x.sel, "is-warn");
    }
    if (!bad.length) err.textContent = "";
    const line = (cls, icon, t) => el(`div.chk.chk-${cls}`, {}, el(`span.st.s-${cls}`, {}, statusGlyph(icon)),
      el("div.grow", {}, ...[t].flat().filter(Boolean)));
    moveCheck.className = "move-check";
    moveCheck.replaceChildren(...bad.map((t) => line("bad", "over_bank", t)),
      ...good.map((t) => line("good", "paid", t)), ...warn.map((t) => line("warn", "over", t)));
  }
  amount.addEventListener("input", drawCheck);
  tidyMoneyInput(amount);
  function moveArea() {
    const usable = activeCats.filter((c) => !c.archived || c.id === st.to || st.sources.some((x) => x.from === c.id));
    // Sources: most money left this month first, without the "To" category or ones already used in another row.
    const spare = (mine) => usable.filter((c) => c.id !== st.to && (c.id === mine || !st.sources.some((x) => x.from === c.id)))
      .sort(bySpare);
    const many = st.sources.length > 1;
    const rows = st.sources.map((src, i) => {
      const amt = el("input.input.num", { inputmode: "decimal", placeholder: "0.00", autocomplete: "off",
        value: src.cents ? centsToGrouped(src.cents) : "", "aria-label": `Amount from ${catById(src.from)?.name || "this category"}` });
      amt.addEventListener("input", () => { src.cents = parseMoney(amt.value); drawCheck(); });
      tidyMoneyInput(amt);
      return el("div.move-src", { class: many ? "many" : null },
        (src.sel = catSelect(src.from, spare(src.from), (id) => { src.from = id; drawCats(); }, many ? `Take money from, source ${i + 1}` : "Take money from")),
        many ? (src.amt = amt) : (src.amt = null),
        many ? el("button.icon-btn", { type: "button", "aria-label": "Remove this category", title: "Remove",
          onclick: () => { st.sources.splice(i, 1); drawCats(); } }, "✕") : null);
    });
    const more = st.sources.length < 10 ? el("button.link-btn", { type: "button", onclick: () => {
      if (st.sources.length === 1) st.sources[0].cents = parseMoney(amount.value) || null;  // first row keeps the whole amount
      st.sources.push({ from: null, cents: null }); drawCats();
    } }, "+ Take from another category too") : null;
    const banner = coverCat && coverCat.balance < 0 ? el("div.banner.info", { style: "margin:0" }, el("div.grow", {},
      el("strong", {}, `${coverCat.name}'s bank is ${money(coverCat.balance)}. `),
      `Moving ${money(-coverCat.balance)} in brings it back to $0.`)) : null;
    const covered = coverCat && coverCat.balance >= 0 ? el("div.banner.info", { style: "margin:0" }, el("div.grow", {},
      el("strong", {}, `${coverCat.name}'s bank isn't below $0 anymore. `),
      `It has ${money(coverCat.balance)} now, so it may already have been covered (maybe from another device). Nothing needs moving.`),
      el("button.btn.sm", { type: "button", style: "margin-left:auto", onclick: () => (history.length > 1 ? history.back() : go("#/bank")) }, "Go back")) : null;
    return [banner, covered,
      el("div.field", {}, el("label", {}, "To"), catSelect(st.to, usable, (id) => { st.to = id; drawCats(); }, "Move money to")),
      el("div.field", {}, el("span.label-row", {}, "From"), ...rows, more, moveCheck)];
  }

  const catArea = el("div.form", { style: "gap:14px" });
  function drawCats() {
    if (st.kind === "move" && existing) {
      catArea.replaceChildren(el("p.muted", { style: "margin:0" }, `From ${catById(st.from)?.name ?? "?"} → to ${catById(st.to)?.name ?? "?"}. To change the categories, delete this move and make a new one.`));
    } else if (st.kind === "move") {
      catArea.replaceChildren(...moveArea().filter(Boolean));
      drawCheck();
    } else if (st.kind === "record") {
      catArea.replaceChildren();
    } else {
      catArea.replaceChildren(el("div.field", {}, el("label", { for: "add-cat" }, "Category"), catPicker(st.cat, (id) => { st.cat = id; st.autoCat = false; })));
    }
  }

  const intentChips = el("div.chips", {});
  function drawIntent() {
    intentChips.replaceChildren(...INTENTS.map(([k, label]) => el("button.chip", {
      type: "button", class: st.intent === k ? "on" : null, "aria-pressed": st.intent === k,
      onclick: () => { st.intent = st.intent === k ? null : k; drawIntent(); },
    }, label)));
  }
  const tagChips = el("div.chips", {});
  function drawTags() {
    const tags = S.tags.filter((t) => !t.archived || st.tags.has(t.id));
    tagChips.replaceChildren(...tags.map((t) => el("button.chip", {
      type: "button", class: st.tags.has(t.id) ? "on" : null, "aria-pressed": st.tags.has(t.id),
      onclick: () => { st.tags.has(t.id) ? st.tags.delete(t.id) : st.tags.add(t.id); drawTags(); },
    }, t.name)), el("a.chip", { href: "#/trackers?new=1" }, "+ New tracker"));
  }

  const seg = el("div.seg", { role: "tablist" });
  // On a phone, your most-used places sit under the box as buttons, narrowing as you type (under, so the box you're
  // typing in doesn't move as they narrow); they stand in for the list there, so the same places aren't shown twice. Elsewhere a short list under the box suggests matches with
  // their category and usual spend.
  const phoneMq = matchMedia("(max-width: 700px)");
  const quick = quickPicks(desc, () => sug, { amount, active: () => phoneMq.matches && st.kind !== "move" && !existing });
  const onPhoneChange = () => { if (!quick.box.isConnected) return phoneMq.removeEventListener("change", onPhoneChange); quick.draw(); };
  phoneMq.addEventListener("change", onPhoneChange);
  redrawQuick = quick.draw;
  const descAc = autoComplete(desc, () => sug, { amount, advance: true, skip: () => !quick.box.hidden });
  refreshList = descAc.refresh;
  const descField = el("div.field", {}, el("label", {}, "Description"), descAc, quick.box);
  const extras = el("details.more", { open: !!(existing && (existing.intent || existing.tag_ids.length || existing.notes || existing.fund)) || st.tags.size > 0 },
    el("summary", {}, "More: notes, type, trackers, emergency fund"),
    el("div.form", {},
      el("div.field", {}, el("label", {}, "Notes"), notes),
      el("div.field.intent-field", {}, el("span.label-row", {}, "This is a… (optional)"), intentChips),
      el("div.field.tags-field", {}, el("span.label-row", {}, "Trackers (for taxes or projects)"), tagChips),
      el("div.check-row", {},
        el("label.check", {}, reimbursed, "Reimbursed (HSA etc.)"),
        el("label.check.fund-field", { for: "fund-flag" }, fundBox, fundTitle))));
  const monthField = el("div.field", {}, el("label", {}, "Counts toward"), month);

  function drawSeg() {
    const kinds = lockedKind || st.kind === "record" ? [[st.kind, { spend: "Spend", add: "Add money", move: "Move money", record: "Tracking only" }[st.kind]]]
      : [["spend", "Spend"], ["add", "Add money"], ...(can("move") ? [["move", "Move money"]] : [])];
    seg.replaceChildren(...kinds.map(([k, label]) => el("button", {
      type: "button", role: "tab", class: st.kind === k ? "on" : null, "aria-selected": st.kind === k,
      onclick: () => { st.kind = k; drawSeg(); drawCats(); layout(); },
    }, label)));
  }
  function layout() {
    descField.classList.toggle("hidden", st.kind === "move");
    quick.draw();
    monthField.classList.toggle("hidden", st.kind === "record");
    extras.querySelector(".intent-field").classList.toggle("hidden", st.kind !== "spend");
    extras.querySelector(".tags-field").classList.toggle("hidden", st.kind === "move");
    reimbursed.parentElement.classList.toggle("hidden", st.kind === "move");
    extras.querySelector(".fund-field").classList.toggle("hidden", st.kind !== "spend" && st.kind !== "add");
    fundTitle.textContent = st.kind === "add" ? "From emergency fund" : "Send to emergency fund";
    extras.querySelector(".fund-field").title = st.kind === "add"
      ? "Money brought back from savings kept outside the budget: added here as usual, and taken off the Emergency fund page's balance."
      : "Money put into savings kept outside the budget: spent from this category as usual, added to the Emergency fund page's balance, and counted as saved in Reports.";
    desc.placeholder = st.kind === "add" ? "e.g. birthday money from mom" : st.kind === "record" ? "e.g. flights on points" : "e.g. costco";
  }

  const saveBtn = el("button.btn.primary", { type: "submit" }, existing ? "Save" : "Save entry");
  const againBtn = existing ? null : el("button.btn", { type: "button", onclick: () => submit(true) }, "Save & add another");
  const delBtn = existing ? el("button.btn.danger", {
    type: "button", onclick: () => confirmBox("Delete this entry?", existing.kind === "move" ? "Both sides of the move will be removed." : "This can't be undone.", "Delete", async () => {
      await api("DELETE", `/api/entries/${existing.id}`); toast("Deleted"); history.length > 1 ? history.back() : go("#/month");
    }, true),
  }, "Delete") : null;

  async function submit(again = false) {
    err.textContent = "";
    const cents = parseMoney(amount.value);
    const problem = cents === null ? moneyWhy(amount.value, "Enter an amount.")
      : cents === 0 ? "Enter an amount more than $0."
      : cents < 0 && st.kind !== "record" ? (st.kind === "spend" ? "Amounts are positive here. For money coming in (a refund or gift), use Add money."
        : "Amounts are positive here. To move money the other way, swap To and From.") : null;
    if (problem) { err.textContent = problem; amount.focus(); return; }
    if (Math.abs(cents) > MAX_CENTS) { err.textContent = `Amounts can be at most ${money(MAX_CENTS)}.`; amount.focus(); return; }
    const body = { notes: notes.value, date: date.value || null };
    let method = "POST", path;
    try {
      if (st.kind === "move") {
        if (existing && (!st.from || !st.to)) { err.textContent = "Pick both categories."; return; }
        if (existing) { method = "PATCH"; path = `/api/entries/${existing.id}`; Object.assign(body, { amount_cents: cents, ym: month.value }); }
        else {
          if (!st.to) { err.textContent = "Pick where the money goes."; return; }
          const srcs = st.sources.length === 1 ? [{ from_id: st.sources[0].from, amount_cents: cents }]
            : st.sources.map((x) => ({ from_id: x.from, amount_cents: x.cents }));
          if (srcs.some((x) => !x.from_id)) { err.textContent = "Pick a category to take the money from."; return; }
          if (srcs.some((x) => !(x.amount_cents > 0))) { err.textContent = "Enter an amount for each category."; return; }
          if (srcs.some((x) => x.amount_cents > MAX_CENTS)) { err.textContent = `Amounts can be at most ${money(MAX_CENTS)}.`; return; }
          if (srcs.reduce((a, x) => a + x.amount_cents, 0) !== cents) { err.textContent = `The amounts have to add up to ${money(cents)}.`; return; }
          path = "/api/moves/split"; Object.assign(body, { ym: month.value, to_id: st.to, sources: srcs });
        }
      } else if (st.kind === "record") {
        if (!st.tags.size) { err.textContent = "Pick at least one tracker above. A tracking-only record counts toward its trackers, so without one it would count toward nothing."; extras.open = true; return; }
        Object.assign(body, { amount_cents: cents, description: desc.value, tag_ids: [...st.tags], reimbursed: reimbursed.checked });
        if (existing) { method = "PATCH"; path = `/api/entries/${existing.id}`; } else path = "/api/records";
      } else {
        if (!st.cat) { err.textContent = "Pick a category."; return; }
        Object.assign(body, {
          kind: st.kind, ym: month.value, category_id: st.cat, amount_cents: cents, description: desc.value,
          intent: st.kind === "spend" ? st.intent : null, tag_ids: [...st.tags], reimbursed: reimbursed.checked,
          fund: fundBox.checked,
        });
        if (existing) { method = "PATCH"; path = `/api/entries/${existing.id}`; } else path = "/api/entries";
      }
      if (Math.abs(cents) >= BIG_CENTS && st.bigOk !== cents && !(existing && Math.abs(existing.amount_cents) === Math.abs(cents))) {
        confirmBox(`Save ${money(cents)}?`, "That's a big amount. Check the zeros and the decimal point before saving.",
          "Yes, save it", () => { st.bigOk = cents; submit(again); });
        return;
      }
      // Covering a bank below $0: check it still is right before moving, in case someone else covered it meanwhile.
      if (coverCat && !existing && st.kind === "move" && st.to === coverCat.id && st.coverOk !== cents) {
        const now = (await api("GET", `/api/state?ym=${month.value}`)).summary.categories.find((c) => c.id === coverCat.id);
        if (now && now.balance >= 0) {
          confirmBox(`${coverCat.name} is already covered`, `Its bank is ${money(now.balance)} now, so someone may have covered it from another device. Move ${money(cents)} into it anyway?`,
            "Yes, move it anyway", () => { st.coverOk = cents; submit(again); });
          return;
        }
      }
      saveBtn.disabled = true;
      await api(method, path, body, { once: method === "POST" ? st.saveKey : null });
      st.saveKey = newKey();  // the next save (Save & add another) is a new entry
      suggestionCache = null; frequentCache = null;
      toast(existing ? "Saved" : "Added " + money(cents));
      if (again) {
        amount.value = ""; desc.value = ""; notes.value = ""; st.cat = null; st.intent = null;
        amount.placeholder = "0.00"; quick.draw();
        st.sources = [{ from: null, cents: null }];
        drawCats(); drawIntent(); amount.focus(); saveBtn.disabled = false;
        await loadState(month.value);
        Object.assign(balances, Object.fromEntries(S.summary.categories.map((c) => [c.id, c.left])));
        drawCats();
      } else if (existing || params.get("back")) {
        history.back();
      } else {
        go(`#/month/${st.kind === "record" ? "" : month.value}`);
      }
    } catch (x) { err.textContent = x.message; saveBtn.disabled = false; }
  }

  const title = existing ? (existing.kind === "move" ? "Edit move" : existing.kind === "record" ? "Edit tracking record" : "Edit entry")
    : isRecord ? "Tracking-only record" : "Add";
  $app.replaceChildren(shell("add",
    topBar(title, existing ? () => (history.length > 1 ? history.back() : go("#/month")) : null,
      existing || isRecord ? null : el("a.btn.sm", { href: `#/batch${params.get("ym") ? "?ym=" + params.get("ym") : ""}` }, batchLabel())),
    el("form.form.card.pad", { onsubmit: (e) => { e.preventDefault(); submit(); }, style: "max-width:560px" },
      seg,
      el("div.amount-wrap", {}, el("span", {}, "$"), amount),
      descField, catArea,
      el("div.row2", {}, el("div.field", {}, el("label", { onclick: () => dateBox.button.click() }, "Date"), dateBox), monthField),
      isRecord ? el("p.small.muted", { style: "margin:0" }, "Tracking-only records count toward trackers but not toward any envelope (e.g. something paid with points).") : null,
      extras,
      // The message sits inside the Save bar, which stays on screen on phones, so a refused Save always says why.
      el("div.actions.entry-actions", {}, err, delBtn, againBtn, saveBtn))));
  if (existing?.kind === "move" && existing.description) desc.value = existing.description;
  // An entry in a closed month, or one this person's role can't change, is shown read-only with the reason
  // instead of a Save that fails.
  const monthLocked = !!existing?.ym && monthStatus(existing.ym) === "closed";
  const roleLocked = !!existing && !mayEditTx(existing);
  if (existing && (monthLocked || roleLocked)) {
    const form = $app.querySelector("form");
    form.querySelectorAll("input, select, textarea, .chip, .seg button").forEach((x) => { x.disabled = true; });
    dateBox.sync();
    [saveBtn, againBtn, delBtn].forEach((x) => x?.remove());
    const why = monthLocked
      ? "Its entries are locked so its leftovers stay as they were. To change this one, reopen the month from its Month page, edit, then close it again."
      : myRole() === "member" ? "Your role (Member) can change only entries you added." + (existing.kind === "move" ? " Moving money between categories is for the Owner and Partners." : " This one was added by someone else.")
      : readOnlyWhy();
    form.prepend(el("div.banner.info", { style: "margin:0" }, el("div.grow", {},
      el("strong", {}, monthLocked ? `${ymLabel(existing.ym)} is closed. ` : "Read-only. "), why),
      monthLocked ? el("a.btn.sm", { href: `#/month/${existing.ym}` }, "Go to month") : null));
  }
  drawSeg(); drawCats(); drawIntent(); drawTags(); layout();
  if (!existing) amount.focus();
  if (draft) {
    amount.value = draft.amount ?? amount.value; desc.value = draft.desc ?? desc.value; notes.value = draft.notes ?? notes.value;
    date.value = draft.date ?? date.value;
    dateBox.sync();
    if (draft.ym && [...month.options].some((o) => o.value === draft.ym)) month.value = draft.ym;
    $app.querySelector("form")?.before(draftBanner());
  }
  draftSaver = () => ({ kind: st.kind, cat: st.cat, from: st.sources?.[0]?.from ?? st.from, to: st.to, intent: st.intent, tags: [...st.tags],
    amount: amount.value, desc: desc.value, notes: notes.value, date: date.value, ym: month.value });
}

async function fetchTx(id) {
  try { return await api("GET", `/api/entries/${id}`); } catch { return null; }
}
async function fetchMoveOther(t) {
  try { return await api("GET", `/api/entries/${t.id}/other`); } catch { return null; }
}

// ------------------------------------------------------------------ search

async function renderSearch(q) {
  await loadState();
  const wrap = el("div.card.tx-list", {}, el("div.empty", {}, "Searching…"));
  const input = el("input.input", { type: "search", value: q, "aria-label": "Search", style: "flex:1" });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && input.value.trim()) go(`#/search/${encodeURIComponent(input.value.trim())}`); });
  const rng = amountRange(q);
  const how = rng ? `Entries of ${money(rng[0])}${rng[1] > rng[0] ? `–${money(rng[1])}` : ""} (money in or out), plus names and notes with “${q}” in them.`
    : "Searches names and notes in every month. Type an amount to find it by value: 45 finds every $45.xx, 45.57 finds exactly $45.57.";
  $app.replaceChildren(shell("month", topBar("Search", `#/month`), el("div.actions", { style: "margin-bottom:6px" }, input),
    el("p.small.faint", { style: "margin:0 0 12px" }, how), wrap));
  const qs = `q=${encodeURIComponent(q)}`;
  // Totals come from the server over every match; the list itself shows the newest 2,000.
  const [rows, tot] = await Promise.all([api("GET", `/api/transactions?${qs}`), api("GET", `/api/transactions/totals?${qs}`)]);
  if (!rows.length) {
    // Nothing logged anywhere yet: searching harder won't help, logging will. Otherwise send them back to
    // the month, where every entry of this month is listed and can be filtered as you type.
    return wrap.replaceWith(S.summary.has_entries
      ? emptyState("No matches", `Nothing in any month has “${q}” in its name or notes. ${rng ? "No entry has that amount either. Check the number, or try a word from its name." : "Try fewer letters, or an amount like 45."}`, "Back to Month", "#/month")
      : emptyState("Nothing to search yet", "Search looks through the name and notes of every entry. Log one and it can be found here.", "Add an entry", "#/add"));
  }
  wrap.before(el("p.muted.small", {}, `${tot.count.toLocaleString()} entries · ${money(tot.spent_cents)} spent`,
    tot.count > rows.length ? ` · showing the newest ${rows.length.toLocaleString()}` : ""));
  wrap.replaceChildren(...rows.map((t) => txRow(t, { showCategory: true, showMonth: true })));
}

// ------------------------------------------------------------------ one place (from Reports → Top places)
// Every entry behind a Top places row: the same period and the same shopping-only rule, so the counts match.

async function renderPlace(params) {
  await loadState();
  const d = (params.get("d") || "").trim();
  const kind = ["month", "quarter", "year"].includes(params.get("by")) ? params.get("by") : "month";
  const PERIOD = { month: /^\d{4}-(0[1-9]|1[0-2])$/, quarter: /^\d{4}-Q[1-4]$/, year: /^\d{4}$/ };
  const p = PERIOD[kind].test(params.get("p") || "") ? params.get("p") : periodOf(kind, currentYm());
  const back = `#/reports?by=${kind}&p=${p}`;
  if (!d) return go(back);
  const [start, end] = periodRange(kind, p);
  const wrap = el("div.card.tx-list", {}, el("div.empty", {}, "Loading…"));
  const sum = el("p.muted.small", { style: "margin:0 0 12px" });
  $app.replaceChildren(shell("reports", topBar(d, back), el("p.small.faint", { style: "margin:-4px 0 8px" }, periodLabel(kind, p)), sum, wrap,
    el("p.small.faint", {}, "Shopping only, like Top places: bills, savings, investments and emergency fund transfers aren't listed. ",
      el("a", { href: `#/search/${encodeURIComponent(d)}` }, `Search every month for “${d}” ›`))));
  const rows = await api("GET", `/api/reports/place?${new URLSearchParams({ d, start, end })}`);
  const amts = rows.map((t) => t.amount_cents).sort((a, b) => a - b), mid = amts.length >> 1;
  const usual = amts.length ? (amts.length % 2 ? amts[mid] : Math.round((amts[mid - 1] + amts[mid]) / 2)) : 0;
  const total = amts.reduce((a, c) => a + c, 0);
  sum.textContent = rows.length ? [`${rows.length} ${rows.length === 1 ? "entry" : "entries"}`, `${money(total)} spent`,
    rows.length > 1 ? `usually ${money(usual)}` : null].filter(Boolean).join(" · ") : "";
  wrap.replaceChildren(...(rows.length ? rows.map((t) => txRow(t, { showCategory: true, showMonth: true })) : [el("div.empty", {}, `No ${d} entries in ${periodLabel(kind, p)}.`)]));
}

// ------------------------------------------------------------------ emergency fund

// What this month's budgets cost over 3, 6 and 12 months, and how long an emergency fund kept outside
// the budget (a savings account) would last. Budgets come from the current month, not the Settings
// defaults, since bills-based categories can differ from their default. All maths is in cents.
async function renderFund() {
  await loadState();
  if (S.summary.ym !== currentYm()) await loadState(currentYm());
  // The balance typed in, adjusted by transfers marked on entries logged since (see /api/fund).
  const f = await api("GET", "/api/fund");
  const ym = S.summary.ym, bal = f.estimate;
  const per = {};
  for (const c of S.summary.categories) {
    if (c.track === "payback" || !c.budget) continue;
    const g = c.grp || "Other";
    per[g] = (per[g] || 0) + c.budget;
  }
  const order = [...GROUPS, ...Object.keys(per).filter((g) => !GROUPS.includes(g))].filter((g) => per[g] > 0);
  const total = order.reduce((s, g) => s + per[g], 0), need = per.Needs || 0, fun = per.Fun || 0;
  // Rounded down, so "3.0 months" never shows while 3 months still has money to go.
  // Grouped like the money ("28,418.0 mo"), so a huge balance can wrap at a comma instead of running past a phone.
  const oneDp = new Intl.NumberFormat(fmt.resolvedOptions().locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  const covers = (m) => `${oneDp.format(Math.floor((bal * 10) / m) / 10)} mo`;
  // An amount reads as one number. On phones the two tables become short lists with each figure on its own line
  // (styles: "fund figures on phones"), so up to "$99,999,999.99" (14 characters) a figure never breaks there.
  // Only something longer, like a "9,999,999,999.0 mo" cover, may still wrap after a comma, so it never pushes the
  // page sideways. Wider screens keep the table, where a $2M group's 10+ character figures may still wrap at a comma.
  const amt = (s) => s.length >= 10 ? el("span.wrap-amt", { class: s.length <= 14 ? "fund-amt" : null }, breakAtCommas(s))
    : el("span.fund-amt", {}, s);
  const glyph = (g) => el("span.g", { "aria-hidden": "true" }, gIcon(g));

  let savings;
  if (bal == null) {
    savings = el("div.card.pad.fund-card", {},
      el("div.section-title", {}, el("span", {}, "Your emergency savings")),
      el("div.fund-hy", {}, el("p.muted", { style: "margin:0" }, "Add your savings account balance to see how many months it covers.",
        f.logged ? ` After that, the ${f.logged} entr${f.logged === 1 ? "y" : "ies"} you've marked as emergency fund transfers ` +
          "will keep it up to date when logged after the balance." : ""),
        can("manage") ? el("button.btn.primary", { onclick: () => fundDialog(null) }, "Add balance") : null));
  } else {
    const goal = (m) => {
      const target = need * m, done = bal >= target, pct = Math.max(0, Math.min(100, Math.floor((bal / target) * 100)));
      return el("div.fund-goal", {},
        el("span", {}, `${m} months of Needs`), el("span.num.r", {}, amt(money(target))),
        el("span.small.faint", {}, done ? "" : `${pct}% there`),
        el("span.num.r", { class: done ? "good-text" : "faint" }, done ? "✓ covered" : [amt(money(target - bal)), " to go"]),
        el("span.hbar", { role: "img", "aria-label": `${done ? 100 : pct}% of ${m} months` }, el("i", { style: `width:${done ? 100 : pct}%` })));
    };
    const moved = bal - f.entered, ts = f.transfers;
    const since = ts.length ? el("div.fund-since", {},
      el("div", {}, el("strong.num", {}, `${moved >= 0 ? "+" : "−"}${money(Math.abs(moved))}`), " from transfers since you entered the balance:"),
      el("ul", {}, ts.map((t) => el("li", {},
        el("span", {}, [t.date ? dateLabel(t.date) : ymLabel(t.ym, true), t.description || (t.kind === "add" ? "Added money" : "(no description)")].join(" · "),
          el("span.faint", {}, ` (${t.category})`)),
        el("span.num", {}, `${t.change >= 0 ? "+" : "−"}${money(Math.abs(t.change))}`)))),
      el("div.small.faint", {}, "Interest isn't included. Update the balance from your bank now and then; that replaces this estimate.")) : null;
    savings = el("div.card.pad.fund-card", {},
      el("div.section-title", {}, el("span", {}, "Your emergency savings"),
        f.as_of ? el("span.small.faint", {}, ts.length ? `you entered ${money(f.entered)} on ${dateLabel(f.as_of)}` : `updated ${dateLabel(f.as_of)}`) : null),
      el("div.fund-hy", {}, el("span.fund-big.num", {}, amt(money(bal))), can("manage") ? el("button.btn", { onclick: () => fundDialog(f) }, "Update balance") : null),
      since,
      need > 0 ? el("p.fund-covers", {}, "Covers ", el("strong", {}, `${covers(need).replace(" mo", " months")}`), " of Needs",
        fun > 0 ? [" · ", el("strong", {}, `${covers(need + fun).replace(" mo", " months")}`), " of Needs + Fun"] : null) : null,
      need > 0 ? [goal(3), goal(6)] : null);
  }

  const scen = [["Needs only", need], ["Needs + Fun", fun > 0 ? need + fun : 0], ["Everything", total]]
    .filter(([, c], i, a) => c > 0 && a.findIndex(([, x]) => x === c) === i);
  const scenCard = scen.length ? el("div.card.pad", { style: "margin-bottom:14px" },
    el("div.section-title", {}, el("span", {}, "If the paychecks stopped")),
    el("table.t.fund-scen", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Keep paying"), el("th.r", {}, "Monthly"), el("th.r", {}, "3 months"),
        el("th.r", {}, "6 months"), el("th.r", {}, "Savings covers"))),
      el("tbody", {}, scen.map(([n, c]) => el("tr", {},
        el("td", {}, n), el("td.r.num", { "data-l": "Monthly" }, amt(money(c))), el("td.r.num", { "data-l": "3 months" }, amt(money(c * 3))),
        el("td.r.num", { "data-l": "6 months" }, amt(money(c * 6))), el("td.r.num", { "data-l": "Covers" }, bal == null ? "–" : amt(covers(c))))))),
    el("p.small.faint", { style: "margin:8px 0 0" }, "Needs only is the bare minimum; Needs + Fun keeps everyday life going but stops investing.")) : null;

  const row = (label, c, tag = "td") => el("tr", {},
    el(tag, {}, label), el(`${tag}.r.num`, { "data-l": "Monthly" }, amt(money(c))),
    el(`${tag}.r.num.opt`, {}, total ? `${((c / total) * 100).toFixed(2)}%` : "–"),
    el(`${tag}.r.num`, { "data-l": "3 months" }, amt(money(c * 3))), el(`${tag}.r.num`, { "data-l": "6 months" }, amt(money(c * 6))),
    el(`${tag}.r.num.opt`, {}, amt(money(c * 12))));
  const hasCats = S.categories.some((c) => !c.archived);
  const groupCard = !order.length ? emptyState("No budgets yet",
    "This page works out what a month of your budget costs, so it needs at least one category with a monthly budget.",
    hasCats ? "Set a budget" : "Add a category", "#/settings?tab=categories") : el("div.card.pad", {},
    el("div.section-title", {}, el("span", {}, "Monthly budget by group")),
    el("div.scroll-x", {}, el("table.t.fund-grp", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Group"), el("th.r", {}, "Monthly"), el("th.r.opt", {}, "Share"),
        el("th.r", {}, "3 months"), el("th.r", {}, "6 months"), el("th.r.opt", {}, "12 months"))),
      el("tbody", {}, order.map((g) => row([glyph(g), groupName(g)], per[g]))),
      el("tfoot", {}, row(el("strong", {}, "Total"), total)))),
    el("p.small.faint", { style: "margin:8px 0 0" },
      `From ${ymLabel(ym)}'s budgets. Change a budget on the Month page or in Settings and these update. ` +
      "Amounts are exact multiples of the budgets in cents."));

  $app.replaceChildren(shell("fund",
    topBar("Emergency fund", null),
    el("div.vault-badges", {}, el("span.vb.acct", {}, "Account"), el("span.vb.off", {}, "Off-budget"),
      el("span.small.faint", {}, `Not part of the Bank's ${money(S.summary.categories.reduce((a, c) => a + c.balance, 0))}. Money gets here when you log a transfer marked “emergency fund”.`)),
    el("p.muted", { style: "margin-top:0" }, "What your budget costs over 3, 6 and 12 months, and how long the money in your " +
      "emergency savings (kept outside the budget, like a savings account) would last if the paychecks stopped. " +
      "The balance you enter here never changes the budget."),
    !can("manage") ? roleNote(`Only the Owner or a Partner can change the emergency-fund balance and its staging bucket. Your role (${roleName()}) can see them.`) : null,
    savings, stageCard(), scenCard, groupCard));
}

// Which budget category saves up money on its way to the savings account. Only labels depend on it.
function stageCard() {
  const cats = S.summary.categories.filter((c) => !c.archived && !payback(c));
  const cur = S.household.fund_category_id || 0, c = cats.find((x) => x.id === cur);
  const sel = el("select.input", { "aria-label": "Staging bucket", style: "max-width:260px", disabled: !can("manage"),
    onchange: async () => {
      sel.disabled = true;
      try { await api("PATCH", "/api/household/fund-category", { category_id: +sel.value }); await renderFund(); toast(+sel.value ? "Staging bucket set" : "No staging bucket"); }
      catch (x) { toast(x.message, true); sel.disabled = false; }
    } },
    el("option", { value: "0", selected: !c }, "None"),
    cats.map((x) => el("option", { value: x.id, selected: x.id === cur }, x.name)));
  return el("div.card.pad", { style: "margin-bottom:14px" },
    el("div.section-title", {}, el("span", {}, "Staging bucket")),
    el("p.small.muted", { style: "margin:0 0 10px" }, "The budget category you save in before moving money to the savings account. " +
      "It gets a “↗ Staged for savings” label, and a Sweep link that logs the transfer: spent from that category, added to the balance above."),
    el("div.actions", { style: "gap:12px;align-items:center;flex-wrap:wrap" }, sel,
      c ? el("span.small", {}, "Bank now: ", el("b.num", { class: bankTone(c.balance) }, money(c.balance))) : null,
      c && c.balance > 0 && S.summary.status === "open" && can("spend") ? el("a.btn.sm", { href: `#/add?cat=${c.id}&fund=1&desc=${encodeURIComponent("Sweep to emergency fund")}&amount=${c.balance}&ym=${S.summary.ym}` }, `Sweep ${money(c.balance)} ›`) : null));
}

function fundDialog(f) {
  const had = f ? f.estimate : null;
  const input = tidyMoneyInput(el("input.input.num", { id: "fund-amt", inputmode: "decimal", autocomplete: "off", placeholder: "0.00",
    value: had == null ? "" : centsToGrouped(had) }));
  const err = el("p.small", { class: "neg", style: "margin:0;min-height:1.2em", role: "alert" });
  const save = async (cents, msg) => {
    await api("PATCH", "/api/household/fund", { fund_cents: cents }); NW = null;
    close(); toast(msg); await renderFund();
  };
  const close = modal("Emergency fund balance", el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      const raw = input.value.trim(), c = parseMoney(raw);
      err.textContent = !raw ? "Enter the balance, or use Clear to remove it."
        : c === null ? moneyWhy(raw)
        : c < 0 ? "Enter a plain amount like 14,200.00 (no minus sign)."
        : c > MAX_CENTS ? "That's more than Banktab can store. Check the amount." : "";
      if (err.textContent) return input.focus();
      try { await save(c, `Emergency fund set to ${money(c)}`); } catch (x) { err.textContent = x.message; }
    },
  },
    el("p.small.muted", { style: "margin:0" }, "What's in the account today, from your bank. It's only used on this page and never changes the budget." +
      (f?.transfers.length ? " Saving it replaces the estimate, so the transfers listed are counted once." : "")),
    el("label", { for: "fund-amt" }, "Balance"), input, err,
    el("div.actions", {},
      had != null ? el("button.btn", { type: "button", onclick: () => { close(); confirmBox("Clear the emergency fund balance?",
        "The page will go back to showing just the budget amounts. You can add the balance again any time.", "Clear",
        () => save(null, "Emergency fund balance cleared")); } }, "Clear") : null,
      el("button.btn", { type: "button", onclick: () => close() }, "Cancel"),
      el("button.btn.primary", { type: "submit" }, "Save"))));
}

// ------------------------------------------------------------------ trackers

async function renderTrackers(params) {
  await loadState();
  const tags = await api("GET", "/api/tags");
  const list = (arr) => el("div.card.tx-list", {}, arr.length ? arr.map((t) => el("a.cat", { href: `#/tracker/${t.id}` },
    el("div.name", {}, t.name, el("span.tag-chip", {}, t.kind === "tax" ? "taxes" : "project")),
    el("div.left.num", {}, money(t.total)),
    el("div.sub", {}, t.years.map((y) => `${y.year}: ${money(y.total)}`).join(" · ") || "No entries yet"),
    el("div.sub.r", {}, `${t.n} entries`))) : el("div.empty", {}, "None."));
  const active = tags.filter((t) => !t.archived), archived = tags.filter((t) => t.archived);
  const manage = can("manage");
  const why = "A tracker totals the entries you tag, for taxes like medical or HSA, or for a project like a trip.";
  // The link opens the dialog in place; its href does the same from a new tab (?new=1 below).
  // Member and Viewer can't add trackers, so they get no link that leads to a form the server will refuse.
  const none = () => manage
    ? emptyState(tags.length ? "No open trackers" : "No trackers yet", why, "New tracker", "#/trackers?new=1",
      (e) => { e.preventDefault(); tagDialog(); })
    : emptyState(tags.length ? "No open trackers" : "No trackers yet", why);
  $app.replaceChildren(shell("trackers",
    topBar("Trackers", null, manage ? el("button.btn.sm.primary", { onclick: () => tagDialog() }, "New tracker") : null),
    manage ? null : roleNote(`Read-only for ${roleName()}: trackers are added by the Owner or a Partner.`),
    el("p.muted", { style: "margin-top:0" }, "Tag entries to total them up for taxes (house repairs, medical/HSA) or one-off projects like a trip. Tag a purchase from the Add screen under “More”."),
    active.length ? list(active) : none(),
    archived.length ? [el("div.group-h", {}, el("span", {}, "Closed")), list(archived)] : null));
  if (params.get("new") && manage) tagDialog();
}

function tagDialog(tag) {
  const name = el("input.input", { id: "tag-name", value: tag?.name || "", maxlength: 60, placeholder: "e.g. Bathroom remodel", autocomplete: "off" });
  const kind = el("select.input", { id: "tag-kind" }, el("option", { value: "project" }, "Project / one-off"), el("option", { value: "tax" }, "Taxes / HSA"));
  kind.value = tag?.kind || "project";
  const archived = el("input", { type: "checkbox", checked: tag?.archived });
  const err = el("p.small", { class: "neg", style: "margin:0;min-height:1.2em", role: "alert" });
  const saveBtn = el("button.btn.primary", { type: "submit" }, "Save");
  const close = modal(tag ? "Edit tracker" : "New tracker", el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      if (saveBtn.disabled) return;   // a double tap: the first save is still going
      if (!name.value.trim()) { err.textContent = "Give the tracker a name."; return name.focus(); }
      err.textContent = ""; saveBtn.disabled = true;
      try {
        const body = { name: name.value.trim(), kind: kind.value, archived: archived.checked };
        if (tag) await api("PUT", `/api/tags/${tag.id}`, body); else await api("POST", "/api/tags", body);
        close(); toast(tag ? "Saved" : `Tracker “${body.name}” added`); render();
      } catch (x) { err.textContent = x.message; saveBtn.disabled = false; name.focus(); }
    },
  },
    el("div.field", {}, el("label", { for: "tag-name" }, "Name"), name),
    el("div.field", {}, el("label", { for: "tag-kind" }, "Kind"), kind),
    tag ? el("label.check", {}, archived, "Closed (finished; hidden from the Add screen, totals kept)") : null,
    err,
    el("div.actions", {},
      tag ? el("button.btn.danger", { type: "button", style: "margin-right:auto", onclick: () => { close(); deleteTagDialog(tag); } }, "Delete…") : null,
      el("button.btn", { type: "button", onclick: () => close() }, "Cancel"), saveBtn)));
}

function deleteTagDialog(tag) {
  deleteBox({ title: `Delete “${tag.name}”?`,
    text: `This removes the tracker and its totals. Purchases tagged with it stay in their envelopes and just lose the tag. ` +
      `Tracking-only records that belong only to this tracker are deleted. ` +
      `If you just want it out of the way, close it instead, which keeps the history for taxes.`,
    okLabel: "Delete tracker" }, async (creds) => {
      const r = await api("DELETE", `/api/tags/${tag.id}`, creds, { stepUp: true });
      toast(r.records_deleted ? `Deleted (and ${r.records_deleted} tracking-only records)` : "Deleted");
      go("#/trackers");
    });
}

async function setTagClosed(tag, closed) {
  try {
    await api("PUT", `/api/tags/${tag.id}`, { name: tag.name, kind: tag.kind, archived: closed });
    toast(closed ? "Tracker closed" : "Tracker reopened"); render();
  } catch (x) { toast(x.message, true); }
}

async function renderTracker(id, params) {
  await loadState();
  const tags = await api("GET", "/api/tags");
  const tag = tags.find((t) => t.id === id);
  if (!tag) return notFound("Tracker not found", "That tracker isn't here any more. It may have been deleted.", "#/trackers", "Go to Trackers", "trackers");
  const year = params.get("year") || "";
  const rows = await api("GET", `/api/transactions?tag_id=${id}`);
  const yearOf = (t) => (t.date || t.ym || String(t.year || "")).slice(0, 4) || "No date";
  const shown = year ? rows.filter((t) => yearOf(t) === year) : rows;
  const total = shown.reduce((a, t) => a + t.amount_cents, 0);   // spending and records add, refunds take away
  const reimbursed = shown.filter((t) => t.reimbursed).reduce((a, t) => a + t.amount_cents, 0);
  shown.sort((a, b) => (b.date || b.ym || "").localeCompare(a.date || a.ym || ""));

  const yearChips = el("div.chips", {},
    el("a.chip", { href: `#/tracker/${id}`, class: !year ? "on" : null }, "All years"),
    tag.years.map((y) => el("a.chip", { href: `#/tracker/${id}?year=${y.year}`, class: year === String(y.year) ? "on" : null }, `${y.year}`)));

  $app.replaceChildren(shell("trackers",
    topBar(tag.name, "#/trackers", can("manage") ? el("button.btn.sm", { onclick: () => tagDialog(tag) }, "Edit") : null),
    tag.archived ? el("p.muted", { style: "margin-top:0" }, "This tracker is closed. ",
      can("manage") ? el("button.btn.sm", { onclick: () => setTagClosed(tag, false) }, "Reopen") : null) : null,
    yearChips,
    el("div.stats", { style: "margin-top:12px" },
      stat(year ? `Total ${year}` : "Total", total),
      stat("Entries", 0, null),
      tag.kind === "tax" ? stat("Reimbursed", reimbursed) : null,
      tag.kind === "tax" ? stat("Not reimbursed", total - reimbursed) : null),
    el("div.actions", { style: "margin-bottom:12px" },
      can("export") ? el("button.btn.sm", { type: "button", onclick: () => csvExportBox(`/api/tags/${id}/export.csv`, year ? { year } : {}) }, "Download CSV") : null,
      can("spend") ? el("a.btn.sm", { href: `#/add?kind=record&tag=${id}&back=1` }, "Add tracking-only record") : null,
      tag.archived || !can("manage") ? null : el("button.btn.sm", { onclick: () => setTagClosed(tag, true) }, "Close tracker")),
    el("div.card.tx-list", {}, shown.length ? shown.map((t) => trackerRow(t, tag)) : el("div.empty", {}, year ? `Nothing tagged in ${year}.` : "Nothing tagged yet.")),
    shown.length ? el("p.small.faint", { style: "margin:8px 0 0;max-width:720px" },
      "Each amount is what it adds to this tracker's total; a refund shows with a minus and takes away. ",
      tag.kind === "tax" ? "Tick reimbursed when your HSA or insurance pays you back. It works on closed months too, and never changes the budget." : "") : null));
  // replace the placeholder entry-count stat
  $app.querySelectorAll(".stat")[1].querySelector(".value").replaceChildren(el("span.num", {}, String(shown.length)));
}

function trackerRow(t, tag) {
  const row = txRow(t, { showCategory: true, showMonth: !t.date, asCost: true, hideTag: tag.id });
  if (tag.kind === "tax") {
    const box = el("input", {
      type: "checkbox", checked: t.reimbursed, "aria-label": "Reimbursed", disabled: !mayEditTx(t),
      onclick: (e) => e.stopPropagation(),
      onchange: async (e) => {
        try { await api("PATCH", `/api/entries/${t.id}`, { reimbursed: e.target.checked }); toast(e.target.checked ? "Marked reimbursed" : "Unmarked"); render(); }
        catch (x) { toast(x.message, true); e.target.checked = !e.target.checked; }
      },
    });
    row.querySelector(".m2").replaceChildren(el("label.check", { onclick: (e) => e.stopPropagation() }, box, "reimbursed"));
  }
  return row;
}

// ------------------------------------------------------------------ add several (weekly catch-up grid)
// Spreadsheet-style: Enter moves down the same column (type all the places, then all the prices),
// Tab moves across. Category fills in from the description. Negative amount = money added.

async function renderBatch(params) {
  await loadState();
  if (!can("spend")) {
    $app.replaceChildren(shell("month", topBar("Add several", () => (history.length > 1 ? history.back() : go("#/month"))),
      roleNote(readOnlyWhy())));
    return;
  }
  const opens = openMonths();
  if (!opens.length) { toast("No open month", true); return go("#/bank"); }
  const cats = S.categories.filter((c) => !c.archived);
  const sug = await getSuggestions();
  const byDesc = new Map(sug.map((s) => [s.description.toLowerCase(), sugCat(s)]));
  const COLS = ["desc", "amount", "cat", "date", "notes"];
  // On a phone the Date and Notes columns don't fit; notes move under the description instead.
  const phone = matchMedia("(max-width: 700px)");

  const month = el("select.input", { "aria-label": "Counts toward", style: "width:auto" }, opens.map((m) => el("option", { value: m }, ymLabel(m))));
  month.value = opens.includes(params.get("ym")) ? params.get("ym") : latestOpen();
  const body = el("tbody", {});
  const rows = [];
  const total = el("strong.num", {});
  const status = el("span.muted", {});

  function makeRow() {
    const r = {};
    r.desc = el("input.input", { maxlength: 200, autocomplete: "off", placeholder: rows.length ? "" : "e.g. costco", "aria-label": "Description" });
    r.amount = el("input.input.num", { inputmode: "decimal", placeholder: rows.length ? "" : "12.34", "aria-label": "Amount" });
    r.cat = el("select.input", { "aria-label": "Category" }, el("option", { value: "" }, ""), cats.map((c) => el("option", { value: c.id }, c.name)));
    r.date = el("input.input", { type: "date", "aria-label": "Date (optional)" });
    r.dateBox = datePicker(r.date, { compact: true });
    r.notes = el("input.input.batch-notes", { maxlength: 1000, "aria-label": "Notes (optional)" });
    r.first = !rows.length;
    r.note = el("div.small.batch-note", {});
    r.catAuto = true;
    r.desc.addEventListener("input", () => {
      const hit = byDesc.get(r.desc.value.trim().toLowerCase());
      if (hit != null && (r.catAuto || !r.cat.value)) { r.cat.value = String(hit); r.catAuto = true; }
      grow(); recheck(r);
    });
    r.cat.addEventListener("change", () => { r.catAuto = false; });
    r.amount.addEventListener("input", () => { grow(); updateTotal(); recheck(r); });
    r.date.addEventListener("change", () => recheck(r));
    const del = el("button.icon-btn", { type: "button", "aria-label": "Remove row", tabindex: "-1", onclick: () => {
      if (rows.length === 1) { r.desc.value = r.amount.value = r.date.value = r.notes.value = ""; r.cat.value = ""; keep(); return; }
      rows.splice(rows.indexOf(r), 1); r.tr.remove(); updateTotal(); keep();
    } }, "×");
    r.descTd = el("td", {}, autoComplete(r.desc, () => sug, { amount: r.amount }), r.note); r.notesTd = el("td.opt", {});
    r.tr = el("tr", {}, r.descTd, el("td", {}, r.amount), el("td", {}, r.cat), el("td.opt", {}, r.dateBox), r.notesTd, el("td", {}, del));
    placeNotes(r);
    r.notes.addEventListener("input", () => grow());
    // The date is a button that opens its calendar on Enter, so Enter there doesn't move down a row.
    for (const k of COLS) if (k !== "date") r[k].addEventListener("keydown", (e) => keyNav(e, r, k));
    r[COLS[0]].addEventListener("paste", (e) => pasteInto(e, r, "desc"));
    r.amount.addEventListener("paste", (e) => pasteInto(e, r, "amount"));
    r.notes.addEventListener("paste", (e) => pasteInto(e, r, "notes"));
    rows.push(r); fill(body, r.tr);
    return r;
  }
  const filled = (r) => r.desc.value.trim() || r.amount.value.trim() || r.notes.value.trim();
  // A blank date means today when adding to this month (like adding one entry). For a catch-up
  // into an earlier month today's date would be wrong, so it stays undated.
  const isThisMonth = () => month.value === todayISO().slice(0, 7);
  const dateOf = (r) => r.date.value || (isThisMonth() ? todayISO() : null);
  // On a phone the notes box sits under the description, so every row's box says what it is.
  function placeNotes(r) {
    (phone.matches ? r.descTd : r.notesTd).append(r.notes);
    r.notes.placeholder = phone.matches ? "Notes (optional)" : r.first ? "e.g. split with Sam" : "";
  }
  const onPhone = () => { if (!body.isConnected) return phone.removeEventListener("change", onPhone); rows.forEach(placeNotes); };
  phone.addEventListener("change", onPhone);
  // Always keep a few empty rows at the bottom.
  function grow() { while (rows.slice(-3).some(filled) || rows.length < 6) makeRow(); }

  function keyNav(e, r, k) {
    if (e.key !== "Enter" || e.isComposing) return;
    e.preventDefault();
    let i = rows.indexOf(r) + (e.shiftKey ? -1 : 1);
    if (i < 0) return;
    while (i >= rows.length) makeRow();
    rows[i][k].focus();
    rows[i][k].select?.();
  }

  // Paste several lines: fills down. Tab-separated (from a spreadsheet) fills across too.
  function pasteInto(e, r, k) {
    const text = e.clipboardData?.getData("text") || "";
    if (!/[\n\t]/.test(text.trim())) return;
    e.preventDefault();
    const lines = text.replace(/\r/g, "").split("\n").filter((l) => l.trim() !== "");
    let i = rows.indexOf(r);
    for (const line of lines) {
      while (i >= rows.length) makeRow();
      const cells = line.split("\t");
      const start = COLS.indexOf(k);
      cells.forEach((v, j) => {
        const col = COLS[start + j];
        if (col === "desc" || col === "amount" || col === "notes") { rows[i][col].value = v.trim(); rows[i][col].dispatchEvent(new Event("input")); }
      });
      i++;
    }
    grow(); updateTotal();
  }

  function updateTotal() {
    const amts = rows.map((r) => parseMoney(r.amount.value) || 0).filter(Boolean);
    const spent = amts.filter((x) => x > 0).reduce((a, x) => a + x, 0);
    const added = -amts.filter((x) => x < 0).reduce((a, x) => a + x, 0);
    status.textContent = `${amts.length} entr${amts.length === 1 ? "y" : "ies"} · `;
    total.textContent = `${money(spent)} spent` + (added ? ` · ${money(added)} added` : "");
  }

  // "Looks already logged" hint, using the same check as bank import (needs a date or the month).
  let pending = new Set(), timer = null;
  function recheck(r) {
    pending.add(r); clearTimeout(timer);
    timer = setTimeout(async () => {
      const batch = [...pending].filter((x) => rows.includes(x)); pending = new Set();
      const ask = batch.map((x) => ({ x, cents: parseMoney(x.amount.value) })).filter((q) => q.cents);
      batch.forEach((x) => { if (!parseMoney(x.amount.value)) x.note.replaceChildren(); });
      if (!ask.length) return;
      try {
        const res = await api("POST", "/api/import/check", { rows: ask.map((q) => ({
          date: dateOf(q.x) || `${month.value}-15`, description: q.x.desc.value, amount_cents: q.cents })) });
        ask.forEach((q, i) => {
          const d = res[i].duplicate_of;
          // Without a date, only flag an undated or same-month match (the ±4 day window is a guess).
          const hit = d && (dateOf(q.x) || d.ym === month.value);
          q.x.note.replaceChildren(hit ? el("span.warn-text", {}, `already logged? “${d.description || "no description"}”${d.date ? " on " + dateLabel(d.date) : ""}`) : "");
        });
      } catch { /* hints only */ }
    }, 450);
  }

  let bigOk = "";
  const batchKey = newKey();  // the grid is left after saving, so one key per visit
  async function save(btn) {
    const ready = [], problems = [];
    rows.forEach((r, i) => {
      r.tr.classList.remove("bad");
      if (!filled(r)) return;
      const cents = parseMoney(r.amount.value);
      const why = !r.amount.value.trim() ? "needs an amount"
          : cents === null ? `“${r.amount.value.trim().slice(0, 30)}”: ${moneyWhy(r.amount.value)}`
        : cents === 0 ? "needs an amount more than $0"
        : Math.abs(cents) > MAX_CENTS ? `can be at most ${money(MAX_CENTS)}`
        : !r.cat.value ? "needs a category" : null;
      if (why) { problems.push({ r, i, why }); r.tr.classList.add("bad"); return; }
      const d = dateOf(r);
      const ym = d && opens.includes(d.slice(0, 7)) ? d.slice(0, 7) : month.value;
      ready.push({ r, row: { ym, category_id: +r.cat.value, amount_cents: cents, description: r.desc.value.trim(), date: d, notes: r.notes.value.trim() } });
    });
    if (problems.length) {
      const p = problems[0];
      (p.why === "needs a category" ? p.r.cat : p.r.amount).focus();
      return toast(`Row ${p.i + 1} ${p.why}` + (problems.length > 1 ? ` (and ${problems.length - 1} more row${problems.length > 2 ? "s" : ""} marked in red)` : ""), true);
    }
    if (!ready.length) return toast("Nothing to add yet", true);
    // Same "are you sure?" as adding one entry: an extra zero is the easiest typo to make in a grid.
    const big = ready.filter((x) => Math.abs(x.row.amount_cents) >= BIG_CENTS);
    const bigKey = big.map((x) => x.row.amount_cents).join(",");
    if (big.length && bigOk !== bigKey) {
      big.forEach((x) => x.r.tr.classList.add("bad"));
      confirmBox(`Save ${big.length === 1 ? money(Math.abs(big[0].row.amount_cents)) : big.length + " big amounts"}?`,
        `${big.map((x) => `${x.row.description || "Row " + (rows.indexOf(x.r) + 1)}: ${money(Math.abs(x.row.amount_cents))}`).join(" · ")}. That's a lot for one entry. Check the zeros and the decimal point before saving.`,
        big.length === 1 ? "Yes, save it" : "Yes, save them", () => { bigOk = bigKey; save(btn); });
      return;
    }
    btn.disabled = true;
    try {
      await api("POST", "/api/entries/batch", { rows: ready.map((x) => x.row) }, { once: batchKey });
      suggestionCache = null; frequentCache = null;
      forgetDrafts();  // added: nothing left to keep or ask about
      toast(`Added ${ready.length} entr${ready.length === 1 ? "y" : "ies"}`);
      go(`#/month/${month.value}`);
    } catch (x) {
      const m = /^Row (\d+)/.exec(x.message);
      if (m) ready[+m[1] - 1]?.r.tr.classList.add("bad");
      toast(x.message, true); btn.disabled = false;
    }
  }

  makeRow(); grow();
  const dateHint = el("span.small.faint", {});
  const showDateHint = () => {
    dateHint.textContent = `(rows with a date in another open month go there; a blank date ${isThisMonth() ? "means today" : `stays blank, since ${ymLabel(month.value)} isn't this month`})`;
  };
  month.addEventListener("change", () => { showDateHint(); rows.filter(filled).forEach(recheck); });
  showDateHint();
  const saveBtn = el("button.btn.primary", { type: "button", onclick: (e) => save(e.target) }, "Add all");
  $app.replaceChildren(shell("add",
    topBar("Add several", () => (history.length > 1 ? history.back() : go("#/month")), el("a.btn.sm", { href: "#/add" }, "Just one")),
    el("p.muted", { style: "margin-top:0" }, "Type all the places, then all the prices: ", el("kbd", {}, "Enter"), " moves down a column, ",
      el("kbd", {}, "Tab"), " moves across. A minus amount adds money to a category. You can also paste a list. ",
      "Places you've used before pop up as you type, with their category and usual price: ", el("kbd", {}, "↑"), " ", el("kbd", {}, "↓"),
      " pick one, ", el("kbd", {}, "Enter"), " or ", el("kbd", {}, "Tab"), " takes it. ",
      "Rows stay on this device until you add them, so you can leave and finish later."),
    el("div.actions", { style: "margin-bottom:10px;align-items:center" }, el("label.small.muted", {}, "Counts toward "), month, dateHint),
    el("div.card.table-wrap", {}, el("table.t.batch", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Description"), el("th", {}, "Amount"), el("th", {}, "Category"), el("th.opt", {}, "Date (optional)"), el("th.opt", {}, "Notes (optional)"), el("th", {}))),
      body)),
    el("div.actions.batch-foot", {}, el("span", {}, status, total), saveBtn)));
  const fromLogin = takeDraft();
  const draft = fromLogin?.rows?.length ? fromLogin : batchDraft();
  if (draft?.rows?.length) {
    if (opens.includes(draft.ym)) month.value = draft.ym;
    draft.rows.forEach((d, i) => {
      while (rows.length <= i) makeRow();
      Object.assign(rows[i].desc, { value: d.desc }); rows[i].amount.value = d.amount; rows[i].cat.value = d.cat; rows[i].date.value = d.date;
      rows[i].notes.value = d.notes || "";
      rows[i].catAuto = false;
    });
    grow(); showDateHint();
    const n = draft.rows.length;
    const kept = el("div.banner.info", { style: "margin:0 0 12px" },
      el("div.grow", {}, el("strong", {}, `${n === 1 ? "1 row" : n + " rows"} from before ${n === 1 ? "isn't" : "aren't"} added yet. `),
        "Check them, then press Add all. Nothing counts toward your budget until you do."),
      el("button.btn.sm", { type: "button", onclick: () => confirmBox(`Clear ${n === 1 ? "this row" : "these rows"}?`,
        "They were never added, so nothing in your budget changes.", "Clear", () => { forgetDrafts(); render(); }, true, null, "Keep them") }, "Clear"));
    $app.querySelector("table.batch")?.closest(".card").before(fromLogin ? draftBanner() : kept);
    rows.filter(filled).forEach(recheck);  // flags any that were added after all
  }
  const snap = () => ({ ym: month.value, rows: rows.filter(filled).map((r) => ({ desc: r.desc.value, amount: r.amount.value, cat: r.cat.value, date: r.date.value, notes: r.notes.value })) });
  draftSaver = snap;
  function keep() { if (body.isConnected) setBatchDraft(snap()); }
  body.addEventListener("input", keep); body.addEventListener("change", keep); month.addEventListener("change", keep);
  keep();
  leaveGuard = () => {
    const n = rows.filter(filled).length;
    return n ? { title: `${n === 1 ? "1 row isn't" : n + " rows aren't"} added yet`,
      text: "Press Add all to add them. If you leave, they stay here on this device so you can finish later, but they don't count toward your budget until you add them." } : null;
  };
  updateTotal();
  rows[0].desc.focus();
}

// ------------------------------------------------------------------ reports
// Spending over a month / quarter / year. "Spent" = purchases only: moves between envelopes aren't
// spending, and money added (gifts, bonuses, refunds) is shown on its own. Categories marked
// "Investment" in Settings count as invested, not spent.

function ymAdd(ym, n) {
  let [y, m] = ym.split("-").map(Number);
  m += n; y += Math.floor((m - 1) / 12); m = ((m - 1) % 12 + 12) % 12 + 1;
  return `${y}-${String(m).padStart(2, "0")}`;
}
function periodRange(kind, p) {  // -> [first ym, last ym]
  if (kind === "year") return [`${p}-01`, `${p}-12`];
  if (kind === "quarter") { const [y, q] = p.split("-Q").map(Number); const s = `${y}-${String(q * 3 - 2).padStart(2, "0")}`; return [s, ymAdd(s, 2)]; }
  return [p, p];
}
function periodOf(kind, ym) {
  const [y, m] = ym.split("-").map(Number);
  return kind === "year" ? String(y) : kind === "quarter" ? `${y}-Q${Math.ceil(m / 3)}` : ym;
}
function periodLabel(kind, p) {
  return kind === "year" ? p : kind === "quarter" ? p.replace(/(\d+)-Q(\d)/, "Q$2 $1") : ymLabel(p);
}
const pctChange = (now, before) => (before > 0 ? (now - before) / before : null);
const monthsBetween = (a, b) => (Number(b.slice(0, 4)) - Number(a.slice(0, 4))) * 12 + Number(b.slice(5)) - Number(a.slice(5)) + 1;

// ------------------------------------------------------------------ reports: budget check
// Each category's average budget against what it really spent over the last 6, 12 or 24 finished
// months, a dot per month (over / under), and a "typical month" suggestion where a budget is clearly
// off. The same numbers the AI connector's budget_vs_actual gives (core.budget_vs_actual).
const CHECK_RANGES = [6, 12, 24];
function reportsSeg(active) {
  return el("div.seg", { style: "margin-bottom:14px;max-width:480px" },
    [["month", "Month"], ["quarter", "Quarter"], ["year", "Year"], ["check", "Budget check"]].map(([k, l]) =>
      el("button", { type: "button", class: active === k ? "on" : null, onclick: () => go(k === "check"
        ? `#/reports?by=check&n=${checkMonths()}` : `#/reports?by=${k}&p=${periodOf(k, viewing.ym || currentYm())}`) }, l)));
}
function checkMonths(v) {
  let n = Number(v);
  if (!CHECK_RANGES.includes(n)) { try { n = Number(localStorage.getItem("banktab.checkMonths")); } catch { n = 0; } }
  return CHECK_RANGES.includes(n) ? n : 12;
}

async function renderBudgetCheck(params) {
  await loadState();
  const n = checkMonths(params.get("n"));
  try { localStorage.setItem("banktab.checkMonths", String(n)); } catch { /* fine */ }
  const body = el("div", {}, el("div.empty", {}, "Loading…"));
  $app.replaceChildren(shell("reports", el("header.top", {}, el("h1", {}, "Budget check")), reportsSeg("check"), body));
  const d = await api("GET", `/api/budget-check?months=${n}`);
  const chips = el("div.chips", {}, CHECK_RANGES.map((k) =>
    el("button.chip", { type: "button", class: k === n ? "on" : null, "aria-pressed": String(k === n), onclick: () => go(`#/reports?by=check&n=${k}`) }, `${k} months`)));
  const range = el("div.bc-range", {}, el("span.muted.small", {}, "Average of the last"), chips,
    d.start ? el("span.small.faint", {}, `${ymLabel(d.start, true)} – ${ymLabel(d.end, true)}`,
      d.counted < n ? ` · the budget only goes back to ${ymLabel(d.start, true)}, so ${d.counted} month${d.counted === 1 ? "" : "s"}` : "",
      d.end < todayISO().slice(0, 7) ? " · this month isn't over, so it isn't counted" : "") : null);
  if (!d.categories.length) {
    body.replaceChildren(range, el("div.empty", {}, "Nothing to compare yet. Budget check needs at least one finished month."));
    return;
  }
  const cs = d.categories;
  const tb = cs.reduce((a, c) => a + c.avg_budget, 0), ts = cs.reduce((a, c) => a + c.avg_spent, 0);
  const sugg = cs.filter((c) => c.status === "suggest");
  const delta = sugg.reduce((a, c) => a + c.suggested - c.current_budget, 0);
  const [h3, tip3] = statHead("Using every suggestion", "If you set every category with a Set budget button to its typical month. More budgeted means Left to assign goes down by the same amount each month.");
  const stats = el("div.stats.bc-stats", {},
    stat("Budgeted, a typical month", tb, null, "Each category's average monthly budget over these months, added up."),
    stat("Spent, a typical month", ts, ts > tb ? `${money(ts - tb)} over budget` : ts < tb ? `${money(tb - ts)} under budget` : "right on budget",
      "Each category's average monthly spending over these months, added up. Investments and emergency fund transfers count, as on the Month page."),
    el("div.card.stat", {}, h3, el("div.value", {}, el("span.num", {}, sugg.length ? `${delta > 0 ? "+" : delta < 0 ? "−" : ""}${money(Math.abs(delta))}` : "—")),
      el("div.small.faint", {}, !sugg.length ? "No budgets look off" : delta > 0 ? "a month more budgeted (Left to assign goes down)"
        : delta < 0 ? "a month less budgeted (Left to assign goes up)" : "no change in total"), tip3));

  const dotsOf = (c) => {
    const hint = c.over >= c.under && c.over ? `over ${c.over} of ${c.months}` : c.under ? `under ${c.under} of ${c.months}` : `on budget every month`;
    return el("div", {}, el("div.bc-dots", { role: "img", "aria-label": `${hint}, oldest month first` },
      c.series.map((m) => el("i", { class: m.spent > m.budget ? "o" : m.spent < m.budget ? "u" : null,
        title: `${ymLabel(m.ym, true)}: spent ${money(m.spent)} of ${money(m.budget)}` }))),
      el("div.small.faint", {}, hint));
  };
  const suggestion = (c) => {
    if (c.status === "suggest") return el("div.bc-sug", {}, el("div.small", {}, "Typical month ", el("b.num", {}, money(c.suggested))),
      can("manage") ? el("button.btn.sm", { type: "button", "data-noRow": "1", onclick: (e) => { e.stopPropagation(); setBudgetTo(c); } }, `Set budget to ${money(c.suggested)}`) : null);
    if (c.status === "bills") return el("div.bc-sug", {}, el("div.small", {}, "Typical month ", el("b.num", {}, money(c.suggested))),
      el("a.small", { href: "#/settings?tab=bills", onclick: (e) => e.stopPropagation() }, "Budget comes from bills: update them in Settings → Bills"));
    const why = { fits: "Fits", few: "Not enough months yet", saving: "Saving up: big months are expected", payback: "Not judged (payback)", retired: "Retired" };
    return el("span.small.faint", {}, why[c.status] || "");
  };
  const groups = {};
  for (const c of cs) (groups[c.archived ? "Retired" : c.grp || "Other"] ||= []).push(c);
  const order = [...GROUPS, ...Object.keys(groups).filter((g) => !GROUPS.includes(g) && g !== "Retired"), "Retired"].filter((g) => groups[g]);
  const diffEl = (v) => el("span.num", { class: v > 0 ? "neg" : v < 0 ? "pos-text" : null }, `${v > 0 ? "+" : v < 0 ? "−" : ""}${money(Math.abs(v))}`);
  const table = el("table.bc", {},
    el("thead", {}, el("tr", {}, el("th", {}, "Category"), el("th.r", {}, "Budget"), el("th.r", {}, "Avg spent"), el("th.r", {}, "Difference"),
      el("th", {}, "Each month"), el("th", {}, "Suggestion"))),
    el("tbody", {}, order.map((g) => [
      el("tr.bc-g", {}, el("td", { colspan: 6 }, el("span", { "aria-hidden": "true" }, [gIcon(g), " "]), g)),
      groups[g].map((c) => el("tr.bc-r", { tabindex: 0, role: "link", "aria-label": `${c.name}: open its page`,
        onclick: () => go(`#/cat/${c.id}/${d.end}`), onkeydown: (e) => { if (e.key === "Enter" && e.target === e.currentTarget) go(`#/cat/${c.id}/${d.end}`); } },
        el("td.bc-name", {}, c.name),
        el("td.r.bc-b", {}, moneyEl(c.avg_budget)), el("td.r.bc-s", {}, moneyEl(c.avg_spent)), el("td.r.bc-d", {}, diffEl(c.avg_diff)),
        el("td.bc-sum", {}, `${money(c.avg_budget)} budget · ${money(c.avg_spent)} avg spent`),
        el("td.bc-dt", {}, dotsOf(c)), el("td.bc-sg", {}, suggestion(c))))])));
  body.replaceChildren(range, stats,
    el("div.card.bc-card", {}, table,
      el("div.bc-legend", {}, el("span", {}, el("i.o"), "spent more than budget"), el("span", {}, el("i.u"), "spent less"),
        el("span", {}, el("i"), "exactly on budget"), el("span", {}, "Oldest month on the left."))),
    el("p.small.faint", { style: "max-width:720px" },
      "Budget and Avg spent are each category's averages over the months it had a budget or spending in this range. ",
      "Typical month is the average spent, rounded up to the next $5. It's only suggested when a category was off by at least $10 on average, ",
      "over at least 3 months, and either by 10% or more, or the same way in at least 3 of every 4 months (small but steady, like an extra mortgage payment). Categories that save up and paybacks aren't judged. A suggestion is a starting point: ",
      "a one-off big month can pull an average up. Tap a category to see its months."));
}

function setBudgetTo(c) {
  const v = c.suggested, m = S.summary;
  const now = m.categories.find((x) => x.id === c.id)?.budget ?? c.current_budget;
  const after = m.status === "open" ? m.unassigned - (v - now) : null;
  confirmBox(`Set ${c.name} to ${money(v)} a month?`,
    `${c.name}: ${money(c.current_budget)} → ${money(v)} a month. ` +
      (after === null ? "" : `Left to assign for ${ymLabel(m.ym)}: ${money(m.unassigned)} → ${money(after)}. `) +
      "Every open month and the months after use it; closed months keep what they had. You can change it back in Settings → Categories.",
    `Set to ${money(v)}`, async () => {
      await api("PATCH", `/api/categories/${c.id}`, { default_budget_cents: v });
      toast(`${c.name} is now ${money(v)} a month`);
      await loadState();
      render();
    });
}

// ------------------------------------------------------------------ cards
// Card exports, analysed for rewards: what's spent in each of the bank's categories, which card pays most
// for it, and purchases that went on the lower-paying card. Kept apart from the budget (nothing here
// changes a category or entry). The rules live on the server (app/cards.py).

const CARD_TABS = [["wrong", "Wrong card"], ["spend", "Spending"], ["import", "Import"], ["cards", "Your cards"]];
const CARD_RANGES = [[6, "6 months"], [12, "12 months"], [24, "24 months"], [0, "Everything"]];
// Labels Capital One uses in its exports; anything already imported is offered too.
const BANK_CATS = ["Dining", "Grocery", "Entertainment", "Merchandise", "Gas/Automotive", "Airfare", "Lodging", "Car Rental",
  "Other Travel", "Health Care", "Phone/Cable", "Internet", "Insurance", "Professional Services", "Other Services", "Other"];
const cardKey = (cards, id) => `ck${Math.max(0, cards.findIndex((c) => c.id === id)) % 4}`;
const cardDot = (cards, id) => el("i.cdot", { class: cardKey(cards, id), "aria-hidden": "true" });
const rateText = (card, rate) => card.unit === "cash" ? `${+rate.toFixed(2)}%` : `${+rate.toFixed(2)}x`;
const centsLabel = (c) => money(Math.round(c * 100) / 100);
const pctText = (a, b) => b > 0 ? `${Math.round(a / b * 100)}%` : "—";
const plural = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? "" : "s"}`;

async function renderCards(params) {
  await loadState();
  const data = await api("GET", "/api/cards");
  const asked = params.get("tab");
  const tab = CARD_TABS.some(([k]) => k === asked) ? asked
    : !data.cards.length ? "cards" : data.cards.some((c) => c.purchases) ? "wrong" : "import";
  const seg = el("div.seg.cd-tabs", { "aria-label": "Cards" }, CARD_TABS.map(([k, l]) =>
    el("button", { type: "button", class: k === tab ? "on" : null, "aria-pressed": String(k === tab), onclick: () => go(`#/cards?tab=${k}`) }, l)));
  const body = el("div", {}, el("div.empty", {}, "Loading…"));
  $app.replaceChildren(shell("cards", el("header.top", {}, el("h1", {}, "Cards")), seg, body));
  if (tab === "cards") return cardsSetup(body, data);
  if (tab === "import") return cardsImport(body, data);
  return cardsAnalysis(body, data, params, tab);
}

function cardsMonths(v) {
  let n = v === null || v === undefined ? NaN : Number(v);
  if (!CARD_RANGES.some(([k]) => k === n)) { try { n = Number(localStorage.getItem("banktab.cardMonths") ?? 12); } catch { n = 12; } }
  return CARD_RANGES.some(([k]) => k === n) ? n : 12;
}

async function cardsAnalysis(body, data, params, tab) {
  if (!data.cards.length) return body.replaceChildren(emptyState("No cards yet", "Add each credit card and what it pays back. Then Banktab can tell you which card to use for what.", "Add your cards", "#/cards?tab=cards"));
  if (!data.cards.some((c) => c.purchases)) return body.replaceChildren(emptyState("No card spending yet",
    "Import the purchases file your card's website exports, and this shows what each card earned and what it could have.", "Import a file", "#/cards?tab=import"));
  const n = cardsMonths(params.get("n"));
  try { localStorage.setItem("banktab.cardMonths", String(n)); } catch { /* fine */ }
  const d = await api("GET", `/api/cards/summary?months=${n}`);
  const cards = d.cards, byId = Object.fromEntries(cards.map((c) => [c.id, c]));
  const chips = el("div.chips", {}, CARD_RANGES.map(([k, l]) =>
    el("button.chip", { type: "button", class: k === n ? "on" : null, "aria-pressed": String(k === n), onclick: () => go(`#/cards?tab=${tab}&n=${k}`) }, l)));
  const range = el("div.bc-range", {}, chips, el("span.small.faint", {},
    `${dateLabel(d.start)} – ${dateLabel(d.end)} · ${plural(d.purchases, "purchase")}`,
    n ? " · counted back from your newest imported purchase" : ""));
  const foot = el("p.small.faint", { style: "max-width:720px" },
    "Rewards are estimates: each purchase times the rate on Your cards for its card and the bank's category label. ",
    "The bank decides the real rate from the store's merchant code, which the label usually follows but not always. ",
    "Travel booked through a card's own travel site can earn more, which an export can't show. Nothing here changes your budget.");
  const ctx = { d, cards, byId, n };
  body.replaceChildren(range, ...(tab === "spend" ? cardsSpendView(ctx) : cardsWrongView(ctx, params)), foot);
}

// ---- Wrong card: purchases on the lower-paying card, grouped by store, with the card to use next time
function cardsWrongView({ d, cards, byId }, params) {
  const all = d.misses.list;
  const hero = el("div.cd-hero", {});
  const groupsOf = (list) => {
    const g = new Map();
    for (const m of list) {
      const k = m.store.toLowerCase();
      if (!g.has(k)) g.set(k, { store: m.store, items: [], spent: 0, lost: 0, grocer: false, next: new Map() });
      const x = g.get(k);
      x.items.push(m); x.spent += m.amount_cents; x.lost += m.lost_cents; x.grocer ||= m.grocer_label;
      const nk = `${m.best_card_id}|${m.best_rate}`;
      x.next.set(nk, (x.next.get(nk) || 0) + m.lost_cents);
    }
    return [...g.values()].sort((a, b) => b.lost - a.lost);
  };
  const everyGroup = groupsOf(all);
  if (!all.length) hero.append(el("div.cd-hero-big", {}, "Every purchase went on the right card."),
    el("div.small.muted", {}, "Nothing to fix in these months."));
  else {
    const top = everyGroup.slice(0, 3), topLost = top.reduce((a, g) => a + g.lost, 0);
    hero.append(el("div.cd-hero-big", {}, `${plural(all.length, "purchase")} on the wrong card cost ${centsLabel(d.misses.total)}`),
      el("div.small.muted", {}, everyGroup.length <= 3 ? `All of it at ${top.map((g) => g.store).join(" and ")}.`
        : topLost / Math.max(1, d.misses.total) >= 0.5
          ? `${top.length} stores make up ${pctText(topLost, d.misses.total)} of it: ${top.map((g) => g.store).join(", ")}. Switch cards there and most of the loss goes away.`
          : `Spread over ${everyGroup.length} stores. The biggest: ${top.map((g) => g.store).join(", ")} (${pctText(topLost, d.misses.total)} of it together).`));
  }

  // Filters: which card was used, category, month.
  const f = { card: "", cat: params.get("cat") || "", ym: "" };
  const cardChips = el("div.chips", {});
  const cats = [...new Set(all.map((m) => m.bank_category))].sort();
  if (f.cat && !cats.includes(f.cat)) f.cat = "";
  const catSel = el("select.input.cd-filter", { "aria-label": "Category" }, el("option", { value: "" }, "All categories"), cats.map((c) => el("option", { value: c }, c)));
  catSel.value = f.cat;
  const yms = [...new Set(all.map((m) => m.date.slice(0, 7)))].sort().reverse();
  const ymSel = el("select.input.cd-filter", { "aria-label": "Month" }, el("option", { value: "" }, "Every month"), yms.map((y) => el("option", { value: y }, ymLabel(y))));
  const list = el("div", {});
  const used = (g) => {
    const by = new Map();
    for (const m of g.items) { const k = `${m.card_id}|${m.used_rate}`; by.set(k, (by.get(k) || 0) + m.amount_cents); }
    return [...by.entries()].map(([k, v]) => { const [id, r] = k.split("|"); const c = byId[+id]; return [c, +r, v]; });
  };
  const groupEl = (g) => {
    const [nk] = [...g.next.entries()].sort((a, b) => b[1] - a[1])[0];
    const [bid, brate] = nk.split("|"), best = byId[+bid];
    const items = el("div.cd-g-items", { hidden: true }, g.items.map((m) => el("div.cd-g-item", {},
      el("span", {}, `${dateLabel(m.date)} · ${money(m.amount_cents)} on `, cardDot(cards, m.card_id), byId[m.card_id].name,
        m.description && m.description.toLowerCase() !== g.store.toLowerCase() ? el("span.faint", {}, ` · ${m.description}`) : null),
      el("span.neg.num", {}, `−${centsLabel(m.lost_cents)}`))));
    const head = el("button.cd-g-head", { type: "button", "aria-expanded": "false",
      onclick: () => { items.hidden = !items.hidden; head.setAttribute("aria-expanded", String(!items.hidden)); } },
      el("span.cd-g-store", {}, g.store,
        g.grocer ? el("span.cd-tag", { title: "The bank labels this store Merchandise (or similar), so it doesn't earn a grocery rate. Superstores and warehouse clubs usually aren't counted as grocery stores." },
          `Grocery store, labelled ${g.items[0].bank_category}`) : null),
      el("span.neg.num", {}, `−${centsLabel(g.lost)}`),
      el("span.cd-g-sub", {}, `${plural(g.items.length, "purchase")} · `,
        used(g).map(([c, r, v], i) => [i ? " and " : "", `${money(v)} on `, cardDot(cards, c.id), `${c.name} (${rateText(c, r)})`]),
        ` · ${[...new Set(g.items.map((m) => m.bank_category))].join(", ")}`),
      el("span.cd-g-next", {}, "Next time: ", el("b", {}, cardDot(cards, best.id), `${best.name} ${rateText(best, +brate)}`)));
    return el("div.cd-g", {}, head, items);
  };
  const draw = () => {
    cardChips.replaceChildren(...[["", "Both cards"], ...cards.filter((c) => all.some((m) => m.card_id === c.id)).map((c) => [String(c.id), `Used ${c.name}`])]
      .map(([k, l]) => el("button.chip", { type: "button", class: f.card === k ? "on" : null, "aria-pressed": String(f.card === k), onclick: () => { f.card = k; draw(); } }, l)));
    const shown = all.filter((m) => (!f.card || String(m.card_id) === f.card) && (!f.cat || m.bank_category === f.cat) && (!f.ym || m.date.startsWith(f.ym)));
    const gs = groupsOf(shown);
    const LIMIT = 25;
    list.replaceChildren(...(gs.length ? gs.slice(0, LIMIT).map(groupEl) : [el("p.small.faint", {}, all.length ? "Nothing wrong with these filters." : "Nothing to fix.")]));
    if (gs.length > LIMIT) list.append(el("button.btn.sm", { type: "button", style: "margin-top:8px", onclick: (e) => { e.target.remove(); list.append(...gs.slice(LIMIT).map(groupEl)); } },
      `Show all ${gs.length} stores`));
    const lost = shown.reduce((a, m) => a + m.lost_cents, 0);
    sum.textContent = shown.length === all.length ? "" : `${plural(shown.length, "purchase")} · ${centsLabel(lost)} with these filters`;
  };
  const sum = el("div.small.faint", { style: "margin:-2px 0 6px" });
  catSel.addEventListener("change", () => { f.cat = catSel.value; draw(); });
  ymSel.addEventListener("change", () => { f.ym = ymSel.value; draw(); });
  draw();
  const wrongCard = el("div.card.pad", {}, el("h2.card-title", {}, "Wrong card, by store"),
    el("p.small.faint", { style: "margin:4px 0 10px" }, "Biggest loss first. Tap a store to see each purchase."),
    all.length ? el("div.cd-filters", {}, cardChips, catSel, ymSel) : null, sum, list);

  const where = el("div.card.pad.cd-where", {}, el("h2.card-title", {}, "Where you shop"),
    el("p.small.faint", { style: "margin:4px 0 10px" }, "Your biggest stores and the card to use at each."),
    el("div.cd-where-list", {}, d.stores.slice(0, 10).map((s) => {
      const best = byId[s.best_card_id];
      return [el("span", {}, s.store, el("small", {}, `${s.bank_category} · ${money(s.spent)} · ${pctText(s.right, s.purchases)} right`)),
        el("b", {}, cardDot(cards, best.id), `${best.name} ${rateText(best, s.best_rate)}`)];
    })));

  const months = d.monthly.slice(-24);
  const trend = el("div.card.pad", {}, el("h2.card-title", {}, "Right card, month by month"),
    el("p.small.faint", { style: "margin:4px 0 6px" }, "Share of purchases on the best card. Watch it climb as habits change."),
    el("div.cd-trend", { class: months.length > 12 ? "many" : null, role: "img", "aria-label": months.map((m) => `${ymLabel(m.ym, true)} ${pctText(m.right, m.purchases)}`).join(", "),
      style: `grid-template-columns:repeat(${Math.max(1, months.length)},minmax(0,1fr))` },
      months.map((m) => { const p = m.purchases ? m.right / m.purchases : 0;
        return el("div", { title: `${ymLabel(m.ym)}: ${m.right} of ${m.purchases} purchases on the best card` },
          el("em", {}, pctText(m.right, m.purchases)), el("i", { style: `height:${Math.max(2, p * 100)}%` }),
          el("span", {}, MONTH_NAMES[+m.ym.slice(5) - 1].slice(0, months.length > 12 ? 1 : 3))); })));
  return [hero, el("div.rep-grid.two", {}, wrongCard, el("div", {}, where, trend))];
}

// ---- Spending: by the card's categories, which card pays most, and how each card did
function cardsSpendView({ d, cards, byId }) {
  const nudge = stat("Left on the table", d.missed, d.misses.count ? `${plural(d.misses.count, "purchase")} on the lower-paying card` : "every purchase was on the best card",
    "What you'd have earned extra by using the best card for every purchase, at the rates on Your cards.");
  if (d.missed > 0) nudge.classList.add("stat-nudge");
  const [rh, rtip] = statHead("Right card", "How many purchases went on a card that pays the most for its category (a tie counts as right), and the share of purchase dollars. Refunds aren't counted.");
  const rightTile = el("div.card.stat", {}, rh, el("div.value", {}, el("span.num", {}, pctText(d.right.purchases, d.right.of_purchases))),
    el("div.small.faint", {}, `${d.right.purchases.toLocaleString()} of ${d.right.of_purchases.toLocaleString()} purchases · ${pctText(d.right.cents, d.right.of_cents)} of the dollars`), rtip);
  const stats = el("div.stats", {},
    stat("Spent on cards", d.spent, "purchases less refunds", "Every purchase in these months, less refunds. Card payments, interest and fees aren't counted."),
    stat("Rewards earned", d.earned, `estimated · ${money(d.best)} with the best card every time`, "Each purchase times the rate you entered for its card and the bank's category. Points count at the value per point you set. The best-card figure is the same purchases, each on whichever card pays the most for its category."),
    rightTile, nudge);

  const total = Math.max(1, d.spent);
  const wrongLink = (c) => c.wrong ? el("a.cd-wrong", { href: `#/cards?tab=wrong&cat=${encodeURIComponent(c.name)}` }, plural(c.wrong, "wrong purchase")) : null;
  const table = el("table.cd-cats", {},
    el("thead", {}, el("tr", {}, el("th", {}, "Category (the bank's label)"), el("th.r", {}, "Spent"), el("th.r.cd-pct", {}, "Share"),
      el("th", {}, "Which card"), el("th", {}, "Best card · share on it"), el("th.r", {}, "Missed"))),
    el("tbody", {}, d.categories.map((c) => {
      const best = byId[c.best_card_id];
      return el("tr", {},
        el("td.cd-name", {}, c.name),
        el("td.r.num.cd-spent", {}, money(c.spent)),
        el("td.r.faint.cd-pct", {}, `${Math.round(c.spent / total * 100)}%`),
        el("td.cd-split", {}, el("div.cd-bar", { role: "img", "aria-label": cards.filter((k) => c.by_card[k.id]).map((k) => `${k.name} ${money(c.by_card[k.id])}`).join(", ") },
          cards.map((k) => c.by_card[k.id] > 0 ? el("i", { class: cardKey(cards, k.id), style: `width:${c.by_card[k.id] / Math.max(1, c.spent) * 100}%`,
            title: `${k.name}: ${money(c.by_card[k.id])}` }) : null))),
        el("td.cd-best", {}, cardDot(cards, best.id), el("b", {}, `${best.name} ${rateText(best, c.best_rate)}`),
          el("span.cd-on", {}, ` · ${pctText(c.right_cents, c.bought)} on it`),
          c.missed > 0 ? el("span.cd-mob", {}, " · missed ", el("span.neg.num", {}, money(c.missed))) : null,
          c.wrong ? el("span.cd-mob", {}, " · ", wrongLink(c)) : null),
        el("td.r.cd-missed", {}, c.missed > 0 ? el("span.neg.num", {}, money(c.missed)) : el("span.faint", {}, "—"),
          c.wrong ? el("div.small", {}, wrongLink(c)) : null));
    })));
  const legend = el("div.cd-legend", {}, cards.map((k) => el("span", {}, cardDot(cards, k.id), k.name)),
    el("span", {}, "Missed: the extra you'd have earned using the best card every time."));

  const cheat = el("div.card.pad.cd-cheat", {}, el("h2.card-title", {}, "Use this card for"),
    el("p.small.faint", { style: "margin:4px 0 10px" }, "From your rates and the categories you spend in."),
    el("div.cd-cheat-list", {}, d.cheat.map((l) => {
      const k = byId[l.card_id];
      return [el("span", {}, l.everything_else ? (d.cheat.length > 1 ? "Everything else" : "Everything") : l.categories.join(", ")),
        el("b", {}, cardDot(cards, k.id), `${k.name} ${rateText(k, l.rate)}`)];
    })));
  const byCard = el("div.card.pad.cd-bycard", {}, el("h2.card-title", {}, "By card"),
    el("p.small.faint", { style: "margin:4px 0 6px" }, "How often each card was the right one for what it bought."),
    cards.filter((k) => k.purchases || k.spent).map((k) => el("div.cd-bc-row", {},
      el("b", {}, cardDot(cards, k.id), k.name),
      el("span.num", {}, pctText(k.right_purchases, k.purchases)),
      el("span.small.faint", {}, `right for ${k.right_purchases.toLocaleString()} of ${plural(k.purchases, "purchase")} · spent ${money(k.spent)} · earned ${money(k.earned)}`))));
  return [stats, el("div.rep-grid.two", {}, el("div.card.cd-card", {}, table, legend), el("div", {}, cheat, byCard))];
}

// ---- import: one or more CSV exports, any of your cards
function cardColumns(head) {
  const h = head.map((x) => x.trim());
  const find = (...res) => { for (const re of res) { const i = h.findIndex((x) => re.test(x)); if (i >= 0) return i; } return -1; };
  return {
    date: find(/^transaction date$/i, /^trans\.? date$/i, /^date$/i, /^(?!post).*date/i),
    desc: find(/^description$/i, /^merchant/i, /^payee$/i, /description|merchant|payee/i),
    cat: find(/^category$/i, /category/i),
    card: find(/^card no\.?$/i, /card (no|num)/i, /^card$/i, /last ?4/i),
    debit: find(/^debit$/i), credit: find(/^credit$/i), amt: find(/^amount$/i, /amount/i),
  };
}

function cardFileRows(rows, m) {
  const out = [], bad = [];
  const amounts = m.debit >= 0 && m.credit >= 0 ? null : rows.slice(1).map((r) => moneyLoose(r[m.amt])).filter((a) => a && !a.error);
  // One amount column: whichever sign most rows have is a purchase (most banks show spending as negative).
  const flip = amounts && amounts.filter((a) => a < 0).length > amounts.length / 2;
  for (const r of rows.slice(1)) {
    if (r.every((x) => !(x || "").trim())) continue;
    const date = parseDateLoose(r[m.date]);
    let cents;
    if (!amounts) { const dd = moneyLoose(r[m.debit]), cc = moneyLoose(r[m.credit]); cents = dd?.error || cc?.error ? null : dd ? Math.abs(dd) : cc ? -Math.abs(cc) : null; }
    else { const a = moneyLoose(r[m.amt]); cents = a === null || a.error ? null : flip ? -a : a; }
    if (!date || !cents || Math.abs(cents) > MAX_CENTS) { bad.push(r); continue; }
    const digits = m.card >= 0 ? (r[m.card] || "").replace(/\D/g, "").slice(-4) : "";
    out.push({ date, description: (r[m.desc] || "").trim().slice(0, 200), bank_category: m.cat >= 0 ? (r[m.cat] || "").trim().slice(0, 60) : "",
      amount_cents: cents, last4: digits.length === 4 ? digits : "" });
  }
  return { out, bad };
}

function cardsImport(body, data) {
  if (!data.cards.length) {
    const note = can("manage") ? null : roleNote(`Read-only for ${roleName()}: card exports are imported by the Owner or a Partner.`);
    return fill(body, note, emptyState("No cards yet", "Add each credit card and what it pays back. Then Banktab can tell you which card to use for what.", "Add your cards", "#/cards?tab=cards"));
  }
  if (!can("manage")) return body.replaceChildren(roleNote(`Read-only for ${roleName()}: card exports are imported by the Owner or a Partner.`));
  const file = el("input", { type: "file", accept: ".csv,text/csv", multiple: true, "aria-label": "Card CSV files" });
  const area = el("div", {});
  body.replaceChildren(
    el("div.card.pad.cd-import", {},
      el("h2.card-title", {}, "Import card exports"),
      el("p.small.muted", {}, "On your card's website, download transactions as a CSV (on Capital One: the card's page → Download transactions → CSV, with a custom date range). ",
        "Pick a year if it lets you; if it only allows a few months at a time, download several. Pick any number of files, from any of your cards. Rows already imported are skipped."),
      file,
      el("p.small.faint", { style: "margin:10px 0 0" }, "Card payments, interest and fees are left out; refunds come off the category they were bought in. ",
        "Only the date, description, the bank's category and the amount are kept. Nothing is added to your budget.")),
    area);
  file.addEventListener("change", () => cardsReadFiles(area, file, data));
}

async function cardsReadFiles(area, file, data) {
  const files = [...file.files];
  if (!files.length) return;
  if (files.length > 24) return toast("Pick up to 24 files at a time", true);
  const parsed = [];
  for (const f of files) {
    if (f.size > 2_000_000) { parsed.push({ name: f.name, error: "too big (2 MB max)" }); continue; }
    const rows = parseCSV(await f.text());
    if (rows.length < 2) { parsed.push({ name: f.name, error: "doesn't look like a CSV with transactions" }); continue; }
    const m = cardColumns(rows[0]);
    const amountOk = (m.debit >= 0 && m.credit >= 0) || m.amt >= 0;
    if (m.date < 0 || m.desc < 0 || !amountOk) { parsed.push({ name: f.name, error: "no date, description and amount columns found" }); continue; }
    const { out, bad } = cardFileRows(rows, m);
    if (!out.length) { parsed.push({ name: f.name, error: "no rows with a date and an amount" }); continue; }
    out.forEach((r) => { r.src = parsed.length; });
    parsed.push({ name: f.name, rows: out, bad: bad.length, hasCat: m.cat >= 0 });
  }
  const all = parsed.filter((p) => p.rows).flatMap((p) => p.rows);
  if (all.length > 5000) return toast(`That's ${all.length.toLocaleString()} rows. Import up to 5,000 at a time: pick fewer files.`, true);

  // Which card each row belongs to: by its last 4 digits, otherwise asked once per number (or per file without one).
  const owner = {};
  for (const c of data.cards) for (const l of c.last4) owner[l] = c.id;
  const groups = new Map();   // key -> {label, rows, select}
  for (const p of parsed.filter((p) => p.rows)) for (const r of p.rows) {
    const key = r.last4 ? `#${r.last4}` : `file:${p.name}`;
    if (!groups.has(key)) groups.set(key, { last4: r.last4, file: p.name, rows: [] });
    groups.get(key).rows.push(r);
  }
  const pick = (g) => {
    const s = el("select.input", { "aria-label": g.last4 ? `Card ending ${g.last4}` : `Card for ${g.file}` },
      el("option", { value: "" }, "Which card?"), data.cards.map((c) => el("option", { value: c.id }, c.name)));
    if (g.last4 && owner[g.last4]) s.value = String(owner[g.last4]);
    else if (data.cards.length === 1) s.value = String(data.cards[0].id);
    return s;
  };
  for (const g of groups.values()) g.select = pick(g);
  const span = (rows) => { const ds = rows.map((r) => r.date).sort(); return `${dateLabel(ds[0])} – ${dateLabel(ds[ds.length - 1])}`; };

  const fileList = el("div.cd-files", {}, parsed.map((p) => el("div.cd-file", {},
    el("b", {}, p.name),
    p.error ? el("span.neg.small", {}, `Skipped: ${p.error}`)
      : el("span.small.faint", {}, `${p.rows.length.toLocaleString()} rows · ${span(p.rows)}`, p.bad ? ` · ${p.bad} without a date or amount left out` : "",
        p.hasCat ? "" : " · no category column, so these count as Uncategorized"))));
  const cardRows = el("div.cd-assign", {}, [...groups.values()].map((g) => el("div.cd-assign-row", {},
    el("div", {}, el("b", {}, g.last4 ? `Card ending ${g.last4}` : g.file),
      el("div.small.faint", {}, `${g.rows.length.toLocaleString()} rows · ${span(g.rows)}`,
        g.last4 && !owner[g.last4] ? " · new number: it's saved on the card you pick" : "")),
    g.select)));
  const go1 = el("button.btn.primary", { type: "button" }, `Import ${all.length.toLocaleString()} rows`);
  const key = newKey();
  go1.addEventListener("click", async () => {
    const gs = [...groups.values()];
    const missing = gs.find((g) => !g.select.value);
    if (missing) { missing.select.focus(); return toast("Pick which card each group is from", true); }
    go1.disabled = true;
    try {
      // New last-4 numbers are remembered on the card picked, so next time they're matched on their own.
      for (const c of data.cards) {
        const add = gs.filter((g) => g.last4 && !owner[g.last4] && +g.select.value === c.id).map((g) => g.last4);
        if (add.length) await api("PUT", `/api/cards/${c.id}`, { name: c.name, last4: [...c.last4, ...add].join(","), unit: c.unit,
          base_rate: c.base_rate, point_cents: c.point_cents, rates: c.rates });
      }
      const rows = gs.flatMap((g) => g.rows.map(({ last4, ...r }) => ({ ...r, card_id: +g.select.value })));
      const r = await api("POST", "/api/cards/import", { rows }, { once: key });
      const left = [r.already && `${r.already.toLocaleString()} already here`, r.payments && `${r.payments} payment${r.payments === 1 ? "" : "s"}`,
        r.fees && `${r.fees} interest or fee charge${r.fees === 1 ? "" : "s"}`].filter(Boolean);
      toast(`Added ${r.added.toLocaleString()} purchase${r.added === 1 ? "" : "s"}${left.length ? ` · skipped ${left.join(", ")}` : ""}`);
      go("#/cards?tab=wrong");
    } catch (x) { toast(x.message, true); go1.disabled = false; }
  });
  area.replaceChildren(el("div.card.pad", {}, el("h2.card-title", {}, "Ready to import"), fileList,
    all.length ? [el("h3.cd-h3", {}, "Which card is which"), cardRows,
      el("div.actions", { style: "margin-top:12px" }, go1, el("button.btn", { type: "button", onclick: () => go("#/cards?tab=import") }, "Cancel"))] : null));
}

// ---- your cards: name, last 4, and what each pays
function cardsSetup(body, data) {
  const manage = can("manage");
  const seen = [...new Set([...data.bank_categories, ...BANK_CATS])];
  const list = el("datalist", { id: "cd-cats" }, seen.map((c) => el("option", { value: c })));
  const forms = el("div.cd-forms", {}, data.cards.map((c) => cardForm(c, data)));
  const addCard = () => {
    const f = cardForm({ id: null, name: "", last4: [], unit: "cash", base_rate: 1, point_cents: 1, rates: [], purchases: 0 }, data);
    forms.append(f); f.querySelector("input").focus();
  };
  const add = el("div.card.pad.cd-add", {},
    el("button.btn.primary", { type: "button", onclick: addCard }, "+ Add a card"),
    el("p.small.faint", { style: "margin:8px 0 0" }, "Copy the rates from your card's current terms: what it pays on everything, and each bonus category with its rate."));
  const intro = el("p.muted.cd-intro", {}, "Each card and what it pays. Bonus categories use the bank's own labels, as they appear in its export.");
  const note = manage ? null : roleNote(`Read-only for ${roleName()}: cards and their rates are changed by the Owner or a Partner.`);
  const showForm = (openFirst) => {
    body.replaceChildren(list, note, intro, forms, manage ? add : null);
    if (openFirst) addCard();
    if (!manage) for (const x of forms.querySelectorAll("input, select, button")) x.disabled = true;
  };
  if (!data.cards.length) {
    // No cards yet: one card that says what this is for. Its link opens the first card's form right here.
    const empty = emptyState("No cards yet", "Add each credit card and what it pays back. Then Banktab can tell you which card to use for what.",
      "Add a card", "#/cards?tab=cards", (e) => { e.preventDefault(); showForm(true); });
    return body.replaceChildren(list, note, intro, empty);
  }
  showForm(false);
}

function cardForm(c, data) {
  const id = (s) => `cd${c.id ?? "new"}-${s}`;
  const name = el("input.input", { id: id("name"), value: c.name, maxlength: 40, required: true });
  const last4 = el("input.input", { id: id("l4"), value: c.last4.join(", "), inputmode: "numeric", placeholder: "e.g. 4821", maxlength: 60 });
  const unit = el("select.input", { id: id("unit") }, el("option", { value: "cash" }, "Cash back %"), el("option", { value: "points" }, "Points / miles"));
  unit.value = c.unit;
  const pc = el("input.input", { id: id("pc"), value: c.point_cents, inputmode: "decimal" });
  const pcField = field("What one point is worth, in cents", pc, "1 is a safe start; more if you transfer points to airlines or hotels.");
  const base = el("input.input", { id: id("base"), value: c.base_rate, inputmode: "decimal" });
  const unitLbl = () => unit.value === "cash" ? "%" : "x";
  const baseUnit = el("span.cd-unit", {}, unitLbl());
  const rows = el("div.cd-rates", {});
  const rateRow = (cat = "", rate = "") => {
    const ci = el("input.input", { value: cat, list: "cd-cats", maxlength: 60, "aria-label": "Bank category", placeholder: "e.g. Dining" });
    const ri = el("input.input", { value: rate, inputmode: "decimal", "aria-label": "Rate" });
    const warn = el("div.small.warn-text.cd-warn", { hidden: true });
    const check = () => {
      const v = ci.value.trim().toLowerCase();
      warn.hidden = !v || !data.bank_categories.length || data.bank_categories.some((k) => k.toLowerCase() === v);
      warn.textContent = warn.hidden ? "" : "No imported purchase has this label yet: check the spelling against the export.";
    };
    ci.addEventListener("input", check); check();
    const row = el("div.cd-rate", {}, ci, el("div.cd-rate-v", {}, ri, el("span.cd-unit", {}, unitLbl())),
      el("button.icon-btn", { type: "button", "aria-label": "Remove this category", onclick: () => row.remove() }, "×"), warn);
    return row;
  };
  for (const r of c.rates) rows.append(rateRow(r.bank_category, r.rate));
  const showUnit = () => { pcField.hidden = unit.value !== "points"; for (const u of form.querySelectorAll(".cd-unit")) u.textContent = unitLbl(); };
  const num = (inp, what) => { const v = Number(String(inp.value).trim()); if (inp.value.trim() === "" || !isFinite(v)) throw new Error(`${what}: enter a number`); return v; };
  const save = el("button.btn.primary", { type: "submit" }, c.id ? "Save" : "Add card");
  const form = el("form.card.pad.form.cd-form", {
    onsubmit: async (e) => {
      e.preventDefault();
      save.disabled = true;
      try {
        const payload = { name: name.value.trim(), last4: last4.value, unit: unit.value, base_rate: num(base, "Everything else"),
          point_cents: unit.value === "points" ? num(pc, "Point value") : 1,
          rates: [...rows.querySelectorAll(".cd-rate")].map((r) => { const [ci, ri] = r.querySelectorAll("input");
            return ci.value.trim() ? { bank_category: ci.value.trim(), rate: num(ri, ci.value.trim()) } : null; }).filter(Boolean) };
        if (c.id) await api("PUT", `/api/cards/${c.id}`, payload); else await api("POST", "/api/cards", payload, { once: newKey() });
        toast(c.id ? `${payload.name} saved` : `${payload.name} added`);
        go("#/cards?tab=cards");
      } catch (x) { toast(x.message, true); save.disabled = false; }
    },
  },
    el("h2.card-title", {}, c.id ? c.name : "New card"),
    el("div.row2", {}, field("Name", name), field("Last 4 digits", last4, "Every card on the account, comma between (yours, a partner's).")),
    el("div.row2", {}, field("Earns", unit), el("div.field", {}, el("label", { for: base.id }, "Everything else"), el("div.cd-rate-v", {}, base, baseUnit))),
    pcField,
    el("div.field", {}, el("label", {}, "Bonus categories"), rows,
      el("button.btn.sm", { type: "button", onclick: () => { const r = rateRow(); rows.append(r); r.querySelector("input").focus(); } }, "+ Bonus category")),
    el("div.actions", {}, save,
      c.id && c.purchases ? el("button.btn", { type: "button", onclick: () => deleteBox({ title: `Clear ${c.name}'s purchases?`,
        text: `Removes the ${c.purchases.toLocaleString()} imported purchases from ${c.name}, so you can import them again. The card and its rates stay.`, okLabel: "Clear purchases" },
        async (creds) => { await api("DELETE", `/api/cards/${c.id}?purchases_only=true`, creds, { stepUp: true }); toast("Purchases cleared"); render(); }) }, "Clear purchases") : null,
      c.id ? el("button.btn", { type: "button", onclick: () => deleteBox({ title: `Delete ${c.name}?`,
        text: `Deletes the card${c.purchases ? ` and its ${c.purchases.toLocaleString()} imported purchases` : ""}. Your budget isn't affected.`, okLabel: "Delete card" },
        async (creds) => { await api("DELETE", `/api/cards/${c.id}`, creds, { stepUp: true }); toast(`${c.name} deleted`); render(); }) }, "Delete")
        : el("button.btn", { type: "button", onclick: () => form.remove() }, "Cancel")));
  unit.addEventListener("change", showUnit);
  showUnit();
  return form;
}

async function renderReports(params) {
  if (params.get("by") === "check") return renderBudgetCheck(params);
  await loadState();
  const thisMonth = todayISO().slice(0, 7);
  // Opens on the month being looked at elsewhere (Bank, Month), in the last Month / Quarter / Year chosen.
  const kind = ["month", "quarter", "year"].includes(params.get("by")) ? params.get("by") : viewing.kind;
  const fallback = periodOf(kind, viewing.ym || currentYm());
  let p = params.get("p") || fallback;
  const PERIOD = { month: /^\d{4}-(0[1-9]|1[0-2])$/, quarter: /^\d{4}-Q[1-4]$/, year: /^\d{4}$/ };
  if (!PERIOD[kind].test(p)) p = fallback;
  const [start, end] = periodRange(kind, p);
  const firstYm = S.months[0]?.ym || start;
  // Only count months that have happened: a period still in progress is compared "so far".
  const lastDone = end < thisMonth ? end : thisMonth;
  // Remember this for Bank and Month: the month already being looked at if it's in this period, otherwise
  // the period's last month so far (Q3 → September).
  viewing.kind = kind;
  if (!(viewing.ym && viewing.ym >= start && viewing.ym <= end)) viewing.ym = lastDone;
  // ...and only months the budget has: a year that started in April averages over April onward.
  const effStart = start < firstYm ? firstYm : start;
  const n = Math.max(0, monthsBetween(effStart, lastDone));
  const span = kind === "year" ? 12 : kind === "quarter" ? 3 : 1;
  const prevStart = ymAdd(start, -span), lyStart = ymAdd(start, -12);
  const chartStart = ymAdd(end, -11);
  const fetchStart = [prevStart, lyStart, chartStart].sort()[0];

  const nav = (by, pp) => `#/reports?by=${by}&p=${pp}`;
  const canPrev = ymAdd(start, -1) >= firstYm, canNext = ymAdd(end, 1) <= thisMonth;
  const arrow = (ok, href, label, name) => ok ? el("a.icon-btn", { href, "aria-label": label }, icon(name))
    : el("button.icon-btn", { disabled: true, "aria-label": label }, icon(name));
  const header = el("header.top", {},
    el("div.month-switch", {},
      arrow(canPrev, nav(kind, periodOf(kind, prevStart)), "Previous", "left"),
      el("h1", { style: "flex:none" }, periodLabel(kind, p)),
      arrow(canNext, nav(kind, periodOf(kind, ymAdd(end, 1))), "Next", "right"),
      (() => { const now = currentYm(); return now >= start && now <= end ? null
        : el("a.btn.sm.now-btn", { href: nav(kind, periodOf(kind, now)) }, kind === "year" ? "This year" : kind === "quarter" ? "This quarter" : "This month"); })()),
    start <= thisMonth && end >= thisMonth ? el("span.pill.open", {}, "So far") : null);
  const seg = reportsSeg(kind);

  // This month at a glance (moved here from the old Dashboard): bills due, then savings goals. Shown
  // while the period on screen includes this month; browsing back in time hides them.
  const openYm = S.summary.status === "open" ? S.summary.ym : null;   // the latest open month
  const isNow = (start <= thisMonth && end >= thisMonth) || (openYm && start <= openYm && end >= openYm);
  const dueWrap = el("div", {});
  const body = el("div", {}, el("div.empty", {}, "Loading…"));
  $app.replaceChildren(shell("reports", header, seg, dueWrap, isNow ? savingsGoals(S.summary) : null,
    isNow ? el("div.section-h", {}, el("h2", {}, "Spending")) : null, body));
  if (isNow && openYm) fillDueCard(dueWrap, openYm).catch(() => {});
  if (n === 0 || start > thisMonth) {
    body.replaceChildren(el("div.empty", {}, start > thisMonth ? "This period hasn't started yet." : "Your budget starts after this period."));
    return;
  }
  // Nothing logged in any month: a page of $0 charts would only look broken.
  if (!S.summary.has_entries) return body.replaceChildren(emptyState("Nothing to report yet",
    "Reports show where your money went: by category, by place and month by month. Log a few entries and they fill in.",
    "Add an entry", "#/add"));

  const [data, places] = await Promise.all([api("GET", `/api/reports?start=${fetchStart}&end=${end}`),
    api("GET", `/api/reports/places?start=${start}&end=${end}`).catch(() => null)]);
  const cat = Object.fromEntries(S.categories.map((c) => [c.id, c]));
  // "Uncategorized" holds old sheet rows that never counted toward any envelope (e.g. travel paid with points).
  data.rows = data.rows.filter((r) => cat[r.category_id]?.name !== "Uncategorized");
  const isSaved = (id) => !!cat[id]?.is_investment;
  // Spent includes investment categories, the same as the Month page (money sent to a
  // Roth IRA left the month's pool to do its job). "Invested" below is the part of it that was invested.
  const spendOnly = () => true;
  const tot = (a, b, key, pred = () => true) =>
    data.rows.reduce((acc, r) => acc + (r.ym >= a && r.ym <= b && pred(r.category_id) ? r[key] : 0), 0);
  // Compare the same stretch of months, one period (or one year) earlier.
  const prevFrom = ymAdd(effStart, -span), prevTo = ymAdd(lastDone, -span);
  const lyFrom = ymAdd(effStart, -12), lyTo = ymAdd(lastDone, -12);

  const spent = tot(effStart, lastDone, "spent", spendOnly);
  const budget = tot(effStart, lastDone, "budget", spendOnly);
  const invested = tot(effStart, lastDone, "spent", isSaved);
  // Spends marked "sent to my emergency fund" were saving too. In an investment category they're
  // already in invested, so only the others are added (nothing counted twice).
  const toFund = tot(effStart, lastDone, "to_fund", (id) => !isSaved(id));
  const saved = invested + toFund;
  const added = tot(effStart, lastDone, "added");
  const prevSpent = prevFrom >= firstYm ? tot(prevFrom, prevTo, "spent", spendOnly) : null;
  const lySpent = lyFrom >= firstYm ? tot(lyFrom, lyTo, "spent", spendOnly) : null;

  // Per category for this period: spent, budget, and what it had (budget + money moved in + added, so a
  // covered overspend isn't "over"); plus the same months of the previous period for Last month / Change.
  // A category that only spent last period is listed too, so the tables' totals add up to the tiles.
  const byCat = {};
  const catRow = (id) => (byCat[id] ||= { id, spent: 0, budget: 0, had: 0, prev: 0, toFund: 0 });
  for (const r of data.rows) {
    if (r.ym < effStart || r.ym > lastDone) continue;
    const t = catRow(r.category_id);
    t.spent += r.spent; t.budget += r.budget; t.had += r.budget + r.moved + r.added; t.toFund += r.to_fund || 0;
  }
  if (prevSpent !== null) for (const r of data.rows)
    if (r.ym >= prevFrom && r.ym <= prevTo && r.spent) catRow(r.category_id).prev += r.spent;
  const list = Object.values(byCat).filter((t) => t.spent || t.had || t.prev);

  // Spending going up is shown in the "bad" color, down in the "good" color, always with an arrow + number.
  const change = (now, before, label) => {
    const c = before === null ? null : pctChange(now, before);
    if (c === null) return el("div.small.faint", {}, `${label}: no data`);
    const up = c > 0;
    return el("div.small", {}, el("span", { class: up ? "neg" : "pos-text" }, `${up ? "▲" : "▼"} ${Math.abs(c * 100).toFixed(0)}%`),
      el("span.faint", {}, ` ${label} (${money(before)})`));
  };
  const tile = (label, cents, help, ...subs) => {
    const [head, tip] = statHead(label, help);
    return el("div.card.stat", {}, head, el("div.value", {}, moneyEl(cents)), ...subs, tip);
  };
  const prevName = kind === "year" ? "vs last year" : kind === "quarter" ? "vs last quarter" : "vs last month";
  const stats = el("div.stats", {},
    tile("Spent", spent, "Every purchase in this period, investments included (the same Spent as the Month page). Arrows compare it with the period before and the same period a year ago: ▲ means more was spent.",
      change(spent, prevSpent, prevName), kind !== "year" ? change(spent, lySpent, "vs a year ago") : null),
    // Budget alone understates what was available: added money (bonuses, paybacks, gifts) gets spent too.
    tile("Budgeted", budget, "What the categories were given in this period. Money added on top (gifts, bonuses, paybacks) is shown under it, since that got spent too.",
      el("div.small.faint", {}, `+ ${money(added)} added (gifts, bonuses, paybacks)`)),
    tile(toFund ? "Saved & invested" : "Invested", saved, "The part of Spent that was saving: categories marked as investments (Settings → Categories → Reports), plus entries marked \"Sent to my emergency fund\". It's counted in Spent too; this just shows how much of it was saved.",
      el("div.small.faint", {}, toFund ? `part of Spent: ${money(invested)} invested, ${money(toFund)} to emergency fund`
        : (S.categories.filter((c) => c.is_investment).map((c) => c.name).join(", ") || "none marked in Settings") + " · part of Spent")),
    n > 1 ? tile("Avg per month", Math.round(spent / n), "Spent divided by the number of finished months in this period.", el("div.small.faint", {}, `spent, over ${n} months`))
      : (() => { const use = (t) => t.spent - t.toFund;
          const top = list.filter((t) => !isSaved(t.id) && use(t) > 0).sort((a, b) => use(b) - use(a))[0];
          return tile(top ? `Most spent: ${cat[top.id]?.name}` : "Most spent", top ? use(top) : 0, "The category that spent the most this month (investments and emergency fund transfers not counted here).", el("div.small.faint", {}, "biggest category this month")); })());

  // Monthly bars: the 12 months ending with this period, months inside the period highlighted.
  const months = Array.from({ length: 12 }, (_, i) => ymAdd(chartStart, i));
  const perMonth = months.map((ym) => ({ ym, spent: tot(ym, ym, "spent", spendOnly), budget: tot(ym, ym, "budget", spendOnly), empty: ym > thisMonth || ym < firstYm }));
  const max = Math.max(1, ...perMonth.map((x) => Math.max(x.spent, x.budget)));
  const chart = el("div.card.pad", { style: "margin-bottom:14px" },
    el("div.section-title", {}, el("span", {}, "Spending by month"),
      el("span.legend", {}, el("i.sw"), "spent", el("b.sw"), "budget")),
    el("div.hist.tall", { role: "img", "aria-label": "Spending by month, last 12 months" },
      perMonth.map((x) => el(x.empty ? "div.col" : "a.col", {
        href: x.empty ? null : nav("month", x.ym), class: (x.ym >= start && x.ym <= end ? "in" : "out"),
        title: x.empty ? ymLabel(x.ym) : `${ymLabel(x.ym)}: spent ${money(x.spent)} of ${money(x.budget)} budgeted`,
      },
        x.budget ? el("b", { style: `bottom:${(x.budget / max) * 100}%` }) : null,
        el("i", { style: `height:${(Math.max(0, x.spent) / max) * 100}%` })))),
    el("div.hist-x", {}, perMonth.map((x) => el("span", {}, ymLabel(x.ym, true).split(" ")[0]))));

  // ---- By category: everything on screen, nothing behind a hover. Used = spent ÷ what it had; the bar is
  // red only when it spent more than it had. Last month / Change compare the same months one period back.
  const prevCol = kind === "year" ? "Last year" : kind === "quarter" ? "Last quarter" : "Last month";
  const hasPrev = prevSpent !== null;
  const usedCell = (spentC, had) => {
    if (had <= 0) return el("td.r", {}, spentC > 0 ? el("span.neg", {}, "no budget") : el("span.faint", {}, "–"));
    const u = Math.max(0, spentC) / had, over = spentC > had;
    return el("td.r", {}, el("div.used", {},
      el("span.hbar", {}, el("i", { class: over ? "over" : null, style: `width:${Math.min(100, u * 100).toFixed(1)}%` })),
      el("span.num.used-pct", { class: over ? "neg" : null }, `${Math.round(u * 100)}%`)));
  };
  const changeCell = (now, before) => {
    if (!hasPrev) return null;
    const c = pctChange(now, before), r = c === null ? 0 : Math.round(c * 100);
    return el("td.r.num", { class: c === null || r === 0 ? "faint" : c > 0 ? "neg" : "pos-text" }, c === null ? "–" : `${c > 0 ? "+" : ""}${r}%`);
  };
  const catTable = (rows) => {
    rows.sort((a, b) => b.spent - a.spent || (cat[a.id]?.name || "").localeCompare(cat[b.id]?.name || ""));
    const sum = (k) => rows.reduce((a, t) => a + t[k], 0);
    return el("div.card.table-wrap", {}, el("table.t.rep", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Category"), el("th.r.c-sp", {}, "Spent"), el("th.r.opt.c-had", {}, "Had"), el("th.r.c-used", {}, "Used"),
        hasPrev ? el("th.r.opt.c-prev", {}, prevCol) : null, hasPrev ? el("th.r.c-chg", {}, "Change") : null)),
      el("tbody", {}, rows.map((t) => el("tr.click", { tabindex: 0, onclick: () => go(`#/cat/${t.id}/${lastDone}`),
        onkeydown: (e) => { if (e.key === "Enter") go(`#/cat/${t.id}/${lastDone}`); } },
        el("td", {}, cat[t.id]?.name || "?"),
        el("td.r.num", {}, money(t.spent)),
        el("td.r.num.opt", {}, money(t.had)),
        usedCell(t.spent, t.had),
        hasPrev ? el("td.r.num.opt.faint", {}, money(t.prev)) : null,
        changeCell(t.spent, t.prev)))),
      el("tfoot", {}, el("tr", {}, el("td", {}, "Total"), el("td.r.num", {}, money(sum("spent"))), el("td.r.num.opt", {}, money(sum("had"))),
        usedCell(sum("spent"), sum("had")), hasPrev ? el("td.r.num.opt", {}, money(sum("prev"))) : null, changeCell(sum("spent"), sum("prev"))))));
  };

  // ---- Where it went: every purchase by group as a donut, with each group's categories listed under it.
  // Investments and emergency fund transfers are included (in their own groups), so the donut adds up to
  // the Spent tile; the Invested tile shows the saving part on its own.
  const groups = {};
  for (const t of list) if (t.spent > 0) {
    const g = cat[t.id]?.grp || "Other";
    (groups[g] ||= { total: 0, cats: [] }).total += t.spent;
    groups[g].cats.push({ id: t.id, spent: t.spent });
  }
  const gOrder = groupOrder(groups);
  const gTotal = gOrder.reduce((a, g) => a + groups[g].total, 0);
  const NCOL = 5;   // group colors are .gc0-.gc4 in styles.css, chosen per theme so neighbors stay distinct
  const shareView = () => {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 200 200"); svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Share of spending by group: " + gOrder.map((g) => `${g} ${Math.round(groups[g].total / gTotal * 100)}%`).join(", "));
    const R = 72, C = 2 * Math.PI * R; let off = 0;
    gOrder.forEach((g, i) => {
      const len = gTotal ? (groups[g].total / gTotal) * C : 0, arc = document.createElementNS(SVG_NS, "circle");
      for (const [k, v] of Object.entries({ r: R, cx: 100, cy: 100, fill: "none", class: `gc${i % NCOL}`, "stroke-width": 30,
        "stroke-dasharray": `${Math.max(0, len - (gOrder.length > 1 ? 2 : 0))} ${C}`, "stroke-dashoffset": -off, transform: "rotate(-90 100 100)" })) arc.setAttribute(k, v);
      svg.append(arc); off += len;
    });
    const label = (y, text, cls) => { const t = document.createElementNS(SVG_NS, "text"); t.setAttribute("x", 100); t.setAttribute("y", y);
      t.setAttribute("text-anchor", "middle"); t.setAttribute("class", cls); t.textContent = text; svg.append(t); };
    label(98, money(gTotal), "donut-total"); label(118, "spent", "donut-sub");
    return el("div.share", {}, svg, el("div.share-list", {}, gOrder.map((g, i) => {
      const sub = el("div.share-cats", { hidden: true }, groups[g].cats.sort((a, b) => b.spent - a.spent).map((t) =>
        el("div", {}, el("span", {}, cat[t.id]?.name || "?"), el("span.num", {}, money(t.spent)))));
      return [el("button.share-g", { type: "button", "aria-expanded": "false", onclick: (e) => {
        sub.hidden = !sub.hidden; e.currentTarget.setAttribute("aria-expanded", String(!sub.hidden)); } },
        el("i", { class: `gc${i % NCOL}` }), el("span.share-gn", {}, groupName(g)),
        el("span.num.faint", {}, `${Math.round((groups[g].total / gTotal) * 100)}%`), el("span.num", {}, money(groups[g].total))), sub];
    })));
  };
  const shareCard = gTotal > 0 ? el("div.card.pad", { style: "margin-bottom:14px" },
    el("div.section-title", {}, el("span", {}, "Where it went"), el("span.small.faint", {}, "by group, the same total as Spent")),
    shareView(), el("p.small.faint", { style: "margin:10px 0 0" }, "Tap a group to see its categories.")) : null;

  // ---- Top places: where the purchases happen, by place (what was typed as the description), ranked by money
  // or by how often. Shopping only, like the Most spent tile: savings, investments and fund transfers left out.
  const placesCard = places?.places.length ? el("div.card.pad", { style: "margin-bottom:14px" }) : null;
  // Opens on how often (where most purchases happen); Most spent is a tap away, and the choice is remembered.
  let placeSort = localStorage.getItem("banktab.placesSort") === "spent" ? "spent" : "often", placeAll = false;
  const p_ = p;   // the period on screen (the rows below use p for a place)
  function drawPlaces() {
    const often = placeSort === "often";
    const ps = [...places.places].sort(often ? (a, b) => b.n - a.n || b.spent_cents - a.spent_cents
      : (a, b) => b.spent_cents - a.spent_cents || b.n - a.n);
    const top = Math.max(1, often ? ps[0].n : ps[0].spent_cents);
    const entries = (n) => `${n} ${n === 1 ? "entry" : "entries"}`;
    const row = (p) => {
      const name = cat[p.category_id]?.name || "?";
      const where = p.n === 1 ? name : `${p.category_n === p.n ? "all" : p.category_n} in ${name}`;
      const sub = [often ? money(p.spent_cents) : entries(p.n), where, p.n > 1 ? `usually ${money(p.usual_cents)}` : null].filter(Boolean).join(" · ");
      const share = Math.max(2, Math.round(((often ? p.n : p.spent_cents) / top) * 100));
      return el("a.place", { href: `#/place?d=${encodeURIComponent(p.description)}&by=${kind}&p=${p_}`, title: `Every ${p.description} entry in ${periodLabel(kind, p_)}` },
        el("div.place-top", {}, el("span.place-n", {}, p.description), el("span.num", {}, often ? entries(p.n) : money(p.spent_cents))),
        el("div.place-bar", {}, el("i", { style: `width:${share}%` })),
        el("div.place-sub", {}, sub));
    };
    const pick = (k, label) => el("button.chip", { type: "button", class: placeSort === k ? "on" : null, "aria-pressed": String(placeSort === k),
      onclick: () => { placeSort = k; localStorage.setItem("banktab.placesSort", k); drawPlaces(); } }, label);
    const more = ps.length > 10 ? el("button.btn.sm", { type: "button", style: "margin-top:10px",
      onclick: () => { placeAll = !placeAll; drawPlaces(); } }, placeAll ? "Show the top 10" : `Show all ${ps.length}`) : null;
    placesCard.replaceChildren(
      el("div.places-head", {}, el("div.section-title", { style: "margin:0" }, el("span", {}, "Top places"),
        el("span.small.faint", {}, `${ps.length} ${ps.length === 1 ? "place" : "places"}`)),
        el("div.chips", { role: "group", "aria-label": "Rank places by" }, pick("spent", "Most spent"), pick("often", "Most often"))),
      el("div.places", {}, (placeAll ? ps : ps.slice(0, 10)).map(row)), more,
      el("p.small.faint", { style: "margin:10px 0 0" }, "Grouped by what you typed, so “kings” and “king soops” count as two places. " +
        "Shopping only: bills (like the mortgage), savings, investments and emergency fund transfers aren't counted" +
        (places.unnamed_n ? `, and ${entries(places.unnamed_n)} (${money(places.unnamed_cents)}) have no description to group by` : "") +
        ". Tap a place to see every entry for it."));
  }
  if (placesCard) drawPlaces();

  // ---- The bank over the 12 months shown in the monthly chart.
  const bankPts = (data.bank || []).filter((x) => x.ym >= chartStart && x.ym <= lastDone);
  let bankCard = null;
  if (bankPts.length > 1) {
    const W = 600, Hh = 140, lo = Math.min(0, ...bankPts.map((x) => x.bank)), hi = Math.max(1, ...bankPts.map((x) => x.bank));
    const X = (i) => (i / (bankPts.length - 1)) * W, Y = (v) => 8 + (hi - v) / (hi - lo || 1) * (Hh - 16);
    const line = bankPts.map((x, i) => `${i ? "L" : "M"}${X(i).toFixed(1)},${Y(x.bank).toFixed(1)}`).join("");
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${Hh}`); svg.setAttribute("preserveAspectRatio", "none"); svg.setAttribute("class", "bank-line");
    svg.setAttribute("role", "img"); svg.setAttribute("aria-label", `The bank went from ${money(bankPts[0].bank)} to ${money(bankPts.at(-1).bank)}`);
    const mk = (d, cls) => { const p2 = document.createElementNS(SVG_NS, "path"); p2.setAttribute("d", d); p2.setAttribute("class", cls); svg.append(p2); };
    mk(`${line}L${W},${Hh}L0,${Hh}Z`, "area"); mk(line, "stroke");
    const first = bankPts[0], last = bankPts.at(-1), delta = last.bank - first.bank;
    bankCard = el("div.card.pad", { style: "margin-bottom:14px" },
      el("div.section-title", {}, el("span", {}, "The bank"), el("span.num", {}, money(last.bank))),
      svg,
      el("div.hist-x", {}, bankPts.map((x) => el("span", {}, ymLabel(x.ym, true).split(" ")[0]))),
      el("p.small", { style: "margin:8px 0 0", class: delta >= 0 ? "good-text" : "warn-text" },
        `${delta >= 0 ? "Up" : "Down"} ${money(Math.abs(delta))} since ${ymLabel(first.ym)}`, el("span.faint", {}, ": money saved up across all categories, month by month.")));
  }

  // Need / want / impulse, when entries are tagged.
  const tagged = data.intents.filter((x) => x.intent);
  const untagged = data.intents.find((x) => !x.intent);
  const INTENT = { need: "Need", necessity: "Necessity", want: "Want", impulse: "Impulse" };
  const intentCard = tagged.length ? el("div.card.pad", {},
    el("div.section-title", {}, el("span", {}, "Need / want / impulse")),
    el("div.chips", {}, tagged.map((x) => el("span.chip", {}, `${INTENT[x.intent] || x.intent}: `, el("span.num", {}, money(x.spent)), el("span.faint", {}, ` (${x.n})`)))),
    untagged ? el("p.small.faint", { style: "margin:8px 0 0" }, `${untagged.n} entries (${money(untagged.spent)}) aren't tagged.`) : null) : null;

  const main = list.filter((t) => !isSaved(t.id)), inv = list.filter((t) => isSaved(t.id));
  body.replaceChildren(...[
    stats, chart, bankCard, shareCard, placesCard,
    el("div.group-h", {}, el("span", {}, "By category"), hasPrev ? el("span.small.faint", {}, `${prevName}`) : null),
    main.length ? catTable(main) : el("div.empty", {}, "No spending in this period."),
    inv.length ? [el("div.group-h", {}, el("span", {}, "Invested (part of Spent)")), catTable(inv)] : null,
    el("p.small.faint", {}, "Had is what each category had to spend in this period: its budget plus money moved in or added. " +
      "Used is Spent ÷ Had; red means it spent more than it had. " +
      (hasPrev ? `${prevCol} is the same months of the period before, and Change compares with it. ` : "") +
      "Spent counts purchases only: moving money between categories isn't spending, the old Uncategorized rows aren't counted, " +
      "and Invested is part of Spent, so the two tables add up to it. Tap a month bar or a category to dig in."),
    intentCard,
  ].flat().filter(Boolean));
}

// ------------------------------------------------------------------ settings

// A segmented row that may be wider than a phone (.seg.tabs): it scrolls sideways instead of squeezing labels.
// Fade whichever edge has more options past it, and bring the selected option into view. Call after it is on the page.
function scrollRow(row) {
  const edges = () => {
    row.classList.toggle("more-l", row.scrollLeft > 6);
    row.classList.toggle("more-r", row.scrollLeft + row.clientWidth < row.scrollWidth - 6);
  };
  row.addEventListener("scroll", edges, { passive: true });
  new ResizeObserver(edges).observe(row);
  const open = row.querySelector(".on");
  if (open && row.scrollWidth > row.clientWidth) {
    const x = open.getBoundingClientRect().left - row.getBoundingClientRect().left + row.scrollLeft;
    row.scrollLeft = Math.max(0, x - (row.clientWidth - open.offsetWidth) / 2);
  }
  edges();
}

async function renderSettings(params) {
  await loadState();
  const tab = params.get("tab") || "categories";
  const tabs = el("div.seg.tabs", { style: "margin-bottom:14px;max-width:720px" },
    [["categories", "Categories"], ["bills", "Bills"], ["income", "Income"], ["import", "Import"], ["household", "Household"], ["appearance", "Appearance"], ["account", "Account"]].map(([k, l]) =>
      el("button", { type: "button", class: tab === k ? "on" : null, "aria-current": tab === k ? "page" : null, onclick: () => go(`#/settings?tab=${k}`) }, l)));
  const body = el("div", {});
  $app.replaceChildren(shell("settings", topBar("Settings"), tabs, body));
  scrollRow(tabs);
  if (tab === "categories") await settingsCategories(body);
  else if (tab === "bills") await settingsBills(body);
  else if (tab === "income") await settingsIncome(body);
  else if (tab === "import") await renderImport(body);
  else if (tab === "household") await settingsHousehold(body);
  else if (tab === "appearance") settingsAppearance(body);
  else settingsAccount(body);
}

async function settingsCategories(body) {
  const manage = can("manage");
  const cats = S.categories;
  const save = async (id, patch) => {
    try { await api("PATCH", `/api/categories/${id}`, patch); toast("Saved"); await loadState(); render(); }
    catch (x) { toast(x.message, true); render(); }
  };
  const active = cats.filter((c) => !c.archived), archived = cats.filter((c) => c.archived);
  const row = (c, i, arr) => {
    const budget = el("input.input.num", { value: centsToInput(c.default_budget_cents), inputmode: "decimal", disabled: !manage || !!c.budget_from_bills || !!c.archived, style: "width:110px", "aria-label": `${c.name} monthly budget` });
    budget.addEventListener("change", () => {
      const v = parseMoney(budget.value);
      const undo = () => { budget.value = centsToInput(c.default_budget_cents); };
      if (v === null) { const why = moneyWhy(budget.value, "Enter an amount like 250.00"); undo(); return toast(why, true); }
      if (v < 0) { undo(); return toast("Enter an amount like 250.00", true); }
      if (v > MAX_CENTS) { undo(); return toast(`A budget can be at most ${money(MAX_CENTS)}`, true); }
      if (v === c.default_budget_cents) return;
      // A big budget is usually an extra zero. Say what it would do to Left to assign before saving.
      if (v >= BIG_CENTS) {
        const m = S.summary, now = m.categories.find((x) => x.id === c.id)?.budget ?? c.default_budget_cents;
        const after = m.status === "open" ? m.unassigned - (v - now) : null;
        return confirmBox(`Budget ${money(v)} a month for ${c.name}?`,
          "That's a big monthly budget. Check the zeros and the decimal point." +
            (after === null ? "" : ` Left to assign for ${ymLabel(m.ym)} would go from ${money(m.unassigned)} to ${money(after)}.`),
          "Yes, save it", () => save(c.id, { default_budget_cents: v }), false, undo);
      }
      save(c.id, { default_budget_cents: v });
    });
    const name = el("input.input", { value: c.name, maxlength: 60, disabled: !manage, style: "min-width:130px", "aria-label": "Name" });
    name.addEventListener("change", () => {
      if (!name.value.trim()) { name.value = c.name; return toast("A category needs a name, so it was left as it was", true); }
      save(c.id, { name: name.value });
    });
    const grp = el("select.input", { "aria-label": "Group", disabled: !manage, style: "min-width:120px" }, el("option", { value: "" }, "—"), GROUPS.map((g) => el("option", { value: g }, g)),
      c.grp && !GROUPS.includes(c.grp) ? el("option", { value: c.grp }, c.grp) : null);   // a group from an import keeps showing
    grp.value = c.grp || "";
    grp.addEventListener("change", () => save(c.id, { grp: grp.value || null }));
    const track = el("select.input", { "aria-label": `${c.name}: how Banktab judges it`, style: "min-width:110px", disabled: !manage || !!c.archived },
      TRACKS.map(([v, label]) => el("option", { value: v }, label)));
    track.value = c.track || "spending";
    track.addEventListener("change", () => save(c.id, { track: track.value }));
    const swap = (j) => async (e) => {
      const other = arr[j];
      e.currentTarget.disabled = true;  // a quick double tap would otherwise swap twice
      try {
        await api("PATCH", `/api/categories/${c.id}`, { sort: other.sort });
        await api("PATCH", `/api/categories/${other.id}`, { sort: c.sort === other.sort ? c.sort + (j > i ? 1 : -1) : c.sort });
      } catch (x) { toast(x.message, true); }
      await loadState(); render();
    };
    return el("tr", {},
      el("td.cs-name", { "data-l": "Name" }, name),
      el("td", { "data-l": "Group" }, grp),
      el("td", { "data-l": "Track" }, track),
      el("td.r", { "data-l": "Monthly" }, budget, c.budget_from_bills ? el("div.small.faint.from-bills", {}, "from bills") : null),
      el("td", { "data-l": "Reports" }, el("label.check", { title: "Reports also show this category's spending as invested (it still counts as spent)" },
        el("input", { type: "checkbox", checked: !!c.is_investment, disabled: !manage, onchange: (e) => save(c.id, { is_investment: e.target.checked }) }), "Investment")),
      el("td.cs-acts", {}, manage ? el("div.actions", { style: "flex-wrap:nowrap;gap:4px" },
        c.archived ? null : el("button.icon-btn", { "aria-label": "Move up", disabled: i === 0, onclick: swap(i - 1) }, "↑"),
        c.archived ? null : el("button.icon-btn", { "aria-label": "Move down", disabled: i === arr.length - 1, onclick: swap(i + 1) }, "↓"),
        el("button.btn.sm", { onclick: () => c.archived ? save(c.id, { archived: false }) : confirmBox(`Retire ${c.name}?`, "It stops getting a budget in open and future months. Its history and bank balance stay. You can bring it back later.", "Retire", () => save(c.id, { archived: true })) }, c.archived ? "Restore" : "Retire")) : null));
  };
  const newName = el("input.input", { placeholder: "New category", maxlength: 60, "aria-label": "New category name" });
  const newGrp = el("select.input", { "aria-label": "New category's group" }, GROUPS.map((g) => el("option", { value: g }, g)));
  const newBudget = el("input.input.num", { placeholder: "Monthly budget", inputmode: "decimal", "aria-label": "New category's monthly budget" });
  fill(body,
    manage ? null : roleNote(`Read-only for ${roleName()}: categories and bills are changed by the Owner or a Partner.`),
    assignSummary(),
    el("p.muted", { style: "margin-top:12px" }, "Monthly budgets here are the defaults. Changing one updates every open month and all future months; closed months keep what they had. To change just one month, open the category from the Month screen. Tick “Investment” for categories that are real investments (like a Roth IRA) so Reports also show how much went to investing. It still counts as spent, like everywhere else."),
    el("p.muted", {}, "Track sets how Banktab judges a category: ", el("strong", {}, "Spending"), " is compared with how far through the month you are (on pace, under pace, spending fast). ",
      el("strong", {}, "Bill"), " shows paid, partly paid or not paid yet. ", el("strong", {}, "Saving"), " is for money you're putting aside (trips, emergency fund), so not spending it is the plan. ",
      el("strong", {}, "Paid back"), " is for someone else's money that passes through (a partner's card, a fund a parent sends): spend from it, log their money coming in with Add money, Its Bank turns red while they owe you and gold when they've sent more than you've spent (say, a few months of a phone bill up front). It's never flagged as over or offered a Cover, since they settle it, not your budget."),
    el("div.card.table-wrap", {}, el("table.t.cat-settings", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Name"), el("th", {}, "Group"), el("th", {}, "Track"), el("th.r", {}, "Monthly"), el("th", { title: "Reports also show it as invested; it still counts as spent" }, "Reports"), el("th", {}))),
      el("tbody", {}, active.map(row)))),
    manage ? el("form.card.pad.actions", {
      style: "margin-top:12px;align-items:flex-end",
      onsubmit: async (e) => {
        e.preventDefault();
        const v = parseMoney(newBudget.value || "0");
        if (!newName.value.trim()) return toast("Give the new category a name", true);
        if (v === null) return badMoney(newBudget, "Enter a monthly budget like 250.00, or leave it empty for $0");
        if (v < 0) return toast("Enter a monthly budget like 250.00, or leave it empty for $0", true);
        if (v > MAX_CENTS) return toast(`A budget can be at most ${money(MAX_CENTS)}`, true);
        const add = async () => {
          try { await api("POST", "/api/categories", { name: newName.value, grp: newGrp.value, default_budget_cents: v }); toast(`Added ${newName.value.trim()}`); await loadState(); render(); }
          catch (x) { toast(x.message, true); }
        };
        if (v >= BIG_CENTS) return confirmBox(`Budget ${money(v)} a month for ${newName.value.trim()}?`, "That's a big monthly budget. Check the zeros and the decimal point.", "Yes, add it", add);
        add();
      },
    }, newName, newGrp, newBudget, el("button.btn.primary", { type: "submit" }, "Add category")) : null,
    archived.length ? [el("div.group-h", {}, el("span", {}, "Retired")), el("div.card.table-wrap", {}, el("table.t", {}, el("tbody", {}, archived.map(row))))] : null);
}

async function settingsBills(body) {
  const manage = can("manage");
  const bills = await api("GET", "/api/bills");
  const perMonth = (b) => b.frequency === "monthly" ? b.amount_cents : b.frequency === "quarterly" ? b.amount_cents / 3 : b.amount_cents / 12;
  const billCats = S.categories.filter((c) => c.budget_from_bills);
  const groups = [...billCats.map((c) => [c, bills.filter((b) => b.category_id === c.id)]),
    [null, bills.filter((b) => !billCats.some((c) => c.id === b.category_id))]];
  fill(body, manage ? null : roleNote(`Read-only for ${roleName()}: bills are changed by the Owner or a Partner.`),
    el("p.muted", { style: "margin-top:0" }, "Bills set the budget of the category they belong to: monthly bills as they are, quarterly ÷ 3, yearly ÷ 12. Leftover cents are spread across the year, so twelve months always add up to exactly what the bills cost. Inactive bills stay listed but don't count."));
  for (const [cat, list] of groups) {
    if (!cat && !list.length) continue;
    const total = list.filter((b) => b.active).reduce((a, b) => a + perMonth(b), 0);
    fill(body,
      el("div.group-h", {}, el("span", {}, cat ? cat.name : "Not linked to a category"), el("span.num", {}, money(Math.round(total)) + " / month")),
      el("div.card.table-wrap", {}, el("table.t", {},
        el("thead", {}, el("tr", {}, el("th", {}, "Bill"), el("th.r", {}, "Amount"), el("th.r", {}, "Per month"))),
        el("tbody", {}, list.length ? list.map((b) => el(manage ? "tr.click" : "tr", { onclick: manage ? () => billDialog(b) : null, style: b.active ? null : "opacity:.5" },
          el("td", {}, b.name, el("div.small.faint", {},
            [b.frequency, dueLabel(b), b.renews && `renews ${b.renews}`, b.notes, !b.active && "inactive"].filter(Boolean).join(" · "))),
          el("td.r", {}, moneyEl(b.amount_cents)),
          el("td.r", {}, moneyEl(Math.round(perMonth(b)))))) : el("tr", {}, el("td.faint", { colspan: 3 }, "No bills"))))));
  }
  if (manage) fill(body, el("div.actions", { style: "margin-top:12px" }, el("button.btn.primary", { onclick: () => billDialog() }, "Add bill")));
}

function dueLabel(b) {
  const day = b.due_day ? `the ${ordinal(b.due_day)}` : null;
  if (b.frequency === "monthly") return day ? `due ${day}` : null;
  if (!b.due_month) return "set a due month";
  const mon = MONTH_NAMES[b.due_month - 1].slice(0, 3);
  return b.frequency === "quarterly" ? `due every 3 months from ${mon}${day ? ", " + day : ""}` : `due ${mon}${day ? " " + b.due_day : ""}`;
}

function billDialog(b) {
  const name = el("input.input", { value: b?.name || "", maxlength: 80 });
  const amount = el("input.input.num", { value: b ? centsToInput(b.amount_cents) : "", inputmode: "decimal" });
  const freq = el("select.input", {}, ["monthly", "quarterly", "yearly"].map((f) => el("option", { value: f }, f)));
  freq.value = b?.frequency || "monthly";
  const renews = el("input.input", { value: b?.renews || "", maxlength: 40, placeholder: "e.g. Dec" });
  const dueDay = el("input.input.num", { type: "number", min: 1, max: 31, value: b?.due_day ?? "", placeholder: "e.g. 15", inputmode: "numeric" });
  const dueMonth = el("select.input", {}, el("option", { value: "" }, "—"), MONTH_NAMES.map((n, i) => el("option", { value: i + 1 }, n)));
  dueMonth.value = b?.due_month ?? "";
  const monthLabel = el("label", {}, "Due in");
  const monthField = el("div.field", {}, monthLabel, dueMonth);
  const syncMonth = () => { monthField.hidden = freq.value === "monthly"; monthLabel.textContent = freq.value === "quarterly" ? "One month it's due in" : "Due in"; };
  freq.addEventListener("change", syncMonth); syncMonth();
  const cat = el("select.input", {}, el("option", { value: "" }, "—"), S.categories.filter((c) => !c.archived).map((c) => el("option", { value: c.id }, c.name + (c.budget_from_bills ? " (from bills)" : ""))));
  cat.value = b?.category_id ?? S.categories.find((c) => c.budget_from_bills)?.id ?? "";
  const notes = el("input.input", { value: b?.notes || "", maxlength: 500 });
  const active = el("input", { type: "checkbox", checked: b ? !!b.active : true });
  const close = modal(b ? "Edit bill" : "Add bill", el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      const v = parseMoney(amount.value);
      if (v === null && amount.value.trim()) return badMoney(amount, "Enter a name and amount");
      if (!name.value.trim() || v === null || v < 0) return toast("Enter a name and amount", true);
      const day = dueDay.value ? +dueDay.value : null;
      if (day !== null && !(day >= 1 && day <= 31)) return toast("Due day is 1 to 31", true);
      if (v > MAX_CENTS) return toast(`Amounts can be at most ${money(MAX_CENTS)}`, true);
      const payload = { name: name.value, amount_cents: v, frequency: freq.value, renews: renews.value, category_id: cat.value ? +cat.value : null, notes: notes.value, active: active.checked,
        due_day: day, due_month: freq.value !== "monthly" && dueMonth.value ? +dueMonth.value : null };
      const send = async () => {
        try {
          if (b) await api("PUT", `/api/bills/${b.id}`, payload); else await api("POST", "/api/bills", payload);
          close(); toast("Saved"); render();
        } catch (x) { toast(x.message, true); }
      };
      // A bill's amount can set its category's budget, so an extra zero here changes the budget too.
      if (v >= BIG_CENTS && v !== b?.amount_cents) return confirmBox(`Save ${money(v)} ${freq.value}?`, "That's a big bill. Check the zeros and the decimal point; it can set this category's budget.", "Yes, save it", send);
      send();
    },
  },
    el("div.field", {}, el("label", {}, "Name"), name),
    el("div.row2", {}, el("div.field", {}, el("label", {}, "Amount"), amount), el("div.field", {}, el("label", {}, "Every"), freq)),
    el("div.row2", {}, el("div.field", {}, el("label", {}, "Due day"), dueDay), monthField),
    el("div.row2", {}, el("div.field", {}, el("label", {}, "Renewal note"), renews), el("div.field", {}, el("label", {}, "Category"), cat)),
    el("div.field", {}, el("label", {}, "Notes"), notes),
    el("label.check", {}, active, "Active (counts toward the budget)"),
    el("div.actions", {},
      b ? el("button.btn.danger", { type: "button", onclick: () => confirmBox("Delete this bill?", "Tip: untick Active instead to keep it on the list.", "Delete", async () => { await api("DELETE", `/api/bills/${b.id}`); close(); render(); }, true) }, "Delete") : null,
      el("button.btn", { type: "button", onclick: () => close() }, "Cancel"),
      el("button.btn.primary", { type: "submit" }, "Save"))));
}

async function settingsIncome(body) {
  const manage = can("manage");
  const inc = await api("GET", "/api/income");
  const total = inc.filter((i) => i.active).reduce((a, i) => a + i.amount_cents, 0);
  const row = (i) => {
    const name = el("input.input", { value: i?.name || "", placeholder: "e.g. Paycheck", maxlength: 80, disabled: !manage });
    const amt = el("input.input.num", { value: i ? centsToInput(i.amount_cents) : "", inputmode: "decimal", placeholder: "Monthly", disabled: !manage, style: "width:130px" });
    const saveIt = async () => {
      const v = parseMoney(amt.value);
      if (v === null && amt.value.trim()) { badMoney(amt, ""); return; }
      if (!name.value.trim() || v === null) return;
      try {
        if (i) await api("PUT", `/api/income/${i.id}`, { name: name.value, amount_cents: v, active: true });
        else await api("POST", "/api/income", { name: name.value, amount_cents: v, active: true });
        toast("Saved"); render();
      } catch (x) { toast(x.message, true); }
    };
    if (i) { name.addEventListener("change", saveIt); amt.addEventListener("change", saveIt); }
    name.setAttribute("aria-label", i ? "Income source name" : "New income source name");
    amt.setAttribute("aria-label", i ? `${i.name} per month` : "New income per month");
    return el("tr", {}, el("td.inc-name", { "data-l": "Source" }, name), el("td.r", { "data-l": "Per month" }, amt),
      el("td.inc-act", {}, !manage ? null : i ? el("button.btn.sm.danger", { onclick: () => confirmBox(`Remove ${i.name}?`, "", "Remove", async () => { await api("DELETE", `/api/income/${i.id}`); render(); }, true) }, "Remove")
        : el("button.btn.sm.primary", { onclick: saveIt }, "Add")));
  };
  fill(body,
    manage ? null : roleNote(`Read-only for ${roleName()}: income is changed by the Owner or a Partner.`),
    el("p.muted", { style: "margin-top:0" }, "Monthly take-home income. Settings → Categories subtracts your category budgets from it to show what's left to assign."),
    el("div.card.table-wrap", {}, el("table.t.inc-settings", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Source"), el("th.r", {}, "Per month"), el("th", {}))),
      el("tbody", {}, inc.map(row), manage ? row(null) : null),
      el("tfoot", {}, el("tr", {}, el("td", {}, el("strong", {}, "Total")), el("td.r", {}, moneyEl(total)), el("td", {}))))));
}

// Activity log (Settings → Household, Owners and Partners only). Reads GET /api/activity one page
// at a time and appends older pages with the `before` cursor. Names and summaries are stored
// snapshots of what people typed, so they are added only as text nodes (el() never uses innerHTML).
const ACTIVITY_PAGE = 25;

// An activity stamp (UTC "YYYY-MM-DD HH:MM:SS") as the household sees it: in the household's
// time zone from Settings → Household, or this device's zone when the household follows the
// server clock (the browser isn't told the server's offset, and the intro says so). Formatted
// the way the rest of the app formats dates (en-US).
function activityWhen(at) {
  const d = utcDate(String(at || ""));
  if (Number.isNaN(+d)) return String(at || "");
  const opts = { weekday: "short", month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" };
  try { return new Intl.DateTimeFormat("en-US", { ...opts, timeZone: S?.household?.timezone || undefined }).format(d); }
  catch { return new Intl.DateTimeFormat("en-US", opts).format(d); }
}

function activitySection() {
  const body = el("div");
  const section = el("section.card.pad.act-card", { "aria-labelledby": "activity-title" },
    el("h2.card-title", { id: "activity-title", style: "margin-bottom:6px" }, "Activity log"),
    el("p.small.muted.act-intro", {},
      "Who changed what in this budget, newest first: when it happened, who made the change, and what they did. " +
      "Times are shown in the household's time zone from Settings, or on this device's clock while the household follows the server's time. " +
      "Only the Owner and Partners can see this log. Banktab keeps the newest 10,000 changes for this household and drops older ones. " +
      "Passwords, sign-in codes and card numbers are never stored in it."),
    body);
  let rows = [], nextBefore = null, total = 0, busy = false, loaded = false, focusAfter = null;

  const draw = (error = null, retry = null) => {
    const kids = [];
    if (!loaded && !error) {
      kids.push(el("p.small.muted.act-load", { role: "status", tabindex: "-1" }, "Loading activity…"));
    } else if (loaded && !rows.length) {
      kids.push(el("p.muted.act-empty", { tabindex: "-1" }, "Nothing has changed yet. Changes to your budget show up here, newest first."));
    } else if (rows.length) {
      kids.push(el("ol.act-list", { "aria-label": "Changes, newest first", tabindex: "-1" }, rows.map((r) => el("li.act-row", {},
        el("div.act-sum", {}, r.summary || ""),
        el("div.act-meta", {},
          el("strong.act-who", {}, r.user_name || "Someone"),
          el("span.small.faint", {}, " · "),
          el("time.small.faint", { datetime: `${String(r.at || "").replace(" ", "T")}Z` }, activityWhen(r.at)))))));
      // Only promise more changes when the cursor can reach them: a change recorded while the
      // screen is open raises total_kept above the rows loaded, but the last page has no cursor.
      const shown = rows.length.toLocaleString(), all = total.toLocaleString();
      kids.push(el("div.act-foot", {},
        el("span.small.faint.act-count", {}, nextBefore !== null && rows.length < total ? `Showing ${shown} of ${all} changes`
          : `${shown} change${rows.length === 1 ? "" : "s"}`),
        nextBefore !== null && !error ? el("button.btn.act-more", { type: "button", disabled: busy, onclick: () => fetchPage(nextBefore) },
          busy ? "Loading older changes…" : "Show older changes") : null));
    }
    if (error) {
      kids.push(el("div.banner.warn.act-err", { role: "alert", style: "margin:12px 0 0" },
        el("div.grow", {}, error), el("button.btn.sm", { type: "button", onclick: retry }, "Try again")));
    }
    body.replaceChildren(...kids);
    const want = focusAfter;
    focusAfter = null;
    if (want === "more") (body.querySelector(".act-more") || body.querySelector(".act-list"))?.focus();
    else if (want === "alert") body.querySelector(".act-err button")?.focus();
    else if (want === "status") body.querySelector(".act-load")?.focus();
    else if (want === "result" || want === "list") (body.querySelector(".act-list") || body.querySelector(".act-empty"))?.focus();
  };

  async function fetchPage(before, retry = false) {
    if (busy) return;
    const paging = before !== null;
    busy = true;
    // A retry replaces the focused button with the loading state or the list, so say where
    // keyboard focus should land next instead of letting it fall to the top of the page.
    if (retry) focusAfter = loaded ? "list" : "status";
    draw();
    try {
      const page = await api("GET", `/api/activity?limit=${ACTIVITY_PAGE}` + (paging ? `&before=${encodeURIComponent(before)}` : ""));
      rows = rows.concat(page.items || []);
      nextBefore = page.next_before ?? null;
      total = page.total_kept ?? rows.length;
      loaded = true;
      busy = false;
      if (paging) focusAfter = "more";
      else if (retry) focusAfter = "result";
      draw();
    } catch (x) {
      busy = false;
      if (!S) return;  // session ended: api() is already showing the login screen
      if (paging || retry) focusAfter = "alert";
      draw(x.message || "Couldn't load the activity log.", () => fetchPage(before, true));
    }
  }

  fetchPage(null);
  return section;
}

async function settingsHousehold(body) {
  const h = await api("GET", "/api/household");
  const me = h.me;
  const manage = can("manage"), mayInvite = can("invite"), owner = can("owner");
  const labelOf = Object.fromEntries(h.roles.map((r) => [r.role, r.label]));
  const descOf = Object.fromEntries(h.roles.map((r) => [r.role, r.description]));
  const grants = me.grants || [];
  const name = el("input.input", { value: h.name, maxlength: 60, disabled: !manage, "aria-label": "Household name" });
  name.addEventListener("change", async () => {
    if (!name.value.trim()) return;
    try { await api("PATCH", "/api/household", { name: name.value }); toast("Saved"); await loadState(); render(); } catch (x) { toast(x.message, true); }
  });
  const CURRENCIES = ["USD", "CAD", "EUR", "GBP", "AUD", "NZD", "MXN", "CHF", "SEK", "NOK", "DKK", "PLN", "INR", "BRL", "ZAR", "SGD"];
  const currency = el("select.input", { disabled: !manage, "aria-label": "Currency", style: "max-width:220px" },
    [...new Set([S.household.currency, ...CURRENCIES])].map((c) => el("option", { value: c }, c)));
  currency.value = S.household.currency;
  currency.addEventListener("change", async () => {
    try { await api("PATCH", "/api/household", { currency: currency.value }); toast("Saved"); await loadState(); render(); } catch (x) { toast(x.message, true); }
  });
  // Usual size of the Left to assign buffer; above it, the card nudges you to give the extra a job.
  const buffer = el("input.input.num", { inputmode: "decimal", placeholder: "e.g. 25.00", disabled: !manage, "aria-label": "Buffer",
    style: "max-width:160px", value: S.household.buffer_cents ? centsToInput(S.household.buffer_cents) : "" });
  buffer.addEventListener("change", async () => {
    const v = buffer.value.trim() === "" ? 0 : parseMoney(buffer.value);
    if (v === null) return badMoney(buffer, "Enter an amount like 25.00, or leave it empty");
    if (v < 0) return toast("Enter an amount like 25.00, or leave it empty", true);
    try { await api("PATCH", "/api/household", { buffer_cents: v }); toast(v ? `Buffer set to ${money(v)}` : "Buffer turned off"); await loadState(); }
    catch (x) { toast(x.message, true); }
  });
  // Time zone: decides when a new day and a new month start for the whole household.
  const tz = await api("GET", "/api/timezones").catch(() => ({ zones: [], server: "" }));
  const curZone = S.household.timezone || "", dev = deviceZone();
  const zoneNames = [...new Set([...(curZone ? [curZone] : []), ...tz.zones])].sort();
  const zone = el("select.input", { disabled: !manage, "aria-label": "Time zone", style: "max-width:320px" },
    el("option", { value: "" }, `Server time (${tz.server || S.household.server_timezone || "server"})`),
    zoneNames.map((z) => el("option", { value: z }, z.replace(/_/g, " "))));
  zone.value = curZone;
  const saveZone = async (value) => {
    try {
      await api("PATCH", "/api/household", { timezone: value });
      toast(value ? `Time zone set to ${value.replace(/_/g, " ")}` : "Using the server's time");
      await loadState(); render();
    } catch (x) { toast(x.message, true); zone.value = curZone; }
  };
  zone.addEventListener("change", () => saveZone(zone.value));
  const useDevice = manage && dev && dev !== curZone && tz.zones.includes(dev)
    ? el("button.btn.sm", { type: "button", style: "margin-top:8px", onclick: () => saveZone(dev) }, `Use this device's zone (${dev.replace(/_/g, " ")})`)
    : null;

  // Changing a role: lowering or giving Member/Viewer takes no password; making someone a Partner does.
  const changeRole = async (m, role) => {
    if (role === m.role) return;
    if (role === "partner") {
      stepUpBox({ title: `Make ${m.display_name} a Partner`, okLabel: "Make Partner", onClose: () => render(),
        why: "A Partner can change the budget, invite people and export data, so Banktab asks for your password first.",
        run: async (creds) => {
          await api("PATCH", `/api/household/members/${m.id}`, { role, ...creds }, { stepUp: true });
          toast(`${m.display_name} is now a Partner`); await loadState();
        } });
      return;
    }
    try { await api("PATCH", `/api/household/members/${m.id}`, { role }); toast(`${m.display_name} is now a ${labelOf[role]}`); await loadState(); render(); }
    catch (x) { toast(x.message, true); render(); }
  };
  const removeMember = (m) => confirmBox(`Remove ${m.display_name}?`, "Their login stops working right away. Entries they added stay, still labeled with their name.", "Remove",
    async () => { await api("DELETE", `/api/household/members/${m.id}`); toast("Removed"); await loadState(); render(); }, true);
  // The picker offers only the roles this person may hand out (from the server's grant list).
  const rolePicker = (m) => {
    const sel = el("select.input", { "aria-label": `Role for ${m.display_name}`, style: "max-width:150px", onchange: () => changeRole(m, sel.value) });
    for (const r of grants) sel.append(el("option", { value: r }, labelOf[r]));
    if (!grants.includes(m.role)) sel.prepend(el("option", { value: m.role, disabled: true }, labelOf[m.role] || m.role));
    sel.value = m.role;
    return sel;
  };
  const memberRow = (m) => {
    const editable = m.manageable && grants.length > 0;
    return el("tr", {},
      el("td", { "data-l": "Person" }, m.display_name, m.id === S.user.id ? el("span.faint", {}, " (you)") : null,
        el("div.small.faint", { style: "overflow-wrap:anywhere" }, m.email || "")),
      el("td", { "data-l": "Role" }, editable ? rolePicker(m) : el("strong", {}, labelOf[m.role] || m.role),
        el("div.small.faint", { style: "margin-top:4px;white-space:normal" }, descOf[m.role] || "")),
      el("td.r", { "data-l": "Remove" }, editable ? el("button.btn.sm.danger", { onclick: () => removeMember(m) }, "Remove") : null));
  };

  const backupBtn = can("export") ? el("div.actions", {}, el("button.btn.sm", { type: "button", onclick: () => stepUpBox({
      title: "Download full backup", okLabel: "Download", why: "The backup holds everything in this budget, so Banktab asks for your password first.",
      run: downloadBackup }) }, "Download full backup (.db)"),
    el("span.small.faint", {}, "Everything in this budget as one file. Keep it somewhere safe.")) : null;

  fill(body,
    roleNote([el("strong", {}, `You are the ${me.label}. `), descOf[me.role] || ""]),
    el("div.card.pad.form", { style: "max-width:620px;margin-bottom:14px" },
      el("div.field", {}, el("label", {}, "Household name"), name,
        el("div.small.faint", {}, "Shown in the menu. Everyone in the household shares one budget.")),
      el("div.field", {}, el("label", {}, "Currency"), currency, el("div.small.faint", {}, "How amounts are shown. Changing it doesn't convert anything. Only currencies with two decimal places (like dollars and euros) are offered, because Banktab keeps money in hundredths."),
        NOT_TWO_DECIMALS.has(S.household.currency) ? el("div.banner.warn", { role: "status", style: "margin-top:8px" },
          `${S.household.currency} doesn't use two decimal places, so amounts here may be shown 100 times too small (or too large). Nothing has been changed or deleted. Switch to a two-decimal currency, or ask for ${S.household.currency} support to be added.`) : null),
      el("div.field", {}, el("label", {}, "Time zone"), zone, useDevice,
        el("div.small.faint", {}, `Decides when a new day and a new month start for everyone in this household, so an entry added late on the 31st stays in that month. Today here is ${dateLabel(todayISO())}. Changing it never moves entries you've already added.${manage ? "" : " Only an Owner or a Partner can change it."}`)),
      el("div.field", {}, el("label", {}, "Left to assign buffer (optional)"), buffer,
        el("div.small.faint", {}, "The amount you like to keep unassigned for mistakes. Leave it empty to turn this off. When Left to assign (shown in Settings → Categories) is more than this, it's pointed out there so the extra can be given a job.")),
      !manage ? el("p.small.faint", { style: "margin:0" }, `Your role (${me.label}) can see these settings but can't change them.`) : null,
      backupBtn),
    el("div.group-h", {}, el("span", {}, "People")),
    el("div.card.table-wrap", { style: "max-width:620px" }, el("table.t.roles-table", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Person"), el("th", {}, "Role"), el("th", {}))),
      el("tbody", {}, h.members.map(memberRow)))),
    el("div.card.pad", { style: "max-width:620px;margin-top:12px" },
      el("div.section-title", {}, el("span", {}, "What each role can do")),
      el("dl.role-list", {}, h.roles.map((r) => [el("dt", {}, r.label), el("dd", {}, r.description)]))));

  // The log is a section of the Household tab rather than a tab of its own: it sits next to the
  // roles that can read it, and people without access simply don't see it. Members and Viewers
  // get no section and no request; the server answers 403 for them anyway.
  if (can("log")) fill(body, activitySection());

  // Hand over ownership: Owner only. The Owner becomes a Partner and the chosen person becomes Owner.
  if (owner) {
    const others = h.members.filter((m) => m.id !== S.user.id);
    const pick = el("select.input", { "aria-label": "New Owner", style: "max-width:220px" },
      others.map((m) => el("option", { value: m.id }, `${m.display_name} · ${labelOf[m.role] || m.role}`)));
    fill(body, el("div.group-h", { style: "margin-top:22px" }, el("span", {}, "Ownership")),
      el("div.card.pad.form", { style: "max-width:620px" },
        el("p.small.muted", { style: "margin:0" }, "The Owner can hand over the household, delete it and make people Partners. There is always exactly one Owner; handing it over makes you a Partner."),
        others.length ? el("div.actions", { style: "align-items:center" }, pick, el("button.btn", { type: "button", onclick: () => {
          const who = others.find((m) => String(m.id) === pick.value);
          if (!who) return;
          stepUpBox({ title: "Hand over ownership", okLabel: "Hand over ownership", onClose: () => render(),
            why: `You become a Partner and ${who.display_name} becomes the Owner. Banktab asks for your password first.`,
            run: async (creds) => {
              await api("POST", "/api/household/transfer", { user_id: who.id, ...creds }, { stepUp: true });
              toast(`${who.display_name} is now the Owner`); await loadState();
            } });
        } }, "Hand over ownership…")) : el("p.small.faint", { style: "margin:0" }, "Invite someone first: you can only hand over ownership to another person in the household.")));
  }

  if (mayInvite) {
    const role = el("select.input", { "aria-label": "Their role", style: "max-width:150px" }, grants.map((r) => el("option", { value: r }, labelOf[r])));
    if (grants.includes("member")) role.value = "member";
    const email = el("input.input", { type: "email", placeholder: "Their email (optional)", maxlength: 254, style: "flex:1;min-width:200px" });
    const out = el("div", {});
    fill(body,
      el("div.group-h", {}, el("span", {}, "Invite someone")),
      el("form.card.pad.form", {
        style: "max-width:620px",
        onsubmit: (e) => {
          e.preventDefault();
          // An invite adds a new login to this budget, so it asks for the password (a stolen login
          // cookie alone can't let someone in).
          stepUpBox({ title: "Create invite link", okLabel: "Create link",
            why: "An invite lets someone new into this budget, so Banktab asks for your password first.",
            run: async (creds) => {
              const r = await api("POST", "/api/household/invites", { email: email.value, role: role.value, ...creds }, { stepUp: true });
              const box = el("input.input", { value: r.link, readonly: true, "aria-label": "Invite link" });
              out.replaceChildren(el("div.banner.info", { style: "margin:0;flex-direction:column;align-items:stretch" },
                el("div", {}, r.emailed ? `Sent to ${email.value}. You can also share this link yourself:` : "Send them this link. It works once, for 7 days:"),
                el("div.actions", { style: "flex-wrap:nowrap" }, box,
                  el("button.btn.sm", { type: "button", onclick: async () => { box.select(); try { await navigator.clipboard.writeText(r.link); toast("Copied"); } catch { document.execCommand("copy"); toast("Copied"); } } }, "Copy"))));
              email.value = "";
              loadInvites();
            } });
        },
      },
        el("p.small.muted", { style: "margin:0" }, "They'll make their own login and share this budget with you (for example, a partner)."),
        el("div.actions", {}, role, email, el("button.btn.primary", { type: "submit" }, "Create invite link")), out),
      el("div", { id: "invites" }));
    const loadInvites = async () => {
      const list = (await api("GET", "/api/household")).invites;
      const wrap = body.querySelector("#invites");
      wrap.replaceChildren(...(list.length ? [el("div.group-h", {}, el("span", {}, "Unused invites")),
        el("div.card.table-wrap", { style: "max-width:620px" }, el("table.t", {}, el("tbody", {}, list.map((i) => el("tr", {},
          el("td", {}, i.email || "Link only", el("div.small.faint", {}, `as ${i.role_label} · expires ${i.expires_at.slice(0, 10)}`)),
          el("td.r", {}, el("button.btn.sm", { onclick: async () => { await api("DELETE", `/api/household/invites/${i.id}`); loadInvites(); } }, "Cancel")))))))] : []));
    };
    loadInvites();
  }

  if (owner) {
    const pw = el("input.input", { type: "password", autocomplete: "current-password", placeholder: "Your password", style: "flex:1;min-width:180px" });
    fill(body,
      el("div.group-h", { style: "margin-top:28px" }, el("span", {}, "Danger zone")),
      el("form.card.pad.form.danger-card", {
        style: "max-width:620px",
        onsubmit: (e) => {
          e.preventDefault();
          confirmBox(`Delete ${h.name} for good?`, "This permanently deletes the whole budget (every month, entry, tracker and setting) and every login in the household. Download a CSV first if you might want it. This can't be undone.",
            "Delete everything", async () => {
              await api("POST", "/api/household/delete", { password: pw.value });
              S = null; CONFIG = null; location.hash = "#/login"; renderLogin(); toast("Household deleted");
            }, true);
        },
      },
        el("p.small.muted", { style: "margin:0" }, "Delete this household's budget and all of its logins."),
        el("div.actions", {}, pw, el("button.btn.danger", { type: "submit" }, "Delete household…"))));
  }
}

const THEMES = [["bank", "Bank", "Dark: wood and gold, like an old vault (the default)"],
  ["paper", "Paper", "Light: warm parchment, low glare"],
  ["system", "Match device", "Bank when your phone or computer is in dark mode, Paper when it's light"]];
const ACCENTS = [["teal", "Teal", "#0f766e"], ["blue", "Blue", "#1d4ed8"], ["violet", "Violet", "#6d28d9"], ["rose", "Rose", "#be123c"],
  ["amber", "Amber", "#a14a08"], ["green", "Green", "#137336"], ["graphite", "Graphite", "#334155"], ["gold", "Gold", "#c9971f"]];

function settingsAppearance(body) {
  const save = async (patch) => {
    // The Bank theme comes with gold; any accent can still be picked afterwards.
    if (patch.theme === "bank" && S.user.theme !== "bank" && !patch.accent) patch = { ...patch, accent: "gold" };
    const theme = patch.theme || S.user.theme, accent = patch.accent || S.user.accent, style = patch.style || S.user.style;
    applyTheme(theme, accent, style);  // instant; the server copy makes it follow you to other devices
    try { await api("PATCH", "/api/account", patch); await loadState(); draw(); } catch (x) { toast(x.message, true); }
  };
  const wrap = el("div", {});
  function draw() {
    wrap.replaceChildren(
      el("div.group-h", { style: "margin-top:0" }, el("span", {}, "Theme")),
      el("div.theme-grid", {}, THEMES.map(([k, label, sub]) => el("button.theme-card", {
        type: "button", class: S.user.theme === k ? "on" : null, "aria-pressed": S.user.theme === k, onclick: () => save({ theme: k }),
      },
        el("span.theme-preview", { "data-preview": k }, el("i"), el("b"), el("u")),
        el("span.theme-name", {}, label), el("span.small.faint", {}, sub)))),
      el("div.group-h", {}, el("span", {}, "Window style")),
      el("div.theme-grid", {}, [["sleek", "Sleek + bevels", "Clean dark app with raised edges"], ["stone", "Stone window", "Carved, beveled bank-window frames around tables and tiles"]].map(([k, label, sub]) => {
        const cur = S.user.style || "sleek";
        return el("button.theme-card", { type: "button", class: cur === k ? "on" : null, "aria-pressed": String(cur === k),
          onclick: () => save({ style: k }) },
          el("span.style-preview", { "data-style": k }, el("i"), el("b"), el("u")),
          el("span.theme-name", {}, label), el("span.small.faint", {}, sub));
      })),
      el("p.small.faint", { style: "margin-top:4px" }, "Works with both themes: dark wood on Bank, carved sandstone on Paper."),
      el("div.group-h", {}, el("span", {}, "Accent color")),
      el("div.accent-row", {}, ACCENTS.map(([k, label, hex]) => el("button.accent-dot", {
        type: "button", class: S.user.accent === k ? "on" : null, "aria-pressed": S.user.accent === k, "aria-label": label, title: label,
        style: `--dot:${hex}`, onclick: () => save({ accent: k }),
      }, el("span", {}, label)))),
      el("p.small.faint", {}, "Saved to your account, so it follows you to every device. Each person in the household picks their own."));
  }
  draw();
  fill(body, wrap);
}

function settingsAccount(body) {
  const name = el("input.input", { value: S.user.display_name, maxlength: 60, "aria-label": "Your name" });
  name.addEventListener("change", async () => {
    if (!name.value.trim()) return;
    try { await api("PATCH", "/api/account", { display_name: name.value }); toast("Saved"); await loadState(); } catch (x) { toast(x.message, true); }
  });
  const email = el("input.input", { type: "email", value: S.user.email || "", maxlength: 254, placeholder: "you@example.com", "aria-label": "Email" });
  const saveEmail = el("button.btn.sm", { type: "button", onclick: () => {
    if (email.value.trim() === (S.user.email || "")) return toast("No change");
    const wanted = email.value;
    stepUpBox({ title: "Change email", okLabel: "Change email",
      why: "Your email is how a lost password gets reset, so Banktab asks for your password first." + (S.user.email ? " We'll also tell your current address." : ""),
      run: async (creds) => {
        const r = await api("PATCH", "/api/account", { email: wanted, ...creds }, { stepUp: true });
        toast(r.verify_sent ? `Check ${wanted} for a link to confirm it` : "No change");
      } });
  } }, "Save email");
  const cur = el("input.input", { type: "password", autocomplete: "current-password", "aria-label": "Current password" });
  const nw = el("input.input", { type: "password", autocomplete: "new-password", minlength: 10, "aria-label": "New password" });
  fill(body,
    el("div.card.pad.form", { style: "max-width:520px;margin-bottom:14px" },
      el("div.field", {}, el("label", {}, "Your name"), name, el("div.small.faint", {}, "Shown on entries you add.")),
      el("div.field", {}, el("label", {}, "Email"), el("div.actions", { style: "flex-wrap:nowrap" }, email, saveEmail),
        el("div.small.faint", {}, S.user.email ? "Used to log in and to reset your password." : "Add one so you can reset your password if you forget it. We'll send a link to confirm it.")),
      S.user.username !== S.user.email ? el("div.small.faint", {}, `Username: ${S.user.username}`) : null),
    el("form.card.pad.form", {
      style: "max-width:520px;margin-bottom:14px",
      onsubmit: async (e) => {
        e.preventDefault();
        try { await api("POST", "/api/account/password", { current: cur.value, new: nw.value }); cur.value = nw.value = ""; toast("Password changed. Other devices were signed out."); }
        catch (x) { toast(x.message, true); }
      },
    },
      el("h2.card-title", {}, "Change password"),
      el("div.row2", {}, el("div.field", {}, el("label", {}, "Current"), cur), el("div.field", {}, el("label", {}, "New (10+ characters)"), nw)),
      el("div.actions", {}, el("button.btn.primary", { type: "submit" }, "Change password"))),
    twofaCard(),
    can("export") ? aiCard() : el("div.card.pad.form", { style: "max-width:520px;margin-bottom:14px" },
      el("h2.card-title", {}, "AI connector"), el("p.small.muted", { style: "margin:0" }, `AI keys are made by the Owner or a Partner. Your role (${roleName()}) can't create or revoke them.`)),
    debugCard(),
    el("div.card.pad.form", { style: "max-width:520px" },
      el("div.actions", {},
        can("export") ? el("button.btn", { type: "button", onclick: () => csvExportBox("/api/export.csv") }, "Download all entries (CSV)") : null,
        el("a.btn", { href: "#/privacy" }, "Privacy"),
        el("button.btn", { onclick: async () => { try { const r = await api("POST", "/api/account/logout-others"); toast(r.signed_out ? `Signed out ${r.signed_out} other device${r.signed_out > 1 ? "s" : ""}` : "No other devices were signed in"); } catch (x) { toast(x.message, true); } } }, "Sign out other devices"),
        el("button.btn.danger", { onclick: async () => { forgetDrafts(); await dbg.stop(true); await api("POST", "/api/logout"); S = null; location.hash = "#/login"; } }, "Log out")),
      el("p.small.faint.about", { style: "margin:0" })));
  getConfig().then(() => {
    const about = body.querySelector("p.about");
    if (!about) return;
    about.append(`Banktab ${CONFIG.version || ""} · free software under the `,
      el("a", { href: "https://www.gnu.org/licenses/agpl-3.0.html", target: "_blank", rel: "noopener noreferrer" }, "AGPL-3.0"),
      CONFIG.source ? [" · ", el("a", { href: CONFIG.source, target: "_blank", rel: "noopener noreferrer" }, "Source code")] : "");
  });
}

// ------------------------------------------------------------------ AI connector (settings)
// Read-only keys for AI apps (Claude Code, the Claude desktop app, Codex, Gemini CLI, Open WebUI + Ollama).
// The app talks to Banktab's /mcp; every number comes from Banktab's own maths. See app/ai.py.
const AI_TOOLS = [
  ["Month overview", "Left to assign, bank, and each category's budget, spent, left and bank for a month"],
  ["Search entries", "By words, category, month range, kind or amount, with exact totals; up to 200 at a time"],
  ["Category history", "One category month by month: budget, spent, bank"],
  ["Report", "Any range of months: spent by category and group, saved and invested"],
  ["Budget vs actual", "Average spending against the budget per category, and how often it went over"],
  ["Emergency fund", "The balance, transfers since, and months covered"],
  ["Bills and trackers", "What's due this month, and tracker totals by year"],
];
function aiSetups(url, key) {
  return [
    ["Claude Code", "In a terminal:", `claude mcp add --transport http --scope user banktab ${url} --header "Authorization: Bearer ${key}"`],
    ["Claude desktop app", "Settings → Developer → Edit config. Add this inside \"mcpServers\" (it needs Node.js), save, and restart the app:",
      `"banktab": {\n  "command": "npx",\n  "args": ["-y", "mcp-remote", "${url}", "--header", "Authorization:\${BANKTAB_AUTH}"],\n  "env": { "BANKTAB_AUTH": "Bearer ${key}" }\n}`],
    ["Codex", "Add to ~/.codex/config.toml, and set the environment variable BANKTAB_AI_KEY to the key:",
      `[mcp_servers.banktab]\nurl = "${url}"\nbearer_token_env_var = "BANKTAB_AI_KEY"`],
    ["Gemini CLI", "Add inside \"mcpServers\" in ~/.gemini/settings.json:",
      `"banktab": {\n  "httpUrl": "${url}",\n  "headers": { "Authorization": "Bearer ${key}" }\n}`],
    ["Open WebUI + Ollama", "Admin settings → External tools → add a connection of type MCP (Streamable HTTP), with Bearer auth. Pick a model that's good with tools (8B or larger). Everything stays on your network.",
      `URL:  ${url}\nAuth: Bearer\nKey:  ${key}`],
  ];
}
const copyBtn = (text, label = "Copy") => el("button.btn.sm", { type: "button", onclick: async () => {
  try { await navigator.clipboard.writeText(text); toast("Copied"); } catch { toast("Couldn't copy; select the text instead", true); }
} }, label);

function aiCard() {
  const card = el("div.card.pad.form", { style: "max-width:520px;margin-bottom:14px" }, el("h2.card-title", {}, "AI connector"), el("p.faint.small", {}, "Loading…"));
  api("GET", "/api/ai-keys").then((d) => {
    const head = el("h2.card-title", {}, "AI connector ",
      el("span.pill", { class: d.keys.length ? "open" : null }, d.keys.length ? `${d.keys.length} key${d.keys.length === 1 ? "" : "s"}` : "Off"));
    const what = el("details.ai-what", {}, el("summary", {}, "What the AI can look up"),
      el("ul.ai-tools", {}, AI_TOOLS.map(([n, t]) => el("li", {}, el("b", {}, n), el("span.muted", {}, t)))),
      el("p.small.faint", { style: "margin:6px 0 0" }, "Never: passwords, emails, login details, or anything from another household. Each lookup is listed below the keys."));
    const create = el("button.btn", { type: "button", class: d.keys.length ? null : "primary", onclick: () => aiCreateDialog(d) },
      d.keys.length ? "Create another key" : "Create a key");
    const when = (s) => s ? utcDate(s).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "never";
    const keys = d.keys.map((k) => el("div.dbg-sess", {},
      el("div", {}, el("b", {}, k.name),
        el("div.small.faint", {}, `Made ${utcDate(k.created_at).toLocaleDateString([], { month: "short", day: "numeric" })} · last used ${when(k.last_used_at)} · ${k.week} lookup${k.week === 1 ? "" : "s"} this week`)),
      el("button.btn.sm.danger", { type: "button", onclick: () => confirmBox(`Revoke “${k.name}”?`, "The AI app using it stops getting answers straight away. Its lookups are removed from the list below.", "Revoke",
        async () => { await api("DELETE", `/api/ai-keys/${k.id}`); toast("Revoked"); render(); }, true) }, "Revoke")));
    card.replaceChildren(head,
      el("p.muted", { style: "margin:0" }, "Ask an AI assistant about your budget in plain words, like “Which categories did we go over most this year?” Banktab works out every number with the same maths as the app, and the AI explains it."),
      el("ul.small.muted", { style: "margin:4px 0 0;padding-left:18px" },
        el("li", {}, el("b", {}, "Read-only."), " The AI can look, never add, change or delete anything."),
        el("li", {}, "Works with Claude Code, the Claude desktop app, Codex, Gemini CLI, and Ollama through Open WebUI, on devices that can reach Banktab (home Wi-Fi or Tailscale). Not the Claude phone app or claude.ai, which connect from Anthropic's servers."),
        el("li", {}, el("b", {}, "Where your data goes:"), " with Claude, Codex or Gemini, what the AI looks up is sent to that company to answer you. With Ollama it stays at home."),
        el("li", {}, "Use it on its own: don't give the same AI chat tools that send things elsewhere (email, web posts), so nothing it reads gets passed on.")),
      what, ...(keys.length ? [el("div", {}, keys)] : []),
      d.keys.length < d.max_keys ? el("div.actions", {}, create) : el("p.small.faint", { style: "margin:0" }, `That's the most keys (${d.max_keys}). Revoke one to make another.`));
    if (d.activity.length) {
      const log = el("div.card.pad.form", { style: "max-width:520px;margin-bottom:14px" },
        el("h2.card-title", {}, "What the AI looked up"),
        el("p.small.faint", { style: "margin:0" }, `Every lookup by your keys, newest first, kept ${d.log_days} days.`),
        el("ul.ai-log", {}, d.activity.map((a) => el("li", {},
          el("span.faint.num", {}, when(a.at)),
          el("span", {}, el("b", {}, a.key_name), ` · ${a.tool.replace(/_/g, " ")}`, a.summary ? `: ${a.summary}` : "",
            a.ok ? "" : el("span.warn-text", {}, " (couldn't answer)"))))));
      card.after(log);
    }
  }).catch((x) => card.replaceChildren(el("h2.card-title", {}, "AI connector"), el("p.err", {}, x.message)));
  return card;
}

// A POST (password in the body, never in a URL), then the file is saved like a normal download. The file
// goes from memory to disk through a short-lived blob: link: it is never in a page URL, the debug log
// (this doesn't go through api()) or the service-worker cache (sw.js skips /api/ and anything not a GET).
async function downloadFile(path, body, fallbackName, doneMsg) {
  let r;
  try { r = await fetch(path, { method: "POST", headers: { "X-Budget": "1", "Content-Type": "application/json" }, credentials: "same-origin", body: JSON.stringify(body) }); }
  catch { throw new Error("Couldn't reach Banktab. Check your connection and try again."); }
  if (!r.ok) {
    const d = await r.json().catch(() => null);
    // The login ended while the box was open: same as any other request (back to the login screen).
    if (r.status === 401 && d?.detail === "Please log in") return api("GET", "/api/state");
    throw new Error(d?.detail || `Something went wrong (${r.status})`);
  }
  const blob = await r.blob();
  const name = /filename="?([^";]+)"?/.exec(r.headers.get("content-disposition") || "")?.[1] || fallbackName;
  const url = URL.createObjectURL(blob);
  const a = el("a", { href: url, download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  toast(doneMsg);
}
const downloadBackup = (creds) => downloadFile("/api/household/backup", creds, "banktab-backup.db", "Backup downloaded");

// CSV exports ask for the password too: the file is every entry, with notes and who entered it.
function csvExportBox(path, extra = {}) {
  stepUpBox({ title: "Download CSV", okLabel: "Download",
    why: "The file lists every entry with its notes, so Banktab asks for your password first. It's saved to this device only.",
    run: (creds) => downloadFile(path, { ...extra, ...creds }, "banktab-export.csv", "CSV downloaded") });
}

function aiCreateDialog(d) {
  const name = el("input.input", { maxlength: 60, value: "Claude Code", "aria-label": "Key name", required: true });
  stepUpBox({ title: "New AI key", okLabel: "Create key", onClose: () => render(),
    why: "An AI key can read your whole budget until you revoke it, so Banktab asks for your password first.",
    lead: el("div", { style: "display:grid;gap:10px" },
      el("p.muted", { style: "margin:0" }, "Name it after where you'll use it, so you know which to revoke later."),
      el("div.field", {}, el("label", {}, "Name"), name)),
    run: async (creds) => {
      if (!name.value.trim()) throw new Error("Give the key a name, like the app you'll use it in.");
      const k = await api("POST", "/api/ai-keys", { name: name.value, ...creds }, { stepUp: true });
      return { show: (body, close) => showKey(k, body, close) };
    } });
  name.select();

  function showKey(k, body, close) {
    const setups = aiSetups(k.url, k.key);
    const pane = el("div", {});
    const tabs = el("div.seg.ai-tabs", {}, setups.map(([label], i) => el("button", { type: "button", class: i ? null : "on", onclick: (e) => pick(i, e.currentTarget) }, label)));
    function pick(i, btn) {
      tabs.querySelectorAll("button").forEach((b) => b.classList.toggle("on", b === btn));
      const [, how, code] = setups[i];
      pane.replaceChildren(el("p.small.muted", { style: "margin:6px 0 4px" }, how), el("pre.ai-pre", {}, code), el("div.actions", {}, copyBtn(code, "Copy setup")));
    }
    body.replaceChildren(el("div.form.ai-form", {},
      el("p.muted", { style: "margin:0" }, `Key for ${k.name}. Copy it now: it won't be shown again. If it's lost, revoke it and make a new one.`),
      el("code.ai-key", { "data-secret": "1" }, k.key),
      el("div.actions", {}, copyBtn(k.key, "Copy key")),
      el("p.small.warn-text", { style: "margin:0" }, "Treat it like a password: anyone with it on your network can read your budget. Keep it out of shared files and chats."),
      el("p.small.muted", { style: "margin:4px 0 0" }, "Then add Banktab to your AI app:"),
      tabs, pane,
      el("div.actions", {}, el("button.btn.primary", { type: "button", onclick: () => close() }, "Done"))));
    pick(0, tabs.querySelector("button"));
  }
}

// ------------------------------------------------------------------ two-step login (settings)

function twofaCard() {
  const card = el("div.card.pad.form", { style: "max-width:520px;margin-bottom:14px" }, el("h2.card-title", {}, "Two-step login"), el("p.faint.small", {}, "Loading…"));
  api("GET", "/api/account/2fa").then((st) => {
    const why = el("p.muted", { style: "margin:0" }, "After your password, Banktab also asks for a 6-digit code from an authenticator app on your phone (Google Authenticator, Microsoft Authenticator, Proton Pass, 1Password and others), so a leaked password alone isn't enough.");
    if (!st.on) {
      card.replaceChildren(el("h2.card-title", {}, "Two-step login"), why,
        el("div.actions", {}, el("button.btn.primary", { type: "button", onclick: twofaSetupDialog }, "Turn on")));
      return;
    }
    card.replaceChildren(el("h2.card-title", {}, "Two-step login ", el("span.pill.open", {}, "On")),
      el("p.muted", { style: "margin:0" }, `On since ${dateLabel(st.since.slice(0, 10))}. `,
        el("span", { class: st.recovery_left < 3 ? "warn-text" : null }, `${st.recovery_left} recovery code${st.recovery_left === 1 ? "" : "s"} left.`)),
      el("div.actions", {},
        el("button.btn", { type: "button", onclick: () => twofaConfirmDialog("new") }, "New recovery codes"),
        el("button.btn.danger", { type: "button", onclick: () => twofaConfirmDialog("off") }, "Turn off")));
  }).catch((x) => card.replaceChildren(el("p.err", {}, x.message)));
  return card;
}

function twofaSetupDialog() {
  const pw = el("input.input", { type: "password", autocomplete: "current-password", required: true });
  const body = el("div", {});
  const close = modal("Turn on two-step login", body);
  // Step 1: password
  fill(body, el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      let r;
      try { r = await api("POST", "/api/account/2fa/start", { password: pw.value }); } catch (x) { return toast(x.message, true); }
      scanStep(r);
    },
  }, el("p.muted", { style: "margin:0" }, "Enter your password to start."),
    el("div.field", {}, el("label", {}, "Password"), pw),
    el("div.actions", {}, el("button.btn", { type: "button", onclick: () => close() }, "Cancel"), el("button.btn.primary", { type: "submit" }, "Next"))));
  pw.focus();

  // Step 2: scan and confirm
  function scanStep(r) {
    const code = el("input.input.num", { autocomplete: "one-time-code", inputmode: "numeric", maxlength: 8, placeholder: "123456", required: true });
    const key = r.secret.match(/.{1,4}/g).join(" ");
    body.replaceChildren(el("form.form", {
      onsubmit: async (e) => {
        e.preventDefault();
        let out;
        try { out = await api("POST", "/api/account/2fa/enable", { code: code.value }); } catch (x) { code.select(); return toast(x.message, true); }
        S.user.twofa = true;   // so the next "password again" box asks for a code too, without a reload
        showCodes(out.recovery_codes, "Two-step login is on");
      },
    },
      el("p.muted", { style: "margin:0" }, "1. In your authenticator app, add an account and scan this code."),
      el("div.qr", {}, el("img", { src: r.qr, alt: "QR code for your authenticator app", width: 200, height: 200 })),
      el("p.small.faint", { style: "margin:0" }, "Can't scan? Choose “enter a setup key” and type: ", el("code.key", {}, key)),
      el("p.muted", { style: "margin:0" }, "2. Type the 6-digit code the app shows for Banktab."),
      el("div.field", {}, el("label", {}, "Code"), code),
      el("div.actions", {}, el("button.btn", { type: "button", onclick: () => close() }, "Cancel"), el("button.btn.primary", { type: "submit" }, "Turn on"))));
    code.focus();
  }

  function showCodes(codes, title) { close(); recoveryCodesDialog(codes, title); }
}

function recoveryCodesDialog(codes, title) {
  const text = `Banktab recovery codes (each works once)\n\n${codes.join("\n")}\n`;
  const close = modal(title, el("div.form", {},
    el("p.muted", { style: "margin:0" }, "Save these recovery codes somewhere safe, like your password manager. If you lose your phone, each one lets you log in once. They won't be shown again."),
    el("ol.codes", {}, codes.map((c) => el("li", {}, el("code", {}, c)))),
    el("div.actions", {},
      el("button.btn", { type: "button", onclick: async () => { try { await navigator.clipboard.writeText(text); toast("Copied"); } catch { toast("Couldn't copy; select them instead", true); } } }, "Copy"),
      el("button.btn", { type: "button", onclick: () => {
        const a = el("a", { href: URL.createObjectURL(new Blob([text], { type: "text/plain" })), download: "banktab-recovery-codes.txt" });
        document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      } }, "Download"),
      el("button.btn.primary", { type: "button", onclick: () => close() }, "I saved them"))), { onClose: () => render() });
}

function twofaConfirmDialog(what) {
  const pw = el("input.input", { type: "password", autocomplete: "current-password", required: true });
  const code = el("input.input", { autocomplete: "one-time-code", autocapitalize: "none", maxlength: 40, required: true, placeholder: "123456" });
  const off = what === "off";
  const close = modal(off ? "Turn off two-step login?" : "Make new recovery codes", el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      try {
        if (off) { await api("POST", "/api/account/2fa/disable", { password: pw.value, code: code.value }); S.user.twofa = false; close(); toast("Two-step login is off"); render(); }
        else { const r = await api("POST", "/api/account/2fa/recovery-codes", { password: pw.value, code: code.value }); close(); recoveryCodesDialog(r.recovery_codes, "New recovery codes"); }
      } catch (x) { toast(x.message, true); }
    },
  },
    el("p.muted", { style: "margin:0" }, off ? "Logging in will only need your password again." : "Your old recovery codes stop working."),
    el("div.field", {}, el("label", {}, "Password"), pw),
    el("div.field", {}, el("label", {}, "Code from your app (or a recovery code)"), code),
    el("div.actions", {}, el("button.btn", { type: "button", onclick: () => close() }, "Cancel"),
      el("button.btn" + (off ? ".danger" : ".primary"), { type: "submit" }, off ? "Turn off" : "Make new codes"))));
  pw.focus();
}

// ------------------------------------------------------------------ bank CSV import
// Everything up to "Add" happens in the browser: the file is read and matched here and only the
// rows you tick are sent to the server.

// Most banks use commas; some exports (European ones especially) use semicolons or tabs instead.
function parseCSV(text) {
  const rows = []; let row = [], cell = "", q = false;
  text = text.replace(/^﻿/, "");
  const first = text.split(/\r?\n/, 1)[0];
  const sep = first.includes(",") ? "," : first.includes(";") ? ";" : first.includes("\t") ? "\t" : ",";
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (q) {
      if (ch === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (ch === '"') q = false;
      else cell += ch;
    } else if (ch === '"') q = true;
    else if (ch === sep) { row.push(cell); cell = ""; }
    else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(cell); cell = "";
      if (row.some((c) => c.trim() !== "")) rows.push(row);
      row = [];
    } else cell += ch;
  }
  row.push(cell);
  if (row.some((c) => c.trim() !== "")) rows.push(row);
  return rows;
}

// "2026-12-05", "12/05/2026", "12/5/26", each optionally followed by a time ("12/05/2026 10:15").
// Only real calendar dates count: "13/45/2026" or "02/30/2026" give null, and the row is reported as skipped.
function parseDateLoose(s) {
  s = (s || "").trim();
  let y, mo, d, m = s.match(/^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T].*)?$/);
  if (m) [y, mo, d] = [+m[1], +m[2], +m[3]];
  else if ((m = s.match(/^(\d{1,2})[/-](\d{1,2})[/-](\d{2}|\d{4})(?:[ T].*)?$/))) [mo, d, y] = [+m[1], +m[2], m[3].length === 2 ? 2000 + +m[3] : +m[3]];
  else return null;
  const real = new Date(Date.UTC(y, mo - 1, d));
  if (y < 2000 || y > 2100 || real.getUTCMonth() !== mo - 1 || real.getUTCDate() !== d) return null;
  return `${y}-${String(mo).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

// A bank file's amount cell: "1,234.56", "-12.00", "(12.00)", "12.00-", "$5". It uses the same strict rule as
// typing (money.js). Returns cents, null for an empty cell, or { error } for one it can't read, so the preview
// can mark that row as an error instead of importing a guess ("12abc" is NOT $12, "4,50" is NOT $450).
function moneyLoose(s) {
  s = String(s ?? "").trim();
  if (!s) return null;
  let neg = false;
  const paren = /^\((.*)\)$/.exec(s);
  if (paren) { neg = true; s = paren[1].trim(); }
  else if (/[0-9.]-$/.test(s)) { neg = true; s = s.slice(0, -1).trim(); }   // trailing minus, "12.00-"
  const r = parseMoneyEx(s, moneySymbols);
  if (r.error) return { error: r.error };
  return neg ? (r.cents && -Math.abs(r.cents)) || 0 : r.cents;
}

async function renderImport(body) {
  if (!can("spend")) {
    fill(body, roleNote(`Your role (${roleName()}) can see the budget but can't import entries. Ask the household Owner.`));
    return;
  }
  const file = el("input", { type: "file", accept: ".csv,text/csv", "aria-label": "Bank CSV file" });
  const area = el("div", {});
  fill(body,
    el("p.muted", { style: "margin-top:0;max-width:680px" },
      "Download recent transactions from your bank's website as a CSV file (US Bank, Capital One and most others offer this), then pick it here. ",
      "You'll review every row before anything is added, and rows that look already logged are left unticked."),
    el("div.card.pad", { style: "max-width:680px;margin-bottom:14px" }, file),
    area);
  file.addEventListener("change", () => startStatement(area, file));
}

// A bank's column choices are remembered per header row, so next week's file from the same bank
// goes straight to the review. "Change columns" brings the step back.
const csvMapKey = (head) => "banktab.csvmap." + head.map((h) => h.trim().toLowerCase()).join("|");
function loadCsvMap(head) {
  try {
    const m = JSON.parse(localStorage.getItem(csvMapKey(head)) || "null");
    return m && ["neg", "pos", "split"].includes(m.mode) && [m.date, m.desc, m.amt, m.debit, m.credit].every((i) => Number.isInteger(i) && i >= -1 && i < head.length) ? m : null;
  } catch { return null; }
}
function saveCsvMap(head, m) { try { localStorage.setItem(csvMapKey(head), JSON.stringify(m)); } catch { /* fine */ } }
function rowsFromCsv(rows, m) {
  const out = [], skipped = [];
  for (const r of rows.slice(1)) {
    const date = parseDateLoose(r[m.date]);
    let cents, bad = null;
    if (m.mode === "split") {
      const d = moneyLoose(r[m.debit]), c = moneyLoose(r[m.credit]);
      bad = d?.error ? [r[m.debit], d.error] : c?.error ? [r[m.credit], c.error] : null;
      cents = bad ? null : d ? Math.abs(d) : c ? -Math.abs(c) : null;
    } else {
      const a = moneyLoose(r[m.amt]);
      bad = a?.error ? [r[m.amt], a.error] : null;
      cents = bad || a === null ? null : m.mode === "neg" ? -a : a;
    }
    if (!date || !cents || Math.abs(cents) > MAX_CENTS) {
      skipped.push(`${(r[m.desc] || "").trim() || "(no description)"}: ${!date ? `date “${(r[m.date] || "").trim() || "blank"}” isn't a real date` : bad ? `amount “${String(bad[0]).trim().slice(0, 30)}” not imported. ${bad[1]}` : !cents ? "no amount" : "amount is far too large to be real"}`);
      continue;
    }
    out.push({ date, description: (r[m.desc] || "").trim().slice(0, 200), amount_cents: cents });
  }
  return { out, skipped };
}
const MAX_IMPORT = 5000;
const tooManyRows = (n) => n > MAX_IMPORT && (toast(`That file has ${n.toLocaleString()} transactions. Banktab checks up to ${MAX_IMPORT.toLocaleString()} at a time, so download a shorter date range.`, true), true);
async function startStatement(area, file) {
  const f = file.files[0];
  if (!f) return;
  if (f.size > 2_000_000) return toast("That file is too big (2 MB max)", true);
  const rows = parseCSV(await f.text());
  if (rows.length < 2) return toast("That file doesn't look like a CSV with transactions", true);
  const saved = loadCsvMap(rows[0]);
  if (saved) {
    const { out, skipped } = rowsFromCsv(rows, saved);
    if (out.length) {
      if (tooManyRows(out.length)) return;
      try { return await importReview(area, out, skipped, { remap: () => importMapping(area, rows), fromSaved: true }); } catch (x) { return toast(x.message, true); }
    }
  }
  importMapping(area, rows);
}

function importMapping(area, rows) {
  const head = rows[0].map((h) => h.trim());
  const find = (...res) => { for (const re of res) { const i = head.findIndex((h) => re.test(h)); if (i >= 0) return i; } return -1; };
  const sel = (idx, allowNone) => {
    const s = el("select.input", {}, allowNone ? el("option", { value: "-1" }, "—") : null, head.map((h, i) => el("option", { value: i }, h || `Column ${i + 1}`)));
    s.value = String(idx); return s;
  };
  const saved = loadCsvMap(rows[0]);
  const dateCol = sel(saved ? saved.date : Math.max(0, find(/^transaction date$/i, /^date$/i, /date/i)));
  const descCol = sel(saved ? saved.desc : Math.max(0, find(/^description$/i, /^name$/i, /payee|merchant|description|transaction/i, /memo/i)));
  const debitIdx = find(/^debit$/i, /withdraw/i), creditIdx = find(/^credit$/i, /deposit/i), amtIdx = find(/^amount$/i, /amount/i);
  const mode = el("select.input", {},
    el("option", { value: "neg" }, "One amount column: negative = spending (US Bank)"),
    el("option", { value: "pos" }, "One amount column: positive = spending"),
    el("option", { value: "split" }, "Separate debit and credit columns (Capital One)"));
  mode.value = saved ? saved.mode : debitIdx >= 0 && creditIdx >= 0 ? "split" : "neg";
  const amtCol = sel(saved ? Math.max(0, saved.amt) : Math.max(0, amtIdx)), debitCol = sel(saved ? saved.debit : debitIdx, true), creditCol = sel(saved ? saved.credit : creditIdx, true);
  const amtField = el("div.field", {}, el("label", {}, "Amount column"), amtCol);
  const splitFields = el("div.row2", {}, el("div.field", {}, el("label", {}, "Debit (spending)"), debitCol), el("div.field", {}, el("label", {}, "Credit (money in)"), creditCol));
  const showMode = () => { amtField.classList.toggle("hidden", mode.value === "split"); splitFields.classList.toggle("hidden", mode.value !== "split"); };
  mode.addEventListener("change", showMode); showMode();

  area.replaceChildren(el("div.card.pad.form", { style: "max-width:680px;margin-bottom:14px" },
    el("h2.card-title", {}, `Found ${rows.length - 1} rows. Which columns are which?`),
    el("p.small.faint", { style: "margin:0" }, "Banktab remembers this for files from the same bank, so next time it goes straight to the review."),
    el("div.row2", {}, el("div.field", {}, el("label", {}, "Date"), dateCol), el("div.field", {}, el("label", {}, "Description"), descCol)),
    el("div.field", {}, el("label", {}, "Amounts"), mode), amtField, splitFields,
    el("div.actions", {}, el("button.btn.primary", {
      onclick: async () => {
        const m = { date: +dateCol.value, desc: +descCol.value, mode: mode.value, amt: +amtCol.value, debit: +debitCol.value, credit: +creditCol.value };
        const { out, skipped } = rowsFromCsv(rows, m);
        if (!out.length) return toast("No rows with a date and amount. Check the columns.", true);
        if (tooManyRows(out.length)) return;
        saveCsvMap(rows[0], m);
        try { await importReview(area, out, skipped, { remap: () => importMapping(area, rows) }); } catch (x) { toast(x.message, true); }
      },
    }, "Next: review rows"))));
}

async function importReview(area, rows, skipped = [], { remap, fromSaved = false } = {}) {
  const commitKey = newKey();
  rows.sort((a, b) => b.date.localeCompare(a.date));
  const [checks, sugg] = await Promise.all([api("POST", "/api/import/check", { rows }), getSuggestions()]);
  const opens = openMonths();
  const cats = S.categories.filter((c) => !c.archived);
  // Guess a category: an earlier entry whose description appears in the bank's text (e.g. "costco" in "COSTCO WHSE #0123").
  const guesses = sugg.filter((s) => s.description.length >= 3).map((s) => ({ ...s, k: s.description.toLowerCase() }));
  // The most specific name wins: "COSTCO GAS #1030" is your "costco gas" (Gas), not "costco" (Food).
  // From the start of a word, so "gas" doesn't match "VEGAS" but your "mc liq" matches "MC LIQUOR";
  // also without spaces, so "circle k" matches "CIRCLEK #2740".
  const startsWord = (text, k) => { for (let i = text.indexOf(k); i >= 0; i = text.indexOf(k, i + 1))
    if (i === 0 || !/[a-z0-9]/.test(text[i - 1])) return true; return false; };
  const wordIn = (text, k) => startsWord(text, k) || (k.includes(" ") && startsWord(text, k.replace(/ /g, "")));
  const known = (desc) => {
    const d = desc.toLowerCase();
    return guesses.find((s) => s.k === d) ||
      guesses.filter((s) => wordIn(d, s.k)).reduce((best, s) => (!best || s.k.length > best.k.length ? s : best), null);
  };
  // Card payments and transfers move money you've already budgeted; adding them would double-count.
  const PAYMENT = /\b(autopay|payment|pymt|thank you|transfer|xfer|online pmt|epay)\b/i;
  // Paychecks are already counted as income (Settings → Income); adding one to a category would count it twice.
  const PAY = /\b(payroll|direct dep(osit)?|dir dep|salary|paycheck)\b/i;
  const items = rows.map((r, i) => {
    const dup = checks[i].duplicate_of, near = checks[i].near, twin = checks[i].twin;
    const pay = r.amount_cents < 0 && PAY.test(r.description);
    const payment = !pay && PAYMENT.test(r.description);
    const ym = opens.includes(r.date.slice(0, 7)) ? r.date.slice(0, 7) : latestOpen();
    const on = el("input", { type: "checkbox", checked: !dup && !payment && !pay && !near, "aria-label": "Add this row" });
    // Saved under your own name for the store ("costco"), like the rest of your entries; the bank's text shows under it.
    const hit = known(r.description);
    const desc = el("input.input", { value: hit ? hit.description : r.description, maxlength: 200, "aria-label": "Description" });
    const cat = el("select.input", { "aria-label": "Category" }, el("option", { value: "" }, "Pick…"), cats.map((c) => el("option", { value: c.id }, c.name)));
    cat.value = hit && sugCat(hit) != null ? String(sugCat(hit)) : "";
    const month = el("select.input", { "aria-label": "Counts toward" }, opens.map((m) => el("option", { value: m }, ymLabel(m, true))));
    month.value = ym;
    const row = el("div.imp-row", { class: dup || payment || pay ? "dup" : null }, on,
      el("div.imp-main", {}, desc,
        el("div.small.faint", {}, dateLabel(r.date), hit && hit.description !== r.description ? ` · bank: ${r.description}` : null,
          dup ? el("span.warn-text", {}, ` · looks already logged: “${dup.description || "(no description)"}”${dup.category ? " in " + dup.category : ""}` +
            (dup.split_count ? `, one of ${dup.split_count} charges that add up to ${money(dup.split_total)}` : "") +
            (dup.ym !== r.date.slice(0, 7) ? ` (counted in ${ymLabel(dup.ym, true)})` : "")) : null,
          near ? el("span.warn-text", {}, ` · close to “${near.description || "(no description)"}” ${money(Math.abs(near.amount_cents))}${near.category ? " in " + near.category : ""}. A typo? `,
            el("a", { href: `#/edit/${near.id}` }, "Fix that entry"), " instead of adding this, or tick it if it's a second purchase.") : null,
          twin ? el("span.warn-text", {}, ` · Same amount as the ${dateLabel(twin.linked_date)} charge, but Banktab only has ${twin.count === 1 ? "one" : twin.count} ` +
            `${money(Math.abs(twin.amount_cents))} “${twin.description || "(no description)"}”. Bought it twice? Then add this one.`) : null,
          payment && !dup ? el("span.warn-text", {}, " · looks like a card payment or transfer") : null,
          pay && !dup ? el("span.warn-text", {}, " · looks like your pay, which is already counted as income") : null,
          ym !== r.date.slice(0, 7) ? el("span", {}, ` · ${ymLabel(r.date.slice(0, 7), true)} is closed, so it goes in the month picked here`) : null)),
      el("div.imp-amt.num", { class: r.amount_cents < 0 ? "pos" : null }, (r.amount_cents < 0 ? "+" : "") + money(Math.abs(r.amount_cents))),
      cat, month);
    return { r, on, desc, cat, month, row, group: dup ? "dup" : payment || pay ? "skip" : "new" };
  });
  // The other direction: entries logged in Banktab inside the statement's dates that no row matched.
  const dates = rows.map((r) => r.date).sort();
  const matched = checks.map((c) => c.duplicate_of?.id).filter(Boolean);
  const notOnStatement = await api("POST", "/api/import/unmatched", { start: dates[0], end: dates[dates.length - 1], matched_ids: matched }).catch(() => []);
  const count = el("strong", {});
  const upd = () => { count.textContent = String(items.filter((x) => x.on.checked).length); };
  const of = (g) => items.filter((x) => x.group === g);
  const fresh = of("new"), dups = of("dup"), skips = of("skip");
  const fold = (title, list, note) => list.length ? el("details.card.imp-fold", {},
    el("summary", {}, title), note ? el("p.small.faint", { style: "margin:0;padding:0 14px 8px" }, note) : null,
    el("div.imp-list", { onchange: upd }, list.map((x) => x.row))) : null;
  area.replaceChildren(...[
    el("div.section-h", {}, el("h2", {}, `Statement ${dateLabel(dates[0])} – ${dateLabel(dates[dates.length - 1])}`),
      el("span.muted", {}, count, " ticked to add")),
    remap ? el("p.small.faint", { style: "margin-top:0" }, fromSaved ? "Columns as last time for this bank. " : "Columns saved for this bank, so next time this step is skipped. ",
      el("button.link-btn", { type: "button", onclick: remap }, "Change columns")) : null,
    skipped.length ? el("details.card.pad.imp-skipped", { style: "margin-bottom:10px" },
      el("summary", {}, `${skipped.length} row${skipped.length > 1 ? "s" : ""} from the file won't be imported (no real date, no amount, or an amount that can't be read exactly)`),
      el("ul.small", { style: "margin:8px 0 0" }, skipped.map((t) => el("li", {}, t)))) : null,
    el("h3.imp-h", {}, `Not logged yet (${fresh.length})`),
    fresh.length ? el("div.card.imp-list", { onchange: upd }, fresh.map((x) => x.row))
      : el("div.card.pad.muted", {}, "Everything on this statement is already in Banktab."),
    el("p.small.faint", {}, "Amounts with + are money coming in (refunds). Pick a category for each, untick anything you don't want, then add them."),
    el("div.actions", { style: "margin:4px 0 18px" }, el("button.btn.primary", {
      onclick: async (e) => {
        const chosen = items.filter((x) => x.on.checked);
        const missing = chosen.filter((x) => !x.cat.value);
        if (missing.length) { missing[0].cat.focus(); return toast(`Pick a category for ${missing.length} row${missing.length > 1 ? "s" : ""}`, true); }
        e.target.disabled = true;
        try {
          const r = await api("POST", "/api/import/commit", { rows: chosen.map((x) => ({
            date: x.r.date, description: x.desc.value, amount_cents: x.r.amount_cents, category_id: +x.cat.value, ym: x.month.value })) }, { once: commitKey });
          suggestionCache = null; frequentCache = null;
          toast(`Added ${r.added} entries`);
          go(`#/month/${latestOpen()}`);
        } catch (x) { toast(x.message, true); e.target.disabled = false; }
      },
    }, "Add ticked rows")),
    fold(`Already logged (${dups.length})`, dups, "Matched to an entry with the same amount within 4 days (or, for entries with only a month, that month or the next/previous one when the purchase was near the edge). Stores that split one order into several charges, like Amazon, match an entry for the total. Tick one only if it really is a second purchase."),
    fold(`Card payments, transfers and pay (${skips.length})`, skips, "Left out so nothing is counted twice: card payments move money that's already budgeted, and pay is already your income."),
    notOnStatement.length ? el("details.card.imp-fold", {},
      el("summary", {}, `In Banktab but not on this statement (${notOnStatement.length})`),
      el("p.small.faint", { style: "margin:0;padding:0 14px 8px" }, "Logged with a date in this statement's range, but no row matched. Fine if it was cash or another card; otherwise check for a typo in the amount or an entry logged twice."),
      el("div", {}, notOnStatement.map((t) => el("a.imp-row.imp-link", { href: `#/edit/${t.id}` },
        el("div.imp-main", {}, el("div", {}, t.description || "(no description)"), el("div.small.faint", {}, `${dateLabel(t.date)} · ${t.category || ""}`)),
        el("div.imp-amt.num", { class: t.amount_cents < 0 ? "pos" : null }, (t.amount_cents < 0 ? "+" : "") + money(Math.abs(t.amount_cents))))))) : null,
  ].filter(Boolean));  // replaceChildren would print an empty section as the word "null"
  upd();
}

// "Check a statement": the weekly routine of putting the card statement next to the budget.
async function renderStatement() {
  await loadState();
  if (!can("spend")) {
    $app.replaceChildren(shell("month", topBar("Check a statement", "#/month"), roleNote(readOnlyWhy())));
    return;
  }
  const file = el("input", { type: "file", accept: ".csv,text/csv", "aria-label": "Statement CSV file" });
  const area = el("div", {});
  file.addEventListener("change", () => startStatement(area, file));
  $app.replaceChildren(shell("month", topBar("Check a statement", "#/month"),
    el("p.muted", { style: "margin-top:0;max-width:680px" },
      "Download your card or bank activity as a CSV (Capital One, US Bank and most banks offer it) and pick it here. ",
      "Banktab shows what's on the statement but not logged yet, ready to add, and anything logged that isn't on it. Nothing is added until you say so. ",
      "Orders split into several charges (Amazon often does) match your one entry for the total, and a charge that looks like a typo of an entry points you to it."),
    el("div.card.pad", { style: "max-width:680px;margin-bottom:14px" }, file),
    area));
}

// ------------------------------------------------------------------ net worth + vaults
// Vaults are what the household owns or owes outside the budget. The Bank is never in net worth: it's this
// month's zero-sum plan (money that already has a job); money counts here once it lands in a vault.

const signedMoney = (c) => (c > 0 ? "+" : c < 0 ? "−" : "") + money(Math.abs(c));
const toneOf = (c) => c > 0 ? "good-text" : c < 0 ? "neg" : "faint";
const upDown = (c) => c > 0 ? "▲ " : c < 0 ? "▼ " : "";
function priceTimeLabel(t) {
  return t ? new Date(t * 1000).toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "";
}
function utcDayLabel(s) {   // "2026-12-18 23:04:00" (UTC) -> "Dec 18"
  return s ? new Date(s.replace(" ", "T") + "Z").toLocaleDateString("en-US", { month: "short", day: "numeric" }) : "";
}
// While prices are being fetched in the background, redraw once a few seconds later.
let nwRetry = 0;
function retryWhileRefreshing(refreshing, hash) {
  if (refreshing && nwRetry < 1) { nwRetry++; setTimeout(() => { if (location.hash === hash && !document.querySelector(".modal-bg")) render(); }, 5000); }
  else if (!refreshing) nwRetry = 0;
}

// A value over time. points: [{day, cents}].
function worthChart(points) {
  if (points.length < 2) return el("p.small.faint", { style: "margin:12px 0 0" },
    "The chart fills in as days go by: each day you open Banktab, that day's value is remembered.");
  const W = 600, H = 150, vals = points.map((p) => p.cents), lo = Math.min(...vals), hi = Math.max(...vals);
  const pad = (hi - lo) * 0.12 || Math.max(100, Math.abs(hi) * 0.02);
  const X = (i) => (i / (points.length - 1)) * W, Y = (v) => 6 + ((hi + pad - v) / ((hi - lo) + 2 * pad)) * (H - 12);
  const line = points.map((p, i) => `${i ? "L" : "M"}${X(i).toFixed(1)},${Y(p.cents).toFixed(1)}`).join("");
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("preserveAspectRatio", "none"); svg.setAttribute("class", "bank-line nw-line");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `From ${money(points[0].cents)} on ${dateLabel(points[0].day)} to ${money(points.at(-1).cents)} on ${dateLabel(points.at(-1).day)}`);
  const mk = (d, cls) => { const p = document.createElementNS(SVG_NS, "path"); p.setAttribute("d", d); p.setAttribute("class", cls); svg.append(p); };
  mk(`${line}L${W},${H}L0,${H}Z`, "area"); mk(line, "stroke");
  const mid = points[Math.floor((points.length - 1) / 2)];
  return el("div.nw-chart", {}, svg, el("div.nw-x", {}, [points[0], mid, points.at(-1)].map((p) => el("span", {}, dateLabel(p.day)))));
}

async function renderNetWorth(params) {
  await loadState();
  const who = params.get("who") || "all";
  const nw = await api("GET", `/api/networth?owner=${encodeURIComponent(who)}`);
  NW = nw; nwAt = Date.now();   // the vault list is the same whoever is picked
  const person = nw.members.find((m) => String(m.id) === who);
  if (who !== "all" && who !== "joint" && !person) return go("#/networth");
  const mine = (v) => who === "all" || (who === "joint" ? !v.owner_id : String(v.owner_id) === who);
  const vs = nw.vaults.filter(mine), counted = vs.filter((v) => v.value_cents != null);
  const total = counted.reduce((s, v) => s + v.value_cents, 0), day = counted.reduce((s, v) => s + v.day_cents, 0);
  const hasHoldings = vs.some((v) => v.valued === "holdings");
  retryWhileRefreshing(nw.refreshing, location.hash);

  const mayVault = can("manage");
  const head = topBar("Net worth", null,
    el("span.grow", {}),
    mayVault && nw.vaults.some((v) => v.valued === "typed") ? el("button.btn", { type: "button", onclick: () => updateBalancesDialog(nw) }, "Update balances") : null,
    mayVault ? el("button.btn.primary", { type: "button", onclick: () => vaultEditor(null) }, "+ Vault") : null);

  if (!nw.vaults.length) {
    $app.replaceChildren(shell("networth", head, el("div.card.pad.nw-empty", {},
      el("div.nw-empty-ic", { "aria-hidden": "true" }, pixIcon("crown")),
      el("h2", {}, "Track what you own and owe"),
      el("p.muted", {}, "Add your savings, brokerage and retirement accounts, your home and any loans as vaults. ",
        "Net worth is everything in them minus what you owe. It never changes the budget."),
      el("ul.nw-how", {},
        el("li", {}, pixIcon("coins"), el("span", {}, el("b", {}, "Investments and retirement: "), "import the positions file from your brokerage about once a month. Prices update every day.")),
        el("li", {}, pixIcon("shield"), el("span", {}, el("b", {}, "Savings, your home, loans: "), "type the balance now and then.")),
        el("li", {}, pixIcon("pouch"), el("span", {}, el("b", {}, "The Bank isn't counted: "), "budget money already has a job. It counts here once it lands in a vault."))),
      el("p.small.muted", {}, "Already keep an emergency fund? Set its balance on the ", el("a", { href: "#/fund" }, "Emergency fund page"), " and it joins your net worth."),
      mayVault ? el("button.btn.primary", { type: "button", onclick: () => vaultEditor(null) }, "+ Add your first vault") : null)));
    return;
  }

  const seg = el("div.seg.tabs.nw-who", { role: "group", "aria-label": "Whose net worth" },
    [["all", "Household"], ...nw.members.map((m) => [String(m.id), m.name]), ["joint", "Joint"]].map(([k, l]) =>
      el("button", { type: "button", class: k === who ? "on" : null, "aria-pressed": String(k === who),
        onclick: () => go(k === "all" ? "#/networth" : `#/networth?who=${k}`) }, l)));

  const kinds = VAULT_ORDER.filter((k) => counted.some((v) => v.kind === k))
    .map((k) => [k, counted.filter((v) => v.kind === k).reduce((s, v) => s + v.value_cents, 0)]);
  const owned = kinds.filter(([, n]) => n > 0).reduce((s, [, n]) => s + n, 0);
  const owed = -kinds.filter(([, n]) => n < 0).reduce((s, [, n]) => s + n, 0);
  const scale = Math.max(owned, owed) || 1;
  const hist = nw.history;
  const label = who === "all" ? "Household net worth" : who === "joint" ? "Joint vaults" : `${person.name}'s vaults`;

  const hero = el("div.nw-hero", {},
    el("div.card.pad", {},
      el("div.nw-label", {}, label),
      el("div.nw-big.num", { class: total < 0 ? "neg" : null }, money(total)),
      el("div.nw-sub", {},
        hasHoldings ? el("span.num", { class: toneOf(day) }, el("b", {}, `${upDown(day)}${signedMoney(day)}`), " today") : null,
        hist.length > 1 ? el("span.num.muted", {}, `${signedMoney(total - hist[0].cents)} since ${dateLabel(hist[0].day)}`) : null,
        hasHoldings ? el("span.small.faint", {}, nw.refreshing ? "Updating prices…" : nw.price_time ? `Prices from ${priceTimeLabel(nw.price_time)}` : "No prices yet") : null),
      worthChart(hist)),
    el("div.card.pad.nw-mix", {},
      el("div.nw-label", {}, "What it's made of"),
      // Two bars on one scale: what's owned, and under it what's owed. The gap between their ends is net worth.
      el("div.nw-bars", { role: "img", "aria-label": `Assets ${money(owned)}: ${kinds.filter(([, n]) => n > 0).map(([k, n]) => `${VAULT_KIND[k]} ${money(n)}`).join(", ")}. Debts ${money(owed)}. Net worth ${money(total)}.` },
        el("span.nw-bar-k", {}, "Assets"),
        el("div.nw-bar", {}, kinds.filter(([, n]) => n > 0).map(([k, n]) => el("i", { class: `vk-${k}`, style: `width:${(n / scale) * 100}%` }))),
        el("span.nw-bar-k", {}, "Debts"),
        el("div.nw-bar.owed", {}, owed ? el("i.vk-debt", { style: `width:${(owed / scale) * 100}%` }) : null)),
      kinds.map(([k, n]) => el("div.nw-leg", {}, el("i", { class: `vk-${k}` }), el("span", {}, VAULT_KIND[k]), el("span.num", { class: n < 0 ? "neg" : null }, money(n)))),
      el("div.nw-math.num", {},
        el("span", {}, "Assets ", el("b", {}, money(owned))), el("span.op", {}, "−"),
        el("span", {}, "Debts ", el("b.neg", {}, money(owed))), el("span.op", {}, "="),
        el("span", {}, "Net worth ", el("b.gold", {}, money(total))))));

  const rows = [];
  for (const k of VAULT_ORDER) {
    const list = vs.filter((v) => v.kind === k);
    if (!list.length) continue;
    const sub = list.reduce((s, v) => s + (v.value_cents || 0), 0), subDay = list.reduce((s, v) => s + v.day_cents, 0);
    rows.push(el("tr.grp", {}, el("td", {}, pixIcon(VAULT_ICON[k]), ` ${VAULT_KIND[k]}`), el("td.hide-sm", {}), el("td.hide-sm", {}),
      el("td.r.num.hide-sm", { class: toneOf(subDay) }, subDay ? signedMoney(subDay) : ""), el("td.r.num", {}, money(sub))));
    for (const v of list) rows.push(el("tr", {},
      el("td", {}, el("a", { href: vaultHref(v) }, el("b", {}, v.name)), v.where_note ? el("div.small.faint", {}, v.where_note) : null),
      el("td.hide-sm", {}, ownerName(nw, v.owner_id)),
      el("td.small.hide-sm", {}, v.valued === "holdings"
        ? [el("span.vb.acct", {}, "Priced daily"), " ", el("span.faint", {}, v.imported_at ? `positions from ${utcDayLabel(v.imported_at)}` : "no positions yet")]
        : [el("span.vb.off", {}, v.builtin ? "Emergency fund" : "Typed"), " ", el("span.faint", {}, v.as_of ? `updated ${dateLabel(v.as_of)}` : "no balance yet")]),
      el("td.r.num.hide-sm", { class: toneOf(v.day_cents) }, v.valued === "holdings" && v.price_time ? `${upDown(v.day_cents)}${signedMoney(v.day_cents)}` : "–"),
      el("td.r.num", { class: (v.value_cents || 0) < 0 ? "neg" : null }, el("b", {}, v.value_cents == null ? "–" : money(v.value_cents)))));
  }
  rows.push(el("tr.tot", {}, el("td", {}, who === "all" ? "Net worth" : "Total"), el("td.hide-sm", {}), el("td.hide-sm", {}),
    el("td.r.num.hide-sm", { class: toneOf(day) }, hasHoldings ? signedMoney(day) : ""), el("td.r.num.gold", {}, money(total))));

  $app.replaceChildren(shell("networth", head, seg, hero,
    el("p.nw-note", {}, el("b", {}, "The Bank isn't counted. "), "It's this month's zero-sum budget: that money already has a job. ",
      "It counts here once it lands in a vault, like a Sweep to the emergency fund or a Roth IRA contribution.",
      person ? " Joint vaults, like the home, show under Household and Joint." : ""),
    el("h2.section-title", {}, "Vaults"),
    vs.length ? el("div.card.table-wrap", {}, el("table.t.nw-table", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Vault"), el("th.hide-sm", {}, "Whose"), el("th.hide-sm", {}, "How it's valued"),
        el("th.r.hide-sm", {}, "Today"), el("th.r", {}, "Value"))),
      el("tbody", {}, rows)))
      : el("p.muted", {}, who === "joint" ? "No joint vaults yet. Pick Joint for a vault you share, like the home." : "No vaults for them yet."),
    el("p.small.faint", { style: "margin-top:12px" }, "Investment vaults use the shares from your last positions file and each fund's latest price, checked at most every 30 minutes. ",
      "Only ticker symbols are sent to the price service (Yahoo Finance), never amounts or accounts. Typed vaults change when you update them.")));
  scrollRow(seg);
}

async function renderVault(id) {
  await loadState();
  const gone = () => notFound("Account not found", "That account isn't in your net worth any more. It may have been deleted.", "#/networth", "Go to Net worth", "networth");
  if (!Number.isInteger(id) || id < 1) return gone();
  let v;
  try { v = await api("GET", `/api/vaults/${id}`); }
  catch (x) { if (/was deleted|doesn't exist/.test(x.message)) return gone(); toast(x.message, true); return go("#/networth"); }
  const nw = await loadNetWorth();
  const holdings = v.valued === "holdings", debt = v.kind === "debt";
  retryWhileRefreshing(holdings && v.refreshing, location.hash);
  const first = v.history[0];
  const head = topBar(v.name, "#/networth",
    el("span.grow", {}),
    can("manage") ? el("button.btn", { type: "button", onclick: () => vaultEditor(v) }, "Edit") : null,
    !can("manage") ? null : holdings ? el("button.btn.primary", { type: "button", onclick: () => importDialog(v) }, "Import", el("span.hide-sm", {}, " positions"))
      : el("button.btn.primary", { type: "button", onclick: () => balanceDialog(v) }, "Update", el("span.hide-sm", {}, debt ? " owed" : " balance")));
  const badges = el("div.vault-badges", {},
    el("span.vb.acct", {}, pixIcon(VAULT_ICON[v.kind]), ` ${VAULT_KIND[v.kind]}`), el("span.vb.off", {}, ownerName(nw, v.owner_id)),
    v.where_note ? el("span.small.faint", {}, v.where_note) : null);
  const tile = (k, val, cls) => el("div.nw-tile", {}, el("span", {}, k), el("b.num", { class: cls || null }, val));
  const since = first && v.value_cents != null && v.history.length > 1 ? v.value_cents - first.cents : null;
  const tiles = el("div.nw-tiles", {},
    tile(debt ? "Owed" : "Value", v.value_cents == null ? "–" : money(Math.abs(v.value_cents)), debt ? "neg" : "gold"),
    holdings ? tile("Today", v.value_cents == null ? "–" : `${upDown(v.day_cents)}${signedMoney(v.day_cents)}`, toneOf(v.day_cents))
      : tile("Updated", v.as_of ? dateLabel(v.as_of) : "Never"),
    tile(since == null ? "Change" : `Since ${dateLabel(first.day)}`, since == null ? "–" : signedMoney(since), since == null ? "faint" : toneOf(since)),
    holdings ? tile("Holdings", String(v.holdings.length)) : tile("Counts for", v.owner_id ? ownerName(nw, v.owner_id) : "Joint"));
  const nextUpdate = holdings ? "import" : "balance you enter";
  const contrib = v.contrib_cents ? el("p.nw-note", {}, "Includes ", el("b", {}, money(v.contrib_cents)), ` ${debt ? "paid" : "added"} from the `,
    el("b", {}, v.category_name || "linked"), ` category since the last ${holdings ? "import" : "update"}. The next ${nextUpdate} replaces this estimate.`)
    : v.category_name ? el("p.small.faint", {}, `Fed by the ${v.category_name} category: money spent there counts here until the next ${nextUpdate}.`) : null;

  let body;
  if (holdings && !v.holdings.length) {
    body = el("div.card.pad", {}, el("h2", { style: "margin-top:0" }, "Import your positions"),
      el("p.muted", {}, "Download the positions (holdings) file from your brokerage as a CSV, then import it here. Banktab keeps each fund's share count and prices them every day."),
      importHelp(),
      can("manage") ? el("button.btn.primary", { type: "button", onclick: () => importDialog(v) }, "Import positions") : null);
  } else if (holdings) {
    const base = v.value_cents - v.contrib_cents || 1;
    body = el("div", {},
      el("div.card.table-wrap", {}, el("table.t.hold-table", {},
        el("thead", {}, el("tr", {}, el("th", {}, "Fund"), el("th.r.hide-sm", {}, "Shares"), el("th.r.hide-sm", {}, "Price"),
          el("th.r", {}, "Today"), el("th.r", {}, "Value"), el("th.r.hide-sm", {}, "Share"))),
        el("tbody", {}, v.holdings.map((h) => el("tr", {},
          el("td", {}, el("b", {}, h.symbol || "—"), el("div.small.faint", {}, h.name,
            !h.priced ? (h.cash ? " · cash" : h.symbol && /^[A-Z][A-Z0-9.\-]{0,9}$/.test(h.symbol) ? " · no price yet, value from your file" : " · value from your file") : "")),
          el("td.r.num.hide-sm", {}, h.priced ? h.shares.toLocaleString("en-US", { maximumFractionDigits: 3 }) : ""),
          el("td.r.num.hide-sm", {}, h.priced ? `$${h.price.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}` : ""),
          el("td.r.num", { class: toneOf(h.day_cents) }, h.priced ? `${upDown(h.day_cents)}${signedMoney(h.day_cents)}` : "–"),
          el("td.r.num", {}, el("b", {}, money(h.value_cents))),
          el("td.r.num.faint.hide-sm", {}, `${((h.value_cents / base) * 100).toFixed(1)}%`)))),
        el("tfoot", {}, el("tr.tot", {}, el("td", {}, "Total"), el("td.hide-sm", {}), el("td.hide-sm", {}),
          el("td.r.num", { class: toneOf(v.day_cents) }, signedMoney(v.day_cents)),
          el("td.r.num.gold", {}, money(v.value_cents - v.contrib_cents)), el("td.hide-sm", {}))))),
      el("p.small.faint", { style: "margin-top:8px" }, v.refreshing ? "Updating prices… " : v.price_time ? `Prices from ${priceTimeLabel(v.price_time)}. ` : "No prices yet. ",
        `Shares from your positions file of ${utcDayLabel(v.imported_at)}. Import again after you buy or sell, or about once a month.`,
        v.price_missing ? " A fund without a price uses the value from your file until one comes in." : ""));
  } else {
    const typed = v.history.filter((h) => h.typed).slice(-12).reverse();
    body = typed.length ? el("div.card.table-wrap", {}, el("table.t", {},
      el("thead", {}, el("tr", {}, el("th", {}, "Entered"), el("th.r", {}, debt ? "Owed" : "Balance"))),
      el("tbody", {}, typed.map((h) => el("tr", {}, el("td", {}, dateLabel(h.day)), el("td.r.num", {}, money(Math.abs(h.cents))))))))
      : el("div.card.pad", {}, el("p.muted", { style: "margin:0 0 12px" }, debt ? "Enter what's left on the loan from your latest statement." : "Enter today's balance to start its history."),
        can("manage") ? el("button.btn.primary", { type: "button", onclick: () => balanceDialog(v) }, debt ? "Enter what's owed" : "Enter balance") : null);
  }
  $app.replaceChildren(shell("networth", head, badges, tiles, contrib, body,
    v.history.length > 1 ? el("div.card.pad", { style: "margin-top:14px" }, el("div.nw-label", {}, "Over time"), worthChart(v.history)) : null,
    el("p.small.faint", { style: "margin-top:12px" }, v.kind === "property" ? "An estimate you keep, like an online home value or an appraisal. Updating it a few times a year is plenty."
      : debt ? "What's left to pay. It counts against net worth." : "Kept outside the budget. It counts toward net worth and never changes the budget.")));
}

function importHelp() {
  return el("details.nw-help", {}, el("summary", {}, "Where to find the positions file"),
    el("ul", {},
      el("li", {}, el("b", {}, "Fidelity: "), "Positions → the download icon (CSV)."),
      el("li", {}, el("b", {}, "Vanguard: "), "Holdings → Download → CSV."),
      el("li", {}, el("b", {}, "Schwab: "), "Positions → Export."),
      el("li", {}, el("b", {}, "A work 401(k): "), "look for Holdings or Investments → Download or Export as CSV. A fund without a ticker keeps the value in the file.")),
    el("p", {}, "The file is read and thrown away. Only each fund's symbol, name, share count and value are kept."));
}

function vaultEditor(v) {
  const isNew = !v;
  let kind = v?.kind || "cash", valued = v?.valued || "typed", owner = isNew ? S.user.id : v.owner_id ?? null;
  const members = NW?.members || [{ id: S.user.id, name: S.user.display_name || S.user.username }];
  const name = el("input.input", { id: "vault-name", maxlength: 40, value: v?.name || "", placeholder: "e.g. Brokerage, 401(k), Home", autocomplete: "off" });
  const where = el("input.input", { id: "vault-where", maxlength: 60, value: v?.where_note || "", placeholder: "e.g. Fidelity, Ally (optional)", autocomplete: "off" });
  const cat = el("select.input", { id: "vault-cat" }, el("option", { value: "" }, "None"),
    S.categories.filter((c) => !c.archived || c.id === v?.category_id).map((c) => el("option", { value: c.id, selected: c.id === v?.category_id }, c.name)));
  const err = el("p.err", { role: "alert" });
  const KINDS = [["cash", "Savings", "Savings, CDs, cash"], ["invest", "Brokerage", "Taxable investing"], ["retire", "Retirement", "401(k), IRA, HSA"],
    ["property", "Property", "Your home, a car"], ["debt", "Debt", "Mortgage, loans"], ["other", "Other", "Anything else"]];
  const kindBox = el("div.vk-grid", { role: "radiogroup", "aria-label": "Type" });
  const valuedBox = el("div.vk-grid.two", { role: "radiogroup", "aria-label": "How it's valued" });
  const ownerBox = el("div.seg", { role: "radiogroup", "aria-label": "Whose" });
  const pick = (on, attrs, ...kids) => el("button.vk-card", { type: "button", role: "radio", "aria-checked": String(on), class: on ? "on" : null, ...attrs }, ...kids);
  const draw = () => {
    const noHold = ["debt", "property"].includes(kind);
    if (noHold) valued = "typed";
    kindBox.replaceChildren(...KINDS.map(([k, l, d]) => pick(k === kind, {
      onclick: () => { kind = k; if (isNew) valued = ["invest", "retire"].includes(k) ? "holdings" : "typed"; draw(); } },
      pixIcon(VAULT_ICON[k]), el("b", {}, l), el("span", {}, d))));
    valuedBox.replaceChildren(
      pick(valued === "holdings", { disabled: noHold, onclick: () => { valued = "holdings"; draw(); } },
        el("b", {}, "Holdings, priced daily"), el("span", {}, noHold ? "Only for investment accounts." : "Import a positions file; prices update every day.")),
      pick(valued === "typed", { onclick: () => { valued = "typed"; draw(); } },
        el("b", {}, "A balance I type"), el("span", {}, "Savings, a home estimate or a loan.")));
    ownerBox.replaceChildren(...[...members.map((m) => [m.id, m.name]), [null, "Joint"]].map(([id, l]) =>
      el("button", { type: "button", role: "radio", "aria-checked": String(id === owner), class: id === owner ? "on" : null, onclick: () => { owner = id; draw(); } }, l)));
  };
  draw();
  const saveBtn = el("button.btn.primary", { type: "submit" }, isNew ? "Add vault" : "Save");
  const close = modal(isNew ? "New vault" : `Edit ${v.name}`, el("form.form.vault-form", {
    onsubmit: async (e) => {
      e.preventDefault(); err.textContent = "";
      if (!name.value.trim()) { err.textContent = "Give the vault a name."; return name.focus(); }
      const body = { name: name.value, kind, owner_id: owner, valued, where_note: where.value, category_id: cat.value ? +cat.value : null };
      const save = async () => {
        saveBtn.disabled = true;
        try {
          const r = await api(isNew ? "POST" : "PUT", isNew ? "/api/vaults" : `/api/vaults/${v.id}`, body);
          close(); NW = null; toast(isNew ? `Added ${name.value.trim()}` : "Vault saved");
          go(`#/vault/${isNew ? r.id : v.id}`);
        } catch (x) { err.textContent = x.message; saveBtn.disabled = false; }
      };
      if (!isNew && v.valued !== valued) confirmBox("Change how it's valued?", valued === "typed"
        ? "Its holdings and their daily history are removed, and you'll type a balance instead."
        : "Its typed balances are removed, and you'll import a positions file instead.", "Change it", save, true);
      else await save();
    } },
    el("p.small.muted", { style: "margin:0" }, "Something you own or owe outside the budget. It counts toward net worth and never changes the budget."),
    el("div.field", {}, el("label", { for: "vault-name" }, "Name"), name),
    el("div.field", {}, el("span.label-row", {}, "Type"), kindBox),
    el("div.field", {}, el("span.label-row", {}, "Whose is it?"), ownerBox),
    el("div.field", {}, el("span.label-row", {}, "How it's valued"), valuedBox),
    el("div.field", {}, el("label", { for: "vault-where" }, "Where it's held"), where),
    el("div.field", {}, el("label", { for: "vault-cat" }, "Budget category that pays into it (optional)"), cat,
      el("div.small.faint", {}, "Money spent from that category, like a Roth IRA contribution or a car payment, counts here until the next import or balance you enter.")),
    err,
    el("div.actions", {},
      isNew ? null : el("button.btn.danger", { type: "button", onclick: () => deleteBox({ title: `Delete ${v.name}?`,
        text: "The vault, its balance history and holdings are removed. The budget isn't touched.", okLabel: "Delete vault" },
        async (creds) => { await api("DELETE", `/api/vaults/${v.id}`, creds, { stepUp: true }); close(); NW = null; toast("Vault deleted"); go("#/networth"); }) }, "Delete"),
      el("span.grow", {}),
      el("button.btn", { type: "button", onclick: () => close() }, "Cancel"), saveBtn)));
  if (isNew) name.focus();
}

// A typed amount: blank or bad input gets a plain message; debts are what's owed, without a minus sign.
function readAmount(input, debt) {
  const raw = input.value.trim(), c = parseMoney(raw);
  if (!raw) return [null, "Enter the amount."];
  if (c === null) return [null, moneyWhy(raw)];
  if (c < 0) return [null, `Enter a plain amount like 14,200.00${debt ? " (what's owed, no minus sign)" : ""}.`];
  if (c > MAX_CENTS) return [null, "That's more than Banktab can store. Check the amount."];
  return [c, ""];
}

function balanceDialog(v) {
  const debt = v.kind === "debt";
  const input = tidyMoneyInput(el("input.input.num", { id: "vault-amt", inputmode: "decimal", autocomplete: "off", placeholder: "0.00",
    value: v.value_cents == null ? "" : centsToGrouped(Math.abs(v.value_cents)) }));
  const err = el("p.err", { role: "alert" });
  const saveBtn = el("button.btn.primary", { type: "submit" }, "Save");
  const close = modal(debt ? `Owed on ${v.name}` : `${v.name} balance`, el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault();
      const [c, msg] = readAmount(input, debt);
      err.textContent = msg;
      if (msg) return input.focus();
      saveBtn.disabled = true;
      try { await api("POST", `/api/vaults/${v.id}/balance`, { cents: c }); close(); NW = null; toast(`${v.name} updated`); render(); }
      catch (x) { err.textContent = x.message; saveBtn.disabled = false; }
    } },
    el("p.small.muted", { style: "margin:0" }, debt ? "What's left to pay, from your latest statement." : "Today's balance, from the account or your best estimate.",
      v.contrib_cents ? " It replaces the estimate that includes what the linked category added." : ""),
    el("div.field", {}, el("label", { for: "vault-amt" }, debt ? "Owed" : "Balance"), input), err,
    el("div.actions", {}, el("span.grow", {}), el("button.btn", { type: "button", onclick: () => close() }, "Cancel"), saveBtn)));
  input.select();
}

// Every typed vault (and the emergency fund) in one form, for a quick monthly pass.
function updateBalancesDialog(nw) {
  const rows = nw.vaults.filter((v) => v.valued === "typed").map((v) => {
    const input = tidyMoneyInput(el("input.input.num", { inputmode: "decimal", autocomplete: "off", placeholder: "0.00",
      "aria-label": `${v.name} ${v.kind === "debt" ? "owed" : "balance"}`, value: v.value_cents == null ? "" : centsToGrouped(Math.abs(v.value_cents)) }));
    return { v, input, before: input.value, row: el("div.upd-row", {}, pixIcon(VAULT_ICON[v.kind]),
      el("div.upd-name", {}, el("b", {}, v.name), el("div.small.faint", {},
        [ownerName(nw, v.owner_id), v.as_of ? `updated ${dateLabel(v.as_of)}` : "no balance yet", v.kind === "debt" ? "owed" : ""].filter(Boolean).join(" · "))),
      input) };
  });
  const err = el("p.err", { role: "alert" });
  const saveBtn = el("button.btn.primary", { type: "submit" }, "Save");
  const close = modal("Update balances", el("form.form", {
    onsubmit: async (e) => {
      e.preventDefault(); err.textContent = "";
      const todo = [];
      for (const r of rows) {
        if (r.input.value.trim() === r.before) continue;   // unchanged: not saved again
        const [c, msg] = readAmount(r.input, r.v.kind === "debt");
        if (msg) { err.textContent = `${r.v.name}: ${msg}`; return r.input.focus(); }
        todo.push([r.v, c]);
      }
      if (!todo.length) { close(); toast("Nothing changed"); return; }
      saveBtn.disabled = true;
      let done = 0;
      try {
        for (const [v, c] of todo) {
          if (v.builtin) await api("PATCH", "/api/household/fund", { fund_cents: c });
          else await api("POST", `/api/vaults/${v.id}/balance`, { cents: c });
          done++;
        }
        close(); NW = null; toast(`Updated ${plural(done, "balance")}`); render();
      } catch (x) { err.textContent = `${done ? `Saved ${done}, then: ` : ""}${x.message}`; saveBtn.disabled = false; NW = null; }
    } },
    el("p.small.muted", { style: "margin:0" }, "The vaults you type in. Investment vaults price themselves every day, so they aren't here. Debts are what's owed, without a minus sign."),
    el("div.upd-list", {}, rows.map((r) => r.row)), err,
    el("div.actions", {}, el("span.grow", {}), el("button.btn", { type: "button", onclick: () => close() }, "Later"), saveBtn)));
}

function importDialog(v) {
  let text = null, account = null;
  const file = el("input.input", { type: "file", accept: ".csv,text/csv,text/plain", id: "pos-file" });
  const out = el("div.imp-out"), err = el("p.err", { role: "alert" });
  const goBtn = el("button.btn.primary", { type: "button", disabled: true }, "Replace holdings");
  const preview = async () => {
    err.textContent = ""; goBtn.disabled = true; out.replaceChildren();
    try {
      const p = await api("POST", `/api/vaults/${v.id}/positions/preview`, { csv: text, account });
      if (p.needs_account) {
        out.replaceChildren(el("p.small", { style: "margin:10px 0 6px" }, "This file has more than one account. Which one is ", el("b", {}, v.name), "?"),
          el("div.vk-grid.two", { role: "radiogroup", "aria-label": "Account" }, p.accounts.map((a) => el("button.vk-card", { type: "button", role: "radio", "aria-checked": "false",
            onclick: () => { account = a.key; preview(); } }, el("b", {}, a.label), el("span", {}, `${plural(a.count, "position")} · ${money(a.total_cents)}`)))));
        return;
      }
      if (!p.rows.length) { err.textContent = "No positions found for that account."; return; }
      out.replaceChildren(
        el("div.card.table-wrap.imp-table", {}, el("table.t", {},
          el("thead", {}, el("tr", {}, el("th", {}, "Fund"), el("th.r", {}, "Shares"), el("th.r", {}, "Value in file"))),
          el("tbody", {}, p.rows.map((r) => el("tr", {},
            el("td", {}, el("b", {}, r.label), el("div.small.faint", {}, r.name, !r.symbol ? (r.cash ? " · cash" : " · no ticker, keeps this value") : "")),
            el("td.r.num", {}, r.shares == null ? "" : r.shares.toLocaleString("en-US", { maximumFractionDigits: 3 })),
            el("td.r.num", {}, money(r.value_cents))))),
          el("tfoot", {}, el("tr.tot", {}, el("td", { colspan: 2 }, plural(p.rows.length, "position")), el("td.r.num.gold", {}, money(p.total_cents)))))),
        el("p.small.faint", { style: "margin:6px 0 0" },
          account ? `Account: ${p.accounts.find((a) => a.key === account)?.label}. ` : "",
          p.skipped ? `Skipped ${plural(p.skipped, "line")} that aren't positions (pending activity, totals, notes). ` : "",
          v.holdings?.length ? `This replaces the ${plural(v.holdings.length, "holding")} there now.` : ""));
      goBtn.disabled = false;
    } catch (x) { err.textContent = x.message; }
  };
  file.addEventListener("change", async () => {
    const f = file.files[0]; account = null; text = null; out.replaceChildren(); err.textContent = ""; goBtn.disabled = true;
    if (!f) return;
    if (f.size > 2_000_000) { err.textContent = "That file is too big for a positions export (over 2 MB)."; return; }
    try { text = await f.text(); } catch { err.textContent = "Couldn't read that file."; return; }
    preview();
  });
  goBtn.addEventListener("click", async () => {
    goBtn.disabled = true;
    try {
      const r = await api("POST", `/api/vaults/${v.id}/positions`, { csv: text, account });
      close(); NW = null; toast(`Imported ${plural(r.count, "position")} (${money(r.total_cents)})`); render();
    } catch (x) { err.textContent = x.message; goBtn.disabled = false; }
  });
  const close = modal(`Import positions: ${v.name}`, el("div.form", {},
    el("p.small.muted", { style: "margin:0" }, "Pick the positions (holdings) CSV from your brokerage. Nothing is saved until you press Replace holdings."),
    importHelp(),
    el("div.field", {}, el("label", { for: "pos-file" }, "Positions file"), file), out, err,
    el("div.actions", {}, el("span.grow", {}), el("button.btn", { type: "button", onclick: () => close() }, "Cancel"), goBtn)));
}

// ------------------------------------------------------------------ router

// A new screen starts at the top; redrawing the same one (after a save, switching Reports tabs, coming
// back to the app) keeps your place. Tapping a menu link always goes to the top.
let lastScreen = null, toTopNext = false;
async function render() {
  // Leaving a screen with unsaved typing: put the address back and ask first.
  if (leaveGuard && !leaving && shownHash !== null && location.hash !== shownHash) {
    const ask = leaveGuard();
    if (ask) {
      const to = location.hash;
      history.replaceState(null, "", shownHash || location.pathname);
      confirmBox(ask.title, ask.text, "Leave", () => { leaving = true; go(to || "#/bank"); }, false, null, "Keep editing");
      return;
    }
  }
  leaving = false;
  const screen = (location.hash.replace(/^#\/?/, "").split(/[/?]/)[0]) || "bank";
  const toTop = toTopNext || screen !== lastScreen;
  toTopNext = false;
  await renderRoute();
  const now = (location.hash.replace(/^#\/?/, "").split(/[/?]/)[0]) || "bank";
  if (now !== screen) return;   // it sent us elsewhere; that render handles the scroll
  lastScreen = screen;
  if (toTop) window.scrollTo(0, 0);
}

async function renderRoute() {
  draftSaver = null; leaveGuard = null; shownHash = location.hash;
  dbg.log("screen", { hash: location.hash || "#/bank" });
  const raw = location.hash.replace(/^#/, "") || "/bank";
  const [path, query = ""] = raw.split("?");
  const params = new URLSearchParams(query);
  const parts = path.split("/").filter(Boolean);
  try {
    switch (parts[0]) {  // screens that work logged out
      case "login": return S ? go("#/bank") : await renderLogin();
      case "signup": return await renderSignup();
      case "verify": return await renderVerify(params);
      case "forgot": return renderForgot();
      case "reset": return await renderReset(params);
      case "join": return await renderJoin(params);
      case "privacy": return renderPrivacy();
    }
    // A brand-new household starts with the setup screen.
    if (!S || !S.household.setup_done) {
      await loadState();
      if (!S.household.setup_done) return await renderSetup();
    }
    switch (parts[0]) {
      case "bank": return await renderBank(parts[1]);
      case "month": return await renderMonth(parts[1]);
      case "cat": return await renderCategory(+parts[1], parts[2]);
      case "add": return await renderEntryForm(params);
      case "batch": return await renderBatch(params);
      case "statement": return await renderStatement();
      case "edit": return await renderEntryForm(params, +parts[1]);
      case "search": return await renderSearch(safeDecode(parts.slice(1).join("/")));
      case "place": return await renderPlace(params);
      case "reports": return await renderReports(params);
      case "trackers": return await renderTrackers(params);
      case "tracker": return await renderTracker(+parts[1], params);
      case "fund": return await renderFund();
      case "networth": return await renderNetWorth(params);
      case "vault": return await renderVault(+parts[1]);
      case "cards": return await renderCards(params);
      case "settings": return await renderSettings(params);
      case undefined: return go("#/bank");   // "#/" on its own
      default: return notFound("Page not found", "There's no page at this address. It may have a typo, or the page has moved.");
    }
  } catch (x) {
    if (x.message !== "Please log in") toast(x.message, true);
  }
}

window.addEventListener("hashchange", render);

// Coming back to the app (a phone unlocked, a tab switched back to) after a while: redraw screens that
// only show numbers, so they include what anyone else in the household logged meanwhile. Screens you
// type into (Add, a statement review, Settings) are left alone so nothing half-typed is lost.
let hiddenAt = 0;
const REFRESHABLE = ["bank", "month", "cat", "reports", "trackers", "tracker", "fund", "networth", "vault", "search"];
document.addEventListener("visibilitychange", () => {
  if (document.hidden) { hiddenAt = Date.now(); return; }
  const route = (location.hash.replace(/^#\/?/, "") || "bank").split(/[/?]/)[0];
  if (S && hiddenAt && Date.now() - hiddenAt > 30_000 && REFRESHABLE.includes(route) && !document.querySelector(".modal-bg")) render();
});
render();

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
