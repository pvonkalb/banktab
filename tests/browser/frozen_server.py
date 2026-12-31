"""Test-only launcher: run Banktab (or build the demo) as if today were BANKTAB_TODAY (YYYY-MM-DD).

    BANKTAB_TODAY=2026-12-31 python tests/browser/frozen_server.py serve --port 8001
    BANKTAB_TODAY=2028-02-29 python tests/browser/frozen_server.py demo /tmp/data

Why a launcher rather than a flag in app/: this is test-only, and a "pretend the date is X" switch in the
real server would be one more thing that could be left on in production. The server reads "today"
through `dt.date.today()` (each module does `import datetime as dt`) or, for a household with a time
zone, through `app.clock.utc_now()`, so we hand those modules a copy of the datetime module whose
`date.today()` returns the fixed day and fix `app.clock.utc_now` at noon UTC of that day. Other
`datetime.now()` calls stay real: session expiry, rate limits and timestamps keep working normally.
"""
from __future__ import annotations

import datetime as _real
import os
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODULES = ("app.core", "app.main", "app.ai", "app.cards", "app.vaults", "app.accounts", "app.clock")


def frozen_datetime(day: _real.date) -> types.ModuleType:
    class FrozenDate(_real.date):
        @classmethod
        def today(cls):
            return cls(day.year, day.month, day.day)

    shim = types.ModuleType("datetime")
    shim.__dict__.update({k: v for k, v in vars(_real).items() if not k.startswith("__")})
    shim.date = FrozenDate
    return shim


def freeze(day: _real.date, extra=()) -> None:
    import importlib
    shim = frozen_datetime(day)
    for name in (*MODULES, *extra):
        mod = sys.modules.get(name) or importlib.import_module(name)
        mod.dt = shim
    import app.clock as app_clock
    noon = _real.datetime(day.year, day.month, day.day, 12, tzinfo=_real.timezone.utc)
    app_clock.utc_now = lambda: noon


def main(argv: list[str]) -> None:
    day = _real.date.fromisoformat(os.environ["BANKTAB_TODAY"])
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    if argv[0] == "demo":
        import importlib.util
        spec = importlib.util.spec_from_file_location("banktab_demo", ROOT / "tools" / "demo.py")
        demo = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(demo)
        freeze(day)
        demo.dt = frozen_datetime(day)
        _, password = demo.build(Path(argv[1]), months=4, seed=7)
        print(password, flush=True)
    elif argv[0] == "serve":
        import uvicorn
        freeze(day)
        from app.main import app
        uvicorn.run(app, host="127.0.0.1", port=int(argv[argv.index("--port") + 1]), log_level="warning")
    else:
        raise SystemExit("usage: frozen_server.py serve --port N | demo DIR")


if __name__ == "__main__":
    main(sys.argv[1:])
