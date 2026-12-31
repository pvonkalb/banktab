# 0032: Private data folder — umask 077 and a 0700/0600 chmod walk at startup

Date: 2026-12-31 · Status: accepted

## Context
Every database, backup, debug recording and `device.key` lives in `BUDGET_DATA_DIR`. They were
created with the process default modes (0644 files in 0755 folders), so another local user or
container on the same host could read the whole budget and, before TOTP secrets were encrypted,
the two-step secrets (finding SEC-012). Two things are needed: new files must start private, and
existing installs must be tightened without the user doing anything.

## Decision
- **`os.umask(0o077)`** is set once before the first file is created, so every file the process
  creates from then on is `0600` and every folder `0700`. New folders are also created with an
  explicit `mkdir(mode=0o700)` in `open_accounts`, `open_household`, `backup_all`, the debug
  folder and the command-line tools.
- **`core.private_files(data_dir)`** runs at the first `_open_acct()` (app startup, before any
  file is created) and at the start of `tools/manage.py`, `tools/backup.py` and
  `tools/offsite_backup.py`. It walks the folder with `os.walk(..., followlinks=False)`, sets
  the data folder and every folder inside it to `0700` and every regular file to `0600`, and only
  calls `chmod` when the mode is looser (any group or other bit is set). Symlinks are skipped
  with `os.lstat`, so a link planted in the folder can't make the walk change a target outside
  it. A missing folder is not created by the walk.
- **Failures never stop the app.** A `PermissionError` or other `OSError` is logged as a warning
  with the relative path (at most five lines, then "...and N more") and the walk continues: a
  bind mount owned by another uid must not keep Banktab from starting.
- **Windows:** the walk returns at once because `chmod` there can only set the read-only bit;
  the folder's ACLs are relied on, and the README and SECURITY.md say so.
- **Container:** the `Dockerfile` creates `/data` with mode `0700`, owned by the non-root user.
- **Why not rely on the umask alone:** it only affects files created afterwards. **Why not set
  the modes per file at creation:** SQLite creates `-wal` and `-shm` itself and copies the `.db`
  file's mode onto them, so tightening the `.db` file covers those too, and the startup walk
  catches everything already on disk.

## Consequences
A copied data folder, a local backup folder or another local account can no longer read the
databases unless OS permissions or container settings allow it. The umask is process-wide, so
every file the server writes is private by default, which is intended. Reversing it: remove the
`private_files` call and the umask line; nothing on disk needs to change, and `chmod` can be
used to loosen the folder again. No data format changes.
