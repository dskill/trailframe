"""Elevation from Mapzen/AWS Terrarium tiles, resampled onto the canvas grid."""

import math
from pathlib import Path

import numpy as np
import requests
from PIL import Image

from .geo import WORLD, Viewport

TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
USER_AGENT = "trailmap-renderer/0.1"
MAX_ZOOM = 15


def _tile(z: int, x: int, y: int, cache: Path) -> np.ndarray:
    path = cache / "dem" / str(z) / str(x) / f"{y}.png"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        r = requests.get(TILE_URL.format(z=z, x=x, y=y), headers={"User-Agent": USER_AGENT}, timeout=60)
        r.raise_for_status()
        path.write_bytes(r.content)
    a = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
    return a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768


def elevation_grid(vp: Viewport, cache: Path, oversample: float = 1.0) -> np.ndarray:
    """Elevation in meters for every canvas pixel (H, W)."""
    merc_per_px = 1 / vp.scale / oversample
    z = math.ceil(math.log2(WORLD / (256 * merc_per_px)))
    z = max(0, min(MAX_ZOOM, z))
    n = 2**z
    tile_m = WORLD / n

    def tx(x: float) -> float:
        return (x + WORLD / 2) / tile_m

    def ty(y: float) -> float:
        return (WORLD / 2 - y) / tile_m

    fx0, fx1 = tx(vp.minx), tx(vp.maxx)
    fy0, fy1 = ty(vp.maxy), ty(vp.miny)
    x0, x1 = math.floor(fx0), math.floor(fx1)
    y0, y1 = math.floor(fy0), math.floor(fy1)
    mosaic = np.zeros(((y1 - y0 + 1) * 256, (x1 - x0 + 1) * 256), dtype=np.float32)
    for ty_ in range(y0, y1 + 1):
        for tx_ in range(x0, x1 + 1):
            if not 0 <= ty_ < n:
                continue
            tile = _tile(z, tx_ % n, ty_, cache)
            mosaic[(ty_ - y0) * 256 : (ty_ - y0 + 1) * 256, (tx_ - x0) * 256 : (tx_ - x0 + 1) * 256] = tile
    extent = ((fx0 - x0) * 256, (fy0 - y0) * 256, (fx1 - x0) * 256, (fy1 - y0) * 256)
    img = Image.fromarray(mosaic, mode="F").transform(
        (vp.width, vp.height), Image.Transform.EXTENT, extent, Image.Resampling.BILINEAR
    )
    return np.asarray(img, dtype=np.float32)


def blur(a: np.ndarray, radius: int) -> np.ndarray:
    """Separable box blur (applied twice, roughly Gaussian)."""
    if radius < 1:
        return a
    k = 2 * radius + 1
    out = a
    for _ in range(2):
        p = np.pad(out, radius, mode="edge")
        c = np.cumsum(np.cumsum(p, axis=0), axis=1)
        c = np.pad(c, ((1, 0), (1, 0)))
        out = (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)
    return out.astype(np.float32)


def hillshade(elev: np.ndarray, m_per_px: float, azimuth: float = 315, altitude: float = 40, z: float = 1.0) -> np.ndarray:
    """Lambertian shade in [0, 1]. Rows run south, columns run east."""
    gy, gx = np.gradient(elev, m_per_px)
    dzdx, dzdy = gx * z, -gy * z
    az, alt = math.radians(azimuth), math.radians(altitude)
    lx, ly, lz = math.sin(az) * math.cos(alt), math.cos(az) * math.cos(alt), math.sin(alt)
    norm = np.sqrt(dzdx**2 + dzdy**2 + 1)
    return np.clip((-dzdx * lx - dzdy * ly + lz) / norm, 0, 1)
