"""The six E Ink Spectra 6 inks.

`rgb` is the idealized color used in the indexed PNG (easy to read on a monitor).
`sim` approximates how the real panel looks (muted, warm paper). Tune `sim`
against the physical panel once it's on the bench.
`code` is the 4-bit value the panel controller expects per pixel.
TODO: confirm `code` values against Waveshare's 9.7inch e-Paper (E) demo driver.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Ink:
    name: str
    rgb: tuple[int, int, int]
    sim: tuple[int, int, int]
    code: int


# Canvas indices. These are what every layer writes into the canvas.
BLACK, WHITE, YELLOW, RED, BLUE, GREEN = range(6)

INKS = [
    Ink("black", (0, 0, 0), (38, 36, 40), 0x0),
    Ink("white", (255, 255, 255), (226, 223, 211), 0x1),
    Ink("yellow", (255, 222, 0), (219, 192, 46), 0x2),
    Ink("red", (205, 28, 28), (168, 48, 42), 0x3),
    Ink("blue", (24, 72, 200), (52, 80, 150), 0x5),
    Ink("green", (24, 138, 72), (66, 116, 78), 0x6),
]


def palette_bytes(sim: bool = False) -> list[int]:
    flat: list[int] = []
    for ink in INKS:
        flat.extend(ink.sim if sim else ink.rgb)
    return flat + [0] * (768 - len(flat))
