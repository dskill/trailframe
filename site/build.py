"""Build the public site (GitHub Pages serves docs/ on main).

    cd renderer && uv run python tools/styles.py --export ridgelines ../content/*/entry.json
    cd .. && python3 site/build.py

Reads content/site.json and, for every content/<slug>/entry.json, the files the
renderer exported for it (renderer/out/<style>/<id>/site.json + poster.png).
Writes docs/index.html and docs/<slug>/index.html. Standard library only.
"""

import html
import json
import math
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONTENT = ROOT / "content"
DOCS = ROOT / "docs"
STYLE = "ridgelines"
SITE = json.loads((CONTENT / "site.json").read_text())

FT, MI = 3.28084, 1609.344
LEAFLET = "https://unpkg.com/leaflet@1.9.4/dist"
FONTS = "https://fonts.googleapis.com/css2?family=Archivo:wght@400;500;700;800;900&display=swap"
ACTIVITY = {"hike": "Hike", "mtb": "Mountain bike", "ski": "Ski run", "bike-tour": "Bike tour", "bike": "Ride", "run": "Run"}

e = html.escape


def ft(m: float) -> str:
    return f"{m * FT:,.0f} ft"


def mi(m: float) -> str:
    v = m / MI
    return f"{v:.1f} mi" if v < 100 else f"{v:,.0f} mi"


def nice_step(span: float, target: int) -> float:
    raw = span / max(target, 1)
    mag = 10 ** math.floor(math.log10(raw))
    return next(s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw)


def profile_svg(d: dict) -> str:
    """Elevation profile, miles across and feet up, as inline SVG."""
    W, H, L, R, T, B = 800, 230, 58, 14, 22, 34
    xs = [p[0] / MI for p in d["profile"]]
    ys = [p[1] * FT for p in d["profile"]]
    x_max = xs[-1]
    y_lo = 0 if min(ys) < 1500 else math.floor(min(ys) / 500) * 500
    y_step = nice_step(max(ys) - y_lo, 4)
    y_hi = math.ceil(max(ys) / y_step) * y_step
    sx = lambda v: L + (W - L - R) * v / x_max  # noqa: E731
    sy = lambda v: H - B - (H - B - T) * (v - y_lo) / (y_hi - y_lo)  # noqa: E731
    line = " ".join(f"{sx(x):.1f},{sy(y):.1f}" for x, y in zip(xs, ys))
    area = f"{sx(0):.1f},{sy(y_lo):.1f} {line} {sx(x_max):.1f},{sy(y_lo):.1f}"
    out = [
        f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Elevation profile: {e(ft(min(ys) / FT))} to {e(ft(max(ys) / FT))} over {e(mi(d["distance_m"]))}">',
        '<defs><pattern id="dots" width="6" height="6" patternUnits="userSpaceOnUse"><circle cx="1.5" cy="1.5" r="1" fill="var(--cream)" opacity=".35"/></pattern></defs>',
    ]
    v = y_lo
    while v <= y_hi + 1e-6:
        out.append(f'<line x1="{L}" x2="{W - R}" y1="{sy(v):.1f}" y2="{sy(v):.1f}" class="grid"/>')
        out.append(f'<text x="{L - 8}" y="{sy(v) + 4:.1f}" text-anchor="end">{v:,.0f}</text>')
        v += y_step
    x_step = nice_step(x_max, 6)
    v = 0.0
    while v <= x_max + 1e-6:
        out.append(f'<text x="{sx(v):.1f}" y="{H - B + 20}" text-anchor="middle">{v:g}</text>')
        v += x_step
    out.append(f'<text x="{W - R}" y="{H - 2}" text-anchor="end" class="unit">miles</text>')
    out.append(f'<text x="{L - 8}" y="{T - 8}" text-anchor="end" class="unit">feet</text>')
    out.append(f'<polygon points="{area}" fill="url(#dots)"/>')
    out.append(f'<polyline points="{line}" class="trace"/>')
    i = max(range(len(ys)), key=ys.__getitem__)
    hx, hy = sx(xs[i]), sy(ys[i])
    anchor = "end" if hx > W * 0.75 else "start"
    dx = -10 if anchor == "end" else 10
    out.append(f'<circle cx="{hx:.1f}" cy="{hy:.1f}" r="4" class="high"/>')
    out.append(f'<text x="{hx + dx:.1f}" y="{hy - 8:.1f}" text-anchor="{anchor}" class="hightext">{ys[i]:,.0f} ft</text>')
    out.append("</svg>")
    return "".join(out)


def head(title: str, desc: str, prefix: str, image: str | None = None, extra: str = "") -> str:
    og_img = f'<meta property="og:image" content="{e(image)}">' if image else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{e(title)}</title>
<meta name="description" content="{e(desc)}">
<meta property="og:title" content="{e(title)}">
<meta property="og:description" content="{e(desc)}">
{og_img}
<meta name="theme-color" content="#262428">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="{FONTS}">
<link rel="stylesheet" href="{prefix}assets/site.css">
{extra}
</head>
"""


def footer() -> str:
    return """<footer>
  <p>Map data © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>.
  Terrain: Mapzen Terrain Tiles (USGS, SRTM and others). Made for a picture frame.</p>
</footer>
"""


def entry_page(entry: dict, d: dict) -> str:
    collection = SITE["collections"].get(d["collection"], d["collection"] or "")
    ski = d["activity"] == "ski"
    stats = [("Distance", mi(d["distance_m"]))]
    stats.append(("Vertical", ft(d["vertical_m"])) if ski else ("Elevation gain", ft(d["gain_m"])))
    stats.append(("High point", ft(d["high_m"])))
    if d.get("days"):
        stats.append(("Days", str(d["days"])))
    stats_html = "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>" for k, v in stats)
    lat, lon = d["start"][1], d["start"][0]
    start_label = d["start_name"] or "the start"
    links = [(f"Directions to {start_label}", f"https://www.google.com/maps/dir/?api=1&destination={lat},{lon}")]
    links += [(link["label"], link["url"]) for link in d.get("links") or []]
    links.append(("Route on OpenStreetMap", d["osm_url"]))
    links_html = "".join(f'<li><a href="{e(u)}" rel="noopener">{e(t)}</a></li>' for t, u in links)
    note = (d.get("note") or "").strip()
    note_md = CONTENT / d["slug"] / "note.md"
    if note_md.exists():
        note = note_md.read_text().strip()
    note_html = "".join(f"<p>{e(p.strip())}</p>" for p in note.split("\n\n") if p.strip())
    note_block = f'<section class="note">{note_html}</section>' if note_html else ""
    desc = f"{d['title']}: {d['places']}. {mi(d['distance_m'])}, {stats[1][1]} {'vertical' if ski else 'gain'}."
    leaflet = f'<link rel="stylesheet" href="{LEAFLET}/leaflet.css">'
    geo = json.dumps({"route": d["route"], "start": d["start"], "end": d["end"]})
    return (
        head(f"{d['title']} · {SITE['name']}", desc, "../", d["page_url"] + "poster.png", leaflet)
        + f"""<body>
<header class="bar"><a href="../" class="brand">{e(SITE['name'].upper())}</a><span>{e(collection)} · {e(ACTIVITY.get(d['activity'], d['activity']))}</span></header>
<main>
  <section class="hero">
    <h1>{e(d['title'])}</h1>
    <p class="places">{e(d['places'])}</p>
    <dl class="stats">{stats_html}</dl>
  </section>
  <figure class="profile">{profile_svg(d)}</figure>
  {note_block}
  <section class="mapwrap">
    <div id="map" aria-label="Map of the route"></div>
    <p class="hint">Yellow dot: start. White dot: finish.</p>
  </section>
  <section class="links"><h2>Go there</h2><ul>{links_html}</ul></section>
  <figure class="poster">
    <img src="poster.png" width="784" height="1120" alt="The {e(d['title'])} map as it appears on the frame: stacked ridgelines with the route in red">
    <figcaption>As it hangs on the frame.</figcaption>
  </figure>
</main>
{footer()}
<script src="{LEAFLET}/leaflet.js"></script>
<script>
const g = {geo};
const ll = g.route.map(p => [p[1], p[0]]);
const map = L.map('map', {{ scrollWheelZoom: false, dragging: !L.Browser.mobile, tap: false, zoomSnap: 0.25 }});
L.tileLayer('https://tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{
  maxZoom: 18, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
}}).addTo(map);
L.polyline(ll, {{ color: '#2b2930', weight: 8, opacity: .6 }}).addTo(map);
L.polyline(ll, {{ color: '#d2453a', weight: 4 }}).addTo(map);
L.circleMarker([g.start[1], g.start[0]], {{ radius: 7, color: '#26242a', weight: 2, fillColor: '#e6c532', fillOpacity: 1 }}).addTo(map);
L.circleMarker([g.end[1], g.end[0]], {{ radius: 7, color: '#26242a', weight: 2, fillColor: '#efece2', fillOpacity: 1 }}).addTo(map);
map.fitBounds(L.latLngBounds(ll), {{ padding: [24, 24] }});
</script>
</body>
</html>
"""
    )


def index_page(items: list[tuple[dict, dict]]) -> str:
    groups: dict[str, list] = {}
    for entry, d in items:
        groups.setdefault(d["collection"] or "", []).append(d)
    order = list(SITE["collections"]) + sorted(k for k in groups if k not in SITE["collections"])
    sections = []
    for key in order:
        if key not in groups:
            continue
        cards = "".join(
            f'<li><a href="{e(d["slug"])}/"><img src="{e(d["slug"])}/poster.png" width="784" height="1120" loading="lazy" alt="">'
            f'<span class="t">{e(d["title"])}</span><span class="s">{e(mi(d["distance_m"]))} · {e(d["places"])}</span></a></li>'
            for d in sorted(groups[key], key=lambda d: d["title"])
        )
        sections.append(f'<section class="group"><h2>{e(SITE["collections"].get(key, key))}</h2><ul class="cards">{cards}</ul></section>')
    return (
        head(SITE["name"], "Trails, rides and places from a picture frame of maps.", "")
        + f"""<body>
<header class="bar"><span class="brand">{e(SITE['name'].upper())}</span></header>
<main>
  <section class="hero intro">
    <h1>{e(SITE['name'])}</h1>
    <p class="places">Trails, rides and places from a picture frame of maps. Each map on the frame has a QR code that leads to its page here.</p>
  </section>
  {''.join(sections)}
</main>
{footer()}
</body>
</html>
"""
    )


def main():
    items = []
    for p in sorted(CONTENT.glob("*/entry.json")):
        entry = json.loads(p.read_text())
        out = ROOT / "renderer" / "out" / STYLE / entry["id"]
        if not (out / "site.json").exists():
            print(f"skip {entry['id']}: not exported (run tools/styles.py --export {STYLE})")
            continue
        d = json.loads((out / "site.json").read_text())
        slug = d["slug"]
        dest = DOCS / slug
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(out / "poster.png", dest / "poster.png")
        (dest / "index.html").write_text(entry_page(entry, d))
        items.append((entry, d))
        print("page", slug)
    (DOCS / "assets").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).parent / "site.css", DOCS / "assets" / "site.css")
    (DOCS / "index.html").write_text(index_page(items))
    (DOCS / ".nojekyll").write_text("")
    print(f"built {len(items)} pages in {DOCS}")


if __name__ == "__main__":
    main()
