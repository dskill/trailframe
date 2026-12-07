"""Render one map spec into a 6-ink portrait 784×1120 image plus metadata."""

import json
import math
from dataclasses import dataclass
from pathlib import Path

import contourpy
import numpy as np
from PIL import Image, ImageDraw

from . import dem, osm
from .geo import Viewport, bbox_of, haversine_m, line_length_m
from .palette import BLACK, BLUE, GREEN, INKS, RED, WHITE, YELLOW, palette_bytes
from .text import Placer, font, font_for

VERSION = "0.2.0"
# The frame hangs in portrait. Maps are drawn at 784x1120; map.bin is in the panel's
# native 1120x784 order, so pack_4bpp rotates. The panel is mounted turned 90° clockwise
# (seen from the front), ribbon cable on the left; np.rot90(k=1) maps portrait to native.
# Verified on the real panel 2026-12-06. (If it were mounted the other way: PANEL_ROT90 = 3.)
W, H = 784, 1120
PANEL_ROT90 = 1

# The mat hides the edges of the panel. Pixels hidden on each side of the portrait
# canvas, measured on the hung frame 2026-12-07 against the Peak to Creek render
# (cartouche top border y=10 just hidden, its right border x=774 just hidden, the
# scale bar's "0.5 mi" text ending at y=1080 just visible, left edge flush).
# Art can run under the mat; text, QR codes and anything important stay inside SAFE.
MAT_LEFT, MAT_TOP, MAT_RIGHT, MAT_BOTTOM = 0, 20, 12, 37
SAFE_PAD = 14
SAFE = (MAT_LEFT + SAFE_PAD, MAT_TOP + SAFE_PAD, W - MAT_RIGHT - SAFE_PAD, H - MAT_BOTTOM - SAFE_PAD)  # x0, y0, x1, y1

# ---------------------------------------------------------------- patterns


def _bayer(n: int) -> np.ndarray:
    m = np.array([[0, 2], [3, 1]])
    while m.shape[0] < n:
        k = m.shape[0]
        m = np.block([[4 * m, 4 * m + 2], [4 * m + 3, 4 * m + 1]])
    return (m + 0.5) / (n * n)


BAYER = _bayer(8)


def bayer_mask(density: np.ndarray | float, shape=(H, W)) -> np.ndarray:
    thr = np.tile(BAYER, (shape[0] // 8 + 1, shape[1] // 8 + 1))[: shape[0], : shape[1]]
    return np.asarray(density) > thr


def _mask_img() -> Image.Image:
    return Image.new("L", (W, H), 0)


def _arr(img: Image.Image) -> np.ndarray:
    return np.asarray(img) > 127


# ---------------------------------------------------------------- geometry helpers


def dashed(draw: ImageDraw.ImageDraw, pts, fill: int, width: int, dash: float, gap: float) -> None:
    on, left = True, dash
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        t = 0.0
        while seg > 0 and t < seg:
            step = min(left, seg - t)
            if on:
                a = t / seg
                b = (t + step) / seg
                draw.line([(x0 + (x1 - x0) * a, y0 + (y1 - y0) * a), (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b)], fill=fill, width=width)
            t += step
            left -= step
            if left <= 1e-9:
                on = not on
                left = dash if on else gap


def area_rings(data: osm.OsmData, pred) -> list[tuple[list, list]]:
    """(outer rings, inner rings) per area feature matching `pred(tags)`."""
    out = []
    for w in data.ways:
        if pred(w.tags) and len(w.coords) > 3 and w.coords[0] == w.coords[-1]:
            out.append(([w.coords], []))
    for r in data.relations:
        if pred(r.tags):
            outers = osm.stitch([c for role, _, c in r.members if role in ("outer", "")])
            inners = osm.stitch([c for role, _, c in r.members if role == "inner"])
            out.append((outers, inners))
    return out


def fill_areas(vp: Viewport, areas) -> np.ndarray:
    img = _mask_img()
    d = ImageDraw.Draw(img)
    for outers, inners in areas:
        for ring in outers:
            if len(ring) > 2:
                d.polygon(vp.pts(ring), fill=255)
        for ring in inners:
            if len(ring) > 2:
                d.polygon(vp.pts(ring), fill=0)
    return _arr(img)


def outline_areas(vp: Viewport, areas, width: int) -> np.ndarray:
    img = _mask_img()
    d = ImageDraw.Draw(img)
    for outers, _ in areas:
        for ring in outers:
            if len(ring) > 2:
                d.line(vp.pts(ring), fill=255, width=width)
    return _arr(img)


# ---------------------------------------------------------------- units


@dataclass
class Units:
    imperial: bool = True

    def dist(self, m: float) -> str:
        if self.imperial:
            mi = m / 1609.344
            return f"{mi:.1f} mi" if mi < 100 else f"{mi:,.0f} mi"
        km = m / 1000
        return f"{km:.1f} km" if km < 100 else f"{km:,.0f} km"

    def elev(self, m: float) -> str:
        return f"{m * 3.28084:,.0f} ft" if self.imperial else f"{m:,.0f} m"


# ---------------------------------------------------------------- route analysis


def sample_line(coords, step_m: float):
    """Resample a lon/lat polyline every `step_m` meters."""
    out = [coords[0]]
    carry = 0.0
    for a, b in zip(coords, coords[1:]):
        seg = haversine_m(a, b)
        t = step_m - carry
        while t <= seg:
            f = t / seg
            out.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))
            t += step_m
        carry = (carry + seg) % step_m
    out.append(coords[-1])
    return out


def elevations_along(vp: Viewport, elev: np.ndarray, coords) -> np.ndarray:
    vals = []
    for x, y in vp.pts(coords):
        xi = min(max(int(round(x)), 0), W - 1)
        yi = min(max(int(round(y)), 0), H - 1)
        vals.append(elev[yi, xi])
    return np.array(vals, dtype=np.float32)


def climb(profile: np.ndarray, threshold: float = 4.0) -> float:
    """Total ascent with hysteresis, so DEM noise doesn't count as climbing."""
    if len(profile) == 0:
        return 0.0
    gain, ref = 0.0, float(profile[0])
    for v in profile[1:]:
        v = float(v)
        if v - ref >= threshold:
            gain += v - ref
            ref = v
        elif ref - v >= threshold:
            ref = v
    return gain


# ---------------------------------------------------------------- main


def render(spec: dict, out_root: Path, cache: Path) -> Path:
    units = Units(imperial=spec.get("units", "imperial") == "imperial")

    # 1. Route geometry
    route_data = osm.parse(osm.overpass(osm.route_query(spec["route"]), cache))
    segs, route_tags = osm.route_segments(route_data)
    if not segs:
        raise RuntimeError(f"no route geometry for {spec['id']}")
    chains = osm.stitch(segs)
    main = max(chains, key=line_length_m)
    total_len = sum(line_length_m(s) for s in segs)

    # 2. Viewport
    vp = Viewport.fit(spec.get("bbox") or bbox_of(segs), W, H, pad=spec.get("pad", 0.12), min_span_m=spec.get("min_span_m", 3000))
    detail = spec.get("detail") or osm.detail_for(vp.ground_width_m)
    mpp = vp.ground_m_per_px

    # 3. Context + terrain
    ctx = osm.parse(osm.overpass(osm.context_query(vp.lonlat_bbox, detail), cache))
    elev = dem.elevation_grid(vp, cache)
    elev_s = dem.blur(elev, 1 if detail == "trail" else 2)

    canvas = np.full((H, W), WHITE, dtype=np.uint8)

    # Land cover (green tints)
    forest = fill_areas(vp, area_rings(ctx, lambda t: t.get("landuse") == "forest" or t.get("natural") == "wood"))
    parks = fill_areas(
        vp,
        area_rings(
            ctx,
            lambda t: t.get("boundary") in ("national_park", "protected_area") or t.get("leisure") in ("park", "nature_reserve"),
        ),
    )
    park_edge = outline_areas(
        vp,
        area_rings(ctx, lambda t: t.get("boundary") in ("national_park", "protected_area") or t.get("leisure") == "nature_reserve"),
        width=2,
    )
    # Hillshade, drawn as tone: in forest, shadow deepens the green; on open land,
    # shadow is a light black stipple. Strength scales with zoom level.
    ski = spec.get("activity") == "ski"
    z = (1.3 if ski else 1.0) if detail == "trail" else 1.8 if detail == "region" else 4.0
    shade = dem.hillshade(elev_s, mpp, z=z)
    flat = math.sin(math.radians(40))
    shadow = np.clip((flat - shade) * 1.4, 0, 1)
    if ski:
        canvas[forest & bayer_mask(0.12)] = GREEN
        canvas[bayer_mask(np.clip(shadow * 0.5, 0, 0.42))] = BLACK
    else:
        if parks.any() and not forest.any():
            canvas[parks & bayer_mask(0.10)] = GREEN
        canvas[forest & bayer_mask(0.28 + 0.45 * shadow)] = GREEN
        canvas[forest & bayer_mask(np.clip(shadow - 0.55, 0, 0.25))] = BLACK
        canvas[~forest & bayer_mask(np.clip(shadow * 0.38, 0, 0.32))] = BLACK
        canvas[park_edge] = GREEN

    # Contours
    relief = float(np.percentile(elev_s, 99) - np.percentile(elev_s, 1))
    interval = next((i for i in (10, 20, 25, 50, 100, 200, 250, 500, 1000) if relief / i <= 10), 1000)
    cimg = _mask_img()
    cdraw = ImageDraw.Draw(cimg)
    gen = contourpy.contour_generator(z=elev_s, line_type="Separate")
    lo = math.ceil(max(float(elev_s.min()), 1) / interval) * interval
    for level in np.arange(lo, float(elev_s.max()), interval):
        index = round(level / interval) % 5 == 0
        for line in gen.lines(float(level)):
            if len(line) > 3:
                if index or not ski:
                    cdraw.line([tuple(p) for p in line], fill=255 if index else 128, width=1)
    c = np.asarray(cimg)
    canvas[c == 255] = BLACK
    canvas[(c == 128) & bayer_mask(0.34)] = BLACK

    # Water: sea from the DEM, lakes from OSM.
    sea = dem.blur(elev, 2) <= 0.5
    water = dem.blur(sea.astype(np.float32), 2) > 0.5
    water |= fill_areas(vp, area_rings(ctx, lambda t: t.get("natural") == "water"))
    canvas[water] = BLUE

    img = Image.fromarray(canvas, mode="P")
    img.putpalette(palette_bytes())
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"

    # Waterways
    for w in ctx.ways:
        ww = w.tags.get("waterway")
        if ww:
            draw.line(vp.pts(w.coords), fill=BLUE, width=2 if ww in ("river", "canal") else 1)

    # Rail
    for w in ctx.ways:
        if w.tags.get("railway") == "rail":
            pts = vp.pts(w.coords)
            draw.line(pts, fill=BLACK, width=3)
            dashed(draw, pts, WHITE, 1, 6, 6)

    # Roads and trails
    if detail == "trail":
        major = {"motorway": 4, "trunk": 4, "primary": 3, "secondary": 3, "tertiary": 2, "motorway_link": 2, "trunk_link": 2, "primary_link": 2}
    else:
        major = {"motorway": 3, "trunk": 3, "primary": 2, "secondary": 2, "motorway_link": 2, "trunk_link": 2}
    minor = {"unclassified", "residential", "living_street"}
    paths = {"track", "path", "footway", "bridleway", "cycleway", "steps"}
    for w in ctx.ways:
        hw = w.tags.get("highway")
        if hw in paths:
            dashed(draw, vp.pts(w.coords), BLACK, 1, 4, 3)
    for w in ctx.ways:
        hw = w.tags.get("highway")
        if hw in minor:
            draw.line(vp.pts(w.coords), fill=BLACK, width=1)
    for width in (2, 3, 4):  # draw wider roads last so they sit on top
        for w in ctx.ways:
            hw = w.tags.get("highway")
            if major.get(hw) == width:
                pts = vp.pts(w.coords)
                draw.line(pts, fill=BLACK, width=width + 2)
                draw.line(pts, fill=YELLOW if width == 4 else WHITE, width=width - 1 if width > 2 else 1)

    # Ski pistes (North American trail colors happen to match the inks) and lifts.
    piste_ink = {"novice": GREEN, "easy": GREEN, "intermediate": BLUE, "advanced": BLACK, "expert": BLACK, "freeride": BLACK}
    for w in ctx.ways:
        if w.tags.get("piste:type") == "downhill" and w.tags.get("area") != "yes":
            diff = w.tags.get("piste:difficulty", "intermediate")
            pts = vp.pts(w.coords)
            draw.line(pts, fill=WHITE, width=5)
            if diff in ("expert", "freeride"):
                dashed(draw, pts, BLACK, 3, 7, 3)
            else:
                draw.line(pts, fill=piste_ink.get(diff, BLUE), width=3)
    for w in ctx.ways:
        if w.tags.get("aerialway") in ("cable_car", "gondola", "mixed_lift", "chair_lift", "drag_lift", "t-bar", "j-bar", "platter", "rope_tow", "magic_carpet"):
            pts = vp.pts(w.coords)
            draw.line(pts, fill=BLACK, width=2)
            for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
                seg = math.hypot(x1 - x0, y1 - y0)
                if seg < 1:
                    continue
                nx, ny = -(y1 - y0) / seg * 4, (x1 - x0) / seg * 4
                for k in range(1, int(seg // 14) + 1):
                    cx, cy = x0 + (x1 - x0) * k * 14 / seg, y0 + (y1 - y0) * k * 14 / seg
                    draw.line([(cx - nx, cy - ny), (cx + nx, cy + ny)], fill=BLACK, width=1)

    # Featured route: white casing, red line.
    for s in segs:
        draw.line(vp.pts(s), fill=WHITE, width=9, joint="curve")
    for s in segs:
        draw.line(vp.pts(s), fill=RED, width=5, joint="curve")

    placer = Placer(W, H)

    # Start / end markers
    start, end = main[0], main[-1]
    is_loop = haversine_m(start, end) < 250
    ends = elevations_along(vp, elev, [start, end])
    downhill_first = spec.get("activity") == "ski" and ends[1] > ends[0]
    if spec.get("reverse") or downhill_first:
        start, end = end, start
        main = main[::-1]
    for pt, kind in [(start, "start")] + ([] if is_loop else [(end, "end")]):
        x, y = vp.px(*pt)
        r = 8
        draw.ellipse((x - r, y - r, x + r, y + r), fill=BLACK)
        draw.ellipse((x - r + 3, y - r + 3, x + r - 3, y + r - 3), fill=YELLOW if kind == "start" else WHITE)
        placer.take((x - r, y - r, x + r, y + r))

    # Cartouche (title block) in the corner the route uses least.
    prof = elevations_along(vp, elev, sample_line(main, max(10.0, total_len / 400)))
    wet = prof <= 1.0
    if wet.any() and not wet.all():
        idx = np.arange(len(prof))
        prof = np.interp(idx, idx[~wet], prof[~wet]).astype(np.float32)
    gain = spec.get("stats", {}).get("elevation_gain_m") or climb(prof)
    if spec.get("activity") == "ski":
        gain = spec.get("stats", {}).get("vertical_m") or climb(prof[::-1])
    # Multi-stage routes keep every member way; single trails use the stitched main line.
    dist = spec.get("stats", {}).get("distance_m") or (total_len if spec.get("days") else line_length_m(main))
    cart = draw_cartouche(draw, spec, units, dist, gain, prof, segs, vp)
    placer.take(cart)

    # Scale bar + north arrow (bottom-left, or right if the cartouche is there)
    furniture = draw_scale(draw, vp, units, left=cart[0] > W / 2 or cart[1] < H / 2)
    placer.take(furniture)

    # Attribution
    attr = "© OpenStreetMap contributors · Terrain: Mapzen, USGS, SRTM"
    f = font(11, "Medium")
    tw = draw.textlength(attr, font=f)
    ax, ay = W - tw - 8, H - 18
    draw.rectangle((ax - 4, ay - 2, W - 4, H - 4), fill=WHITE)
    draw.text((ax, ay), attr, font=f, fill=BLACK)
    placer.take((ax - 4, ay - 2, W - 4, H - 4))

    # Places
    rank = {"city": 0, "town": 1, "village": 2, "hamlet": 3}
    places = sorted((n for n in ctx.nodes if n.tags.get("place") in rank), key=lambda n: rank[n.tags["place"]])
    for n in places[: spec.get("max_places", 14)]:
        x, y = vp.px(n.lon, n.lat)
        name = n.tags.get("name:en") or n.tags.get("name")
        if not name:
            continue
        big = rank[n.tags["place"]] <= 1
        lf = font_for(name, 17 if big else 14, "Bold" if big else "Demi Bold")
        place_label(draw, placer, name.upper() if big else name, lf, x, y, BLACK, centered=True)

    # Peaks
    peaks = sorted(
        (n for n in ctx.nodes if n.tags.get("natural") in ("peak", "volcano")),
        key=lambda n: -float(_num(n.tags.get("ele"))),
    )
    for n in peaks[: spec.get("max_peaks", 8)]:
        x, y = vp.px(n.lon, n.lat)
        name = n.tags.get("name:en") or n.tags.get("name")
        ele = _num(n.tags.get("ele"))
        label = f"{name}" + (f"  {units.elev(ele)}" if ele else "")
        lf = font_for(label, 14, "Demi Bold")
        tri = [(x, y - 6), (x - 6, y + 5), (x + 6, y + 5)]
        if not placer.free((x - 7, y - 7, x + 7, y + 6)):
            continue
        if place_label(draw, placer, label, lf, x, y, BLACK):
            draw.polygon(tri, fill=BLACK, outline=WHITE)
            placer.take((x - 7, y - 7, x + 7, y + 6))

    # Outputs
    out_dir = out_root / spec["id"]
    out_dir.mkdir(parents=True, exist_ok=True)
    img.save(out_dir / "map.png", optimize=True)
    sim = img.copy()
    sim.putpalette(palette_bytes(sim=True))
    sim.convert("RGB").save(out_dir / "preview_panel.png")
    write_thumb(img, out_dir / "thumb.png")
    (out_dir / "map.bin").write_bytes(pack_4bpp(np.asarray(img)))

    profile64 = np.interp(np.linspace(0, len(prof) - 1, 64), np.arange(len(prof)), prof).round(1).tolist()
    meta = {
        "id": spec["id"],
        "collection": spec.get("collection"),
        "title": spec["title"],
        "subtitle": spec.get("subtitle", ""),
        "region": spec.get("region", ""),
        "activity": spec.get("activity", "hike"),
        "distance_m": round(dist),
        "elevation_gain_m": round(gain),
        "loop": is_loop,
        "days": spec.get("days"),
        "note": spec.get("note", ""),
        "profile_m": profile64,
        "bbox": [round(v, 5) for v in vp.lonlat_bbox],
        "osm_route": spec["route"],
        "route_tags": {k: v for k, v in route_tags.items() if k in ("name", "route", "network", "distance", "ref")},
        "detail": detail,
        "sources": ["© OpenStreetMap contributors (ODbL)", "Terrain: Mapzen Terrain Tiles (USGS, SRTM, and others)"],
        "renderer_version": VERSION,
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))
    return out_dir


def write_thumb(img: Image.Image, path: Path) -> None:
    """196x280 preview as a small palette PNG (served to agents over MCP)."""
    small = img.convert("RGB").resize((196, 280), Image.Resampling.BOX)
    small.quantize(colors=32, method=Image.Quantize.MEDIANCUT).save(path, optimize=True)


def _num(v) -> float:
    try:
        return float(str(v).replace(",", "").split()[0])
    except (TypeError, ValueError, IndexError):
        return 0.0


def place_label(draw, placer: Placer, text: str, f, x: float, y: float, fill: int, centered: bool = False) -> bool:
    tw = draw.textlength(text, font=f)
    asc, desc = f.getmetrics()
    th = asc + desc
    options = (
        [(x - tw / 2, y - th / 2), (x - tw / 2, y - th - 10), (x - tw / 2, y + 10), (x + 12, y - th / 2), (x - tw - 12, y - th / 2)]
        if centered
        else [(x + 9, y - th / 2), (x - tw - 9, y - th / 2), (x - tw / 2, y - th - 8), (x - tw / 2, y + 7)]
    )
    for tx, ty in options:
        box = (tx - 2, ty - 1, tx + tw + 2, ty + th + 1)
        if placer.free(box):
            draw.text((tx, ty), text, font=f, fill=fill, stroke_width=2, stroke_fill=WHITE)
            placer.take(box)
            return True
    return False


def draw_cartouche(draw, spec, units: Units, dist, gain, prof, segs, vp: Viewport):
    title = spec["title"]
    subtitle = spec.get("subtitle", "")
    activity = {"hike": "Hike", "mtb": "Mountain bike", "ski": "Ski", "bike-tour": "Bike tour", "bike": "Ride"}.get(
        spec.get("activity", "hike"), spec.get("activity", "")
    )
    climb_word = "vertical" if spec.get("activity") == "ski" else "gain"
    stats = f"{units.dist(dist)}  ·  {units.elev(gain)} {climb_word}  ·  {activity}"
    if spec.get("days"):
        stats += f"  ·  {spec['days']} days"

    tf = font_for(title, 34, "Bold")
    sf = font_for(subtitle, 16, "Demi Bold")
    stf = font(15, "Medium")
    pad = 14
    inner_w = max(draw.textlength(title, font=tf), draw.textlength(subtitle, font=sf), draw.textlength(stats, font=stf), 300)
    prof_h = 46
    bw = int(inner_w + 2 * pad)
    bh = int(pad + 40 + (22 if subtitle else 0) + 22 + 10 + prof_h + pad)

    # pick the corner that hides the least route
    route_img = _mask_img()
    rd = ImageDraw.Draw(route_img)
    for s in segs:
        rd.line(vp.pts(s), fill=255, width=9)
    rmask = _arr(route_img)
    m = 10
    corners = {
        "tl": (m, m),
        "tr": (W - bw - m, m),
        "bl": (m, H - bh - m),
        "br": (W - bw - m, H - bh - m - 20),
    }
    prefer = spec.get("cartouche")
    if prefer in corners:
        x0, y0 = corners[prefer]
    else:
        x0, y0 = min(corners.values(), key=lambda c: rmask[c[1] : c[1] + bh, c[0] : c[0] + bw].sum())
    x1, y1 = x0 + bw, y0 + bh

    draw.rectangle((x0, y0, x1, y1), fill=WHITE, outline=BLACK, width=2)
    draw.rectangle((x0 + 4, y0 + 4, x1 - 4, y0 + 9), fill=RED)
    y = y0 + pad + 2
    draw.text((x0 + pad, y), title, font=tf, fill=BLACK)
    y += 42
    if subtitle:
        draw.text((x0 + pad, y), subtitle, font=sf, fill=BLACK)
        y += 22
    draw.text((x0 + pad, y), stats, font=stf, fill=BLACK)
    y += 26

    # elevation profile
    if len(prof) > 1:
        px0, px1 = x0 + pad, x1 - pad
        py0, py1 = y, y + prof_h
        lo, hi = float(prof.min()), float(prof.max())
        span = max(hi - lo, 30.0)
        xs = np.linspace(px0, px1, len(prof))
        ys = py1 - (prof - lo) / span * (prof_h - 4)
        poly = [(px0, py1)] + list(zip(xs.tolist(), ys.tolist())) + [(px1, py1)]
        draw.polygon(poly, fill=GREEN)
        draw.line(list(zip(xs.tolist(), ys.tolist())), fill=BLACK, width=2)
        draw.line([(px0, py1), (px1, py1)], fill=BLACK, width=1)
        lf = font(11, "Demi Bold")
        draw.text((px0 + 2, py0 - 2), units.elev(hi), font=lf, fill=BLACK, stroke_width=2, stroke_fill=WHITE)
    return (x0, y0, x1, y1)


def draw_scale(draw, vp: Viewport, units: Units, left: bool):
    mpp = vp.ground_m_per_px
    unit_m = 1609.344 if units.imperial else 1000.0
    target = 140 * mpp / unit_m
    nice = [0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500]
    length = min(nice, key=lambda v: abs(v - target))
    px = length * unit_m / mpp
    label = f"{length:g} {'mi' if units.imperial else 'km'}"
    f = font(13, "Demi Bold")
    x0 = 18 if left else W - px - 70
    y0 = H - 34
    draw.rectangle((x0 - 8, y0 - 22, x0 + px + 52, y0 + 20), fill=WHITE)
    half = px / 2
    draw.rectangle((x0, y0, x0 + half, y0 + 6), fill=BLACK)
    draw.rectangle((x0 + half, y0, x0 + px, y0 + 6), fill=WHITE, outline=BLACK)
    draw.text((x0, y0 - 18), "0", font=f, fill=BLACK)
    draw.text((x0 + px - draw.textlength(label, font=f) / 2, y0 - 18), label, font=f, fill=BLACK)
    # north arrow
    nx, ny = x0 + px + 30, y0 + 4
    draw.polygon([(nx, ny - 16), (nx - 7, ny + 6), (nx, ny + 1), (nx + 7, ny + 6)], fill=BLACK)
    draw.text((nx - 5, ny + 6), "N", font=font(12, "Bold"), fill=BLACK)
    return (x0 - 8, y0 - 22, x0 + px + 52, y0 + 22)


def pack_4bpp(indices: np.ndarray) -> bytes:
    """Two pixels per byte, high nibble first, using the panel's color codes, in the
    panel's native 1120x784 orientation."""
    lut = np.array([ink.code for ink in INKS], dtype=np.uint8)
    codes = lut[np.rot90(indices, PANEL_ROT90)]
    assert codes.shape == (784, 1120), codes.shape
    return ((codes[:, 0::2] << 4) | codes[:, 1::2]).astype(np.uint8).tobytes()
