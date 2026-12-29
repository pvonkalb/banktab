# 0011: Input limits at the edge (ids, lengths, months, dates, email)

- Status: accepted
- Date: 2026-12-25

## Context

The QA audit found inputs that gave a 500 or let one member spoil a page for the whole household:
an id over 64 bits (SEC-007), a 3,000-character category group that made the Bank page 31,074 px
wide (SEC-008), a tracker export named in Chinese (SEC-005), a debug event kind sent as a list
(SEC-009), and loose month, date, email and positions checks (SEC-022).

## Decision

1. **Ids.** One shared type in `app/main.py`: `1 <= id < 2**63`. It is used for every path, query
   and body id (`PathId`, `QueryId`, `StrictId`). Body ids are strict integers: lax mode read
   JSON `true` as id 1 (found in review). Path and query ids arrive as text, so they stay lax. SQLite stores INTEGER as a signed 64-bit
   value, so this is the widest range the database can hold. Out of range is a 422. An
   `OverflowError` handler returns a 422 as a safety net for anything missed.
2. **Lengths.** Every string and list in the API models has a `max_length`. A unit test reads
   each model's JSON schema and fails if one is missing, so new fields can't skip it. The limits
   match the UI: `grp` 40, tag lists 50, `ym` 7, dates 10, `intent` 20. Path and query strings
   are capped too.
3. **Months.** `core.valid_ym` uses `re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", ym, re.ASCII)` and no
   `assert`, since `python -O` strips asserts.
4. **Dates.** `core.valid_date` takes only plain `YYYY-MM-DD` in ASCII digits.
   `date.fromisoformat` also accepts `20261225` and week dates since Python 3.11, so it is not
   enough on its own.
5. **Year range: 1970 to 2099.** This applies to new months and dates. A budget covers the near
   past and the near future; a year outside it is almost always a typo (`0226`, `9999`). Such a
   typo would sort first or last forever and stretch every report. `0001-01-01` also crashed the
   statement check: it overflowed when the check took 4 days off. Data already saved is never
   re-checked on read.
6. **Email.** RFC 5322 dot-atom local part, letters in any script (RFC 6531), and `+`. The domain
   is labels of letters and digits in any script (IDN) with inner hyphens, and the last label
   isn't all digits. Quoted local parts and IP literals are refused.
7. **Positions.** A negative quantity or value refuses the whole file, with a plain message. A
   vault is what you own; Banktab doesn't model short sales or margin loans.
8. **Export filenames.** `Content-Disposition` sends an ASCII-folded `filename=` and a UTF-8
   `filename*=`, as RFC 6266 section 4.3 recommends. The encoding is RFC 8187, which replaced
   RFC 5987. The name keeps letters, digits, symbols (So), combining marks (Mn, Mc, Me) and
   U+FE0F, so `नमस्ते` and `Café` (decomposed) keep their vowel signs and accents. A zero-width
   joiner stays only between two kept characters, so `👨‍👩‍👧` stays one emoji. Every other format
   character (U+202E, U+200B), control characters, dots and slashes are dropped.

## Consequences

- Older data with a year outside 1970-2099 still loads and shows. Only a new entry or edit with
  such a date is refused.
- A brokerage file with a short position must be cleaned up first, or the balance typed in.

## How to reverse

- Widen the year range: change `core.MIN_YEAR` / `core.MAX_YEAR`.
- Allow negative positions: remove the check in `vaults.parse_positions`.
- A specific length limit: edit the `Field(max_length=...)` and keep the schema test passing.
