"""The museum-label caption for the 4.2" RLCD: 400×300, 1-bit, no anti-aliasing.

Output format (`caption.bin`, `status_*.bin`): plain 1 bit per pixel, row-major,
MSB = leftmost pixel, 1 = white. The firmware maps it to the panel's layout.
"""

from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from .text import font, font_for

CW, CH = 400, 300
STATUS_H = 26  # bottom strip the firmware may overwrite with a status message
INK, PAPER = 0, 1

COLLECTIONS = {"bay-area": "Bay Area", "ski": "Ski", "japan": "Japan"}
ACTIVITIES = {"hike": "Hike", "mtb": "Mountain bike", "ski": "Ski run", "bike-tour": "Bike tour", "bike": "Ride"}


def _canvas() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("1", (CW, CH), PAPER)
    d = ImageDraw.Draw(img)
    d.fontmode = "1"
    return img, d


def _fit(d: ImageDraw.ImageDraw, text: str, sizes, style: str, max_w: int):
    for s in sizes:
        f = font_for(text, s, style)
        if d.textlength(text, font=f) <= max_w:
            return f
    return font_for(text, sizes[-1], style)


def pack_1bpp(img: Image.Image) -> bytes:
    a = np.asarray(img.convert("1"), dtype=np.uint8)
    return np.packbits(a, axis=1).tobytes()


def render_caption(meta: dict, index: int | None = None, count: int | None = None, imperial: bool = True) -> Image.Image:
    img, d = _canvas()
    m = 16  # margin
    activity = meta.get("activity", "hike")

    # Kicker: collection · activity, with position on the right
    kicker = f"{COLLECTIONS.get(meta.get('collection') or '', meta.get('collection') or '').upper()}  ·  {ACTIVITIES.get(activity, activity).upper()}"
    kf = font(13, "Demi Bold")
    d.text((m, 12), kicker, font=kf, fill=INK)
    if index is not None and count:
        pos = f"{index} / {count}"
        d.text((CW - m - d.textlength(pos, font=kf), 12), pos, font=kf, fill=INK)
    d.line([(m, 34), (CW - m, 34)], fill=INK, width=2)

    # Title + subtitle
    title = meta["title"]
    tf = _fit(d, title, (40, 36, 32, 28, 24), "Bold", CW - 2 * m)
    d.text((m, 40), title, font=tf, fill=INK)
    y = 40 + tf.getmetrics()[0] + tf.getmetrics()[1] + 2
    sub = meta.get("subtitle", "")
    if sub:
        sf = _fit(d, sub, (17, 16, 15, 14), "Medium", CW - 2 * m)
        d.text((m, y), sub, font=sf, fill=INK)
        y += 24

    # Stats: big number over a small label
    dist_m, gain_m = meta.get("distance_m", 0), meta.get("elevation_gain_m", 0)
    if imperial:
        mi = dist_m / 1609.344
        dist = (f"{mi:.1f}" if mi < 100 else f"{mi:,.0f}", "MILES")
        gain = (f"{gain_m * 3.28084:,.0f}", "FT VERTICAL" if activity == "ski" else "FT GAIN")
    else:
        km = dist_m / 1000
        dist = (f"{km:.1f}" if km < 100 else f"{km:,.0f}", "KM")
        gain = (f"{gain_m:,.0f}", "M VERTICAL" if activity == "ski" else "M GAIN")
    third = ("Loop", "ROUTE") if meta.get("loop") else ("One way", "ROUTE")
    if meta.get("days"):
        third = (str(meta["days"]), "DAYS")
    y += 8
    col_w = (CW - 2 * m) / 3
    nf, lf = font(26, "Bold"), font(11, "Demi Bold")
    for i, (num, label) in enumerate((dist, gain, third)):
        x = m + i * col_w
        d.text((x, y), num, font=nf, fill=INK)
        d.text((x + 1, y + 32), label, font=lf, fill=INK)
    y += 54

    # Elevation profile: checker-filled area with a solid outline
    prof = np.array(meta.get("profile_m") or [], dtype=float)
    note = meta.get("note", "")
    bottom = CH - STATUS_H - (24 if note else 6)
    if len(prof) > 1 and bottom - y > 30:
        x0, x1, y0, y1 = m, CW - m, y + 4, bottom
        lo, hi = float(prof.min()), float(prof.max())
        span = max(hi - lo, 30.0)
        xs = np.linspace(x0, x1, len(prof))
        ys = y1 - (prof - lo) / span * (y1 - y0 - 14)
        fill = Image.new("1", (CW, CH), PAPER)
        fd = ImageDraw.Draw(fill)
        fd.polygon([(x0, y1)] + list(zip(xs, ys)) + [(x1, y1)], fill=INK)
        checker = (np.indices((CH, CW)).sum(axis=0) % 2).astype(bool)
        a = np.asarray(img).copy()
        a[(np.asarray(fill) == INK) & checker] = INK
        img.paste(Image.fromarray(a))
        d = ImageDraw.Draw(img)
        d.fontmode = "1"
        d.line(list(zip(xs, ys)), fill=INK, width=2)
        d.line([(x0, y1), (x1, y1)], fill=INK, width=1)
        ef = font(11, "Demi Bold")
        hi_label = f"{hi * 3.28084:,.0f} ft" if imperial else f"{hi:,.0f} m"
        d.text((x0, y0 - 2), hi_label, font=ef, fill=INK, stroke_width=2, stroke_fill=PAPER)

    if note:
        nf2 = _fit(d, note, (14, 13, 12), "Italic", CW - 2 * m)
        d.text((m, CH - STATUS_H - 22), note, font=nf2, fill=INK)
    return img


def render_status(message: str, inverted: bool = True) -> Image.Image:
    """A full-width strip for the bottom STATUS_H rows."""
    img = Image.new("1", (CW, STATUS_H), INK if inverted else PAPER)
    d = ImageDraw.Draw(img)
    d.fontmode = "1"
    f = font(14, "Demi Bold")
    tw = d.textlength(message, font=f)
    d.text(((CW - tw) / 2, 4), message, font=f, fill=PAPER if inverted else INK)
    return img


def write_caption(out_dir: Path, meta: dict, imperial: bool = True) -> None:
    img = render_caption(meta, imperial=imperial)
    img.save(out_dir / "caption.png")
    (out_dir / "caption.bin").write_bytes(pack_1bpp(img))
