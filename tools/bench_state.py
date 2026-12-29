"""Time GET /api/state on a demo household and count the SQL statements it runs.

    python tools/bench_state.py --months 120 [--runs 20] [--dump state.json]

Builds a fresh demo household (tools/demo.py) in a temporary folder, logs in through the real
app with FastAPI's TestClient, then calls /api/state `--runs` times. Prints the transaction
count, statements per request, and the median / p95 time. `--dump` writes the response body so
two branches can be compared byte for byte. Demo data only: it never touches a real data folder.
"""
from __future__ import annotations

import argparse
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from fastapi.testclient import TestClient  # noqa: E402

import demo  # noqa: E402
from app import main  # noqa: E402

H = {"X-Budget": "1"}


def count_statements(conn, fn):
    """How many SQL statements `fn` runs on `conn` (sqlite3 trace callback, one call per statement)."""
    seen: list[str] = []
    conn.set_trace_callback(seen.append)
    try:
        fn()
    finally:
        conn.set_trace_callback(None)
    return seen


def run(months: int, runs: int, dump: Path | None, seed: int = 7) -> dict:
    with tempfile.TemporaryDirectory(prefix="banktab-bench-") as tmp:
        data = Path(tmp)
        user, pw = demo.build(data, months, seed)
        main.DATA_DIR, main._acct, main._households, main._synced = data, None, {}, set()
        main.BACKUP_KEEP = 0
        main._hits.clear()
        with TestClient(main.app) as c:
            r = c.post("/api/login", headers=H, json={"username": user, "password": pw})
            assert r.status_code == 200, r.text
            c.get("/api/state")  # warm the connection cache and member sync
            conn = next(iter(main._households.values()))
            tx = conn.execute("SELECT count(*) FROM transactions").fetchone()[0]
            sql = count_statements(conn, lambda: c.get("/api/state"))
            times, body = [], b""
            for _ in range(runs):
                t0 = time.perf_counter()
                resp = c.get("/api/state")
                times.append((time.perf_counter() - t0) * 1000)
                body = resp.content
            gz = c.get("/api/state", headers={"Accept-Encoding": "gzip"})
        for conn in list(main._households.values()) + [main._acct]:
            if conn:
                conn.close()
        main._acct, main._households = None, {}
    if dump:
        dump.write_bytes(body)
    times.sort()
    return {"months": months, "transactions": tx, "statements": len(sql), "bytes": len(body),
            "content_encoding": gz.headers.get("content-encoding", "-"),
            "median_ms": round(statistics.median(times), 1),
            "p95_ms": round(times[max(0, int(len(times) * 0.95) - 1)], 1)}


def main_cli() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=120)
    ap.add_argument("--runs", type=int, default=20)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--dump", type=Path)
    a = ap.parse_args()
    print(run(a.months, a.runs, a.dump, a.seed))


if __name__ == "__main__":
    main_cli()
