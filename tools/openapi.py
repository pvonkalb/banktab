"""Write the API reference docs/openapi.json from the FastAPI app (dev tool; no extra packages).

    python tools/openapi.py            # rewrite docs/openapi.json
    python tools/openapi.py --check    # exit 1 if docs/openapi.json is out of date
    python tools/openapi.py --out FILE

The live server keeps /docs, /redoc and /openapi.json turned off on purpose; this file is the
reference. It holds only what FastAPI derives from the route declarations: sorted keys, two-space
indent, LF line endings, no server URL and no data from a household.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "docs" / "openapi.json"
REGENERATE = "python tools/openapi.py"


def build() -> dict:
    """The OpenAPI schema the app declares, as a plain dict."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.main import app
    return app.openapi()


def render(spec: dict) -> str:
    """The exact bytes written to the file: sorted keys, two-space indent, one trailing newline."""
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write the API reference from the FastAPI app.")
    ap.add_argument("--out", type=Path, default=TARGET, help="file to write (default: docs/openapi.json)")
    ap.add_argument("--check", action="store_true", help="only check that the file is up to date")
    args = ap.parse_args(argv)
    text = render(build())
    if args.check:
        # Compare raw bytes so CRLF endings or a non-UTF-8 file count as stale rather than being
        # normalised away by universal newlines (or crashing the decoder).
        try:
            current = args.out.read_bytes() if args.out.exists() else None
        except OSError as e:
            print(f"error: cannot read {args.out}: {e}", file=sys.stderr)
            return 1
        if current != text.encode("utf-8"):
            print(f"{args.out} is out of date. Run: {REGENERATE}", file=sys.stderr)
            return 1
        print(f"{args.out} is up to date.")
        return 0
    try:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with open(args.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    except OSError as e:
        print(f"error: cannot write {args.out}: {e}", file=sys.stderr)
        return 1
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
