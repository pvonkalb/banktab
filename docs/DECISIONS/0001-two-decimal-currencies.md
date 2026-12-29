# 0001. Strict money input, and only two-decimal currencies

Date: 2026-12-25 · Status: accepted

## Context
Banktab stores every amount as whole cents (hundredths). Two things could make a stored amount differ from what the person meant:

1. **Typed amounts were guessed.** `12,50` was read as $1,250.00 and `1,5` as $15.00 (the comma was just deleted). CSV import turned `12abc` into $12.00.
2. **Currencies without two decimals.** The picker offered JPY (0 decimals). A household using it sees ¥1,250 stored as 125,000 "cents", so amounts looked 100× too small or too large.

## Decision
**One strict parsing rule** (`app/static/money.js`, mirrored by `_AMOUNT_RE` / `amount_range` in `app/main.py`):
- Optional sign, optional currency sign (`$` always; the household's own sign such as `€` or `£`), then digits with an optional dot and at most two decimals. `.5` and `5.` are fine.
- A comma is only a thousands separator, and only when exactly three digits follow it (`1,000.50`).
- Everything else that is ambiguous (`12,50`, `1,5`, `1,00`, `1,2345`) is **refused with a message**: "Use a dot for cents, like 12.50". We do not guess a locale.
- ASCII digits only. Arabic-Indic, full-width and other digits are refused ("Use the digits 0-9 only"), as are `1e3`, `0x10`, zero-width characters and anything over 10 whole digits.
- `parseMoneyEx` returns `{cents}` or `{error}`; `parseMoney` keeps returning cents or `null`. Every call site shows the reason next to the field.
- CSV and statement import use the same rule. A row whose amount can't be read is listed as not imported, with the reason, and never imported as a guess.

**Only currencies whose ISO 4217 minor unit is 2 are supported.** JPY is gone from the picker, and `PATCH /api/household` answers 422 for any code in `NOT_TWO_DECIMALS` (0, 3 and 4 decimal currencies and the funds/metals codes). A household that already has such a currency keeps working, sees a warning in Settings, and **nothing is rewritten**. Amounts are always *displayed* with two decimals, because CLDR formats a few ISO two-decimal currencies (HUF, COP, ...) with none, which would hide cents.

## Why not the alternatives
- *Guess the locale from the browser or the currency* ("EUR means comma"): wrong for people who type either way, and silent when wrong. Money is the one place to refuse rather than guess.
- *Support JPY properly (store whole yen)*: a schema and arithmetic change across every total, report and import. Not worth it for a household budget today; revisit if there is real demand.
- *Convert existing JPY data*: would rewrite live data. Explicitly out of scope.

## Evidence for the minor units
Checked against two sources:
1. ISO 4217 list one from the maintenance agency (SIX), published 2026-09-17: non-2 codes are BHD BIF CLF CLP DJF GNF IQD ISK JOD JPY KMF KRW KWD LYD OMR PYG RWF TND UGX UYI UYW VND VUV XAF XOF XPF, plus funds/metals with no minor unit.
2. `Intl.NumberFormat(...).resolvedOptions().maximumFractionDigits` (Node 24 / CLDR): every real ISO non-2 currency above also reports a non-2 value. CLDR additionally reports 0 for ALL, AFN, COP, HUF, IDR, IRR, KPW, LAK, LBP, MGA, MMK, PKR, SLL, SOS, SYP, YER, which ISO lists with 2 decimals (CLDR describes everyday cash use). ISO is the rule for storage, so those stay allowed and are shown with two decimals.

`tests/js/money.test.mjs` and `tests/test_money_input.py` check the two lists (JS and Python) match each other and the ISO list.

## Consequences
- Typing `12,50` now gets a message instead of a wrong amount. People who use a decimal comma must type a dot. This is a deliberate behaviour change.
- Storage and the schema do not change. A demo database copy keeps identical `*_cents` sums.
- Search: `12,50` is no longer an amount search (it never matched a sensible range); it is plain text search.
