// Parser table for app/static/money.js. Run: node --test tests/js   (no dependencies)
import test from "node:test";
import assert from "node:assert/strict";
import { parseMoneyEx, amountRangeOf, symbolsFor, NOT_TWO_DECIMALS } from "../../app/static/money.js";

const ok = [
  ["12.50", 1250], ["12", 1200], ["0", 0], ["-0", 0], ["1,000", 100000], ["1,000.50", 100050], ["1,234,567.89", 123456789],
  ["$5", 500], ["-5", -500], ["+5", 500], ["$-5", -500], ["-$5", -500], ["$ 12.50", 1250], [" 12.50 ", 1250],
  [".5", 50], ["5.", 500], ["5.5", 550], ["007", 700], ["99999999.99", 9999999999],
];
for (const [text, cents] of ok) test(`accepts ${JSON.stringify(text)}`, () => {
  const r = parseMoneyEx(text); assert.equal(r.error, undefined); assert.equal(r.cents, cents); assert.ok(!Object.is(r.cents, -0));
});

const ambiguousComma = ["12,50", "1,5", "1,00", "1,2345", "1,0000", "12,5", ",5", "1.5,00", "1,000,00"];
for (const text of ambiguousComma) test(`refuses ${text} with the dot-for-cents message`, () => {
  const r = parseMoneyEx(text); assert.equal(r.cents, undefined); assert.match(r.error, /Use a dot for cents, like 12\.50/);
});
test("refuses 12.345 with a decimals message", () => assert.match(parseMoneyEx("12.345").error, /at most two decimal places/));
test("refuses non-ASCII digits with a digits message", () => {
  for (const t of ["١٢٣", "１２３", "१२३"]) assert.match(parseMoneyEx(t).error, /digits 0-9/, t);
});
const garbage = ["", "   ", ".", "-", "$", "1e3", "0x10", "12abc", "abc", "1.2.3", "5 - 3", "😀", "😀5", "1​2", "​5", "5​",
  "1 000", "--5", "$$5", "-$-5", "5-", "(5)", "€5", "12.50.", "NaN", "Infinity", "<img src=x onerror=alert(1)>", "' OR 1=1--", "../../etc/passwd"];
for (const text of garbage) test(`refuses ${JSON.stringify(text)}`, () => {
  const r = parseMoneyEx(text); assert.equal(r.cents, undefined); assert.ok(r.error && r.error.length > 5);
});
test("refuses a 400-digit string and 11 whole digits", () => {
  assert.ok(parseMoneyEx("9".repeat(400)).error); assert.ok(parseMoneyEx("9".repeat(11)).error);
  assert.ok(parseMoneyEx("1," + "000,".repeat(60) + "000").error);
});
test("null and undefined are 'enter an amount'", () => { assert.ok(parseMoneyEx(null).error); assert.ok(parseMoneyEx(undefined).error); });
test("household currency sign is accepted, others are not", () => {
  assert.equal(parseMoneyEx("€12.50", ["€"]).cents, 1250);
  assert.equal(parseMoneyEx("£3", ["£"]).cents, 300);
  assert.equal(parseMoneyEx("-€3", ["€"]).cents, -300);
  assert.equal(parseMoneyEx("$3", ["€"]).cents, 300);
  assert.ok(parseMoneyEx("£3", ["€"]).error);
  assert.deepEqual(symbolsFor("EUR"), ["€"]); assert.deepEqual(symbolsFor("GBP"), ["£"]); assert.deepEqual(symbolsFor("NOPE"), []);
});
test("search ranges narrow as you type, and ambiguous text is not an amount", () => {
  assert.deepEqual(amountRangeOf("45"), [4500, 4599]); assert.deepEqual(amountRangeOf("45.5"), [4550, 4559]);
  assert.deepEqual(amountRangeOf("45.57"), [4557, 4557]); assert.deepEqual(amountRangeOf("$1,000"), [100000, 100099]);
  assert.deepEqual(amountRangeOf("-45"), [4500, 4599]);
  for (const q of ["12,50", "4,5", "45.123", "coffee", "", "99999999999"]) assert.equal(amountRangeOf(q), null, q);
});
test("non-two-decimal list agrees with Intl: every ISO non-2 currency is non-2 in CLDR too", () => {
  for (const c of NOT_TWO_DECIMALS) {
    if (c.startsWith("X") || c === "CLF" || c === "UYI" || c === "UYW") continue;   // funds, metals, test codes: no Intl entry
    const d = new Intl.NumberFormat("en", { style: "currency", currency: c }).resolvedOptions().maximumFractionDigits;
    assert.notEqual(d, 2, c);
  }
  for (const c of ["USD", "EUR", "GBP", "CAD", "AUD", "INR", "CHF", "BRL"]) assert.ok(!NOT_TWO_DECIMALS.has(c));
});
