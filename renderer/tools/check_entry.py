"""Check content entries before they go in: geometry, distance, climb, endpoints, and a
quick picture of the route over terrain shading (out/check/<slug>.png).

    cd renderer && uv run python tools/check_entry.py ../content/<slug>/entry.json [...]

Exit status 1 if any entry fails to load. Read the numbers against the trail's
published distance and climb; look at the picture for detours or missing pieces.
"""

import json
import math
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).parent))

from styles import CACHE, Trail, smoothed  # noqa: E402
from trailmap import dem, osm  # noqa: E402
from trailmap.geo import Viewport, bbox_of, haversine_m, line_length_m  # noqa: E402
from trailmap.render import climb  # noqa: E402
from trailmap.text import font  # noqa: E402

KM, MI, FT = 1000, 1609.344, 3.28084


def check(path: Path) -> bool:
    entry = json.loads(path.read_text())
    slug = path.parent.name
    try:
        t = Trail(entry)
    except Exception as e:  # noqa: BLE001
        print(f"FAIL {slug}: {e}")
        return False
    chains = osm.stitch(t.segs)
    total = sum(line_length_m(s) for s in t.segs)
    d, e, _ = t.profile()
    gain = climb(smoothed(e, 1 / 400))
    start, end = t.main[0], t.main[-1]
    gap = haversine_m(start, end)
    kind = next(k for k in ("relation", "ways_named", "via") if k in entry["route"])
    warn = []
    if len(chains) > 1:
        other = total - t.length
        if other > 0.05 * total:
            warn.append(f"{len(chains)} pieces; {other / KM:.1f} km not in the main line")
    if "via" in entry["route"]:
        mode = "bicycle" if entry.get("activity") in ("mtb", "bike-tour") else "foot"
        bad = osm.closed_ways(entry["route"]["via"], entry["route"].get("profile", "hiking-mountain"), CACHE, mode)
        if bad:
            warn.append(f"{sum(m for m, _ in bad):.0f} m on ways closed to {mode} (e.g. {bad[0][1]})")
    if entry.get("loop") and gap > 300:
        warn.append(f"marked loop but ends {gap:.0f} m apart")
    print(
        f"ok   {slug:28s} {kind:10s} {t.length / KM:6.1f} km {t.length / MI:5.1f} mi  "
        f"gain {gain:5.0f} m {gain * FT:6.0f} ft  high {e.max() * FT:5.0f} ft  "
        f"start→end {gap / KM:5.2f} km" + ("  WARN " + "; ".join(warn) if warn else "")
    )

    # Picture: route on hillshade, all pieces grey, main line red, via points blue
    vp = Viewport.fit(bbox_of(t.segs), 600, 800, pad=0.08, min_span_m=1500)
    elev = dem.blur(dem.elevation_grid(vp, CACHE), 1)
    shade = dem.hillshade(elev, vp.ground_m_per_px)
    base = (180 + 70 * shade).clip(0, 255).astype(np.uint8)
    rgb = np.stack([base, base, base], -1)
    rgb[elev <= 0.5] = (170, 195, 220)
    img = Image.fromarray(rgb, "RGB")
    dr = ImageDraw.Draw(img)
    for s in t.segs:
        dr.line(vp.pts(s), fill=(120, 120, 120), width=3)
    dr.line(vp.pts(t.main), fill=(200, 40, 40), width=3)
    for lon, lat in entry["route"].get("via", []):
        x, y = vp.px(lon, lat)
        dr.ellipse((x - 4, y - 4, x + 4, y + 4), outline=(30, 60, 200), width=2)
    for (lon, lat), c in ((start, (230, 190, 0)), (end, (255, 255, 255))):
        x, y = vp.px(lon, lat)
        dr.ellipse((x - 6, y - 6, x + 6, y + 6), fill=c, outline=(0, 0, 0), width=2)
    km = 10 ** math.floor(math.log10(max(vp.ground_width_m / 4000, 1e-3)))
    bar = km * KM / vp.ground_m_per_px
    dr.line((16, 780, 16 + bar, 780), fill=(0, 0, 0), width=3)
    f = font(13, "Demi Bold")
    dr.text((16, 760), f"{km:g} km", font=f, fill=(0, 0, 0))
    dr.text((16, 12), f"{entry['title']}  {t.length / MI:.1f} mi  {gain * FT:,.0f} ft", font=font(16, "Demi Bold"), fill=(0, 0, 0))
    out = ROOT / "out" / "check" / f"{slug}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return True


if __name__ == "__main__":
    ok = all([check(Path(p)) for p in sys.argv[1:]])
    sys.exit(0 if ok else 1)
