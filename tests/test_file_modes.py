"""Private data folder (SEC-012, decision 0032): umask 077 and a 0700/0600 chmod walk.

Everything Banktab keeps on disk (accounts.db, households/*.db, backups, debug recordings,
device.key) lives in BUDGET_DATA_DIR. On POSIX these tests prove the folder and its files are
private after a fresh start and after an upgrade from a loose install, that symlinks can't make
the walk change anything outside the folder, and that a failed chmod only logs a warning.
Skipped when the tests run as root (root can chmod anything) or on Windows (no POSIX modes).
"""
from __future__ import annotations

import logging
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import accounts, core, main
from tests.test_api import reset_app

ROOT = Path(__file__).resolve().parents[1]
SKIP = os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0)
pytestmark = pytest.mark.skipif(SKIP, reason="POSIX file modes, and not run as root")


@pytest.fixture(autouse=True)
def known_umask():
    """Start every test with the usual 022 umask and leave the process as it was found."""
    old = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(old)


def mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def close_app():
    for conn in list(main._households.values()) + [main._acct]:
        if conn:
            conn.close()
    main._households.clear()
    main._acct = None


# ---------------------------------------------------------------- the walk

def test_tightens_an_old_install_and_skips_symlinks(tmp_path):
    data = tmp_path / "data"
    (data / "households").mkdir(parents=True)
    (data / "backups" / "backup-1").mkdir(parents=True)
    (data / "debug").mkdir()
    dirs = [data, data / "households", data / "backups", data / "backups" / "backup-1", data / "debug"]
    for d in dirs:
        os.chmod(d, 0o755)
    files = [data / "households" / "1.db", data / "accounts.db-wal", data / "loose.txt",
             data / "debug" / "a.jsonl"]
    for i, f in enumerate(files):
        f.write_bytes(b"x")
        os.chmod(f, (0o644, 0o666, 0o604, 0o666)[i])
    outside_file = tmp_path / "outside.txt"
    outside_file.write_bytes(b"x")
    os.chmod(outside_file, 0o644)
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    os.chmod(outside_dir, 0o755)
    os.symlink(outside_file, data / "link-file")
    os.symlink(outside_dir, data / "link-dir")

    core.private_files(data)

    for d in dirs:
        assert mode(d) == 0o700, d
    for f in files:
        assert mode(f) == 0o600, f
    assert mode(outside_file) == 0o644                      # targets outside are never touched
    assert mode(outside_dir) == 0o755
    assert os.path.islink(data / "link-file") and os.path.islink(data / "link-dir")


def test_only_chmods_entries_that_are_looser(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    os.chmod(data, 0o700)
    f = data / "accounts.db"
    f.write_bytes(b"")
    os.chmod(f, 0o600)
    calls = []
    real = os.chmod

    def spy(p, m, *a, **k):
        calls.append((Path(p), m))
        return real(p, m, *a, **k)

    monkeypatch.setattr(os, "chmod", spy)
    core.private_files(data)
    assert calls == []


def test_missing_folder_is_harmless_and_never_created(tmp_path):
    missing = tmp_path / "nope"
    core.private_files(missing)
    assert not missing.exists()


def test_empty_folder_is_tightened(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    os.chmod(data, 0o777)
    core.private_files(data)
    assert mode(data) == 0o700


def test_sets_umask_so_new_files_and_folders_start_private(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    core.private_files(data)
    assert os.umask(0o077) == 0o077            # returns the umask that was in force
    new_file = data / "new.txt"
    new_file.write_bytes(b"x")
    new_dir = data / "sub"
    new_dir.mkdir()
    assert mode(new_file) == 0o600
    assert mode(new_dir) == 0o700


def test_chmod_failure_logs_five_lines_then_a_count_and_keeps_going(tmp_path, monkeypatch, caplog):
    data = tmp_path / "data"
    (data / "sub").mkdir(parents=True)
    os.chmod(data, 0o700)
    os.chmod(data / "sub", 0o700)
    for i in range(7):
        p = data / f"f{i}.txt"
        p.write_bytes(b"x")
        os.chmod(p, 0o644)
    real = os.chmod

    def flaky(p, m, *a, **k):
        if Path(p).name.startswith("f"):
            raise PermissionError(13, "Permission denied")
        return real(p, m, *a, **k)

    monkeypatch.setattr(os, "chmod", flaky)
    with caplog.at_level(logging.WARNING, logger="budget"):
        core.private_files(data)               # must not raise
    lines = [r.getMessage() for r in caplog.records if r.name == "budget"]
    assert len(lines) == 6                     # five warnings plus the summary line
    for i in range(5):
        assert f"f{i}.txt" in lines[i]
    assert "...and 2 more" in lines[-1]


def test_windows_skips_the_walk(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    os.chmod(data, 0o755)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(os, "chmod", lambda *a, **k: pytest.fail("chmod called on Windows"))
    core.private_files(data)
    assert mode(data) == 0o755


# ---------------------------------------------------------------- startup and new folders

def test_fresh_start_makes_every_folder_and_file_private(tmp_path, monkeypatch):
    data = tmp_path / "data"
    reset_app(monkeypatch, data)
    try:
        with TestClient(main.app):
            assert mode(data) == 0o700
            assert mode(data / "accounts.db") == 0o600
            hid = accounts.create_household(main._acct, data, "Home", setup_done=True)
            hconn = accounts.open_household(data, hid)
            hconn.execute("INSERT INTO income(name, amount_cents) VALUES ('pay', 100)")
            out, n, _ = accounts.backup_all(data, data / "backups", 1)
            main._debug_append("abc", [{"k": "x"}])
            hconn.close()
            assert mode(data / "households") == 0o700
            assert mode(data / "households" / f"{hid}.db") == 0o600
            assert mode(data / "backups") == 0o700
            assert mode(out) == 0o700
            assert n >= 2 and all(mode(p) == 0o600 for p in out.rglob("*.db"))
            assert mode(data / "debug") == 0o700
            assert mode(data / "debug" / "abc.jsonl") == 0o600
            for p in data.rglob("*"):
                if p.is_file() and not p.is_symlink():
                    assert mode(p) == 0o600, p
                if p.is_dir() and not p.is_symlink():
                    assert mode(p) == 0o700, p
    finally:
        close_app()


def test_startup_tightens_an_old_loose_install(tmp_path, monkeypatch):
    data = tmp_path / "data"
    reset_app(monkeypatch, data)
    try:
        conn = accounts.open_accounts(data)
        conn.close()
        os.chmod(data, 0o755)
        os.chmod(data / "accounts.db", 0o644)
        (data / "households").mkdir()
        os.chmod(data / "households", 0o755)
        (data / "households" / "1.db").write_bytes(b"")
        os.chmod(data / "households" / "1.db", 0o644)
        (data / "debug").mkdir()
        os.chmod(data / "debug", 0o755)
        (data / "debug" / "old.jsonl").write_bytes(b"{}\n")
        os.chmod(data / "debug" / "old.jsonl", 0o644)
        with TestClient(main.app):
            assert mode(data) == 0o700
            assert mode(data / "accounts.db") == 0o600
            assert mode(data / "households") == 0o700
            assert mode(data / "households" / "1.db") == 0o600
            assert mode(data / "debug") == 0o700
            assert mode(data / "debug" / "old.jsonl") == 0o600
    finally:
        close_app()


def test_startup_keeps_serving_when_chmod_fails(tmp_path, monkeypatch, caplog):
    data = tmp_path / "data"
    data.mkdir()
    os.chmod(data, 0o755)
    reset_app(monkeypatch, data)
    monkeypatch.setattr(os, "chmod", lambda *a, **k: (_ for _ in ()).throw(PermissionError(13, "denied")))
    try:
        with caplog.at_level(logging.WARNING, logger="budget"):
            with TestClient(main.app) as c:
                assert c.get("/api/health").status_code == 200
        msgs = [r.getMessage() for r in caplog.records if r.name == "budget"]
        assert any("." in m for m in msgs)
    finally:
        close_app()


# ---------------------------------------------------------------- the command-line tools

def _loose_data(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    os.chmod(data, 0o755)
    stale = data / "old.txt"
    stale.write_bytes(b"x")
    os.chmod(stale, 0o644)
    return data, stale


def _run_tool(script, args, data, **env):
    full = {**os.environ, "BUDGET_DATA_DIR": str(data), "BUDGET_BACKUP_KEEP": "0", **env}
    return subprocess.run([sys.executable, str(ROOT / "tools" / script), *args], env=full,
                          capture_output=True, text=True, cwd=str(data.parent))


def test_manage_tightens_the_data_folder(tmp_path):
    data, stale = _loose_data(tmp_path)
    r = _run_tool("manage.py", ["households"], data)
    assert r.returncode == 0, r.stderr
    assert mode(data) == 0o700
    assert mode(stale) == 0o600
    assert mode(data / "accounts.db") == 0o600


def test_backup_tool_tightens_data_and_writes_private_backups(tmp_path):
    data, stale = _loose_data(tmp_path)
    c = sqlite3.connect(data / "accounts.db")
    c.execute("CREATE TABLE t(x)")
    c.commit()
    c.close()
    os.chmod(data / "accounts.db", 0o644)
    r = _run_tool("backup.py", [], data)
    assert r.returncode == 0, r.stderr
    assert mode(data) == 0o700
    assert mode(stale) == 0o600
    backups = list((data / "backups").glob("backup-*"))
    assert len(backups) == 1
    assert mode(data / "backups") == 0o700
    assert mode(backups[0]) == 0o700
    assert mode(backups[0] / "accounts.db") == 0o600


def test_offsite_backup_tightens_the_data_folder_first(tmp_path):
    data, stale = _loose_data(tmp_path)
    r = _run_tool("offsite_backup.py", ["--dry-run"], data, OFFSITE_RECIPIENT="")
    assert r.returncode == 1 and "OFFSITE_RECIPIENT" in r.stderr
    assert mode(data) == 0o700
    assert mode(stale) == 0o600


def test_backup_all_reuses_a_folder_made_in_the_same_second(tmp_path, monkeypatch):
    """Two backups in the same second share the stamped folder name, as they always have."""
    data = tmp_path / "data"
    accounts.open_accounts(data).close()
    core.private_files(data)                   # as the app and tools do before backing up
    out1, _, _ = accounts.backup_all(data, tmp_path / "backups", keep=0)
    out2, _, _ = accounts.backup_all(data, tmp_path / "backups", keep=0)
    assert out1 == out2
    assert mode(out1) == 0o700 and mode(out1 / "accounts.db") == 0o600


def test_data_dir_that_is_a_file_is_left_alone(tmp_path):
    not_a_dir = tmp_path / "data"
    not_a_dir.write_bytes(b"x")
    os.chmod(not_a_dir, 0o644)
    core.private_files(not_a_dir)              # must not raise
    assert mode(not_a_dir) == 0o644


def test_unreadable_subfolder_logs_rather_than_stopping(tmp_path, caplog):
    data = tmp_path / "data"
    locked = data / "locked"
    locked.mkdir(parents=True)
    os.chmod(data, 0o700)
    os.chmod(locked, 0o000)                    # can't be listed, so os.walk reports an error
    try:
        with caplog.at_level(logging.WARNING, logger="budget"):
            core.private_files(data)
    finally:
        os.chmod(locked, 0o700)
    msgs = [r.getMessage() for r in caplog.records if r.name == "budget"]
    assert any("locked" in m for m in msgs)


def test_an_entry_that_vanishes_mid_walk_is_a_warning_not_a_crash(tmp_path, monkeypatch, caplog):
    data = tmp_path / "data"
    data.mkdir()
    os.chmod(data, 0o700)
    for name in ("gone.txt", "here.txt"):
        p = data / name
        p.write_bytes(b"x")
        os.chmod(p, 0o644)
    real = os.lstat

    def flaky(p, *a, **k):
        if Path(p).name == "gone.txt":
            raise FileNotFoundError(2, "No such file or directory", str(p))
        return real(p, *a, **k)

    monkeypatch.setattr(os, "lstat", flaky)
    with caplog.at_level(logging.WARNING, logger="budget"):
        core.private_files(data)
    monkeypatch.setattr(os, "lstat", real)
    assert mode(data / "here.txt") == 0o600   # the rest of the walk still ran
    msgs = [r.getMessage() for r in caplog.records if r.name == "budget"]
    assert any("gone.txt" in m for m in msgs)
