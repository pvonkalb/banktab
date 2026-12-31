# 0026: Display names and household names are stored on one line

- Status: accepted
- Date: 2026-12-30

## Context

A display name or household name could hold a newline (or another control character), because the
API models only limited length. The invite email puts both names in the subject, and Python's
`email` package refuses a header value with a line feed (`ValueError: Header values may not contain
linefeed or carriage return characters`). The send runs in a background thread, so the API still
answered `emailed: true`, the error only reached the server log, and the invited person got
nothing. A crafted name such as `Sam\nBcc: evil@example.com` was also a header-injection attempt
waiting for a looser mail path.

## Decision

1. **Clean on every write, don't refuse.** `accounts.one_line` replaces line breaks and tabs with
   one space, drops other control characters (Unicode category `Cc`) and unpaired surrogates
   (`Cs`, which SQLite and email cannot encode), and trims the ends. It keeps letters in every
   script, emoji sequences, zero-width joiners, right-to-left marks and non-breaking spaces. Every
   path that stores a person's or household's name uses it: first run, sign up, join,
   `PATCH /api/account`, `PATCH /api/household`, `create_household`, the management CLI
   (`tools/manage.py adduser` and `import-household`), and legacy migration. A name that is empty
   after cleaning gets a plain error ("Enter your name.") instead of being saved blank. Name fields
   run the same cleaner before pydantic checks the type, so a JSON string with an unpaired
   surrogate is cleaned instead of rejected with an error that cannot be serialised; a validation
   error handler strips surrogates from error details as a safety net. `PATCH /api/account` checks
   and cleans every field before writing any, and saves its updates in one transaction.
2. **Clean headers again when sending.** `accounts.send_email` runs `one_line` over the From, To
   and Subject headers. Rows saved before this change, or carried over by a migration, may still
   hold a newline; the defensive pass keeps the mail going out and makes header injection
   impossible.
3. **Do not rewrite old rows.** Stored names are cleaned when someone next saves them. Nothing is
   re-checked on read, and the subject is safe at send time.

Cleaning was chosen over refusing so a pasted line break in a name field still saves the way a
single-line HTML input would, and the existing invite test keeps its 200 response.

## Consequences

- A name saved through the app, the management CLI or a legacy migration is always one printable
  line without control characters or unpaired surrogates.
- Old rows may keep a newline until they are saved again; email still sends.
- Names in other scripts and with emoji are unchanged.

## How to reverse

- **Refuse instead of clean:** make `accounts.one_line` raise `AccountError` when it finds a line
  break, control character or unpaired surrogate, and update the name tests to expect a 400.
- **Remove the write-time cleaning:** delete `CleanName` and the `accounts.one_line` calls in
  `app/main.py`, `create_household`, `tools/manage.py` and `migrate_legacy`; keep the header
  cleaning in `send_email` so email still works.
