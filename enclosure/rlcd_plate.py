# /// script
# requires-python = ">=3.11"
# dependencies = ["manifold3d", "numpy"]
# ///
"""RLCD mounting plate: a flat ~6x8 in plate that's glued to the frame's backing board;
the ESP32-S3-RLCD-4.2 sits on M2 brass standoffs above it (screen facing out, 18650 in
the gap). Run: uv run enclosure/rlcd_plate.py  -> enclosure/out/rlcd_plate.stl

Coordinates: x right, y up (as hung, landscape), z out of the plate (away from wall
side... i.e. toward the RLCD). z=0 is the glue face.
"""
from pathlib import Path

import numpy as np
from manifold3d import CrossSection, JoinType, Manifold

# Plate
W, H, T = 203.2, 152.4, 3.0  # 8 x 6 in, 3 mm thick
CORNER_R = 6.0

# RLCD board (Waveshare drawing): 92.5 x 70.1, holes 85.5 x 62.1, Ø2.1 (M2)
PCB_W, PCB_H = 92.5, 70.1
HOLE_DX, HOLE_DY = 85.5, 62.1
PCB_EDGE_BOTTOM = 4.5  # hole-to-edge on one long edge; 3.5 on the others
RLCD_CX, RLCD_CY = W / 2, H / 2  # where the hole pattern is centered on the plate

# M2 clearance hole, countersunk on the glue face for flat-head screws (flush when glued)
M2_HOLE = 2.4
M2_CSK = 4.4  # 90° countersink diameter

# Optional screws into the backing board at the corners (countersunk on top)
CORNER_HOLE, CORNER_CSK, CORNER_INSET = 3.4, 6.8, 10.0

# Wire pass-through under the RLCD (HAT harness comes up through the backing board)
SLOT_W, SLOT_H = 50.0, 14.0

# Engraved guides on the top face
ENGRAVE_D, LINE_W = 0.6, 0.8

SEG = 64


def rounded_rect(w, h, r):
    sq = CrossSection.square((w - 2 * r, h - 2 * r)).translate((r, r))
    return sq.offset(r, JoinType.Round, circular_segments=SEG)


def cyl(d, h, z=0.0, x=0.0, y=0.0, d_top=None):
    return Manifold.cylinder(h, d / 2, (d_top if d_top else d) / 2, circular_segments=SEG).translate((x, y, z))


def build():
    plate = Manifold.extrude(rounded_rect(W, H, CORNER_R), T)
    cuts = []

    hx, hy = HOLE_DX / 2, HOLE_DY / 2
    holes = [(RLCD_CX + sx * hx, RLCD_CY + sy * hy) for sx in (-1, 1) for sy in (-1, 1)]
    for x, y in holes:
        cuts.append(cyl(M2_HOLE, T + 2, -1, x, y))
        csk_h = (M2_CSK - M2_HOLE) / 2  # 90°
        cuts.append(cyl(M2_CSK + 0.2, csk_h + 0.1, -0.1, x, y, d_top=M2_HOLE))

    for sx, sy in ((0, 0), (1, 0), (0, 1), (1, 1)):
        x = CORNER_INSET if sx == 0 else W - CORNER_INSET
        y = CORNER_INSET if sy == 0 else H - CORNER_INSET
        cuts.append(cyl(CORNER_HOLE, T + 2, -1, x, y))
        csk_h = (CORNER_CSK - CORNER_HOLE) / 2
        cuts.append(cyl(CORNER_HOLE, csk_h + 0.1, T - csk_h, x, y, d_top=CORNER_CSK + 0.2))

    slot = rounded_rect(SLOT_W, SLOT_H, SLOT_H / 2 - 0.01).translate((RLCD_CX - SLOT_W / 2, RLCD_CY - SLOT_H / 2))
    cuts.append(Manifold.extrude(slot, T + 2).translate((0, 0, -1)))

    # Board outline groove (hole pattern sits 4.5 mm from the bottom edge, 3.5 from the rest)
    x0 = RLCD_CX - hx - 3.5
    y0 = RLCD_CY - hy - PCB_EDGE_BOTTOM
    outer = CrossSection.square((PCB_W, PCB_H)).translate((x0, y0))
    inner = CrossSection.square((PCB_W - 2 * LINE_W, PCB_H - 2 * LINE_W)).translate((x0 + LINE_W, y0 + LINE_W))
    cuts.append(Manifold.extrude(outer - inner, ENGRAVE_D + 1).translate((0, 0, T - ENGRAVE_D)))

    # "Up" arrow above the board outline
    ax, ay = RLCD_CX, y0 + PCB_H + 8
    arrow = CrossSection([[(ax - 6, ay), (ax + 6, ay), (ax, ay + 9)]]) + CrossSection.square((3, 8)).translate((ax - 1.5, ay - 8))
    cuts.append(Manifold.extrude(arrow, ENGRAVE_D + 1).translate((0, 0, T - ENGRAVE_D)))

    for c in cuts:
        plate = plate - c
    return plate


def write_stl(m: Manifold, path: Path):
    mesh = m.to_mesh()
    v = np.asarray(mesh.vert_properties)[:, :3].astype(np.float32)
    f = np.asarray(mesh.tri_verts)
    tri = v[f]
    n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    n /= np.linalg.norm(n, axis=1, keepdims=True) + 1e-12
    rec = np.zeros(len(f), dtype=[("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
    rec["n"], rec["v"] = n, tri
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"rlcd_plate".ljust(80, b" "))
        fh.write(np.uint32(len(f)).tobytes())
        fh.write(rec.tobytes())


if __name__ == "__main__":
    m = build()
    out = Path(__file__).parent / "out" / "rlcd_plate.stl"
    write_stl(m, out)
    lo, hi = m.bounding_box()[:3], m.bounding_box()[3:]
    print(f"{out}: {m.num_tri()} triangles, {hi[0]-lo[0]:.1f} x {hi[1]-lo[1]:.1f} x {hi[2]-lo[2]:.1f} mm, "
          f"volume {m.volume()/1000:.1f} cm3, genus {m.genus()}")
