"""Graphique PNG d'une alerte (LW-106) : histogramme dessine sans bibliotheque externe.

Le PNG est ecrit "a la main" (zlib + struct de la bibliotheque standard) : pas de dependance en plus
dans l'image Docker. Seuls les chiffres, ':' '.' '-' sont dessines (axes) ; le titre est dans l'email.
"""
import struct
import zlib

WIDTH, HEIGHT = 640, 300
LEFT, RIGHT, TOP, BOTTOM = 56, 16, 16, 34
WHITE, BLACK, GRID, BAR, RED = (255, 255, 255), (40, 40, 40), (225, 225, 225), (54, 126, 219), (214, 48, 49)
SCALE = 2  # taille des caracteres (police 3x5 agrandie)

_FONT = {
    "0": "111101101101111", "1": "010110010010111", "2": "111001111100111", "3": "111001111001111",
    "4": "101101111001001", "5": "111100111001111", "6": "111100111101111", "7": "111001001001001",
    "8": "111101111101111", "9": "111101111001111", ":": "000010000010000", ".": "000000000000010",
    "-": "000000111000000",
}


class Canvas:
    def __init__(self, width, height):
        self.width, self.height = width, height
        self.rows = [bytearray(WHITE * width) for _ in range(height)]

    def pixel(self, x, y, color):
        if 0 <= x < self.width and 0 <= y < self.height:
            self.rows[y][x * 3:x * 3 + 3] = bytes(color)

    def rect(self, x0, y0, x1, y1, color):
        for y in range(max(0, y0), min(self.height, y1)):
            for x in range(max(0, x0), min(self.width, x1)):
                self.pixel(x, y, color)

    def text(self, x, y, value, color=BLACK):
        for char in value:
            glyph = _FONT.get(char)
            if glyph:
                for i, bit in enumerate(glyph):
                    if bit == "1":
                        px, py = x + (i % 3) * SCALE, y + (i // 3) * SCALE
                        self.rect(px, py, px + SCALE, py + SCALE, color)
            x += 4 * SCALE

    def text_width(self, value):
        return len(value) * 4 * SCALE - SCALE

    def png(self):
        raw = b"".join(b"\x00" + bytes(row) for row in self.rows)

        def chunk(kind, data):
            body = kind + data
            return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def _nice_max(value):
    """Borne haute "ronde" de l'axe vertical (1, 2, 5 x 10^n)."""
    if value <= 0:
        return 1
    magnitude = 1
    while magnitude * 10 <= value:
        magnitude *= 10
    for factor in (1, 2, 5, 10):
        if factor * magnitude >= value:
            return factor * magnitude
    return 10 * magnitude


def _label(value):
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def render_chart(points, threshold=None, labels=None):
    """points : valeurs (une barre chacune) ; threshold : ligne rouge ; labels : {index: texte} sous l'axe."""
    canvas = Canvas(WIDTH, HEIGHT)
    plot_w, plot_h = WIDTH - LEFT - RIGHT, HEIGHT - TOP - BOTTOM
    values = [float(v) for v in points] or [0.0]
    top = _nice_max(max(values + ([float(threshold)] if threshold is not None and threshold > 0 else [])))

    for step in range(5):  # grille horizontale et graduations
        y = TOP + plot_h - round(plot_h * step / 4)
        canvas.rect(LEFT, y, LEFT + plot_w, y + 1, GRID)
        text = _label(top * step / 4)
        canvas.text(LEFT - 6 - canvas.text_width(text), y - 5, text)

    slot = plot_w / len(values)
    for i, value in enumerate(values):
        height = round(plot_h * value / top)
        x0 = LEFT + round(i * slot) + 1
        x1 = LEFT + round((i + 1) * slot) - 1
        canvas.rect(x0, TOP + plot_h - height, max(x1, x0 + 1), TOP + plot_h, BAR)

    canvas.rect(LEFT, TOP, LEFT + 1, TOP + plot_h + 1, BLACK)          # axe vertical
    canvas.rect(LEFT, TOP + plot_h, LEFT + plot_w, TOP + plot_h + 1, BLACK)  # axe horizontal

    if threshold is not None and 0 < threshold <= top:
        y = TOP + plot_h - round(plot_h * float(threshold) / top)
        canvas.rect(LEFT, y, LEFT + plot_w, y + 2, RED)

    for index, text in (labels or {}).items():
        center = LEFT + round((index + 0.5) * slot)
        canvas.text(center - canvas.text_width(text) // 2, TOP + plot_h + 8, text)
    return canvas.png()
