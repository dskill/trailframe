# /// script
# requires-python = ">=3.11"
# dependencies = ["manifold3d", "numpy"]
# ///
"""8x10 portrait backing board: replaces the frame's own backing. Its front face presses
on the back of the e-paper (which sits in a shallow locating pocket); the HAT and the
folded ribbon pass through a window; the ESP32-S3-RLCD-4.2 sits on the back on M2 brass
standoffs (screen facing out, 18650 in the gap).

Stack, front to back: glass, mat, e-paper (in the pocket), this board, standoffs, RLCD.

Run: uv run enclosure/backing_board.py  -> enclosure/out/backing_board.stl
Print front face UP (the STL is oriented that way): the back face is flat on the bed.

Coordinates are the FRONT view (as if looking through the glass with the panel
removed): x right, y up, z toward the viewer. z=0 is the back face. On the back of
the frame everything appears mirrored left-right: the HAT window is on the right.
"""
from pathlib import Path

from manifold3d import CrossSection, Manifold

from rlcd_plate import HOLE_DX, HOLE_DY, M2_CSK, M2_HOLE, PCB_EDGE_BOTTOM, PCB_H, PCB_W, cyl, rounded_rect, write_stl

# Board: an 8x10 in opening, a little under so it drops in (the X1C bed is 256 mm)
BW, BH, T = 202.5, 253.0, 3.0
CORNER_R = 2.0

# E-paper (Waveshare 9.7" E), turned 90° clockwise into portrait: ribbon on the left
PW, PH, PT = 154.9, 210.8, 0.78
AW, AH = 141.12, 201.6  # active area
A_LEFT, A_TOP = 10.78, 4.6  # active-area margins from the panel edge (ribbon side is wider)
POCKET_CLEAR, POCKET_D = 0.4, 0.6  # panel stands ~0.2 mm proud so the mat clamps it

# Ribbon fold + HAT window (through). The ribbon leaves the panel's left edge
# 70.4-100.9 mm from the top per the drawing (or mirrored, 110-140 mm, if the drawing
# was a rear view): the window covers both. Tighten once the HAT is in place.
WIN_OUT, WIN_IN = 6.0, 50.0  # beyond the panel edge (fold), and inward (HAT)
WIN_H = 95.0

# RLCD: landscape, beside the window (on the back it sits left of the HAT)
RLCD_CX_FROM_RIGHT = 75.0

ENGRAVE_D, LINE_W = 0.6, 0.8


def build() -> Manifold:
    board = Manifold.extrude(rounded_rect(BW, BH, CORNER_R), T)
    cuts = []

    # Panel placement: active area centered on the board (so the mat window is centered)
    px0 = BW / 2 - AW / 2 - A_LEFT
    py1 = BH / 2 + AH / 2 + A_TOP  # panel top
    py0 = py1 - PH
    pocket = CrossSection.square((PW + 2 * POCKET_CLEAR, PH + 2 * POCKET_CLEAR)).translate(
        (px0 - POCKET_CLEAR, py0 - POCKET_CLEAR)
    )
    cuts.append(Manifold.extrude(pocket, POCKET_D + 1).translate((0, 0, T - POCKET_D)))

    # Window for the ribbon fold and HAT, centered on the panel's height
    wy = (py0 + py1) / 2 - WIN_H / 2
    win = rounded_rect(WIN_OUT + WIN_IN, WIN_H, 3).translate((px0 - WIN_OUT, wy))
    cuts.append(Manifold.extrude(win, T + 2).translate((0, 0, -1)))

    # RLCD standoff holes, countersunk on the front. They're under the panel, so the
    # flat-head M2 screws must sit 0.2 mm below the pocket floor, not the board face.
    cx, cy = BW - RLCD_CX_FROM_RIGHT, BH / 2
    hx, hy = HOLE_DX / 2, HOLE_DY / 2
    csk_h = (M2_CSK - M2_HOLE) / 2
    head_top = T - POCKET_D - 0.2
    for sx in (-1, 1):
        for sy in (-1, 1):
            x, y = cx + sx * hx, cy + sy * hy
            cuts.append(cyl(M2_HOLE, T + 2, -1, x, y))
            cuts.append(cyl(M2_HOLE, csk_h, head_top - csk_h, x, y, d_top=M2_CSK + 0.2))
            cuts.append(cyl(M2_CSK + 0.2, 2, head_top, x, y))

    # Back face guides (z=0): RLCD board outline and an "up" arrow
    x0 = cx - hx - 3.5
    y0 = cy - hy - PCB_EDGE_BOTTOM
    ring = CrossSection.square((PCB_W, PCB_H)).translate((x0, y0)) - CrossSection.square(
        (PCB_W - 2 * LINE_W, PCB_H - 2 * LINE_W)
    ).translate((x0 + LINE_W, y0 + LINE_W))
    ax, ay = cx, BH - 30
    arrow = CrossSection([[(ax - 8, ay), (ax + 8, ay), (ax, ay + 12)]]) + CrossSection.square((4, 12)).translate((ax - 2, ay - 12))
    for g in (ring, arrow):
        cuts.append(Manifold.extrude(g, ENGRAVE_D + 1).translate((0, 0, -1)))

    for c in cuts:
        board = board - c
    return board


if __name__ == "__main__":
    m = build()
    out = Path(__file__).parent / "out" / "backing_board.stl"
    write_stl(m, out)
    b = m.bounding_box()
    print(f"{out}: {b[3]-b[0]:.1f} x {b[4]-b[1]:.1f} x {b[5]-b[2]:.1f} mm, volume {m.volume()/1000:.0f} cm3, genus {m.genus()}")
