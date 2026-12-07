# /// script
# requires-python = ">=3.11"
# dependencies = ["manifold3d", "numpy"]
# ///
"""French cleat + bottom spacers for hanging the frame.

    wall │█┃ frame cleat (screwed to the frame's top moulding)
         │◢┃ <- matching 45° bevels
         │█  wall cleat (screwed to the wall)
         │ ┃  frame
         │ ┃▐ RLCD (stands 1/4" proud of the frame's back)
         │█┃  spacer (x2, bottom corners)

Like one board sawn lengthwise at 45°: the frame cleat's bottom bevel hooks down behind
the wall cleat's top bevel, and gravity pulls the frame in toward the wall. Both cleats
are CLEAT_T thick and sit side by side in the same layer, so frame back to wall =
CLEAT_T = 12 mm and the RLCD (6.4 mm) clears by ~5.6 mm. The spacers are 12 mm too.

Frame (measured 2026-12-07): moulding 1/2" wide on the back, 3/4" deep.

Run: uv run enclosure/cleat.py -> enclosure/out/cleat_frame.stl, cleat_wall.stl, spacer.stl
Each STL lies flat on the face that's screwed down (countersinks up): print as is,
no supports. Print the spacer twice.
"""
from pathlib import Path

from manifold3d import CrossSection, Manifold

from rlcd_plate import cyl, write_stl

MOULDING_W = 12.7  # back of the frame's moulding (1/2")
CLEAT_T = 12.0  # both cleats: the frame's distance from the wall

FRAME_L, FRAME_H = 200.0, 25.0  # top 12.7 mm sits on the moulding, the rest overhangs
WALL_L, WALL_H = 150.0, 40.0  # shorter so the frame can slide sideways to level

# Screws: #4 wood screws into the frame (pre-drill); #8 into wall anchors or a stud
FRAME_SCREW, FRAME_CSK, FRAME_SCREW_FROM_END = 3.0, 6.5, 20.0
WALL_SCREW, WALL_CSK, WALL_SCREW_SPACING = 4.5, 9.0, 100.0

SPACER_L, SPACER_W = 30.0, 12.0  # sits on the bottom moulding
SPACER_T = CLEAT_T


def countersunk(d, csk, t, x, y):
    """Hole through a plate of thickness t lying on z=0..t, countersink at the top."""
    h = (csk - d) / 2
    return cyl(d, t + 2, -1, x, y) + cyl(d, h, t - h, x, y, d_top=csk) + cyl(csk, 1, t, x, y)


def profile_solid(poly, length) -> Manifold:
    """Extrude a cross-section (x = thickness away from the screwed face, y = height)
    along the length, oriented flat for printing: screwed face on z=0."""
    m = Manifold.extrude(CrossSection([poly]), length)  # x thick, y height, z length
    # rotate 90° about y: (x, y, z) -> (z, y, -x); mirror z: -> (z, y, x)
    return m.rotate((0, 90, 0)).mirror((0, 0, 1))


def frame_cleat() -> Manifold:
    t, h = CLEAT_T, FRAME_H
    # bottom edge slopes down toward the wall: higher at the frame (x=0), lower at x=t
    m = profile_solid([(0, t), (t, 0), (t, h), (0, h)], FRAME_L)
    y = h - MOULDING_W / 2  # screws into the middle of the top moulding
    for x in (FRAME_SCREW_FROM_END, FRAME_L - FRAME_SCREW_FROM_END):
        m = m - countersunk(FRAME_SCREW, FRAME_CSK, t, x, y)
    return m


def wall_cleat() -> Manifold:
    t, h = CLEAT_T, WALL_H
    # top edge slopes down toward the wall: lower at the wall (x=0), higher at x=t
    m = profile_solid([(0, 0), (t, 0), (t, h), (0, h - t)], WALL_L)
    y = (h - t) / 2
    for x in (WALL_L / 2 - WALL_SCREW_SPACING / 2, WALL_L / 2 + WALL_SCREW_SPACING / 2):
        m = m - countersunk(WALL_SCREW, WALL_CSK, t, x, y)
    return m


def spacer() -> Manifold:
    sq = CrossSection.square((SPACER_L - 4, SPACER_W - 4)).translate((2, 2)).offset(2, circular_segments=32)
    m = Manifold.extrude(sq, SPACER_T)
    return m - countersunk(FRAME_SCREW, FRAME_CSK, SPACER_T, SPACER_L / 2, SPACER_W / 2)


if __name__ == "__main__":
    out = Path(__file__).parent / "out"
    for name, m in (("cleat_frame", frame_cleat()), ("cleat_wall", wall_cleat()), ("spacer", spacer())):
        write_stl(m, out / f"{name}.stl")
        b = m.bounding_box()
        print(f"{name}.stl: {b[3]-b[0]:.1f} x {b[4]-b[1]:.1f} x {b[5]-b[2]:.1f} mm, z from {b[2]:.1f}, genus {m.genus()}")
