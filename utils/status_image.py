"""The picture on the live server card: the map, the player count and a bar of taken slots."""
from io import BytesIO
from pathlib import Path
import re

from PIL import Image, ImageDraw

from utils.leaderboard_image import BOARD_BG, BOARD_GOLD, BOARD_TEXT, SCALE, WIDTH, _Canvas, board_font, clean_name

MAPS = Path(__file__).parent / "maps"
HEIGHT = 340
ONLINE, OFFLINE = "#58c26b", "#e0605a"
SLOT_EMPTY = "#3a403c"
LABEL = "#c3cac0"  # brighter than the scoreboard's grey: this one sits on a picture


def map_title(map_name):
    """"de_dust2" -> "Dust2"; the winter version keeps its season."""
    name = clean_name(map_name).lower()
    if "dust2" in name:
        return "Winter Dust2" if "winter" in name else "Dust2"
    return clean_name(name.split("_", 1)[-1].replace("_", " ")).title()


def map_picture(map_name):
    """The map's own picture (utils/maps/<map name>.jpg) when there is one, otherwise a Dust2 one."""
    name = (map_name or "").lower()
    if re.fullmatch(r"[a-z0-9_-]+", name) and (MAPS / f"{name}.jpg").is_file():
        return MAPS / f"{name}.jpg"
    return MAPS / ("winter-dust2.jpg" if map_title(name) == "Winter Dust2" else "dust2.jpg")


def _backdrop(map_name, title, online):
    """The map's screenshot, darkened from the left and the bottom so the text stays readable."""
    size = (WIDTH * SCALE, HEIGHT * SCALE)
    with Image.open(map_picture(map_name)) as picture:
        picture = picture.convert("RGB").resize(size, Image.Resampling.LANCZOS)
    if not online:
        picture = picture.convert("L").convert("RGB")
    shade = Image.new("L", (WIDTH, HEIGHT))
    base = 170 if not online else 30 if title == "Winter Dust2" else 70  # the winter picture is dark already
    shade.putdata([min(236, round(base + 140 * abs(1 - 2 * x / WIDTH) ** 1.5 + 130 * (y / HEIGHT) ** 2.2))
                   for y in range(HEIGHT) for x in range(WIDTH)])
    picture.paste(Image.new("RGB", size, BOARD_BG), mask=shade.resize(size))
    return picture


def render_status(map_name, players, slots):
    """JPEG bytes. ``players`` is None while the server can't be reached."""
    online = players is not None
    title = map_title(map_name) if online else ""
    canvas = _Canvas(HEIGHT)
    canvas.image.paste(_backdrop(map_name if online else "", title, online))
    colour = ONLINE if online else OFFLINE
    label, face = "ONLINE" if online else "OFFLINE", board_font(26)
    width = canvas.draw.textlength(label, font=face) / SCALE
    canvas.box(36, 34, 36 + width + 58, 76, 10, BOARD_BG, colour, 1)
    canvas.box(51, 48, 65, 62, 7, colour)
    canvas.text(76, 55, label, face, BOARD_TEXT, "lm")
    if online:
        canvas.text(36, 178, "MAP", board_font(26, 600), LABEL, "ls")
        canvas.text(34, 244, title, board_font(76), BOARD_TEXT, "ls")
        right = WIDTH - 36
        total, big = f" / {slots}", str(players)
        small = board_font(56, 600)
        canvas.text(right, 244, total, small, BOARD_TEXT, "rs")
        edge = right - canvas.draw.textlength(total, font=small) / SCALE
        canvas.text(edge, 244, big, board_font(132), BOARD_GOLD, "rs")
        canvas.text(right, 140, "PLAYERS", board_font(26, 600), LABEL, "rs")
        gap = 6
        step = (WIDTH - 72 + gap) / max(1, slots)
        for slot in range(slots):
            x = 36 + slot * step
            canvas.box(x, 276, x + step - gap, 300, 4, BOARD_GOLD if slot < players else SLOT_EMPTY)
    else:
        canvas.text(34, 218, "Server not reachable", board_font(72), BOARD_TEXT, "ls")
        canvas.text(36, 266, "Checking again every minute", board_font(32, 600), LABEL, "ls")
    output = BytesIO()
    canvas.image.save(output, format="JPEG", quality=88, optimize=True)
    return output.getvalue()
