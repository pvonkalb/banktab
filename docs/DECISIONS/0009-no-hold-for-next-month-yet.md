# 0009. No "hold income for next month" while income is a planned monthly figure

- Status: Proposed
- Date: 2026-12-25

## Context
Some envelope budgeting apps let you set aside income that arrived this month so it is budgeted next
month. Actual Budget calls this "Hold for next month".
It exists because, in those apps, the money you can budget is the cash that has actually arrived. If
pay lands on the 31st, it inflates this month and starves the next one.

Banktab works differently. "Left to assign" is the sum of the household's **active planned monthly
income** (Settings → Income) minus the month's total budget (`app/core.py:546`). Income rows have no
date and no month. The same planned income applies to every month. "Add money" entries (a refund, a
gift) go into a category's bank, not into Left to assign (see [0008](0008-rollover-bank-overspending.md)).
So the date your pay lands does not change any month's numbers, and the problem "hold" solves does not
happen today.

It would happen if Banktab ever budgeted **actual dated income** (for example, for households with
irregular pay). Months also close in order and lock (`app/core.py:332`), so any hold feature would have
to say what happens to money held out of a month that is later closed.

## Options
1. **Do nothing in the model; say it in the help.** Add one sentence to the Left to assign tooltip:
   "Based on your planned monthly income in Settings → Income, not on when pay arrives."
2. **Add a per-month "held" amount.** A new `months.held_cents` column: Left to assign for month M
   becomes `income - budget - held(M) + held(M-1)`. Useful only if income differs by month, which it
   doesn't, so it would just be a second way to under-budget.
3. **Switch to actual dated income and add hold.** Income becomes "Add money" to Left to assign, with
   a date; "hold" moves some of it to next month. This changes what every month's Left to assign means.

## Decision
Option 1 now. Revisit options 2 and 3 together, in a new record, only if Banktab adds actual or
irregular income.

## Consequences
- No schema or money change. The only work is a tooltip and README sentence (one checkbox for the
  follow-up build task).
- Households with irregular pay still have to type a planned figure and adjust it. That is a real gap
  for them; this record does not close it.
- **Risk to existing households:**
  - Option 1: none. Text only.
  - Option 2: a migration plus a new term in Left to assign. Closed months would need `held_cents = 0`,
    so their numbers don't change. Low data risk, but it adds confusion.
  - Option 3: high. Every open month's Left to assign would be recomputed from dated entries.
    Households that never logged income would see $0 to assign until they did. This would need a
    migration test on a demo DB and a "your numbers changed" notice.

## How to reverse
Supersede this record with one that picks option 2 or 3. Option 1 leaves nothing in the data to undo;
the tooltip sentence can simply be deleted.
