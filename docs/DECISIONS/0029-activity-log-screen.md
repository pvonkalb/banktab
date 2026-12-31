# 0029: The activity log screen lives in Settings → Household, one cursor-paged list

Date: 2026-12-30 · Status: accepted

## Context
The activity log has storage (decision 0024) and a read API, `GET /api/activity` (decision 0025).
Owners and Partners need a screen that answers "who changed what" in plain words. The Settings
page already has seven tabs that scroll sideways on a phone; Members and Viewers must not see the
log or its controls.

## Decision
- **A section in Settings → Household, not an eighth tab.** It sits right after the roles card
  and is rendered only when the signed-in person's permission map includes `log` (Owner and
  Partner). The tabs row stays the same length for everyone, the log is next to the role
  description that says who can read it, and the Household tab is already the place for
  household-wide information. Members and Viewers get no section, no "Show older" button and no
  request; the server still refuses them with `403`.
- **One list, newest first, 25 changes per page.** The first page loads when the section opens.
  "Show older changes" asks for the next page with the previous page's `before` cursor (the API
  default stays 50 for other callers). A double click sends one request; the button is disabled
  and shown as "Loading older changes…" while it runs. Rows append below the existing ones, so
  nothing on screen moves or repeats. When `next_before` is `null` the button goes. The footer
  only says "Showing X of Y changes" while the cursor can still reach the rest; when a change is
  recorded from another device between pages, `total_kept` rises above the rows loaded but the
  last page has no cursor, so the footer counts the rows on screen ("38 changes") rather than
  promising rows there is no way to load.
- **Times are shown in the household's time zone**, using the zone from Settings → Household
  (decision 0019). When the household follows the server's clock the app does not know the
  server's offset, so it falls back to the device's zone, as the rest of the app does; the intro
  on the screen says so ("on this device's clock while the household follows the server's
  time"). Each row carries a `<time datetime="...Z">` with the UTC instant from the API.
- **Every state says what is happening.** Loading announces "Loading activity…" (`role=status`);
  an empty log says "Nothing has changed yet. Changes to your budget show up here, newest first.";
  a failure shows the server's or network's plain message in a `role=alert` banner with **Try
  again**, never the empty state. A failure while paging keeps the rows already loaded and puts
  the retry next to the list. An expired session goes to the log-in screen through the same
  `api()` path as every other screen. Offline messages come from `api()` unchanged.
- **Text only, no markup.** Actor names and summaries are snapshots of what people typed, so
  they are added as text nodes with `el()`: no `innerHTML`, no HTML parsing. Long words and
  right-to-left or zero-width text wrap inside the card (`overflow-wrap: anywhere`) down to
  320 px.
- **Focus follows the action.** After "Show older changes" finishes, focus stays on the new
  button if there is another page, or moves to the list when there isn't; if paging fails, focus
  moves to **Try again**. Pressing **Try again** on the first load also keeps focus inside the
  card: on the "Loading activity…" status while the retry runs, on the list (or empty message)
  when rows arrive, and on the new **Try again** if it fails again. Buttons in the card use the
  app's 2 px accent focus ring; the loading status, empty message and list take the same ring
  when focused.
- **Plain-words explanation on the screen.** The intro says what the log is, that it is newest
  first, that times follow the household's time zone from Settings (or this device's clock while
  the household follows the server's time), that only the Owner and Partners can see it, that
  the newest 10,000 changes are kept, and that passwords, sign-in codes and card numbers are
  never stored in it.

## Alternatives considered
- **Its own Settings tab:** consistent with the other settings areas, but makes eight tabs that
  scroll on a phone, hides a tab for two of four roles, and separates the log from the role
  descriptions that explain who may read it.
- **A modal or a disclosure (`<details>`):** hides the list behind an extra tap and makes the
  empty and error states easy to miss. A plain section is readable and testable as it is.
- **Loading the whole kept log at once:** up to 10,000 rows would make the Household tab heavy
  on a phone and slow to open; cursor paging keeps the first screen small and works with the API.
- **Formatting times on the server:** would need another API field or a per-household setting in
  the response; the household's IANA zone is already in `/api/state`, so the browser can format
  it with `Intl.DateTimeFormat`.

## How to reverse it
Delete the `activitySection` / `activityWhen` functions and the `can("log")` fill call in
`app/static/app.js`, the `.act-*` rules in `app/static/styles.css`, bump the cache versions in
`index.html` and `sw.js`, and remove the screen section from the README. The API and table stay.
