# Banktab design system

This file is where Banktab's look, components and voice are written down. The edge-case polish change started it, so it
covers the parts that change touched. The other sections are listed at the end and get filled in as each
area is next worked on. The source of truth for values is `app/static/styles.css`; this file explains
**why** and **when**.

## Foundations

- **Type:** the system font stack (`--font`), 15 px / 1.45 body. Amounts use `.num`, with tabular
  figures so columns line up.
- **Colour:** tokens are in `:root` at the top of `styles.css`. Themes (`data-theme`: Bank is dark,
  Paper is light, plus the others in Settings → Appearance) and accents (`data-accent`) only swap
  tokens. Components never hard-code a colour except the Bank/Paper tile textures.
- **Focus:** every interactive element shows a 2 px `--accent` outline (`outline-offset: 2px`) on
  `:focus-visible`. Text boxes use a 3 px `--accent-soft` ring.
- **Targets:** 24 px minimum (WCAG 2.5.8); 44 px for primary auth controls.

## Layout across widths

| Width | What happens | Where |
|---|---|---|
| 195–300 px (a phone at 300–400% zoom) | Fallbacks: Bank and stat tiles in 1 column, segmented controls scroll, the month header wraps, big totals at 24 px, table cards scroll inside themselves, buttons wrap their words, and a text box in a row of controls takes its own line. Nothing overlaps, and the page never scrolls sideways. | `@media (max-width: 300px)` |
| 320–859 px | Phone layout, with the bottom tab bar | many rules |
| 860 px and up | Side rail, with a 980 px content column | `main { max-width: 980px }` |
| 1800 px and up | The column and its text scale ×1.125 (×1.25 at 2400 px) with CSS `zoom` on `main` and `.login`. 1280 doesn't change. | end of `styles.css` |

Why `zoom` and not bigger `rem` values: every size in the app is in px. `zoom` scales type, spacing
and the column together, with one rule, and it's Baseline since May 2024 (RESEARCH, show-password and big-screen table, C3). It's on
the column only, not `<html>`, because the date picker, autocomplete list and rail tips live on
`<body>` and position themselves from `getBoundingClientRect`.

## Components

### Password box with Show / Hide (`passwordInput()`)
- A box plus a separate `<button type="button">` beside it (`.pw-wrap`, `.pw-toggle`): never an icon
  inside the box, which would cover text and be a small target.
- Visible text: **Show** / **Hide**. Accessible name: **Show password** / **Hide password**. A polite
  live line says "Your password is visible" / "Your password is hidden". No `aria-pressed`
  ([ADR 0023](DECISIONS/0023-show-password-toggle.md)).
- Starts hidden. It's hidden again on submit and on a back/forward-cache restore.
- Use it for every password a person types on an auth page. The Settings password fields don't use it yet.

### Not-found note (`notFound(title, text, back, label)`)
- For an address that leads nowhere: a typo, an old bookmark, or a deleted record. It's shown inside
  the normal app shell, so the navigation is still there.
- **Title:** what's missing, in two or three words ("Page not found", "Entry not found").
- **Text:** one sentence on the likely reason, without blame ("Someone in your household may have
  deleted it.").
- **One primary action** back to the nearest useful screen. The address is shown in small text, as
  plain text.
- Not for network errors: those keep the toast and stay put, so nothing typed is lost.

### Expired-link page
- Auth pages that open from an email link check the link first (Verify, Join, and now Reset). A dead
  link gets a title that says so ("This link has expired"), one sentence on the rule ("Reset links
  work once, for 1 hour"), and the action that fixes it (**Send a new link**).
- If the check itself fails (offline, rate limited), the page says "We couldn't check your link"
  with **Try again**. It never claims the link is dead.

## Voice
- Short sentences. Say what happened and what to do next.
- Name the thing ("entry", "category"), not the system ("record", "resource", "404").
- Buttons are verbs: **Send a new link**, **Go to Month**, **Show**.

## Still to write
Colour token table and contrast pairs (planned with the contrast work), spacing scale, buttons, cards, tables, the month
picker, the date picker, toasts, empty states and dialogs.
