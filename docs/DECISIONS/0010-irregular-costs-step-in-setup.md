# 0010. Ask about irregular costs during setup

- Status: Proposed
- Date: 2026-12-25

## Context
Costs that don't come every month (car repairs, gifts, a yearly insurance bill, the vet) are the
classic way a monthly budget fails. YNAB's second rule, "Embrace your true expenses", says to budget a
monthly slice of them. Consumer guidance from the US CFPB also tells people to save ahead for
expenses that come one to four times a year.

Banktab can already handle them. A category's bank rolls over ([0008](0008-rollover-bank-overspending.md)),
goals have a "save up to" amount, and bills can be quarterly or yearly. A yearly bill's cost is spread
across the 12 months so the year adds up exactly (`app/core.py:271`). But nothing tells a new
household to set any of this up. Setup offers a fixed list of monthly categories. The six-line "How
Banktab works" card has no line about irregular costs.

## Options
1. **Do nothing.** Users find goals and yearly bills on their own, or don't.
2. **One more line on the intro card**: "Plan for costs that don't come monthly. Give them a category
   with a goal, or add them as a yearly bill." Text only; existing households see it too.
3. **A setup step, "Costs that don't come every month"**, after the category list. Offer 5 common
   ones (car repairs and upkeep, gifts and holidays, yearly subscriptions and insurance, medical and
   dental, home repairs), each unticked, with an optional yearly amount. Each ticked row creates a
   category whose monthly budget is the yearly amount divided by 12, rounded up to the cent. A blank amount creates the category with $0.
4. **A nudge later**, for example after the first time a category goes below $0.

## Decision
Options 2 and 3. Option 3 only runs for new households (setup runs once). Option 2 reaches existing
households without touching their data. Option 4 is deferred: a nudge at the moment of overspending
can feel like blame, and it needs its own design work.

## Consequences
- New households get a visible prompt at the moment they are deciding their categories.
- Rows are unticked by default. Pre-ticked rows would quietly take money from Left to assign.
- Setup still needs to work with no irregular costs entered. A test must cover that.
- **The setup total and Left to assign must include the new rows.** The setup summary already sums the
  ticked rows; the new rows must be in that sum.
- Default budgets are whole cents per month, so a yearly amount rarely divides evenly. The monthly
  default is the yearly amount divided by 12, **rounded up** to the cent: a yearly $1,000 becomes
  $83.34 a month ($1,000.08 a year). Rounding up means the year is always covered; the extra few cents
  stay in the category's bank (it rolls over). The help text says "about $83.34 a month". This is the
  same number a largest-remainder split of $1,000 over 12 months gives, but a
  single default needs only the rounding rule, not the helper. The exact-year spread for bills
  (`bill_month_cents`) is not changed by this record.
- **Risk to existing households:**
  - Option 2: none. It's text, and the card can still be dismissed.
  - Option 3: none. Setup is refused once a household is set up, so existing data is never touched.

## How to reverse
Remove the setup step and the intro line. Categories made by the step are ordinary categories and
stay; nothing needs migrating.
