# 0023. Show-password button: the name changes, with no aria-pressed

- Status: Accepted. One acceptance criterion asked for both; the open question is noted in the change's review notes.
- Date: 2026-12-27 (found in the visual and UX review)

## Context
Password boxes on login, sign-up, reset, join and first-run had no way to see what you typed. That's
the main cause of a mistyped new password. The brief asked for a real `<button>` whose name changes
between "Show password" and "Hide password", **and** `aria-pressed`.

The two sources disagree with that combination:
- The **W3C ARIA Authoring Practices button pattern** says that for a toggle button with `aria-pressed`,
  "it is critical the label on a toggle does not change when its state changes". It also says that a
  label that changes ("Mute" to "Unmute") does not need `aria-pressed`.
- The **GOV.UK Design System password input** (and its govuk-frontend code) changes the visible text
  ("Show" / "Hide") and the `aria-label` ("Show password" / "Hide password"). It does not use
  `aria-pressed`. It puts the new state in a polite live region ("Your password is visible" /
  "Your password is hidden"), and hides the password again on submit and on a back/forward cache
  restore.

With both, a screen reader would say "Hide password, toggle button, pressed". That makes it unclear
whether "pressed" means the password is hidden or shown.

## Options
1. **A changing name, no `aria-pressed`, plus a live line** (GOV.UK).
2. **A fixed name "Show password" with `aria-pressed`** (APG toggle). The visible text would have to stay
   "Show" too, or the label would no longer match the name (WCAG 2.5.3).
3. **Both**, as the brief asked.

## Decision
Option 1. It's the one both sources support, and GOV.UK's version comes from their user research.
`passwordInput()` in `app/static/app.js`:
- A `<button type="button">` beside the box, never inside it, so it can't cover the text.
  44 px tall, with the accent focus ring.
- `aria-controls` points to the box.
- `spellcheck=false` and `autocapitalize=none` on the box, so a shown password isn't sent to a spell checker.
- It's hidden again before every submit and on a `pageshow` from the back/forward cache.

## Consequences
- The brief's `aria-pressed` item is knowingly not met. The browser test checks that the attribute is absent.
- The browser's own reveal eye (`::-ms-reveal`, Edge) is hidden, so there is only one control.

## How to reverse
For option 2, keep the name fixed at "Show password", set `aria-pressed` in `setShown()`, keep the
visible text "Show", and drop the live line. The tests in `tests/browser/test_ui_edges.py` name
the expected attributes.
