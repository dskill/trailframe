import argparse
import json
import sys
from pathlib import Path

from .render import render

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    p = argparse.ArgumentParser(prog="trailmap", description="Render 6-color trail maps")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render", help="render one or more spec files")
    r.add_argument("specs", nargs="+", type=Path)
    r.add_argument("--out", type=Path, default=ROOT / "out")
    r.add_argument("--cache", type=Path, default=ROOT / "cache")
    args = p.parse_args()

    failed = 0
    for spec_path in args.specs:
        spec = json.loads(spec_path.read_text())
        try:
            out = render(spec, args.out, args.cache)
            print(f"ok   {spec['id']} -> {out}")
        except Exception as e:  # noqa: BLE001 - report and keep going through the batch
            failed += 1
            print(f"FAIL {spec.get('id', spec_path)}: {e}", file=sys.stderr)
    sys.exit(1 if failed else 0)
