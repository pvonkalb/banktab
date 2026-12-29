// One strict rule for typed money, shared by every amount box, the search box and CSV import.
// (The server's amount_range in app/main.py applies the same rule to the search box.)
// A comma only ever means "thousands", and only with exactly 3 digits after it. Anything
// ambiguous ("12,50", "1,5") is refused with a reason, because guessing a locale once saved
// 12,50 as $1,250.00. Digits are ASCII 0-9 only.
export const MAX_WHOLE_DIGITS = 10;   // storage caps an amount below 10**10 cents

const NUM = /^[0-9]{1,3}(,[0-9]{3})+$|^[0-9]+$|^$/;

// -> { neg, whole, frac } (frac is "" when no dot) or { error }.
// `symbols` are the currency signs allowed before the number ("$" always works).
export function splitAmount(input, symbols = ["$"]) {
  const generic = { error: "That isn't an amount. Type something like 12.50." };
  if (input === null || input === undefined) return { error: "Enter an amount, like 12.50." };
  const s = String(input).trim();
  if (!s) return { error: "Enter an amount, like 12.50." };
  if (s.length > 60) return generic;
  const sym = [...new Set(["$", ...symbols])].map((x) => x.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  const m = new RegExp(`^([+-]?)\\s*(?:(?:${sym})\\s*)?([+-]?)\\s*([0-9.,]+)$`).exec(s);
  if (!m || (m[1] && m[2])) {
    return /(?![0-9])\p{Nd}/u.test(s) ? { error: "Use the digits 0-9 only, like 12.50." } : generic;
  }
  const num = m[3], parts = num.split(".");
  if (parts.length > 2) return generic;
  const [intPart, frac = ""] = parts;
  if (num === ".") return generic;
  if (frac.includes(",") || !NUM.test(intPart)) {
    return { error: "Use a dot for cents, like 12.50. A comma is only for thousands, like 1,000.50." };
  }
  if (frac.length > 2) return { error: "Use at most two decimal places, like 12.34." };
  const whole = intPart.replace(/,/g, "").replace(/^0+(?=\d)/, "");
  if (whole.length > MAX_WHOLE_DIGITS) return { error: "That amount is far too large to be real." };
  return { neg: (m[1] || m[2]) === "-", whole, frac };
}

// Typed text -> { cents } or { error: "why" }. Never guesses.
export function parseMoneyEx(input, symbols) {
  const p = splitAmount(input, symbols);
  if (p.error) return { error: p.error };
  const cents = Number(p.whole || "0") * 100 + (p.frac ? Number(p.frac.padEnd(2, "0")) : 0);
  return { cents: p.neg && cents ? -cents : cents };
}

// A search that looks like an amount -> [lo, hi] cents, else null. Typed precision sets the range, so it
// narrows as you type: "45" = 45.00-45.99, "45.5" = 45.50-45.59, "45.57" exactly. Searches also accept "5."
export function amountRangeOf(q, symbols) {
  const p = splitAmount(q, symbols);
  if (p.error) return null;
  const lo = Number(p.whole || "0") * 100 + (p.frac ? Number(p.frac.padEnd(2, "0")) : 0);
  return [lo, lo + (p.frac === "" ? 99 : p.frac.length === 1 ? 9 : 0)];
}

// Currency signs worth accepting for a household currency, e.g. EUR -> ["€"], GBP -> ["£"].
export function symbolsFor(code) {
  try {
    const parts = new Intl.NumberFormat("en-US", { style: "currency", currency: code, currencyDisplay: "narrowSymbol" }).formatToParts(1);
    const s = parts.find((x) => x.type === "currency")?.value;
    return s && !/^[A-Za-z]{3}$/.test(s) ? [s] : [];
  } catch { return []; }
}

// ISO 4217 currencies whose minor unit is not 2 (plus funds/metals codes). Keep equal to NOT_TWO_DECIMALS in
// app/main.py; tests/test_money_input.py checks the two lists match. See docs/DECISIONS/0001-two-decimal-currencies.md.
export const NOT_TWO_DECIMALS = new Set(
  "BHD BIF CLF CLP DJF GNF IQD ISK JOD JPY KMF KRW KWD LYD OMR PYG RWF TND UGX UYI UYW VND VUV XAF XOF XPF XAG XAU XBA XBB XBC XBD XDR XPD XPT XSU XTS XUA XXX".split(" "));
