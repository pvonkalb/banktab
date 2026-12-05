"""Read debug mode sessions (Settings → Account → Debug mode) as a timeline.

    python tools/debug.py list                 recent sessions, newest first
    python tools/debug.py show [id] [--full]   one session (default: the newest)
    python tools/debug.py show --json          the raw steps, one JSON object per line

The timeline shows times in the browser's own time zone, with server errors (tracebacks and
500s from `journalctl -u banktab`) from the same minutes merged in when journalctl is there.
Read-only: it never changes a session.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.main import DATA_DIR  # noqa: E402

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{DATA_DIR / 'accounts.db'}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def utc(s: str) -> dt.datetime:
    s = s.replace("Z", "+00:00").replace(" ", "T")
    d = dt.datetime.fromisoformat(s)
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def cmd_list(conn) -> None:
    rows = conn.execute("""SELECT d.*, u.username FROM debug_sessions d LEFT JOIN users u ON u.id = d.user_id
                           ORDER BY d.started_at DESC""").fetchall()
    if not rows:
        print("No debug sessions.")
    now = dt.datetime.now(dt.timezone.utc)
    for r in rows:
        on = r["ended_at"] is None and utc(r["ends_at"]) > now
        print(f"{r['id']}  {r['started_at']} UTC  {r['username'] or '?':20} {'ON  ' if on else '    '}"
              f"{r['steps']:4} steps {r['notes']:2} note{'' if r['notes'] == 1 else 's'}  {r['device']}")


def journal(start: dt.datetime, end: dt.datetime) -> list[tuple[dt.datetime, str]]:
    """Server errors between start and end: each traceback as one item, plus 500 responses."""
    if not shutil.which("journalctl"):
        return []
    fmt = "%Y-%m-%d %H:%M:%S"
    try:
        out = subprocess.run(["journalctl", "-u", "banktab", "--no-pager", "-o", "short-iso-precise", "--utc",
                              "--since", (start - dt.timedelta(seconds=5)).strftime(fmt),
                              "--until", (end + dt.timedelta(seconds=5)).strftime(fmt)],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    items, tb = [], None
    for line in out.splitlines():
        stamp, _, rest = line.partition(" ")
        msg = rest.split(": ", 1)[1] if ": " in rest else rest
        try:
            when = utc(stamp)
        except ValueError:
            continue
        if msg.startswith("Traceback"):
            tb = [when, [msg]]
            items.append(tb)
        elif tb and (msg.startswith((" ", "\t")) or not msg.strip() or "Error" in msg.split(":")[0] or "Exception" in msg.split(":")[0]):
            tb[1].append(msg)
            if not msg.startswith((" ", "\t")) and msg.strip():
                tb = None  # the "SomeError: message" line ends it
        else:
            tb = None
            if '" 500' in msg:
                items.append([when, [msg.strip()]])
    return [(w, "\n".join(lines)) for w, lines in items]


def clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + f"… (+{len(s) - n} chars)"


def describe(e: dict, full: bool) -> tuple[str, str]:
    k = e.get("k")
    if k == "start":
        return "Started", f"by {e.get('user')} · {e.get('device', '')}"
    if k == "info":
        return "Device", (f"{e.get('ua')}\n  screen {e.get('screen')} · window {e.get('window')} · {e.get('tz')} · theme {e.get('theme')}/"
                          f"{e.get('accent')} · app v{e.get('app')} · {'installed app' if e.get('standalone') else 'browser tab'}"
                          f"{'' if e.get('online', True) else ' · OFFLINE'}")
    if k == "screen":
        return "Screen", e.get("hash", "")
    if k == "tap":
        return "Tap", f"\"{e.get('what', '')}\"" + (f" → {e['href']}" if e.get("href") else "") + f" ({e.get('tag')})"
    if k == "change":
        extra = f" → {e['picked']}" if "picked" in e else f" → {'ticked' if e['checked'] else 'unticked'}" if "checked" in e else ""
        return "Changed", f"{e.get('field', '')}{extra}"
    if k == "api":
        verb = "Load" if e.get("m") == "GET" else "Save"
        bad = not (200 <= (e.get("s") or 0) < 400)
        line = f"{e.get('m')} {e.get('p')} → {e.get('s') or 'no answer'} in {e.get('ms')} ms"
        if e.get("body") is not None:
            line += "\n  sent: " + clip(json.dumps(e["body"], ensure_ascii=False), 100000 if full else 800)
        if e.get("err"):
            line += f"\n  answer: {e['err']}"
        return ("ERROR" if bad else verb), line
    if k == "toast":
        return ("Red msg" if e.get("bad") else "Message"), e.get("msg", "")
    if k == "error":
        stack = "\n".join("  " + x for x in (e.get("stack") or "").splitlines()[: (40 if full else 6)])
        return "JS ERROR", f"{e.get('msg')} {e.get('src', '')}\n{stack}".rstrip()
    if k == "note":
        line = f"\"{e.get('text', '')}\"  on {e.get('hash', '')}"
        if e.get("screen"):
            text = clip(e["screen"], 100000 if full else 3000)
            line += "\n  screen text:\n" + "\n".join("    " + x for x in text.splitlines() if x.strip())
        return "NOTE", line
    if k == "stop":
        return "Stopped", e.get("why", "")
    return k or "?", json.dumps(e, ensure_ascii=False)


def cmd_show(conn, sid: str | None, full: bool, raw: bool) -> None:
    if sid:
        r = conn.execute("SELECT d.*, u.username FROM debug_sessions d LEFT JOIN users u ON u.id = d.user_id WHERE d.id=?", (sid,)).fetchone()
    else:
        r = conn.execute("SELECT d.*, u.username FROM debug_sessions d LEFT JOIN users u ON u.id = d.user_id ORDER BY d.started_at DESC LIMIT 1").fetchone()
    if r is None:
        sys.exit("No such debug session.")
    path = DATA_DIR / "debug" / f"{r['id']}.jsonl"
    events = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    if raw:
        for e in events:
            print(json.dumps(e, ensure_ascii=False))
        return
    info = next((e for e in events if e.get("k") == "info"), {})
    tz = None
    if ZoneInfo and info.get("tz"):
        try:
            tz = ZoneInfo(info["tz"])
        except Exception:
            tz = None
    if tz is None and isinstance(info.get("offset"), int):
        tz = dt.timezone(dt.timedelta(minutes=info["offset"]))
    tz = tz or dt.timezone.utc
    rows = []
    for i, e in enumerate(events):
        when = utc(e.get("t") or e.get("at"))
        rows.append((when, i, *describe(e, full)))
    start, end = utc(r["started_at"]), utc(r["ended_at"] or r["ends_at"])
    if events:
        end = min(end, max(x[0] for x in rows) + dt.timedelta(minutes=1))
    # Steps stay in the order they were saved (the browser's and server's clocks can differ by a
    # moment); each server error goes in after the last step that happened before it.
    for when, text in journal(start, end):
        at = next((j for j, x in enumerate(rows) if x[0] > when), len(rows))
        rows.insert(at, (when, -1, "SERVER", text))
    print(f"Debug session {r['id']} · {r['username']} · {r['device']}")
    print(f"{start.astimezone(tz):%a %b %d %Y %I:%M %p} to {end.astimezone(tz):%I:%M %p} ({tz}) · "
          f"{r['steps']} steps · {r['notes']} note{'' if r['notes'] == 1 else 's'}{' · still on' if r['ended_at'] is None and utc(r['ends_at']) > dt.datetime.now(dt.timezone.utc) else ''}\n")
    for when, _, kind, text in rows:
        lines = text.splitlines() or [""]
        print(f"{when.astimezone(tz):%H:%M:%S}  {kind:8} {lines[0]}")
        for x in lines[1:]:
            print(f"{'':18}{x}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    s = sub.add_parser("show")
    s.add_argument("id", nargs="?")
    s.add_argument("--full", action="store_true", help="don't shorten long bodies or screen text")
    s.add_argument("--json", action="store_true", help="raw steps")
    a = ap.parse_args()
    conn = connect()
    if a.cmd == "list":
        cmd_list(conn)
    else:
        cmd_show(conn, a.id, a.full, a.json)


if __name__ == "__main__":
    main()
