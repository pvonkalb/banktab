# 0003. Money as integer cents

- Status: Accepted
- Date: written 2026-12-25 from decisions visible in the code

## Context
Budget totals must add up exactly. Binary floating point cannot represent 0.10 exactly, so sums drift.

## Options
1. Floats in dollars.
2. Decimal strings or `Decimal` objects.
3. Integers in the smallest unit (cents).

## Decision
Option 3. Every stored amount is an integer number of cents (`app/schema.sql:1`; every `*_cents` column is `INTEGER`). The API accepts `StrictInt` with an upper bound (for example `app/main.py:715`). The browser converts typed text to cents once, in `parseMoney` (`app/static/app.js:180`).

## Consequences
- Sums, balances and the bank are exact integer arithmetic.
- Floats remain only in display and estimates: card rewards (`app/cards.py`), price quotes (`app/vaults.py`) and one AI search filter (`app/ai.py`). They never feed stored budget amounts.
- Division needs a rounding rule. Bill amounts use exact fractions and spread leftover cents (`app/core.py:266-277`).
- The UI assumes two decimal places for every currency. That is wrong for currencies such as JPY. It is a known gap, not a decision.
