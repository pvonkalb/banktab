"""Off-site backup: what's kept, and a full run end to end (to a local folder standing in for Drive)."""
import io
import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from offsite_backup import keep_set  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def names(days):
    return [f"banktab-{d}-031500.tar.gz.age" for d in days]


def test_keeps_newest_daily_and_one_per_month():
    days = [f"2026{m:02d}{d:02d}" for m in range(1, 13) for d in (1, 15, 28)]   # 36 files over a year
    all_ = names(days)
    keep = keep_set(all_ + ["notes.txt"], daily=5, monthly=3)
    assert "notes.txt" in keep                                   # not ours: never deleted
    assert set(names(days[-5:])) <= keep                         # newest 5
    assert "banktab-20261028-031500.tar.gz.age" in keep          # newest of October (3rd month)
    assert "banktab-20260928-031500.tar.gz.age" not in keep      # 4th month back: gone
    assert len(keep) == 5 + 1 + 1                                 # Dec+Nov are already in the daily 5


def test_keeps_everything_while_young():
    few = names(["20261201", "20261202"])
    assert keep_set(few, daily=30, monthly=12) == set(few)


@pytest.mark.skipif(not (shutil.which("age") and shutil.which("age-keygen") and shutil.which("rclone")),
                    reason="needs age and rclone installed")
def test_full_run_uploads_a_backup_that_restores(tmp_path):
    data = tmp_path / "data"
    (data / "households").mkdir(parents=True)
    for p in (data / "accounts.db", data / "households" / "1.db"):
        c = sqlite3.connect(p)
        c.execute("CREATE TABLE t(x)"); c.execute("INSERT INTO t VALUES (12345)"); c.commit(); c.close()
    key = tmp_path / "key.txt"
    subprocess.run(["age-keygen", "-pq=false", "-o", str(key)], check=True, capture_output=True)
    pub = subprocess.run(["age-keygen", "-y", str(key)], check=True, capture_output=True, text=True).stdout.strip()
    remote = tmp_path / "drive"
    remote.mkdir()
    env = {**os.environ, "BUDGET_DATA_DIR": str(data), "OFFSITE_REMOTE": str(remote), "OFFSITE_RECIPIENT": pub,
           "RCLONE_CONFIG": str(tmp_path / "rclone.conf"), "HC_PING_URL": ""}
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "offsite_backup.py")], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "uploaded and MD5 verified" in r.stdout
    [up] = list(remote.iterdir())
    assert b"12345" not in up.read_bytes()                                       # locked, not readable
    plain = subprocess.run(["age", "-d", "-i", str(key), str(up)], check=True, capture_output=True).stdout
    out = tmp_path / "restored"
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz") as t:
        t.extractall(out, filter="data")
    for rel in ("accounts.db", "households/1.db"):
        assert sqlite3.connect(out / rel).execute("SELECT x FROM t").fetchone()[0] == 12345
    # a bad recipient fails loudly and uploads nothing
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "offsite_backup.py")],
                       env={**env, "OFFSITE_RECIPIENT": "nope"}, capture_output=True, text=True)
    assert r.returncode == 1 and "FAILED" in r.stderr and len(list(remote.iterdir())) == 1
