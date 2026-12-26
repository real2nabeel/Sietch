"""The season scoreboard pictures (top 3 cards and the places below), and the font helpers other pictures share."""
from io import BytesIO
from pathlib import Path
import unicodedata

from PIL import Image, ImageDraw, ImageFont
import arabic_reshaper
from bidi.algorithm import get_display

from utils.database import kd_ratio
from utils.tiers import row_tier, tier_name

# Shared with the server activity graph (utils/activity.py).
BACKGROUND = "#14171f"
SURFACE = "#1d2230"
TEXT = "#f2f4f8"
MUTED = "#aab4c7"
GOLD = "#f3b955"

# The scoreboard uses the website's rank page colours and font.
FONTS = Path(__file__).parent / "fonts"
SCALE = 2  # drawn at twice the layout size, so it stays sharp when opened
WIDTH = 1000
BOARD_BG, BOARD_ROW, BOARD_LINE = "#0f1311", "#151a17", "#232925"
BOARD_TEXT, BOARD_MUTED, BOARD_GOLD = "#f0f2ec", "#939c91", "#d9b23a"
PLACE_COLOURS = {1: "#e2b93b", 2: "#c9d1d9", 3: "#cd8a4f"}
# Rank band: background, text, border.
BAND_COLOURS = {
    "Legend": ("#2a1f3d", "#c8a8ff", "#6b4fa8"),
    "Diamond": ("#13283a", "#7cc4f5", "#2f6c99"),
    "Gold": ("#2a2512", "#e6c34a", "#7a6420"),
    "Silver": ("#22262a", "#c9d1d9", "#59626b"),
    "Bronze": ("#2b1a10", "#d9925a", "#7a4a28"),
}
MAX_AVATAR_SIDE = 1024


def font(size, bold=False):
    filename = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    windows = "arialbd.ttf" if bold else "arial.ttf"
    for path in (Path("/usr/share/fonts/truetype/dejavu") / filename,
                 Path("C:/Windows/Fonts") / windows):
        if path.is_file():
            # Shape names explicitly for identical Windows/Linux rendering.
            return ImageFont.truetype(str(path), size, layout_engine=ImageFont.Layout.BASIC)
    raise RuntimeError("Leaderboard font missing: install fonts-dejavu-core")


def board_font(size, weight=700):
    return ImageFont.truetype(str(FONTS / f"rajdhani-{weight}.woff"), round(size * SCALE),
                              layout_engine=ImageFont.Layout.BASIC)


def clean_name(name):
    """Drop control characters and turn full-width letters and signs into normal ones the fonts have."""
    name = "".join(unicodedata.normalize("NFKC", c) if "\uff00" <= c <= "\uffef" else c
                   for c in str(name or "") if not unicodedata.category(c).startswith("C"))
    return name.strip()[:256] or "Unknown"


def fit_name(draw, name, size, width):
    """The name ready to draw and its font, cut to `width` layout units."""
    name = clean_name(name)
    # Rajdhani only has Latin letters; every other script uses the wide font, which is larger for its size.
    face = board_font(size) if all(ord(c) < 0x180 for c in name) else font(round(size * SCALE * 0.8), True)
    shown = get_display(arabic_reshaper.reshape(name))
    cut = name
    while draw.textlength(shown, font=face) > width * SCALE and cut:
        cut = cut[:-1].rstrip()
        # Cut before the text is turned around, so an Arabic name loses its end and not its start.
        shown = get_display(arabic_reshaper.reshape(cut + "..."))
    return shown, face


class _Canvas:
    """Drawing in layout units; everything is scaled up by SCALE."""

    def __init__(self, height):
        self.image = Image.new("RGB", (WIDTH * SCALE, height * SCALE), BOARD_BG)
        self.draw = ImageDraw.Draw(self.image)

    def text(self, x, y, text, face, fill, anchor="mm"):
        self.draw.text((x * SCALE, y * SCALE), text, font=face, fill=fill, anchor=anchor)

    def box(self, x0, y0, x1, y1, radius, fill=None, outline=None, width=1):
        self.draw.rounded_rectangle([v * SCALE for v in (x0, y0, x1, y1)], radius * SCALE,
                                    fill=fill, outline=outline, width=width * SCALE)

    def pill(self, x, y, row, width=None):
        label = tier_name(row_tier(row))
        back, fore, line = BAND_COLOURS.get(label.split()[0], (BOARD_BG, BOARD_MUTED, BOARD_LINE))
        face = board_font(21)
        width = width or self.draw.textlength(label, font=face) / SCALE + 27
        self.box(x - width / 2, y - 15, x + width / 2, y + 15, 6, back, line)
        self.text(x, y, label, face, fore)

    def avatar(self, x, y, size, name, data, radius, ring=None):
        if ring:
            self.box(x - 4, y - 4, x + size + 4, y + size + 4, radius + 4, ring)
        side = round(size * SCALE)
        picture = _avatar_picture(data, side)
        if picture is None:  # no Steam picture: the first letter of the name
            self.box(x, y, x + size, y + size, radius, BOARD_LINE)
            letter, face = fit_name(self.draw, clean_name(name)[0].upper(), size * 0.6, size)
            self.text(x + size / 2, y + size / 2, letter, face, BOARD_MUTED)
            return
        mask = Image.new("L", (side, side), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, side - 1, side - 1), radius * SCALE, fill=255)
        self.image.paste(picture, (round(x * SCALE), round(y * SCALE)), mask)

    def png(self):
        output = BytesIO()
        self.image.save(output, format="PNG", optimize=True)
        return output.getvalue()


def _avatar_picture(data, side):
    if not data:
        return None
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "GIF")) as picture:
            if max(picture.size) > MAX_AVATAR_SIDE:
                return None
            return picture.convert("RGB").resize((side, side), Image.Resampling.LANCZOS)
    except (OSError, ValueError, SyntaxError):
        return None


def _numbers(row):
    return f"{row['score']:,}", f"{row['kills']:,}", f"{kd_ratio(row['kills'], row['deaths']):.2f}"


def render_podium(rows, avatars):
    """Cards for the first one to three players: first in the middle, second on the left, third on the right."""
    height = 402
    canvas = _Canvas(height)
    slots = ((344, 312, 22), (24, 300, 66), (676, 300, 66))  # x, width, top
    for index, (row, (x, width, top)) in enumerate(zip(rows, slots)):
        first = index == 0
        colour = PLACE_COLOURS[index + 1]
        middle = x + width / 2
        canvas.box(x, top, x + width, height - 22, 14, "#221e10" if first else BOARD_ROW,
                   colour if first else BOARD_LINE, 2)
        side, y = (124 if first else 104), top + 26
        canvas.avatar(middle - side / 2, y, side, row["name"], avatars.get(row["avatar"]), 12, colour)
        canvas.box(middle - 24, y + side - 14, middle + 24, y + side + 22, 8, colour)
        canvas.text(middle, y + side + 4, str(row["position"]), board_font(32), "#111111")
        y += side + 50
        canvas.text(middle, y, *fit_name(canvas.draw, row["name"], 36 if first else 32, width - 28), BOARD_TEXT)
        canvas.pill(middle, y + 39, row)
        y += 86
        for i, (value, label) in enumerate(zip(_numbers(row), ("MMR", "KILLS", "K/D"))):
            column = x + width * (i * 2 + 1) / 6
            canvas.text(column, y, value, board_font(33 if first else 30), BOARD_TEXT if i else BOARD_GOLD)
            canvas.text(column, y + 27, label, board_font(19, 600), BOARD_MUTED)
    return canvas.png()


def render_places(rows, avatars):
    """The table under the cards: MMR, rank, kills and K/D of each player."""
    head, line = 40, 47
    canvas = _Canvas(head + line * len(rows) + 10)
    label = board_font(20, 600)
    canvas.text(130, 20, "PLAYER", label, BOARD_MUTED, "lm")
    canvas.text(536, 20, "MMR", label, BOARD_MUTED, "rm")
    canvas.text(660, 20, "RANK", label, BOARD_MUTED)
    canvas.text(846, 20, "KILLS", label, BOARD_MUTED, "rm")
    canvas.text(962, 20, "K/D", label, BOARD_MUTED, "rm")
    for index, row in enumerate(rows):
        top = head + index * line
        y = top + line / 2
        if index % 2 == 0:
            canvas.box(16, top, 984, top + line, 8, BOARD_ROW)
        score, kills, kd = _numbers(row)
        canvas.text(48, y, str(row["position"]), board_font(28), BOARD_MUTED)
        canvas.avatar(82, y - 17, 34, row["name"], avatars.get(row["avatar"]), 6)
        canvas.text(130, y, *fit_name(canvas.draw, row["name"], 29, 310), BOARD_TEXT, "lm")
        canvas.text(536, y, score, board_font(29), BOARD_GOLD, "rm")
        canvas.pill(660, y, row, 132)
        canvas.text(846, y, kills, board_font(28, 600), BOARD_TEXT, "rm")
        canvas.text(962, y, kd, board_font(28, 600), BOARD_TEXT, "rm")
    return canvas.png()
