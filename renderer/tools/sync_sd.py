"""Copy rendered maps onto the frame's microSD card.

Usage: uv run python tools/sync_sd.py "/Volumes/NO NAME" out/bay-area/dipsea out/ski/... 
       uv run python tools/sync_sd.py "/Volumes/NO NAME" --all      (every map under out/)

Layout on the card: /frame/maps/<collection>/<slug>/{map.bin, meta.json, thumb.png}
Uses plain data copies (no macOS metadata), so no ._ files land on the FAT card.
"""

import shutil
import sys
from pathlib import Path

FILES = ("map.bin", "meta.json", "thumb.png")
root = Path(sys.argv[1])
if not root.is_dir():
    sys.exit(f"{root} is not a mounted volume")
dirs = sorted(p.parent for p in Path("out").glob("*/*/map.bin")) if sys.argv[2:] == ["--all"] else [Path(p) for p in sys.argv[2:]]
dest_root = root / "frame" / "maps"
for d in dirs:
    rel = d.relative_to("out")
    dest = dest_root / rel
    dest.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        if not (d / f).exists():
            sys.exit(f"{d} is missing {f}; re-render it")
        shutil.copyfile(d / f, dest / f)
    print(f"copied {rel}")
print(f"{len(dirs)} maps on {root}")
