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
    oab = d.get("out_and_back")
    trip_m, trip_gain = d.get("trip_m", d["distance_m"]), d.get("trip_gain_m", d["gain_m"])
    stats = [("Round trip" if oab else ("Loop" if d.get("loop") else "Distance"), mi(trip_m))]
    stats.append(("Vertical", ft(d["vertical_m"])) if ski else ("Elevation gain", ft(trip_gain)))
    stats.append(("High point", ft(d["high_m"])))
    if d.get("days"):
        stats.append(("Days", str(d["days"])))
    stats_html = "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>" for k, v in stats)
    lat, lon = d["start"][1], d["start"][0]
    start_label = d["start_name"] if d.get("end_name") else "the trailhead"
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
    desc = f"{d['title']}: {d['places']}. {mi(trip_m)}, {stats[1][1]} {'vertical' if ski else 'gain'}."
    chips = [SITE["activities"].get(d["activity"], d["activity"])]
    if d.get("difficulty"):
        chips.append(SITE["difficulty"].get(d["difficulty"], d["difficulty"]))
    chips += [SITE["tags"].get(tg, tg) for tg in d.get("tags") or []]
    chips_html = "".join(f"<li>{e(c)}</li>" for c in chips)
    poster_html = (
        f'''<figure class="poster">
    <img src="poster.png" width="784" height="1120" alt="The {e(d['title'])} map as it appears on the frame: stacked ridgelines with the route in red">
    <figcaption>{"Ridgelines · Frame preview" if d.get("web_preview") else "As it hangs on the frame."}</figcaption>
  </figure>'''
        if d.get("_poster")
        else ""
    )
    leaflet = f'<link rel="stylesheet" href="{LEAFLET}/leaflet.css">'
    geo = json.dumps({"route": d["route"], "start": d["start"], "end": d["end"]})
    return (
        head(f"{d['title']} · {SITE['name']}", desc, "../", d["page_url"] + "poster.png" if d.get("_poster") else None, leaflet)
        + f"""<body>
<header class="bar"><a href="../" class="brand">{e(SITE['name'].upper())}</a><span>{e(collection)}{(" · " + e(d["area"])) if d.get("area") else ""}</span></header>
<main>
  <section class="hero">
    <h1>{e(d['title'])}</h1>
    <p class="places">{e(d['places'])}</p>
    <ul class="chips">{chips_html}</ul>
    <dl class="stats">{stats_html}</dl>
  </section>
  <figure class="profile">{profile_svg(d)}</figure>
  {note_block}
  <section class="mapwrap">
    <div id="map" aria-label="Map of the route"></div>
    <p class="hint">Yellow dot: start. White dot: finish.</p>
  </section>
  <section class="links"><h2>Go there</h2><ul>{links_html}</ul></section>
  {poster_html}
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


def route_sketch(d: dict) -> str:
    """Small SVG of the route line, for cards that have no frame picture yet."""
    pts = d["route"]
    lat0 = math.radians(sum(p[1] for p in pts) / len(pts))
    xs = [p[0] * math.cos(lat0) for p in pts]
    ys = [-p[1] for p in pts]
    W_, H_, pad = 200, 286, 26
    span = max(max(xs) - min(xs), (max(ys) - min(ys)) * W_ / H_, 1e-9)
    k = (W_ - 2 * pad) / span
    ox = W_ / 2 - k * (max(xs) + min(xs)) / 2
    oy = H_ / 2 - k * (max(ys) + min(ys)) / 2
    line = " ".join(f"{ox + k * x:.1f},{oy + k * y:.1f}" for x, y in zip(xs, ys))
    sx, sy = ox + k * xs[0], oy + k * ys[0]
    return (
        f'<svg viewBox="0 0 {W_} {H_}" class="sketch" aria-hidden="true"><polyline points="{line}"/>'
        f'<circle cx="{sx:.1f}" cy="{sy:.1f}" r="5"/></svg>'
    )


def index_page(items: list[tuple[dict, dict]]) -> str:
    def facet(key, label, values, names):
        if len(values) < 2:
            return ""
        chips = "".join(
            f'<button type="button" aria-pressed="false" data-facet="{key}" data-value="{e(v)}">{e(names.get(v, v))}</button>' for v in values
        )
        return f'<div class="facet"><span class="flabel">{e(label)}</span><div class="fchips">{chips}</div></div>'

    present = lambda f: sorted({v for _, d in items for v in ([d.get(f)] if f != "tags" else d.get("tags") or []) if v})  # noqa: E731
    region_order = [k for k in SITE["collections"] if k in present("collection")]
    area_order = [a for r in region_order for a in SITE["areas"].get(r, []) if a in present("area")]
    act_order = [k for k in SITE["activities"] if k in present("activity")]
    diff_order = [k for k in SITE["difficulty"] if k in present("difficulty")]
    tag_order = [k for k in SITE["tags"] if k in present("tags")]
    filters = (
        facet("activity", "Activity", act_order, SITE["activities"])
        + facet("collection", "Region", region_order, SITE["collections"])
        + facet("area", "Area", area_order, {})
        + facet("difficulty", "Difficulty", diff_order, SITE["difficulty"])
        + facet("tags", "Tags", tag_order, SITE["tags"])
    )

    groups: dict[str, list] = {}
    for _, d in items:
        groups.setdefault(d["collection"] or "", []).append(d)
    sections = []
    for key in region_order + sorted(k for k in groups if k not in SITE["collections"]):
        cards = []
        areas = SITE["areas"].get(key, [])
        for d in sorted(groups[key], key=lambda d: (areas.index(d["area"]) if d.get("area") in areas else 99, d["title"])):
            pic = (
                f'<img src="{e(d["slug"])}/poster.png" width="784" height="1120" loading="lazy" alt="">' if d.get("_poster") else route_sketch(d)
            )
            meta = " · ".join(x for x in (mi(d.get("trip_m", d["distance_m"])), d.get("area") or "", SITE["activities"].get(d["activity"], "")) if x)
            attrs = " ".join(
                f'data-{k}="{e(v)}"'
                for k, v in (("activity", d["activity"]), ("collection", d["collection"]), ("area", d.get("area") or ""),
                             ("difficulty", d.get("difficulty") or ""), ("tags", " ".join(d.get("tags") or [])))
            )
            cards.append(
                f'<li class="card" {attrs}><a href="{e(d["slug"])}/">{pic}'
                f'<span class="t">{e(d["title"])}</span><span class="s">{e(meta)}</span></a></li>'
            )
        sections.append(
            f'<section class="group" data-group="{e(key)}"><h2>{e(SITE["collections"].get(key, key))}</h2><ul class="cards">{"".join(cards)}</ul></section>'
        )
    script = """<script>
const sel = {};
const cards = [...document.querySelectorAll('.card')];
const count = document.getElementById('count');
function apply() {
  let shown = 0;
  for (const c of cards) {
    const ok = Object.entries(sel).every(([k, vals]) => !vals.size ||
      (k === 'tags' ? c.dataset.tags.split(' ').some(t => vals.has(t)) : vals.has(c.dataset[k])));
    c.hidden = !ok; if (ok) shown++;
  }
  for (const g of document.querySelectorAll('.group')) g.hidden = !g.querySelector('.card:not([hidden])');
  count.textContent = shown === cards.length ? `${cards.length} entries` : `${shown} of ${cards.length} entries`;
  document.getElementById('clear').hidden = !Object.values(sel).some(v => v.size);
}
document.querySelectorAll('.facet button').forEach(b => b.addEventListener('click', () => {
  const k = b.dataset.facet, v = b.dataset.value;
  (sel[k] ??= new Set());
  const on = b.getAttribute('aria-pressed') !== 'true';
  b.setAttribute('aria-pressed', on);
  on ? sel[k].add(v) : sel[k].delete(v);
  apply();
}));
document.getElementById('clear').addEventListener('click', () => {
  for (const k in sel) sel[k].clear();
  document.querySelectorAll('.facet button').forEach(b => b.setAttribute('aria-pressed', 'false'));
  apply();
});
apply();
</script>"""
    return (
        head(SITE["name"], "Trails, rides and places from a picture frame of maps.", "")
        + f"""<body>
<header class="bar"><span class="brand">{e(SITE['name'].upper())}</span></header>
<main>
  <section class="hero intro">
    <h1>{e(SITE['name'])}</h1>
    <p class="places">Trails, rides and places from a picture frame of maps. Each map on the frame has a QR code that leads to its page here.</p>
  </section>
  <section class="filters" aria-label="Filter entries">
    {filters}
    <div class="fstatus"><span id="count" aria-live="polite"></span><button type="button" id="clear" hidden>Clear filters</button></div>
  </section>
  {''.join(sections)}
</main>
{footer()}
{script}
</body>
</html>
"""
    )


FIELDS = ("id", "kind", "collection", "area", "title", "subtitle", "activity", "days", "note", "links", "loop", "out_and_back",
          "difficulty", "tags", "web_preview")


def main():
    items = []
    for p in sorted(CONTENT.glob("*/entry.json")):
        entry = json.loads(p.read_text())
        styled = ROOT / "renderer" / "out" / STYLE / entry["id"]
        data = ROOT / "renderer" / "out" / "data" / entry["id"]
        src = next((x / "site.json" for x in (data, styled) if (x / "site.json").exists()), None)
        if not src:
            print(f"skip {entry['id']}: no data (cd renderer && uv run python tools/styles.py --data ../content/{p.parent.name}/entry.json)")
            continue
        d = json.loads(src.read_text())
        d.update({k: entry.get(k) for k in FIELDS})  # content is authoritative for facts
        d["slug"] = p.parent.name
        dest = DOCS / d["slug"]
        dest.mkdir(parents=True, exist_ok=True)
        d["_poster"] = (styled / "poster.png").exists()
        if d["_poster"]:
            shutil.copyfile(styled / "poster.png", dest / "poster.png")
        else:
            print(f"warning: {entry['id']} will use a sketch because {styled / 'poster.png'} is missing")
            (dest / "poster.png").unlink(missing_ok=True)
        (dest / "index.html").write_text(entry_page(entry, d))
        items.append((entry, d))
    for old in DOCS.iterdir():  # pages whose entry was removed or renamed
        if old.is_dir() and old.name != "assets" and not (CONTENT / old.name / "entry.json").exists():
            shutil.rmtree(old)
    (DOCS / "assets").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).parent / "site.css", DOCS / "assets" / "site.css")
    (DOCS / "index.html").write_text(index_page(items))
    (DOCS / ".nojekyll").write_text("")
    print(f"built {len(items)} pages in {DOCS}")


if __name__ == "__main__":
    main()
