"""Nightly off-site backup: a fresh, checked, encrypted copy of every database, uploaded and verified.

    python tools/offsite_backup.py            # run it (settings from the environment, see below)
    python tools/offsite_backup.py --dry-run  # everything except upload, prune and ping

Steps, and nothing is reported as OK unless every one passes:
  1. consistent copies of accounts.db and households/*.db (same as tools/backup.py), into a
     private temporary folder;
  2. PRAGMA integrity_check on each copy;
  3. one .tar.gz of them, encrypted with `age` to OFFSITE_RECIPIENT (the public half of a key
     the owner keeps off the server, so the server can lock backups but never open them);
  4. upload with `rclone` to OFFSITE_REMOTE, then compare the uploaded file's MD5 with ours;
  5. prune old uploads: keep the newest OFFSITE_KEEP_DAILY, plus the newest of each of the
     last OFFSITE_KEEP_MONTHLY months (never touching anything if fewer than 2 would remain);
  6. ping HC_PING_URL (healthchecks.io) with a short note. Failures ping HC_PING_URL/fail with
     the reason. No budget data is ever sent to the ping.

Environment: BUDGET_DATA_DIR, OFFSITE_REMOTE (e.g. "gdrive:Banktab backups"), OFFSITE_RECIPIENT
(age1...), RCLONE_CONFIG, HC_PING_URL (optional), OFFSITE_KEEP_DAILY (30), OFFSITE_KEEP_MONTHLY (12).

To restore: download a file, then `age -d -i banktab-backup-key.txt FILE | tar xz`.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import os
import re
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import core  # noqa: E402
from app.accounts import backup_all  # noqa: E402

# The trailing "Z" (UTC) is optional so backups named before it are still pruned.
NAME = re.compile(r"^banktab-(\d{8})-(\d{6})Z?\.tar\.gz\.age$")


def keep_set(names: list[str], daily: int, monthly: int) -> set[str]:
    """Which backup files to keep: the newest `daily`, plus the newest one of each of the newest
    `monthly` months. Files that don't look like our backups are always kept (never ours to delete)."""
    ours = sorted((n for n in names if NAME.match(n)), reverse=True)
    keep = {n for n in names if not NAME.match(n)} | set(ours[:daily])
    months: dict[str, str] = {}
    for n in ours:
        months.setdefault(NAME.match(n).group(1)[:6], n)
    keep |= set(list(months.values())[:monthly])
    return keep


def run(cmd: list[str], **kw) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode:
        raise RuntimeError(f"{Path(cmd[0]).name} failed: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout


def ping(url: str | None, suffix: str = "", body: str = "") -> None:
    if not url:
        return
    try:
        urllib.request.urlopen(urllib.request.Request(url + suffix, data=body.encode()[:10000]), timeout=15)
    except OSError as e:   # a failed ping mustn't hide the backup's own result; healthchecks will alert anyway
        print(f"warning: ping failed: {e}", file=sys.stderr)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    data = Path(os.environ.get("BUDGET_DATA_DIR", "data"))
    core.private_files(data)
    remote = os.environ.get("OFFSITE_REMOTE", "")
    recipient = os.environ.get("OFFSITE_RECIPIENT", "")
    hc = None if a.dry_run else os.environ.get("HC_PING_URL") or None
    daily, monthly = int(os.environ.get("OFFSITE_KEEP_DAILY", 30)), int(os.environ.get("OFFSITE_KEEP_MONTHLY", 12))
    ping(hc, "/start")
    try:
        if not recipient.startswith("age1"):
            raise RuntimeError("OFFSITE_RECIPIENT isn't an age public key (age1...)")
        if not remote and not a.dry_run:
            raise RuntimeError("OFFSITE_REMOTE isn't set")
        with tempfile.TemporaryDirectory(prefix="banktab-offsite-") as tmp:
            os.chmod(tmp, 0o700)
            tmp = Path(tmp)
            out, n, _ = backup_all(data, tmp / "copies", keep=0)
            dbs = sorted(out.rglob("*.db"))
            if n == 0 or not dbs:
                raise RuntimeError(f"no databases found in {data}")
            for db in dbs:
                c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                ok = c.execute("PRAGMA integrity_check").fetchone()[0]
                c.close()
                if ok != "ok":
                    raise RuntimeError(f"integrity check failed for {db.relative_to(out)}: {ok}")
            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%SZ")
            tarball, name = tmp / "b.tar.gz", f"banktab-{stamp}.tar.gz.age"
            with tarfile.open(tarball, "w:gz") as t:
                for db in dbs:
                    t.add(db, arcname=str(db.relative_to(out)))
            locked = tmp / name
            run(["age", "-r", recipient, "-o", str(locked), str(tarball)])
            md5 = hashlib.md5(locked.read_bytes()).hexdigest()
            size = locked.stat().st_size
            note = f"ok: {len(dbs)} databases, integrity ok, {size // 1024} KB encrypted"
            if a.dry_run:
                print(note + " (dry run: not uploaded)")
                return 0
            run(["rclone", "copyto", str(locked), f"{remote}/{name}"])
            got = run(["rclone", "md5sum", f"{remote}/{name}"]).split()
            if not got or got[0].lower() != md5:
                raise RuntimeError(f"uploaded file doesn't match (MD5 {got[:1]} vs {md5})")
            note += ", uploaded and MD5 verified"
        names = [x.strip() for x in run(["rclone", "lsf", "--files-only", remote]).splitlines() if x.strip()]
        if name not in names:
            raise RuntimeError("the new backup isn't in the remote listing")
        keep = keep_set(names, daily, monthly)
        old = [x for x in names if x not in keep]
        if old and len(keep & {x for x in names if NAME.match(x)}) >= 2:
            for x in old:
                run(["rclone", "deletefile", f"{remote}/{x}"])
            note += f", pruned {len(old)} old"
        note += f", {len(names) - len(old)} kept"
        print(note)
        ping(hc, "", note)
        return 0
    except Exception as e:  # noqa: BLE001 - report every failure, then fail the run
        msg = f"FAILED: {e}"
        print(msg, file=sys.stderr)
        ping(hc, "/fail", msg)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
