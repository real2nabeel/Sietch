"""Release notes as Discord cards: one for players and one for admins.

The notes come in as text (see README, "Patch notes"):

    # v1.41.0
    date: 2026-12-27

    ## Weapons
    - **AWP:** limit raised from 2 to 3 per team

    ## For admins
    ### Weapons
    - Failed AWP pickups: report to the server manager

Run inside the bot's container:  python -m utils.patch_notes check|send < notes.md
"check" only builds the cards. "send" posts each card once: a card that is already in its channel is skipped.
"""
import asyncio
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from pathlib import Path
import re
import sys
import time

import discord
from PIL import Image

from utils.constants import ADMIN_PATCH_NOTES_CHANNEL_ID, DB_CONFIG_BOT, PATCH_NOTES_CHANNEL_ID, TOKEN
from utils.database import Database
from utils.leaderboard_image import BOARD_BG, BOARD_GOLD, BOARD_TEXT, SCALE, WIDTH, _Canvas, board_font
from utils.status_image import LABEL

VERSION = re.compile(r"v\d+\.\d+\.\d+$")
ADMIN_SECTION = "for admins"
ADMIN_BLUE = "#7cc4f5"
HEIGHT = 210
MAX_TEXT = 3900  # Discord allows 4000 characters of text in one card
BANNER = "patch-notes.jpg"
BACKGROUND = Path(__file__).with_name("patch_notes.jpg")  # Dust2, B site


@dataclass
class Notes:
    title: str
    day: date
    sections: list  # [(name, [line, ...]), ...] for players
    admin: list     # the same for admins, from the "### " sections under "## For admins"


def parse_notes(text):
    title, day, sections, admin = None, None, [], []
    current = None  # the list the next section goes in
    for number, line in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if line.lower() == f"## {ADMIN_SECTION}":
            current = admin
        elif line.startswith("### ") and current is admin:
            admin.append((line[4:].strip(), []))
        elif line.startswith("## "):
            current = sections
            sections.append((line[3:].strip(), []))
        elif line.startswith("# ") and title is None:
            title = line[2:].strip()
        elif line.lower().startswith("date:") and current is None:
            day = date.fromisoformat(line[5:].strip())
        elif line.startswith("- ") and current:
            current[-1][1].append(line[2:].strip())
        else:
            raise ValueError(f"Line {number} is not a title, date, section or change: {line[:60]}")
    if not title or not day:
        raise ValueError('The notes need a "# title" and a "date: YYYY-MM-DD" line')
    empty = [name for name, lines in sections + admin if not lines]
    if empty or not sections + admin or (current is admin and not admin):
        raise ValueError(f"No changes under: {', '.join(empty) or title}")
    return Notes(title, day, sections, admin)


def long_date(day):
    return f"{day.day} {day:%B %Y}"


def render_banner(title, day, admin=False):
    """The picture on top of the card: what it is, the version and the date."""
    colour = ADMIN_BLUE if admin else BOARD_GOLD
    canvas = _Canvas(HEIGHT)
    size = canvas.image.size
    with Image.open(BACKGROUND) as picture:
        picture = picture.convert("RGB").resize(size, Image.Resampling.LANCZOS)
    if admin:
        picture = Image.blend(picture.convert("L").convert("RGB"), Image.new("RGB", size, "#1d3a52"), 0.45)
    shade = Image.new("L", (WIDTH, 1))
    shade.putdata([round(238 - 150 * (x / WIDTH) ** 1.5) for x in range(WIDTH)])
    picture.paste(Image.new("RGB", size, BOARD_BG), mask=shade.resize(size))
    canvas.image.paste(picture)
    canvas.box(36, 38, 42, HEIGHT - 38, 3, colour)
    canvas.text(64, 60, "ADMIN NOTES" if admin else "PATCH NOTES", board_font(30), colour, "ls")
    face = board_font(92)
    while canvas.draw.textlength(title, font=face) > (WIDTH - 110) * SCALE and face.size > 40:
        face = board_font(face.size / SCALE - 4)
    canvas.text(62, 134, title, face, BOARD_TEXT, "ls")
    canvas.text(64, 172, long_date(day), board_font(30, 600), LABEL, "ls")
    output = BytesIO()
    canvas.image.save(output, format="JPEG", quality=90, optimize=True)
    return output.getvalue()


def banner_text(notes, admin):
    return f"{'Admin notes' if admin else 'Patch notes'}, {notes.title}, {long_date(notes.day)}"


def build_card(notes, admin=False, player_url=None):
    """(view, picture bytes) of one card."""
    blocks = [f"**[ {name.upper()} ]**\n" + "\n".join(f"- {line}" for line in lines)
              for name, lines in (notes.admin if admin else notes.sections)]
    if sum(map(len, blocks)) > MAX_TEXT:
        raise ValueError(f"{banner_text(notes, admin)}: too long for one Discord message")
    items = [discord.ui.MediaGallery(discord.MediaGalleryItem(
        f"attachment://{BANNER}", description=banner_text(notes, admin)))]
    for index, block in enumerate(blocks):
        if index:
            items.append(discord.ui.Separator())
        items.append(discord.ui.TextDisplay(block))
    if admin and player_url:
        items.append(discord.ui.ActionRow(discord.ui.Button(label="Changes for players", url=player_url)))
    elif not admin and re.fullmatch(r"v\d+(\.\d+)+", notes.title):
        items.append(discord.ui.TextDisplay(f"-# {notes.title}, also in the game with **/patch**"))
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_colour=discord.Colour.from_str(ADMIN_BLUE if admin else BOARD_GOLD)))
    return view, render_banner(notes.title, notes.day, admin)


def find_card(messages, text):
    for message in messages:
        for container in message.components:
            for part in getattr(container, "children", []):
                if any(item.description == text for item in getattr(part, "items", [])):
                    return message


async def everyone_can_see(client, channel):
    guild_id = channel.guild.id
    everyone = next(role for role in await (await client.fetch_guild(guild_id)).fetch_roles() if role.id == guild_id)
    own = next((o.view_channel for target, o in channel.overwrites.items() if target.id == guild_id), None)
    return everyone.permissions.view_channel if own is None else own


async def post_card(client, channel_id, notes, admin=False, player_url=None):
    channel = await client.fetch_channel(channel_id)
    if admin and await everyone_can_see(client, channel):
        raise ValueError("The admin patch notes channel can be seen by everyone")
    text = banner_text(notes, admin)
    old = find_card([m async for m in channel.history(limit=50) if m.author.id == client.user.id], text)
    if old:
        print("already posted:", text, old.jump_url)
        return old
    view, picture = build_card(notes, admin, player_url)
    message = await channel.send(view=view, file=discord.File(BytesIO(picture), filename=BANNER),
                                 allowed_mentions=discord.AllowedMentions.none())
    print("posted:", text, message.jump_url)
    return message


async def send(notes):
    if not PATCH_NOTES_CHANNEL_ID or not ADMIN_PATCH_NOTES_CHANNEL_ID:
        raise ValueError("Set PATCH_NOTES_CHANNEL_ID and ADMIN_PATCH_NOTES_CHANNEL_ID")
    async with discord.Client(intents=discord.Intents.none()) as client:
        await client.login(TOKEN)
        player = await post_card(client, PATCH_NOTES_CHANNEL_ID, notes) if notes.sections else None
        if notes.admin:
            await post_card(client, ADMIN_PATCH_NOTES_CHANNEL_ID, notes, True, player and player.jump_url)
    if VERSION.match(notes.title):
        try:
            await mark_release(notes.title)
        except Exception as error:  # the cards are out, and the graph can do without a mark
            print("no mark on the activity graph:", type(error).__name__)


async def mark_release(version):
    """Remember when a game server version came out, for the server activity graph."""
    db = Database(DB_CONFIG_BOT)
    await db.connect()
    try:
        await db.ensure_release_marks()
        await db.add_release_mark(version, time.time())
    finally:
        db.pool.close()
        await db.pool.wait_closed()


def main():
    if sys.argv[1:] not in (["check"], ["send"]):
        sys.exit(__doc__)
    notes = parse_notes(sys.stdin.buffer.read().decode("utf-8"))
    for admin, wanted in ((False, notes.sections), (True, notes.admin)):
        if wanted:
            build_card(notes, admin)  # find mistakes in both before posting either
            print("ready:", banner_text(notes, admin))
    if sys.argv[1] == "send":
        asyncio.run(send(notes))


if __name__ == "__main__":
    main()
