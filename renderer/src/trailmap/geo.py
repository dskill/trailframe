"""Web Mercator viewport math and distances."""

import math

R = 6378137.0
WORLD = 2 * math.pi * R


def merc(lon: float, lat: float) -> tuple[float, float]:
    lat = max(min(lat, 85.0), -85.0)
    return R * math.radians(lon), R * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def unmerc(x: float, y: float) -> tuple[float, float]:
    return math.degrees(x / R), math.degrees(2 * math.atan(math.exp(y / R)) - math.pi / 2)


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h))


def line_length_m(coords: list[tuple[float, float]]) -> float:
    return sum(haversine_m(coords[i], coords[i + 1]) for i in range(len(coords) - 1))


def bbox_of(coord_lists) -> tuple[float, float, float, float]:
    lons = [c[0] for cl in coord_lists for c in cl]
    lats = [c[1] for cl in coord_lists for c in cl]
    return min(lons), min(lats), max(lons), max(lats)


class Viewport:
    """Maps lon/lat to canvas pixels. Canvas pixels are linear in Web Mercator."""

    def __init__(self, minx: float, miny: float, maxx: float, maxy: float, width: int, height: int):
        self.minx, self.miny, self.maxx, self.maxy = minx, miny, maxx, maxy
        self.width, self.height = width, height
        self.scale = width / (maxx - minx)  # px per mercator meter

    @classmethod
    def fit(cls, bbox, width: int, height: int, pad: float = 0.1, min_span_m: float = 0.0) -> "Viewport":
        """Fit a lon/lat bbox (w, s, e, n) into the canvas, padded, preserving aspect."""
        w, s, e, n = bbox
        x0, y0 = merc(w, s)
        x1, y1 = merc(e, n)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        sw = (x1 - x0) * (1 + 2 * pad)
        sh = (y1 - y0) * (1 + 2 * pad)
        if min_span_m:
            # ground meters -> mercator meters at this latitude
            k = 1 / math.cos(math.radians((s + n) / 2))
            sw = max(sw, min_span_m * k)
        aspect = width / height
        if sw / max(sh, 1e-9) < aspect:
            sw = sh * aspect
        else:
            sh = sw / aspect
        return cls(cx - sw / 2, cy - sh / 2, cx + sw / 2, cy + sh / 2, width, height)

    def px(self, lon: float, lat: float) -> tuple[float, float]:
        x, y = merc(lon, lat)
        return (x - self.minx) * self.scale, (self.maxy - y) * self.scale

    def pts(self, coords) -> list[tuple[float, float]]:
        return [self.px(lon, lat) for lon, lat in coords]

    @property
    def lonlat_bbox(self) -> tuple[float, float, float, float]:
        w, s = unmerc(self.minx, self.miny)
        e, n = unmerc(self.maxx, self.maxy)
        return w, s, e, n

    @property
    def center_lat(self) -> float:
        return unmerc(0, (self.miny + self.maxy) / 2)[1]

    @property
    def ground_m_per_px(self) -> float:
        return (1 / self.scale) * math.cos(math.radians(self.center_lat))

    @property
    def ground_width_m(self) -> float:
        return self.ground_m_per_px * self.width
