# 0008. Rollover bank: overspending carries forward

- Status: Accepted
- Date: written 2026-12-25 from decisions visible in the code

## Context
Envelope budgeting apps handle overspending in different ways. Some reset an overspent category to zero and take the overspend from next month's budget. Others carry the negative forward. A budget app should say which it does.

## Options
1. Reset the category to zero and charge next month's budget.
2. Carry the negative balance forward in that category.
3. Offer both as a setting.

## Decision
Option 2. Each category's **bank** is its running balance: `left = budget + moved + added - spent`, summed over every month up to the one shown (`app/core.py:471-477`; totals at `app/core.py:546`). Unspent money rolls in. Overspending can take the bank negative and it stays negative until covered. A "Cover" action moves money from another category (see README, "How it works").

## Consequences
- The bank always equals the sum of its monthly history, which is easy to check and test.
- A category stays visibly overspent until the user fixes it.
- Closed months keep their budgets, because each month copies the default (`app/schema.sql:44-52`).
- The tooltip and help text should say that overspending carries forward. Review found it does not say so clearly. That text change is not made by this record.
- No setting for the alternative model; adding one would need a new record.
