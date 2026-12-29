# Changelog

All notable changes to Banktab are recorded here. The format follows [Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/). Banktab has not tagged a release yet; the app reports `VERSION = "1.0.0"` (`app/main.py`). Version links will be added when a release is tagged.

## [Unreleased]

### Added
- `tools/shots.py`: screenshots of every screen at 320/390/768/1280 px in both themes, a contact sheet, and a list of squeezed controls, cut titles and hidden table columns. It's required for CSS and layout reviews (TESTING.md). It also shoots the logged-out pages (log in, sign up, forgot password, privacy). The browser tests run the same checks on every screen at phone widths.
- Docs: architecture overview, decision records and a testing guide.
- Docs: budgeting-model decision records.
- Docs: `ACCESSIBILITY.md`, a WCAG 2.2 AA conformance report (WCAG-EM 2), with browser tests behind its checked claims (`tests/browser/test_a11y_claims.py`). 1.4.10 records text cut off at 320 px, with a strict xfail (finding A11Y-005).
- Docs: `THIRD_PARTY.md`, a STRIDE threat model and an ASVS L2 summary in `SECURITY.md`, and a test that keeps the licence list in step with `requirements.txt`.
- Tests: migration tests for the payback-track schema rewrite.
- Browser tests can use an installed Chromium or Chrome through `BANKTAB_BROWSER_PATH`.

### Changed
- **[MONEY]** Typed amounts are read strictly. `12,50` and `1,5` used to save as $1,250.00 and $15.00; they now show "Use a dot for cents, like 12.50" and save nothing. `1,000.50`, `$5`, `-5` still work, and so do `€` / `£` for a household in that currency. Every amount box shows the reason next to the field.
- **[MONEY]** CSV and statement import use the same rule. A row with an amount it can't read (`12abc`, `4,50`) is listed as "not imported" with the reason, never imported as a guess.
- **[MONEY]** Currencies without two decimal places (JPY, KRW, ...) are no longer offered, and the server refuses to set one. A household that already has one keeps working and sees a warning in Settings; nothing is rewritten.
- Docs: README, `.env.example`, privacy text and `SECURITY.md` now match the code; the Docker image includes `demo.py` and `debug.py`; the documented environment variables are test-enforced.

### Fixed
- Month and category history tables stay inside their card with hostile data: a 60-letter name with no spaces, a $1,234,567.89 category, or a pasted 200-character bank reference. Names, descriptions and notes wrap as a last resort, and only amounts over 10 characters may wrap, after a thousands comma. On phones, long group names wrap instead of being cut, and the history headers drop their spaced capitals below 360 px. On wider screens amounts never wrap, and the add row's Add button is never squeezed by a long note. Ordinary data looks the same as before.
- Emergency fund page on phones with a $2M group budget or a huge savings balance: the page no longer scrolls sideways, the "If the paychecks stopped" figures no longer draw over each other or past the card, and the "Monthly budget by group" table shows every digit. Amounts over 10 characters wrap after a thousands comma, long group names wrap instead of being cut, and month counts are grouped ("28,418.0 mo"). Ordinary amounts look the same. Cache: styles v85, app.js v124, sw `banktab-v131`.
- **[SECURITY]** Login limits can't be dodged with a forged `X-Forwarded-For` (Docker now trusts only `127.0.0.1`; set `FORWARDED_ALLOW_IPS` to your proxy). A global failed-login throttle stops spraying from many addresses, and a browser that logged in before (a signed known-device cookie) is never locked out by it. IPv6 clients are limited per /64. Password hashing no longer blocks other requests, and the right password sent twice after a few typos is no longer refused as "too many attempts".
- Phones and tablets, from a screenshot pass of every screen:
  - "Net worth" and "Dec 2026" are no longer cut to "N…" and "Dec …" on small phones.
  - On the Month page at 320 px, amounts aren't cut at the right edge, and transfer rows get one tint instead of a patch behind each cell.
  - The category page's 12-month table shows its Bank column on small phones.
  - Settings → Income gives each source name a full line, and its Remove button stays on the card.
  - Settings → Household: Make owner and Remove wrap instead of falling off the card.
  - Settings → Account: the password fields stack on small phones, and "Save email" stays on one line.
  - Settings → Categories uses cards up to 999 px, three fields across on tablets (the table needed 840 px).
  - A long group name stays inside its group tab; a 60-character category wraps on Reports.
  - The file picker's button matches the app instead of the browser's grey one.
- Phones: the Settings tabs and the net worth picker scroll sideways with a fade instead of squeezing their labels on top of each other, and the open tab is scrolled into view. Settings → Categories cards line up their labels and the Investment box.
- No screen scrolls sideways at 320 to 2560 px, even with a 60-character category name in a 40-character group, 50+ categories and 200-character descriptions. Long group names are cut with an ellipsis and keep the full name as a tooltip; amounts never split across lines.
- The Month table on phones shows the Bank number under each category name, in the same gold, amber and gray as the wide Bank column.
- Slate and amber text tones now meet WCAG AA contrast (4.5:1) at 12 px in both themes.

### Security
- The API refuses category group names longer than 40 characters (422), on create and on edit. A 5,000-character group used to make every list page 52,000 px wide.
