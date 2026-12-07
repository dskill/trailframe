"""OpenStreetMap data via Overpass, cached on disk."""

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

# Public mirrors were returning HTML errors with HTTP 200 during testing; use the
# main instance with backoff. Batch rendering should move to local extracts.
OVERPASS_URLS = ["https://overpass-api.de/api/interpreter"]
USER_AGENT = "trailmap-renderer/0.1"

Coords = list[tuple[float, float]]


@dataclass
class Way:
    id: int
    tags: dict
    coords: Coords


@dataclass
class Relation:
    id: int
    tags: dict
    members: list[tuple[str, int, Coords]] = field(default_factory=list)  # (role, way id, coords)


@dataclass
class Node:
    id: int
    tags: dict
    lon: float
    lat: float


@dataclass
class OsmData:
    ways: list[Way] = field(default_factory=list)
    relations: list[Relation] = field(default_factory=list)
    nodes: list[Node] = field(default_factory=list)


def overpass(query: str, cache: Path) -> dict:
    key = hashlib.sha1(query.encode()).hexdigest()[:16]
    path = cache / "overpass" / f"{key}.json"
    if path.exists():
        return json.loads(path.read_text())
    last_err: Exception | None = None
    for attempt in range(8):
        url = OVERPASS_URLS[attempt % len(OVERPASS_URLS)]
        try:
            r = requests.post(url, data={"data": query}, headers={"User-Agent": USER_AGENT}, timeout=300)
            if r.status_code in (429, 504):
                raise RuntimeError(f"Overpass busy ({r.status_code})")
            r.raise_for_status()
            data = r.json()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data))
            return data
        except Exception as e:  # noqa: BLE001 - retry any network/server failure
            last_err = e
            time.sleep(min(15 * 2**attempt, 240))
    raise RuntimeError(f"Overpass query failed: {last_err}")


def parse(data: dict) -> OsmData:
    out = OsmData()
    for e in data.get("elements", []):
        t, tags = e["type"], e.get("tags", {})
        if t == "node" and "lon" in e:
            out.nodes.append(Node(e["id"], tags, e["lon"], e["lat"]))
        elif t == "way" and e.get("geometry"):
            out.ways.append(Way(e["id"], tags, [(p["lon"], p["lat"]) for p in e["geometry"] if p]))
        elif t == "relation":
            rel = Relation(e["id"], tags)
            for m in e.get("members", []):
                if m["type"] == "way" and m.get("geometry"):
                    rel.members.append((m.get("role", ""), m["ref"], [(p["lon"], p["lat"]) for p in m["geometry"] if p]))
            out.relations.append(rel)
    return out


def stitch(segments: list[Coords]) -> list[Coords]:
    """Join line segments that share endpoints into the fewest chains (or rings)."""
    segs = [list(s) for s in segments if len(s) >= 2]
    chains: list[Coords] = []
    while segs:
        cur = segs.pop(0)
        changed = True
        while changed and cur[0] != cur[-1]:
            changed = False
            for i, s in enumerate(segs):
                if s[0] == cur[-1]:
                    cur = cur + s[1:]
                elif s[-1] == cur[-1]:
                    cur = cur + s[::-1][1:]
                elif s[-1] == cur[0]:
                    cur = s[:-1] + cur
                elif s[0] == cur[0]:
                    cur = s[::-1][:-1] + cur
                else:
                    continue
                segs.pop(i)
                changed = True
                break
        chains.append(cur)
    return chains


def bbox_str(bbox) -> str:
    w, s, e, n = bbox
    return f"{s:.5f},{w:.5f},{n:.5f},{e:.5f}"


def route_query(sel: dict) -> str:
    if "relation" in sel:
        rid = sel["relation"]
        # The route plus up to two levels of child relations (stages of long routes).
        return (
            f"[out:json][timeout:180];relation({rid})->.top;rel(r.top)->.c1;rel(r.c1)->.c2;"
            "(.top;.c1;.c2;);out geom;"
        )
    if "ways_named" in sel:
        b = bbox_str(sel["bbox"])
        return f'[out:json][timeout:180];way["name"~"{sel["ways_named"]}"]({b});out geom;'
    raise ValueError(f"unknown route selector: {sel}")


BROUTER_URL = "https://brouter.de/brouter"


def brouter_path(via: list, profile: str, cache: Path) -> Path:
    lonlats = "|".join(f"{lon:.6f},{lat:.6f}" for lon, lat in via)
    return cache / "brouter" / f"{hashlib.sha1(f'{profile}|{lonlats}'.encode()).hexdigest()[:16]}.json"


def closed_ways(via: list, profile: str, cache: Path, mode: str) -> list[tuple[float, str]]:
    """(metres, tags) of routed segments not open to `mode` ("bicycle" or "foot"),
    from the way tags BRouter returns. Profiles don't always avoid these."""
    path = brouter_path(via, profile, cache)
    if not path.exists():
        return []
    rows = json.loads(path.read_text())["features"][0]["properties"].get("messages", [])[1:]
    out = []
    for row in rows:
        tags = dict(t.split("=", 1) for t in row[9].split() if "=" in t)
        own = tags.get(mode)
        closed = own in ("no", "private") or (own not in ("yes", "designated", "permissive") and tags.get("access") in ("no", "private"))
        if mode == "bicycle" and own == "dismount":
            closed = False
        if closed:
            out.append((float(row[3]), row[9]))
    return out


def brouter(via: list, profile: str, cache: Path) -> Coords:
    """Route through waypoints along OSM ways with BRouter (cached). Waypoints should
    sit on the intended trails (taken from OSM features), so the router can't wander."""
    lonlats = "|".join(f"{lon:.6f},{lat:.6f}" for lon, lat in via)
    key = hashlib.sha1(f"{profile}|{lonlats}".encode()).hexdigest()[:16]
    path = cache / "brouter" / f"{key}.json"
    if not path.exists():
        r = requests.get(
            BROUTER_URL,
            params={"lonlats": lonlats, "profile": profile, "alternativeidx": 0, "format": "geojson"},
            headers={"User-Agent": USER_AGENT},
            timeout=120,
        )
        r.raise_for_status()
        if not r.text.lstrip().startswith("{"):
            raise RuntimeError(f"BRouter: {r.text.strip()[:200]}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(r.text)
    gj = json.loads(path.read_text())
    return [(c[0], c[1]) for c in gj["features"][0]["geometry"]["coordinates"]]


def load_route(sel: dict, cache: Path) -> tuple[list[Coords], dict]:
    """Route geometry for any selector: {"relation": id}, {"ways_named": re, "bbox": ...},
    or {"via": [[lon, lat], ...], "profile": "hiking-mountain" | "mtb" | "trekking"}."""
    if "via" in sel:
        return [brouter(sel["via"], sel.get("profile", "hiking-mountain"), cache)], {}
    return route_segments(parse(overpass(route_query(sel), cache)))


def route_segments(data: OsmData) -> tuple[list[Coords], dict]:
    """All way geometry of a route (deduplicated by way id) plus the top relation's tags."""
    seen: set[int] = set()
    segs: list[Coords] = []
    tags: dict = data.relations[0].tags if data.relations else {}
    for rel in data.relations:
        for role, wid, coords in rel.members:
            if wid not in seen and role not in ("platform", "stop"):
                seen.add(wid)
                segs.append(coords)
    for w in data.ways:
        if w.id not in seen:
            seen.add(w.id)
            segs.append(w.coords)
    return segs, tags


# Detail level by ground width of the map.
DETAIL = {
    "trail": {
        "highway": "motorway|trunk|primary|secondary|tertiary|unclassified|residential|living_street|"
        "motorway_link|trunk_link|primary_link|track|path|footway|bridleway|cycleway|steps",
        "place": "city|town|village|hamlet",
        "landcover": True,
        "streams": True,
    },
    "region": {
        "highway": "motorway|trunk|primary|secondary|tertiary|cycleway",
        "place": "city|town|village",
        "landcover": False,
        "streams": False,
    },
    "country": {
        "highway": "motorway|trunk|primary",
        "place": "city|town",
        "landcover": False,
        "streams": False,
    },
}


def detail_for(ground_width_m: float) -> str:
    if ground_width_m <= 30_000:
        return "trail"
    if ground_width_m <= 160_000:
        return "region"
    return "country"


def context_query(bbox, detail: str) -> str:
    d = DETAIL[detail]
    b = bbox_str(bbox)
    parts = [
        f'way["highway"~"^({d["highway"]})$"]({b});',
        f'way["natural"="water"]({b});',
        f'relation["natural"="water"]({b});',
        f'way["waterway"~"^(river|canal{"|stream" if d["streams"] else ""})$"]({b});',
        f'way["boundary"~"^(national_park|protected_area)$"]({b});',
        f'relation["boundary"~"^(national_park|protected_area)$"]({b});',
        f'way["leisure"~"^(park|nature_reserve)$"]({b});',
        f'relation["leisure"~"^(park|nature_reserve)$"]({b});',
        f'node["place"~"^({d["place"]})$"]({b});',
        f'node["natural"~"^(peak|volcano)$"]["name"]({b});',
        f'way["railway"="rail"]({b});',
        f'way["aerialway"]({b});',
        f'way["piste:type"="downhill"]({b});',
    ]
    if d["landcover"]:
        parts += [
            f'way["landuse"="forest"]({b});',
            f'relation["landuse"="forest"]({b});',
            f'way["natural"="wood"]({b});',
            f'relation["natural"="wood"]({b});',
        ]
    return "[out:json][timeout:240];(" + "".join(parts) + ");out geom;"
