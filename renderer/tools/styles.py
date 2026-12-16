"""Style exploration: one route rendered several ways, to pick a direction.

    cd renderer && uv run python tools/styles.py ../content/dipsea/entry.json
    uv run python tools/styles.py --export ridgelines ../content/*/entry.json   # frame + site files

Writes out/styles/<slug>/<style>.png (simulated panel colors, 784x1120) and a
contact sheet. Uses the same cache as the main renderer (no new downloads for a
route that has been rendered before). Every image uses only the six inks.
"""

import json
import math
import sys
from pathlib import Path

import contourpy
import segno
import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from trailmap import dem, osm  # noqa: E402
from trailmap.geo import Viewport, bbox_of, haversine_m, line_length_m  # noqa: E402
from trailmap.palette import BLACK, BLUE, GREEN, INKS, RED, WHITE, YELLOW, palette_bytes  # noqa: E402
from trailmap.render import dashed
from trailmap.text import Placer
from trailmap.render import H, MAT_BOTTOM, MAT_LEFT, MAT_RIGHT, MAT_TOP, SAFE, W, Units, area_rings, bayer_mask, climb, sample_line  # noqa: E402
from trailmap.text import font  # noqa: E402

CACHE = ROOT / "cache"
NO_CONTEXT = "--no-context" in sys.argv
if NO_CONTEXT:
    sys.argv.remove("--no-context")
U = Units()


# ---------------------------------------------------------------- shared data


class Trail:
    def __init__(self, spec: dict):
        self.spec = spec
        self.segs, _ = osm.load_route(spec["route"], CACHE)
        self.main = max(osm.stitch(self.segs), key=line_length_m)
        self.length = line_length_m(self.main)
        self.ski = spec.get("activity") == "ski"
        self._ctx = None
        sub = spec.get("subtitle", "").split(" · ")[0]
        self.start_name, _, self.end_name = sub.partition(" to ")
        parts = spec.get("subtitle", "").split(" · ")
        self.places = f"{self.start_name}  —  {self.end_name}" if self.end_name else "  —  ".join(parts)
        if self.ski:  # draw ski runs top to bottom
            d, e, _ = self.profile()
            if e[0] < e[-1]:
                self.main = self.main[::-1]

    @property
    def ctx(self):
        """Context (lakes, peaks) for the main renderer's viewport: fetched on first use.
        With --no-context (Overpass busy), an empty set: maps render without lakes."""
        if self._ctx is None and NO_CONTEXT:
            self._ctx = osm.OsmData()
        if self._ctx is None:
            vp0 = Viewport.fit(bbox_of(self.segs), W, H, pad=0.12, min_span_m=3000)
            self._ctx = osm.parse(osm.overpass(osm.context_query(vp0.lonlat_bbox, osm.detail_for(vp0.ground_width_m)), CACHE))
        return self._ctx

    def area(self, w: int, h: int, pad: float = 0.12, min_span_m: float = 3000):
        """Viewport, elevation grids, sea mask and context for a w x h map area."""
        vp = Viewport.fit(bbox_of(self.segs), w, h, pad=pad, min_span_m=min_span_m)
        ctx = self.ctx
        elev = dem.elevation_grid(vp, CACHE)
        elev_s = dem.blur(elev, 2)
        sea = dem.blur(dem.blur(elev, 2) <= 0.5, 2) > 0.5
        lakes = Image.new("L", (w, h), 0)
        ld = ImageDraw.Draw(lakes)
        for outers, inners in area_rings(ctx, lambda t: t.get("natural") == "water"):
            for ring in outers:
                ld.polygon(vp.pts(ring), fill=255) if len(ring) > 2 else None
            for ring in inners:
                ld.polygon(vp.pts(ring), fill=0) if len(ring) > 2 else None
        sea |= np.asarray(lakes) > 127
        return vp, ctx, elev, elev_s, sea

    def profile(self, step_m: float = 15):
        """(distance m, elevation m, lon/lat) along the main line, from a fine DEM grid."""
        pts = sample_line(self.main, step_m)
        d = np.concatenate([[0], np.cumsum([haversine_m(a, b) for a, b in zip(pts, pts[1:])])])
        if self.spec.get("elevation_profile") == "rail":
            # A surface DEM climbs over tunnels and drops beneath trestles.
            # Use BRouter's routed heights and smooth over a kilometre of rail grade.
            route = self.spec["route"]
            path = osm.brouter_path(route["via"], route["profile"], CACHE)
            coords = json.loads(path.read_text())["features"][0]["geometry"]["coordinates"]
            along = np.cumsum([0] + [haversine_m(a[:2], b[:2]) for a, b in zip(coords, coords[1:])])
            heights = np.interp(d * along[-1] / d[-1], along, [c[2] for c in coords])
            half = max(1, round(500 / step_m))
            kernel = np.ones(2 * half + 1) / (2 * half + 1)
            return d, np.convolve(np.pad(heights, half, mode="edge"), kernel, mode="valid"), pts
        vp = Viewport.fit(bbox_of([self.main]), 1200, 1200, pad=0.02)
        e = dem.blur(dem.elevation_grid(vp, CACHE), 1)
        px = np.array(vp.pts(pts))
        xi = np.clip(px[:, 0].astype(int), 0, 1199)
        yi = np.clip(px[:, 1].astype(int), 0, 1199)
        return d, e[yi, xi], pts


def peaks(ctx, vp, w, h):
    out = []
    for n in ctx.nodes:
        if n.tags.get("natural") == "peak" and n.tags.get("name"):
            x, y = vp.px(n.lon, n.lat)
            if 20 < x < w - 20 and 20 < y < h - 20:
                try:
                    ele = float(str(n.tags.get("ele", "")).split()[0])
                except (ValueError, IndexError):
                    ele = None
                out.append((n.tags["name"], x, y, ele))
    return out


# ---------------------------------------------------------------- ink helpers


def canvas_img(canvas: np.ndarray) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.fromarray(canvas.astype(np.uint8), mode="P")
    img.putpalette(palette_bytes())
    d = ImageDraw.Draw(img)
    d.fontmode = "1"
    return img, d


def sim(i: int) -> np.ndarray:
    return np.array(INKS[i].sim, dtype=np.float32)


def diffuse(rgb: np.ndarray, inks: list[int]) -> np.ndarray:
    """Floyd-Steinberg onto a subset of inks, matching in simulated panel color."""
    pal = []
    for i in inks:
        pal += list(INKS[i].sim)
    pal += list(INKS[inks[0]].sim) * (256 - len(inks))
    p = Image.new("P", (1, 1))
    p.putpalette(pal)
    q = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB").quantize(palette=p, dither=Image.Dither.FLOYDSTEINBERG)
    idx = np.minimum(np.asarray(q), len(inks) - 1)
    return np.array(inks, dtype=np.uint8)[idx]


def mix(stops: list[tuple[float, int]], t: np.ndarray) -> np.ndarray:
    """Piecewise blend between inks (in simulated color) by t in [0, 1]."""
    xs = [s for s, _ in stops]
    cols = np.stack([sim(i) for _, i in stops])
    return np.stack([np.interp(t, xs, cols[:, c]) for c in range(3)], axis=-1)


def text(d, xy, s, size, style="Demi Bold", fill=BLACK, track=0.0, anchor="la"):
    f = font(size, style)
    if not track:
        d.text(xy, s, font=f, fill=fill, anchor=anchor)
        return d.textlength(s, font=f)
    total = sum(d.textlength(c, font=f) for c in s) + track * (len(s) - 1)
    x, y = xy
    asc, desc = f.getmetrics()
    y = {"t": y + asc, "a": y + asc, "m": y + (asc - desc) / 2, "s": y, "b": y - desc, "d": y - desc}[anchor[1]]
    if anchor[0] == "m":
        x -= total / 2
    elif anchor[0] == "r":
        x -= total
    for c in s:
        d.text((x, y), c, font=f, fill=fill, anchor="ls")
        x += d.textlength(c, font=f) + track
    return total


def tracked_width(d, s, size, style, track) -> float:
    f = font(size, style)
    return sum(d.textlength(c, font=f) for c in s) + track * max(len(s) - 1, 0)


def route_line(d, pts, color, width, casing=None, casing_w=0):
    if casing is not None:
        d.line(pts, fill=casing, width=width + casing_w * 2, joint="curve")
    d.line(pts, fill=color, width=width, joint="curve")


def dot(d, x, y, r, fill, outline=BLACK, ow=2):
    d.ellipse((x - r - ow, y - r - ow, x + r + ow, y + r + ow), fill=outline)
    d.ellipse((x - r, y - r, x + r, y + r), fill=fill)


def stats(t: Trail):
    d, e, _ = t.profile()
    return U.dist(t.length), U.elev(climb(e)), U.elev(float(e.max()))


# ---------------------------------------------------------------- styles


def qr_tile(url: str, module: int = 3, border: int = 3, dark: bool = True) -> np.ndarray:
    """QR code as an ink array. dark=True: light modules on black (inverted, which
    phone cameras read), with the three finder eyes' centers in yellow."""
    q = segno.make(url, error="m", micro=False)
    m = np.array([[bool(v) for v in row] for row in q.matrix], dtype=bool)
    n = m.shape[0]
    ink = np.where(m, WHITE if dark else BLACK, BLACK if dark else WHITE).astype(np.uint8)
    if dark:
        for r, c in ((0, 0), (0, n - 7), (n - 7, 0)):
            ink[r + 2 : r + 5, c + 2 : c + 5] = YELLOW
    ink = np.pad(ink, border, constant_values=BLACK if dark else WHITE)
    return np.kron(ink, np.ones((module, module), dtype=np.uint8))


SITE = json.loads((ROOT.parent / "content" / "site.json").read_text())


def page_url(t: "Trail") -> str:
    """The entry's page on the site (what the QR code opens)."""
    return SITE["base_url"] + t.spec["id"].split("/")[-1] + "/"


def osm_url(t: "Trail") -> str:
    r = t.spec["route"]
    if "relation" in r:
        return f"https://www.openstreetmap.org/relation/{r['relation']}"
    w, s_, e, n = bbox_of(t.segs)
    return f"https://www.openstreetmap.org/#map=14/{(s_ + n) / 2:.4f}/{(w + e) / 2:.4f}"


def ridgelines(t: Trail) -> Image.Image:
    """Stacked elevation slices, white on black; title block with the trail's own
    profile drawn as one more red ridgeline, and a QR code to the source."""
    x0, y0, x1, y1 = SAFE
    block_top = y1 - title_layout(t)["block_h"]  # title block (taller when the title wraps)
    vp, ctx, elev, elev_s, sea = t.area(W, block_top + 40, pad=0.2)
    img, d = canvas_img(np.full((H, W), BLACK))
    rows = 74
    top, bottom = 140, block_top - 10
    gap = (bottom - top) / rows
    # Lift = a little of the absolute height + mostly local relief (height above a
    # heavily blurred trend). Pure height fails where terrain rises toward the
    # viewer (bottom): each nearer line would hide everything behind it.
    lo, hi = np.percentile(elev_s, 1), np.percentile(elev_s, 99.5)
    trend = dem.blur(elev_s, 45)
    detail = elev_s - trend
    spread = max(float(np.percentile(np.abs(detail[~sea]), 99)) if (~sea).any() else 1.0, 1.0)
    # No clipping: valleys dip below their row instead of flattening out.
    lift_px = gap * 3 * (elev_s - lo) / max(hi - lo, 1) + gap * 1.75 * detail / spread
    lift_px = np.where(sea, 0, lift_px)
    xs = np.arange(0, W, 2)
    eh, ew = elev_s.shape
    route = vp.pts(t.main)

    def lift(x, y):
        yi, xi = int(np.clip(y, 0, eh - 1)), int(np.clip(x, 0, ew - 1))
        return y - lift_px[yi, xi]

    prev_y = -1e9
    for r in range(rows + 1):
        yr = top + r * gap
        yi = int(np.clip(yr, 0, eh - 1))
        for a, b in zip(route, route[1:]):
            if prev_y <= (a[1] + b[1]) / 2 < yr:
                d.line([(a[0], lift(*a)), (b[0], lift(*b))], fill=RED, width=5)
        ys = [yr - lift_px[yi, int(x)] for x in xs]
        d.polygon(list(zip(xs, ys)) + [(W, H), (0, H)], fill=BLACK)
        on_sea = sea[yi, xs]
        for i in range(len(xs) - 1):
            d.line([(xs[i], ys[i]), (xs[i + 1], ys[i + 1])], fill=BLUE if on_sea[i] else WHITE, width=1 if on_sea[i] else 2)
        prev_y = yr
    for (x, y), c in ((route[0], YELLOW), (route[-1], WHITE)):
        dot(d, x, lift(x, y), 6, c, outline=BLACK, ow=2)
    return title_block(img, t, block_top)


def _wrap(d, s_, size, style, track, room):
    words, lines, cur = s_.split(), [], ""
    for w_ in words:
        nxt = (cur + " " + w_).strip()
        if cur and tracked_width(d, nxt, size, style, track) > room:
            lines.append(cur)
            cur = w_
        else:
            cur = nxt
    return lines + [cur]


def title_layout(t: "Trail") -> dict:
    """Fit the title and places line beside the QR code: shrink a little, then wrap.
    Returns the lines, sizes and how tall the title block must be."""
    x0, y0, x1, y1 = SAFE
    d = ImageDraw.Draw(Image.new("P", (1, 1)))
    qs = qr_tile(page_url(t)).shape[0]
    room = x1 - qs - 28 - (x0 + 22)
    title = t.spec["title"].upper()
    ts, tlines = 40, [title]
    while ts > 30 and tracked_width(d, title, ts, "Heavy", 9 * ts / 40) > room:
        ts -= 1
    if tracked_width(d, title, ts, "Heavy", 9 * ts / 40) > room:
        ts = 32
        tlines = _wrap(d, title, ts, "Heavy", 9 * ts / 40, room)
        while len(tlines) > 2 or any(tracked_width(d, ln, ts, "Heavy", 9 * ts / 40) > room for ln in tlines):
            ts -= 1
            tlines = _wrap(d, title, ts, "Heavy", 9 * ts / 40, room)
    parts = t.places.upper().split("  —  ")
    places, ps = t.places.upper(), 13
    while ps > 11 and tracked_width(d, places, ps, "Demi Bold", 4 * ps / 13) > room:
        ps -= 1
    if tracked_width(d, places, ps, "Demi Bold", 4 * ps / 13) > room and not t.end_name and len(parts) > 1:
        places = parts[0]  # drop the park name, keep the route
    plines = _wrap(d, places, ps, "Demi Bold", 4 * ps / 13, room)[:2]
    h = 22 + len(tlines) * ts * 1.2 + 14 - ts * 0.2 + len(plines) * (ps + 6) + 104
    return {"title": tlines, "ts": ts, "places": plines, "ps": ps, "block_h": max(200, int(math.ceil(h)))}


def title_block(img: Image.Image, t: "Trail", block_top: int) -> Image.Image:
    """Black band at the bottom: title, places, the trail's profile as a small red
    ridgeline, distance + gain, and the QR code to the entry's page."""
    x0, y0, x1, y1 = SAFE
    d = ImageDraw.Draw(img)
    d.fontmode = "1"
    d.rectangle((0, block_top, W, H), fill=BLACK)

    # Title block: title, places, then the trail's profile as a small red ridgeline
    dists, e, _ = t.profile()
    gain = climb(smoothed(e, 1 / 400))  # raw DEM noise (bridges, cliffs) inflates gain
    win = max(1, len(e) // 160)  # smooth DEM noise (bridges, cliffs) for the small chart
    feet = np.convolve(np.pad(e, win, mode="edge"), np.ones(2 * win + 1) / (2 * win + 1), mode="valid") * 3.28084
    qr = qr_tile(page_url(t))
    qs = qr.shape[0]
    tx = x0 + 22
    lay = title_layout(t)
    y = block_top + 22
    for line in lay["title"]:
        text(d, (tx, y), line, lay["ts"], "Heavy", WHITE, track=9 * lay["ts"] / 40)
        y += lay["ts"] * 1.2
    y += 14 - lay["ts"] * 0.2
    for line in lay["places"]:
        text(d, (tx + 2, y), line, lay["ps"], "Demi Bold", WHITE, track=4 * lay["ps"] / 13)
        y += lay["ps"] + 6
    px0, px1 = tx + 2, x1 - qs - 34
    py1, ph = y1 - 34, 54
    fx = px0 + (px1 - px0) * dists / dists[-1]
    fy = py1 - ph * (feet - feet.min()) / max(feet.max() - feet.min(), 1)
    d.polygon(list(zip(fx, fy)) + [(px1, py1), (px0, py1)], fill=BLACK)
    for x in range(int(px0), int(px1), 4):  # faint stipple under the curve
        j = int(np.searchsorted(fx, x))
        for y in range(int(fy[min(j, len(fy) - 1)]) + 4, int(py1), 4):
            d.point((x, y), fill=WHITE)
    d.line(list(zip(fx, fy)), fill=RED, width=3)
    d.line((px0, py1, px1, py1), fill=WHITE, width=1)
    i = int(np.argmax(feet))
    d.ellipse((fx[i] - 3, fy[i] - 3, fx[i] + 3, fy[i] + 3), fill=WHITE)
    text(d, (fx[i] + 8, fy[i] - 2), f"{feet[i]:,.0f} FT", 11, "Demi Bold", WHITE, track=1.5, anchor="lm")
    text(d, (px0, py1 + 8), f"{U.dist(t.length).upper()}", 11, "Demi Bold", YELLOW, track=2)
    climb_txt = f"{U.elev(float(e.max() - e.min())).upper()} VERTICAL" if t.ski else f"{U.elev(gain).upper()} GAIN"
    text(d, (px1, py1 + 8), climb_txt, 11, "Demi Bold", YELLOW, track=2, anchor="ra")

    a = np.asarray(img).copy()
    qx, qy = x1 - qs, y1 - qs
    a[qy : qy + qs, qx : qx + qs] = qr
    img, d = canvas_img(a)
    return img


def framed(rgb: Image.Image) -> Image.Image:
    """Preview with the mat drawn over the hidden edges."""
    out = rgb.copy()
    d = ImageDraw.Draw(out)
    mat = (238, 236, 228)
    for box in ((0, 0, W, MAT_TOP), (0, H - MAT_BOTTOM, W, H), (0, 0, MAT_LEFT, H), (W - MAT_RIGHT, 0, W, H)):
        if box[2] > box[0] and box[3] > box[1]:
            d.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=mat)
    d.rectangle((MAT_LEFT, MAT_TOP, W - MAT_RIGHT - 1, H - MAT_BOTTOM - 1), outline=(200, 197, 186))
    return out


def topo(t: Trail) -> Image.Image:
    """Swiss minimal: dense contours, hatched sea, a poster title block."""
    MH = 900
    vp, ctx, elev, elev_s, sea = t.area(W, MH, pad=0.14)
    canvas = np.full((H, W), WHITE)
    sub = canvas[:MH]
    yy = np.arange(MH)[:, None]
    sub[sea & (yy % 5 < 2)] = BLUE
    img, d = canvas_img(canvas)
    gen = contourpy.contour_generator(z=np.where(sea, 0, elev_s), line_type="Separate")
    step = 20
    for lvl in range(step, int(elev_s.max()), step):
        idx = lvl % 100 == 0
        for line in gen.lines(float(lvl)):
            if len(line) > 4:
                d.line([tuple(p) for p in line], fill=BLACK, width=2 if idx else 1)
    for line in gen.lines(1.0):
        if len(line) > 4:
            d.line([tuple(p) for p in line], fill=BLUE, width=2)
    pts = vp.pts(t.main)
    route_line(d, pts, RED, 6, WHITE, 3)
    dot(d, *pts[0], 6, WHITE)
    dot(d, *pts[-1], 6, BLACK, outline=WHITE)
    for name, x, y, ele in peaks(ctx, vp, W, MH)[:6]:
        d.polygon([(x, y - 6), (x - 6, y + 5), (x + 6, y + 5)], fill=BLACK)

    dist, gain, high = stats(t)
    d.rectangle((0, MH, W, H), fill=WHITE)
    d.line((40, MH + 28, W - 40, MH + 28), fill=BLACK, width=2)
    text(d, (40, MH + 46), t.spec["title"], 58, "Heavy", BLACK)
    text(d, (42, MH + 118), f"{t.start_name} to {t.end_name}", 20, "Medium", BLACK)
    cols = [("DISTANCE", dist), ("ELEVATION GAIN", gain), ("HIGH POINT", high)]
    for i, (k, v) in enumerate(cols):
        x = 40 + i * 245
        text(d, (x, MH + 160), k, 12, "Demi Bold", RED, track=2.5)
        text(d, (x, MH + 178), v, 26, "Demi Bold", BLACK)
    return img


def golden_hour(t: Trail) -> Image.Image:
    """Painterly relief: low western sun, yellow light, blue shadow, error-diffused."""
    vp, ctx, elev, elev_s, sea = t.area(W, H, pad=0.16)
    shade = dem.hillshade(dem.blur(elev, 1), vp.ground_m_per_px, azimuth=250, altitude=30, z=1.0)
    flat = math.sin(math.radians(30))
    light = np.clip((shade - flat) / (1 - flat), 0, 1)
    dark = np.clip((flat - shade) / flat, 0, 1)
    tone = 0.5 + 0.5 * light - 0.5 * dark  # 0 = deep shadow, 0.5 = flat, 1 = full sun
    rgb = mix([(0.0, BLACK), (0.12, BLUE), (0.38, WHITE), (0.62, WHITE), (1.0, YELLOW)], tone)
    rgb[sea] = mix([(0, BLUE), (1, BLUE)], np.zeros(int(sea.sum())))
    canvas = diffuse(rgb, [BLACK, WHITE, YELLOW, BLUE])
    canvas[sea] = BLUE
    img, d = canvas_img(canvas)
    pts = vp.pts(t.main)
    route_line(d, pts, RED, 5, BLACK, 2)
    dot(d, *pts[0], 6, WHITE)
    dot(d, *pts[-1], 6, WHITE)
    dist, gain, _ = stats(t)
    text(d, (40, H - 120), t.spec["title"].upper(), 44, "Heavy", WHITE, track=8)
    text(d, (42, H - 64), f"{t.start_name} to {t.end_name}  ·  {dist}  ·  {gain} gain", 18, "Demi Bold", WHITE)
    return img


def park_poster(t: Trail) -> Image.Image:
    """Vintage park poster: hypsometric bands, bold frame, title band."""
    B, TB = 22, 210
    MW, MH = W - 2 * B, H - 2 * B - TB
    vp, ctx, elev, elev_s, sea = t.area(MW, MH, pad=0.1)
    hi = float(np.percentile(elev_s, 99.5))
    h = np.clip(elev_s / hi, 0, 1)
    shade = dem.hillshade(dem.blur(elev, 1), vp.ground_m_per_px, azimuth=315, altitude=35, z=1.3)
    flat = math.sin(math.radians(35))
    s = np.clip((shade - flat) * 1.6, -1, 1)
    band = np.floor(h * 6) / 6  # posterized elevation
    base = mix([(0.0, GREEN), (0.5, GREEN), (0.67, YELLOW), (0.84, YELLOW), (1.0, WHITE)], band)
    rgb = base * (1 + np.clip(s, -1, 0)[..., None] * 0.75) + (255 - base) * np.clip(s, 0, 1)[..., None] * 0.5
    terrain = diffuse(rgb, [BLACK, WHITE, YELLOW, GREEN])
    terrain[sea] = BLUE
    canvas = np.full((H, W), BLACK)
    canvas[B : B + MH, B : B + MW] = terrain
    img, d = canvas_img(canvas)
    off = lambda p: [(x + B, y + B) for x, y in p]  # noqa: E731
    gen = contourpy.contour_generator(z=elev_s, line_type="Separate")
    for line in gen.lines(1.0):
        if len(line) > 4:
            d.line(off(line.tolist()), fill=WHITE, width=3)
    pts = off(vp.pts(t.main))
    route_line(d, pts, RED, 6, WHITE, 3)
    dot(d, *pts[0], 7, WHITE)
    dot(d, *pts[-1], 7, WHITE)
    d.rectangle((B, H - B - TB + 12, W - B, H - B), fill=BLACK)
    text(d, (W / 2, H - B - TB + 40), t.spec["title"].upper(), 66, "Heavy", YELLOW, track=6, anchor="mt")
    text(d, (W / 2, H - B - TB + 125), f"{t.start_name.upper()}  ·  {t.end_name.upper()}", 20, "Demi Bold", WHITE, track=5, anchor="mt")
    dist, gain, _ = stats(t)
    text(d, (W / 2, H - B - TB + 160), f"{dist}  ·  {gain} gain", 18, "Medium", WHITE, track=2, anchor="mt")
    return img


def profile_hero(t: Trail) -> Image.Image:
    """Data-forward: a quiet stippled map above a large, annotated elevation profile."""
    MH = 640
    vp, ctx, elev, elev_s, sea = t.area(W, MH, pad=0.08)
    shade = dem.hillshade(elev_s, vp.ground_m_per_px, z=1.2)
    shadow = np.clip((math.sin(math.radians(40)) - shade) * 1.6, 0, 1)
    canvas = np.full((H, W), WHITE)
    m = canvas[:MH]
    m[bayer_mask(np.clip(shadow * 0.55, 0, 0.5), (MH, W))] = BLACK
    m[sea] = BLUE
    img, d = canvas_img(canvas)
    pts = vp.pts(t.main)
    route_line(d, pts, RED, 5, WHITE, 3)

    dists, e, lonlat = t.profile()
    feet = e * 3.28084
    x0, x1, y0, y1 = 70, W - 40, MH + 120, H - 110
    fmax = math.ceil(feet.max() / 500) * 500
    X = x0 + (x1 - x0) * dists / dists[-1]
    Y = y1 - (y1 - y0) * feet / fmax
    d.polygon(list(zip(X, Y)) + [(x1, y1), (x0, y1)], fill=GREEN)
    for xv in range(int(x0), int(x1), 6):  # vertical hatching for texture
        d.line((xv, y1, xv, y0 - 10), fill=WHITE, width=1)
    d.polygon(list(zip(X, Y)) + [(x1, y1), (x0, y1)], outline=None)
    d.line(list(zip(X, Y)), fill=BLACK, width=3)
    # mask hatching above the profile
    over = Image.new("L", (W, H), 0)
    od = ImageDraw.Draw(over)
    od.polygon(list(zip(X, Y)) + [(x1, y0 - 20), (x0, y0 - 20)], fill=255)
    a = np.asarray(img).copy()
    a[(np.asarray(over) > 0) & (a == WHITE)] = WHITE
    a[(np.asarray(over) > 0) & (a == GREEN)] = WHITE
    img, d = canvas_img(a)
    d.line(list(zip(X, Y)), fill=BLACK, width=3)
    for ft in range(0, fmax + 1, 500):
        y = y1 - (y1 - y0) * ft / fmax
        d.line((x0 - 6, y, x0, y), fill=BLACK, width=1)
        text(d, (x0 - 10, y), f"{ft:,}", 12, "Medium", BLACK, anchor="rm")
    miles = dists[-1] / 1609.344
    for mi in range(0, int(miles) + 1):
        x = x0 + (x1 - x0) * mi / miles
        d.line((x, y1, x, y1 + 6), fill=BLACK, width=1)
        text(d, (x, y1 + 10), f"{mi}", 12, "Medium", BLACK, anchor="mt")
        # same mile on the map
        j = int(np.searchsorted(dists, mi * 1609.344))
        mx, my = vp.px(*lonlat[min(j, len(lonlat) - 1)])
        if 0 < mi:
            dot(d, mx, my, 3, WHITE, ow=2)
    d.line((x0, y1, x1, y1), fill=BLACK, width=2)
    i = int(np.argmax(e))
    d.line((X[i], Y[i] - 8, X[i], y0 - 30), fill=RED, width=2)
    text(d, (X[i], y0 - 34), f"High point {feet[i]:,.0f} ft", 14, "Demi Bold", RED, anchor="mb")
    text(d, (x0, y1 + 30), t.start_name, 14, "Demi Bold", BLACK)
    text(d, (x1, y1 + 30), t.end_name, 14, "Demi Bold", BLACK, anchor="ra")

    dist, gain, _ = stats(t)
    text(d, (40, MH + 22), t.spec["title"], 40, "Heavy", BLACK)
    text(d, (W - 40, MH + 30), f"{dist}  ·  {gain} gain", 18, "Demi Bold", BLACK, anchor="ra")
    text(d, (W / 2, H - 40), "MILES", 11, "Demi Bold", BLACK, track=3, anchor="mm")
    return img


def gesture(t: Trail) -> Image.Image:
    """The line as the art: route colored by grade (red climbs, blue descends), mile marks."""
    vp, ctx, elev, elev_s, sea = t.area(W, H, pad=0.07, min_span_m=0)
    canvas = np.full((H, W), WHITE)
    gen = contourpy.contour_generator(z=elev_s, line_type="Separate")
    img, d = canvas_img(canvas)
    for lvl in range(100, int(elev_s.max()), 100):
        for line in gen.lines(float(lvl)):
            if len(line) > 4:
                d.line([tuple(p) for p in line], fill=128, width=1)
    a = np.asarray(img).copy()
    a[(a == 128) & ~bayer_mask(0.5)] = WHITE
    a[a == 128] = BLACK
    coast = np.zeros_like(sea)
    coast[1:-1, 1:-1] = sea[1:-1, 1:-1] & ~(sea[:-2, 1:-1] & sea[2:, 1:-1] & sea[1:-1, :-2] & sea[1:-1, 2:])
    yy = np.arange(H)[:, None]
    a[sea & (yy % 8 == 0)] = BLUE
    a[coast] = BLUE
    a[:170, :] = WHITE
    img, d = canvas_img(a)

    dists, e, lonlat = t.profile(10)
    px = vp.pts(lonlat)
    win = 8  # ~80 m grade window
    for i in range(len(px) - 1):
        j0, j1 = max(0, i - win), min(len(e) - 1, i + win)
        g = (e[j1] - e[j0]) / max(dists[j1] - dists[j0], 1)
        col = RED if g > 0.03 else BLUE if g < -0.03 else BLACK
        w = 7 + int(10 * (e[i] - e.min()) / max(e.max() - e.min(), 1))
        d.line([px[i], px[i + 1]], fill=col, width=w)
        r = w / 2
        d.ellipse((px[i + 1][0] - r, px[i + 1][1] - r, px[i + 1][0] + r, px[i + 1][1] + r), fill=col)
    for mi in range(1, int(dists[-1] / 1609.344) + 1):
        j = int(np.searchsorted(dists, mi * 1609.344))
        x, y = px[min(j, len(px) - 1)]
        dot(d, x, y, 9, WHITE, ow=2)
        text(d, (x, y + 1), str(mi), 12, "Bold", BLACK, anchor="mm")
    for (x, y), label in ((px[0], t.start_name), (px[-1], t.end_name)):
        dot(d, x, y, 7, BLACK, outline=WHITE)
        anchor = "rb" if x > W / 2 else "lb"
        text(d, (x + (10 if x < W / 2 else -10), y - 16), label.upper(), 14, "Demi Bold", BLACK, track=3, anchor=anchor)

    dist, gain, _ = stats(t)
    text(d, (44, 50), t.spec["title"], 50, "Ultra Light", BLACK)
    text(d, (46, 120), f"{dist}  ·  {gain} gain", 18, "Medium", BLACK)
    ly = H - 60
    d.line((44, ly, 84, ly), fill=RED, width=8)
    text(d, (92, ly), "climbing", 14, "Medium", BLACK, anchor="lm")
    d.line((200, ly, 240, ly), fill=BLUE, width=8)
    text(d, (248, ly), "descending", 14, "Medium", BLACK, anchor="lm")
    text(d, (390, ly), "line weight = elevation", 14, "Medium", BLACK, anchor="lm")
    return img


# ---------------------------------------------------------------- night maps (Leaflet look)

TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"


def osm_tiles(vp: Viewport) -> np.ndarray:
    """Standard OSM raster tiles resampled onto the viewport (RGB, H x W x 3).
    Cached; a handful of tiles per map, well inside the tile usage policy."""
    import requests

    from trailmap.geo import WORLD

    z = max(0, min(17, round(math.log2(vp.scale * WORLD / 256))))
    n = 2**z
    tile_m = WORLD / n
    fx0, fx1 = (vp.minx + WORLD / 2) / tile_m, (vp.maxx + WORLD / 2) / tile_m
    fy0, fy1 = (WORLD / 2 - vp.maxy) / tile_m, (WORLD / 2 - vp.miny) / tile_m
    x0, x1, y0, y1 = math.floor(fx0), math.floor(fx1), math.floor(fy0), math.floor(fy1)
    mosaic = Image.new("RGB", ((x1 - x0 + 1) * 256, (y1 - y0 + 1) * 256))
    for ty in range(y0, y1 + 1):
        for tx in range(x0, x1 + 1):
            path = CACHE / "osmtiles" / str(z) / str(tx) / f"{ty}.png"
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                r = requests.get(TILE_URL.format(z=z, x=tx % n, y=ty), headers={"User-Agent": "trailmap-renderer/0.1 (personal map frame)"}, timeout=60)
                r.raise_for_status()
                path.write_bytes(r.content)
            mosaic.paste(Image.open(path).convert("RGB"), ((tx - x0) * 256, (ty - y0) * 256))
    ext = ((fx0 - x0) * 256, (fy0 - y0) * 256, (fx1 - x0) * 256, (fy1 - y0) * 256)
    return np.asarray(mosaic.transform((vp.width, vp.height), Image.Transform.EXTENT, ext, Image.Resampling.BICUBIC), dtype=np.float32)


def night_route(d, vp, t, width=5):
    pts = vp.pts(t.main)
    route_line(d, pts, RED, width, BLACK, 3)
    dot(d, *pts[0], 6, YELLOW, outline=BLACK, ow=2)
    dot(d, *pts[-1], 6, WHITE, outline=BLACK, ow=2)


def night_tiles(t: Trail) -> Image.Image:
    """The website's Leaflet view: OSM tiles, greyscale + inverted (the same CSS
    filter), dithered to black/white; water kept as blue."""
    block_top = SAFE[3] - title_layout(t)["block_h"]
    vp, ctx, elev, elev_s, sea = t.area(W, block_top + 30, pad=0.14)
    rgb = osm_tiles(vp)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    grey = 0.299 * r + 0.587 * g + 0.114 * b
    v = 255 - grey  # invert(1)
    v = v * 0.82  # brightness(.82)
    v = (v - 128) * 0.92 + 128  # contrast(.92)
    water = (b > r + 25) & (b > g - 5) & (b > 170)  # OSM water #aad3df
    # After the filter: roads ~10, land ~19, parks ~28, forest ~54, label text ~140.
    # Stretch that range and use an ordered dither: land becomes a fine dot texture,
    # roads stay as dark channels through it, text goes solid.
    tone = np.clip((v - 12) / (140 - 12), 0, 1)
    canvas = np.full((H, W), BLACK, dtype=np.uint8)
    canvas[: vp.height][bayer_mask(tone, (vp.height, W))] = WHITE
    canvas[: vp.height][water] = BLUE
    img, d = canvas_img(canvas)
    night_route(d, vp, t)
    return title_block(img, t, block_top)


ROAD_W = {"motorway": 3, "trunk": 3, "primary": 2, "secondary": 2, "tertiary": 1, "motorway_link": 1, "trunk_link": 1,
          "primary_link": 1, "unclassified": 1, "residential": 1, "living_street": 1}
PATHS = {"track", "path", "footway", "bridleway", "cycleway", "steps"}


def night_vector(t: Trail, relief: bool = False) -> Image.Image:
    """Our own dark map from OSM vectors: grey (dithered) land cover, white roads,
    dotted trails, blue water, cream labels."""
    block_top = SAFE[3] - title_layout(t)["block_h"]
    MH = block_top + 30
    vp, ctx, elev, elev_s, sea = t.area(W, MH, pad=0.14)
    canvas = np.full((H, W), BLACK, dtype=np.uint8)
    m = canvas[:MH]
    if relief:
        shade = dem.hillshade(elev_s, vp.ground_m_per_px, z=1.3)
        light = np.clip((shade - math.sin(math.radians(40))) * 2.2, 0, 1)
        m[bayer_mask(light * 0.42, (MH, W))] = WHITE
    forest = np.zeros((MH, W), bool)
    fimg = Image.new("L", (W, MH), 0)
    fd = ImageDraw.Draw(fimg)
    for outers, inners in area_rings(ctx, lambda tg: tg.get("landuse") == "forest" or tg.get("natural") == "wood"):
        for ring in outers:
            if len(ring) > 2:
                fd.polygon(vp.pts(ring), fill=255)
        for ring in inners:
            if len(ring) > 2:
                fd.polygon(vp.pts(ring), fill=0)
    forest = np.asarray(fimg) > 127
    m[forest & bayer_mask(0.09 if relief else 0.16, (MH, W))] = WHITE
    m[sea] = BLUE
    img, d = canvas_img(canvas)
    for w in ctx.ways:
        ww = w.tags.get("waterway")
        if ww:
            d.line(vp.pts(w.coords), fill=BLUE, width=2 if ww == "river" else 1)
    for w in ctx.ways:
        hw = w.tags.get("highway")
        if hw in PATHS:
            dashed(d, vp.pts(w.coords), WHITE, 1, 1, 3)
        elif w.tags.get("railway") == "rail":
            dashed(d, vp.pts(w.coords), WHITE, 2, 8, 4)
    for tier in (1, 2, 3, 4):
        for w in ctx.ways:
            wd = ROAD_W.get(w.tags.get("highway"))
            if wd == tier:
                pts = vp.pts(w.coords)
                if tier >= 2:
                    d.line(pts, fill=BLACK, width=wd + 2)
                d.line(pts, fill=WHITE, width=wd)
    night_route(d, vp, t)

    placer = Placer(W, MH)
    for x, y in vp.pts(sample_line(t.main, max(20.0, t.length / 150))):  # keep labels off the route
        placer.take((x - 6, y - 6, x + 6, y + 6))

    def label(s, x, y, size, style, fill, track=0.0):
        f = font(size, style)
        tw = sum(d.textlength(c, font=f) for c in s) + track * max(len(s) - 1, 0)
        asc, desc = f.getmetrics()
        for tx, ty in ((x + 9, y - asc / 2), (x - tw - 9, y - asc / 2), (x - tw / 2, y - asc - 8), (x - tw / 2, y + 8)):
            box = (tx - 2, ty - 2, tx + tw + 2, ty + asc + desc)
            if placer.free(box):
                cx = tx
                for c in s:
                    d.text((cx, ty + asc), c, font=f, fill=fill, anchor="ls", stroke_width=2, stroke_fill=BLACK)
                    cx += d.textlength(c, font=f) + track
                placer.take(box)
                return True
        return False

    rank = {"city": 0, "town": 1, "village": 2, "hamlet": 3}
    for n in sorted((n for n in ctx.nodes if n.tags.get("place") in rank and n.tags.get("name")), key=lambda n: rank[n.tags["place"]]):
        x, y = vp.px(n.lon, n.lat)
        if 0 < x < W and 0 < y < MH:
            label(n.tags["name"].upper(), x - 9, y, 13 if rank[n.tags["place"]] < 2 else 11, "Demi Bold", WHITE, 2.5)
    for name, x, y, ele in sorted(peaks(ctx, vp, W, MH), key=lambda p: -(p[3] or 0))[:5]:
        txt = name.upper()
        if label(txt, x, y, 10, "Demi Bold", WHITE, 1.5):
            d.polygon([(x, y - 5), (x - 5, y + 4), (x + 5, y + 4)], fill=YELLOW)
    return title_block(img, t, block_top)


def night_relief(t: Trail) -> Image.Image:
    return night_vector(t, relief=True)


STYLES = {
    "night-tiles": night_tiles,
    "night-vector": night_vector,
    "night-relief": night_relief,
    "ridgelines": ridgelines,
    "topo": topo,
    "golden-hour": golden_hour,
    "park-poster": park_poster,
    "profile": profile_hero,
    "gesture": gesture,
}


def smoothed(e: np.ndarray, frac: float = 1 / 160) -> np.ndarray:
    win = max(1, int(len(e) * frac))
    return np.convolve(np.pad(e, win, mode="edge"), np.ones(2 * win + 1) / (2 * win + 1), mode="valid")


def site_data(t: "Trail", dists=None, e=None, es=None, gain=None, vertical=None) -> dict:
    """Everything the website needs for an entry (no rendering, no map context)."""
    spec = t.spec
    if dists is None:
        dists, e, _ = t.profile()
        es = smoothed(e)
        gain = climb(smoothed(e, 1 / 400))
        vertical = float(e.max() - e.min())
    n = min(240, len(es))
    idx = np.linspace(0, len(es) - 1, n).round().astype(int)
    route = sample_line(t.main, max(10.0, t.length / 500))
    site = {
        **{k: spec.get(k) for k in ("id", "kind", "collection", "area", "title", "subtitle", "activity", "days", "note", "links",
                                   "loop", "out_and_back", "difficulty", "tags")},
        "slug": spec["id"].split("/")[-1],
        "places": t.places,
        "start_name": t.start_name,
        "end_name": t.end_name,
        "distance_m": round(t.length),
        "gain_m": round(gain),
        "vertical_m": round(vertical),
        # Out-and-back routes are drawn one way; the trip is twice the distance, and
        # the climb is the climb out plus the climb back.
        "trip_m": round(t.length * (2 if spec.get("out_and_back") else 1)),
        "trip_gain_m": round(gain + (climb(smoothed(e[::-1], 1 / 400)) if spec.get("out_and_back") else 0)),
        "high_m": round(float(es.max())),
        "low_m": round(float(es.min())),
        "profile": [[round(float(dists[i])), round(float(es[i]), 1)] for i in idx],
        "route": [[round(lon, 5), round(lat, 5)] for lon, lat in route],
        "start": [round(t.main[0][0], 5), round(t.main[0][1], 5)],
        "end": [round(t.main[-1][0], 5), round(t.main[-1][1], 5)],
        "osm_url": osm_url(t),
        "page_url": page_url(t),
    }
    return site


def export(t: Trail, img: Image.Image, style: str) -> Path:
    """For the frame: map.bin + meta.json + thumb.png. For the site: site.json + poster.png.
    All in out/<style>/<id>/."""
    from trailmap.render import VERSION, pack_4bpp, write_thumb

    out = ROOT / "out" / style / t.spec["id"]
    out.mkdir(parents=True, exist_ok=True)
    (out / "map.bin").write_bytes(pack_4bpp(np.asarray(img)))
    write_thumb(img, out / "thumb.png")
    poster = img.copy()
    poster.putpalette(palette_bytes(sim=True))
    poster.convert("RGB").save(out / "poster.png", optimize=True)

    spec = t.spec
    dists, e, pts = t.profile()
    es = smoothed(e)
    gain = climb(smoothed(e, 1 / 400))  # raw DEM noise (bridges, cliffs) inflates gain
    vertical = float(e.max() - e.min())
    meta = {
        "id": spec["id"],
        "collection": spec.get("collection"),
        "title": spec["title"],
        "subtitle": spec.get("subtitle", ""),
        "activity": spec.get("activity", "hike"),
        "distance_m": round(t.length),
        "elevation_gain_m": round(vertical if t.ski else gain),
        "days": spec.get("days"),
        "note": spec.get("note", ""),
        "profile_m": np.interp(np.linspace(0, len(es) - 1, 64), np.arange(len(es)), es).round(1).tolist(),
        "link": page_url(t),
        "style": style,
        "sources": ["© OpenStreetMap contributors (ODbL)", "Terrain: Mapzen Terrain Tiles (USGS, SRTM, and others)"],
        "renderer_version": VERSION,
    }
    (out / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))

    site = site_data(t, dists, e, es, gain, vertical)
    (out / "site.json").write_text(json.dumps(site, ensure_ascii=False))
    return out


def main():
    if sys.argv[1] == "--data":  # styles.py --data entry.json...: site data only, no picture
        for sp in sys.argv[2:]:
            t = Trail(json.loads(Path(sp).read_text()))
            out = ROOT / "out" / "data" / t.spec["id"]
            out.mkdir(parents=True, exist_ok=True)
            (out / "site.json").write_text(json.dumps(site_data(t), ensure_ascii=False))
            print("data", t.spec["id"])
        return
    if sys.argv[1] == "--export":  # styles.py --export <style> spec.json...
        style = sys.argv[2]
        for sp in sys.argv[3:]:
            t = Trail(json.loads(Path(sp).read_text()))
            img = STYLES[style](t)
            out = export(t, img, style)
            s = img.copy()
            s.putpalette(palette_bytes(sim=True))
            framed(s.convert("RGB")).save(out / "preview_framed.png")
            print("ok", out)
        return
    spec = json.loads(Path(sys.argv[1]).read_text())
    only = sys.argv[2:] or list(STYLES)
    t = Trail(spec)
    out = ROOT / "out" / "styles" / spec["id"].split("/")[-1]
    out.mkdir(parents=True, exist_ok=True)
    tiles = []
    for name in only:
        img = STYLES[name](t)
        s = img.copy()
        s.putpalette(palette_bytes(sim=True))
        s = s.convert("RGB")
        s.save(out / f"{name}.png")
        framed(s).save(out / f"{name}.framed.png")
        img.save(out / f"{name}.index.png")
        tiles.append(s)
        print("ok", out / f"{name}.png")
    sheet = Image.new("RGB", (len(tiles) * (W // 2 + 10), H // 2), (255, 255, 255))
    for i, s in enumerate(tiles):
        sheet.paste(s.resize((W // 2, H // 2), Image.Resampling.LANCZOS), (i * (W // 2 + 10), 0))
    sheet.save(out / "sheet.png")


if __name__ == "__main__":
    main()
