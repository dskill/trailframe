"""Fonts and label placement. Text is drawn without anti-aliasing (6 inks only)."""

from functools import cache

from PIL import ImageFont

LATIN = "/System/Library/Fonts/Avenir Next.ttc"
CJK = {
    "Bold": "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
    "Demi Bold": "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
    "Medium": "/System/Library/Fonts/ヒラギノ角ゴシック W4.ttc",
    "Regular": "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
    "Italic": "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
}


@cache
def _ttc_index(path: str, style: str) -> int:
    for i in range(32):
        try:
            f = ImageFont.truetype(path, 12, index=i)
        except OSError:
            break
        if f.getname()[1] == style:
            return i
    return 0


def has_cjk(s: str) -> bool:
    return any("　" <= ch <= "鿿" or "＀" <= ch <= "￯" for ch in s)


@cache
def font(size: int, style: str = "Demi Bold", cjk: bool = False) -> ImageFont.FreeTypeFont:
    if cjk:
        return ImageFont.truetype(CJK.get(style, CJK["Regular"]), size)
    return ImageFont.truetype(LATIN, size, index=_ttc_index(LATIN, style))


def font_for(s: str, size: int, style: str = "Demi Bold") -> ImageFont.FreeTypeFont:
    return font(size, style, has_cjk(s))


class Placer:
    """Greedy collision avoidance for labels and map furniture."""

    def __init__(self, width: int, height: int, margin: int = 4):
        self.boxes: list[tuple[float, float, float, float]] = []
        self.width, self.height, self.margin = width, height, margin

    def free(self, box) -> bool:
        x0, y0, x1, y1 = box
        m = self.margin
        if x0 < m or y0 < m or x1 > self.width - m or y1 > self.height - m:
            return False
        return not any(x0 < b[2] + m and x1 > b[0] - m and y0 < b[3] + m and y1 > b[1] - m for b in self.boxes)

    def take(self, box) -> None:
        self.boxes.append(box)
