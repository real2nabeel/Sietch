"""The "This week" picture for the staff channel: the last 7 days against the 7 before.

No Discord or database access here: the cog feeds in rows, these functions compare and draw them.
"""
from datetime import timedelta
import re

from utils.activity import DAY, HOUR, day_key
from utils.leaderboard_image import BOARD_GOLD, BOARD_LINE, BOARD_MUTED, BOARD_ROW, BOARD_TEXT, SCALE, WIDTH, _Canvas, board_font

WEEK = 7
EVENING_HOURS = (20, 21, 22, 23, 0, 1)  # local time
BUSY_PLAYERS = 10  # busy hours and admin cover count from this many players
COVER_POLLS = 1000  # busy polls, about one evening, before admin cover says anything
BUSY_BUCKET = 900  # seconds; busy hours are found in quarters of an hour
BUSY_DIP = 2  # quarters below BUSY_PLAYERS that don't end the busy hours
OLDEST_DAY = 3  # days; older numbers from the server's logs mean the nightly job stopped
BETTER, WORSE = "#58c26b", "#e0605a"

_GAMETRACKER = re.compile(r"Game Server Rank:\s*([\d,]+)\w{2}.*?Highest \(past month\):\s*([\d,]+)\w{2}"
                          r".*?Lowest \(past month\):\s*([\d,]+)\w{2}", re.S)


# ---------------- the numbers ----------------
def player_weeks(rows, now, offset_hours):
    """[last 7 days, the 7 before] from the hourly totals: average and evening average."""
    weeks = []
    for week in range(2):
        end = now - week * WEEK * DAY
        samples = players = evening_samples = evening_players = 0
        for row in rows:
            if not end - WEEK * DAY <= row["hour_ts"] < end or not row["samples"]:
                continue
            count, total = int(row["samples"]), int(row["humans_sum"])
            samples, players = samples + count, players + total
            if (int(row["hour_ts"]) // HOUR + offset_hours) % 24 in EVENING_HOURS:
                evening_samples, evening_players = evening_samples + count, evening_players + total
        weeks.append({"average": players / samples if samples else None,
                      "evening": evening_players / evening_samples if evening_samples else None})
    return weeks


def busy_weeks(buckets, now, offset_hours):
    """[last 7 days, the 7 before]: (start, end) of the busy hours in minutes after local midnight, or None.

    ``buckets``: {local time // BUSY_BUCKET: average players}. A day runs from noon to noon, because the evening does
    not end at midnight, and its busy hours are the longest stretch with BUSY_PLAYERS or more.
    """
    per_day = DAY // BUSY_BUCKET
    last = (int(now) + offset_hours * HOUR - DAY // 2) // DAY  # the noon-to-noon day going on now, not counted
    weeks = []
    for week in range(2):
        found = []
        for day in range(last - WEEK * (week + 1), last - WEEK * week):
            first = day * per_day + per_day // 2
            best = start = end = None
            for index in range(first, first + per_day):
                if buckets.get(index, 0) < BUSY_PLAYERS:
                    continue
                if start is None or index - end > BUSY_DIP:
                    start = index
                end = index + 1
                if best is None or end - start > best[1] - best[0]:
                    best = start, end
            if best:
                found.append([(edge - day * per_day) * BUSY_BUCKET // 60 for edge in best])
        weeks.append(tuple(sum(edges) / len(found) for edges in zip(*found)) if len(found) == WEEK else None)
    return weeks


def log_weeks(numbers, today):
    """[last 7 days, the 7 before] from the numbers per day out of the server's logs ({day: {...}}).

    Counts are shown per week, shares over the week's total. Who came back is known 7 days later, so that is about the
    players who were new in the week before.
    """
    empty = dict.fromkeys(("players", "minutes", "joined", "left_early", "returned", "stuck", "stay", "one_sided", "maps",
                           "regulars", "new_regulars"))
    if not numbers or max(numbers) < today - timedelta(days=OLDEST_DAY):
        return [dict(empty), dict(empty)]

    def total(last, *columns):
        days = [numbers.get(last - timedelta(days=i), {}) for i in range(WEEK)]
        if any(day.get(column) is None for day in days for column in columns):
            return [None] * len(columns)
        return [sum(day[column] for day in days) for column in columns]

    def share(part, whole):
        return part / whole if whole else None

    weeks = []
    for week in range(2):
        last = max(numbers) - timedelta(days=WEEK * week)
        players, seconds = total(last, "players", "seconds")
        joined, early = total(last, "joined", "left_early")
        tried, stuck = total(last, "tried", "stuck")
        end, stay = total(last, "map_end", "map_stay")
        maps, one_sided = total(last, "maps", "one_sided")
        before, returned = total(last - timedelta(days=WEEK), "joined", "returned")
        latest = numbers.get(last, {})
        weeks.append({"players": players and players / WEEK, "minutes": share(seconds, players and players * 60),
                      "joined": joined, "left_early": share(early, joined), "returned": share(returned, before),
                      "stuck": share(stuck, tried), "stay": share(stay, end), "one_sided": share(one_sided, maps),
                      "maps": maps, "regulars": latest.get("regulars"), "new_regulars": latest.get("new_regulars")})
    return weeks


def cover_weeks(rows, now):
    """[last 7 days, the 7 before]: share of busy polls with an admin on the server, None with too few."""
    weeks = []
    for week in range(2):
        end = now - week * WEEK * DAY
        inside = [r for r in rows if end - WEEK * DAY <= r["hour_ts"] < end]
        polls = sum(int(r["polls"]) for r in inside)
        weeks.append(sum(int(r["covered"]) for r in inside) / polls if polls >= COVER_POLLS else None)
    return weeks


def parse_gametracker(html):
    """(rank, best and worst of the past month) from a GameTracker server page, or None."""
    match = _GAMETRACKER.search(re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", html)))
    return tuple(int(n.replace(",", "")) for n in match.groups()) if match else None


def ordinal(number):
    ending = "th" if number % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number:,}{ending}"


# ---------------- the picture ----------------
def _tile(label, note, now, before, show, lower_is_better=False, change=None):
    """One box: (label, value, change line, colour, direction, note)."""
    if now is None:
        return label, "Soon", change or "not known yet", BOARD_MUTED, 0, note
    value = show(now)
    if change or before is None:
        return label, value, change or "no week before yet", BOARD_MUTED, 0, note
    if show(before) == value:
        return label, value, "same as before", BOARD_MUTED, 0, note
    up = now > before
    return label, value, f"from {show(before)}", BETTER if up != lower_is_better else WORSE, 1 if up else -1, note


def clock(minutes):
    """Minutes after midnight as a time, to the nearest 5 minutes."""
    minutes = round(minutes / 5) * 5 % (24 * 60)
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


DONATE_FROM = {"game": "the game", "discord": "Discord", "website": "the website", "other": "elsewhere"}
DONATE_SIZES = {"1": "€1", "5": "€5", "20": "€20", "any": "Own amount"}


def donate_weeks(rows, today):
    """The donate page's counts for the last 7 days and the 7 before (None while those aren't complete)."""
    def week(first, last):
        out = {"opened": 0, "visitors": 0, "sizes": dict.fromkeys(DONATE_SIZES, 0), "came": {}}
        for row in rows:
            if not first <= row["day"] <= last:
                continue
            if row["what"] == "open":
                out["opened"] += row["times"]
                out["visitors"] += row["people"]
                out["came"][row["came"]] = out["came"].get(row["came"], 0) + row["people"]
            elif row["size"] in out["sizes"]:
                out["sizes"][row["size"]] += row["times"]
        return out
    day = timedelta(days=1)
    complete = any(row["day"] <= today - 13 * day for row in rows)
    return week(today - 6 * day, today), week(today - 13 * day, today - 7 * day) if complete else None


def donate_section(weeks):
    this, last = weeks

    def box(label, note, now, before):
        return _tile(label, note, now, before, "{:,.0f}".format, change=None if last else "first week")
    came = sorted(this["came"].items(), key=lambda item: -item[1])
    return ("DONATE PAGE", [
        box("Page opened", f"by {this['visitors']:,} visitor{'' if this['visitors'] == 1 else 's'}",
            this["opened"], last and last["opened"]),
        *(box(name, "PayPal button", this["sizes"][size], last and last["sizes"][size])
          for size, name in DONATE_SIZES.items()),
    ], ",  ".join(f"{people:,} from {DONATE_FROM.get(name, name)}" for name, people in came))


def week_tiles(players, logs, cover, busy, rank, donate=None):
    """[(section title or None, its boxes, maybe a line beside the title)], the first being the two wide boxes on top.

    ``rank``: {"rank", "best", "before"} or None. ``donate``: from donate_weeks, or None to leave that part out.
    """
    (now, old), (this, last) = players, logs
    one, whole, share = "{:.1f}".format, "{:,.0f}".format, "{:.0%}".format

    def hours(span):
        return f"{clock(span[0])} to {clock(span[1])}"
    if busy[0] is None:
        busiest = _tile("Busy hours", "", None, None, hours)
    else:
        length = [span and span[1] - span[0] for span in busy]
        same = busy[1] is None or hours(busy[0]) == hours(busy[1])
        busiest = ("Busy hours", hours(busy[0]),
                   ("no week before yet" if busy[1] is None else "same as before") if same else f"was {hours(busy[1])}",
                   BOARD_MUTED if same or length[0] == length[1] else BETTER if length[0] > length[1] else WORSE, 0,
                   f"{BUSY_PLAYERS} or more players")
    tracker = (_tile("GameTracker rank", "", None, None, ordinal) if rank is None else
               _tile("GameTracker rank", f"best this month {ordinal(rank['best'])}", rank["rank"], rank["before"], ordinal,
                     lower_is_better=True))
    regulars = "8+ days a month"
    if this["new_regulars"] is not None:
        regulars += f", {this['new_regulars']} new"
    return [
        (None, [busiest, tracker]),
        ("PLAYERS", [
            _tile("Average", "all day", now["average"], old["average"], one),
            _tile("Evening average", "20:00 to 02:00", now["evening"], old["evening"], one),
            _tile("Different players", "per day", this["players"], last["players"], whole),
            _tile("Time per player", "per day", this["minutes"], last["minutes"], "{:.0f} min".format),
        ]),
        ("NEW PLAYERS", [
            _tile("Joined", "first time here", this["joined"], last["joined"], whole),
            _tile("Returned", "within 7 days", this["returned"], last["returned"], share),
            _tile("Left early", "under 5 minutes", this["left_early"], last["left_early"], share, lower_is_better=True),
            _tile("Never got in", "stopped while loading", this["stuck"], last["stuck"], share, lower_is_better=True),
        ]),
        ("REGULARS AND MATCHES", [
            _tile("Regulars", regulars, this["regulars"], last["regulars"], whole),
            _tile("Stay for next map", "of those at the end", this["stay"], last["stay"], share),
            _tile("One-sided maps", "won by 10+ rounds", this["one_sided"], last["one_sided"], share,
                  lower_is_better=True),
            _tile("Admin cover", f"with {BUSY_PLAYERS}+ players on", cover[0], cover[1], share,
                  change="counting from now" if cover[0] is None else None),
        ]),
        *([donate_section(donate)] if donate else []),
    ]


# Discord shows the picture at a little over half its size, so nothing is smaller than 20.
LABEL_FONT, CHANGE_FONT, NOTE_FONT = (24, 600), (21, 700), (20, 600)
CELL = 238  # width of one of four boxes
CELL_PAD = 20
PILL_PAD = 11
TINTS = {BETTER: ("#1c3023", "#86d596"), WORSE: ("#35211f", "#f09a94")}  # behind and in the change line


def change_width(canvas, change, direction, colour):
    width = canvas.draw.textlength(change, font=board_font(*CHANGE_FONT)) / SCALE + (20 if direction else 0)
    return width + (2 * PILL_PAD if colour in TINTS else 0)


def _change(canvas, x, y, change, colour, direction):
    """The line that compares with the week before: a soft pill with an arrow, or plain text without a change."""
    fill = colour
    if colour in TINTS:
        back, fill = TINTS[colour]
        canvas.box(x, y - 16, x + change_width(canvas, change, direction, colour), y + 16, 16, back)
        x += PILL_PAD
    if direction:
        half = 5
        points = [(x, y + half * direction), (x + 13, y + half * direction), (x + 6.5, y - half * direction)]
        canvas.draw.polygon([(px * SCALE, py * SCALE) for px, py in points], fill=fill)
        x += 20
    canvas.text(x, y, change, board_font(*CHANGE_FONT), fill, "lm")


MAX_HEIGHT = WIDTH * 350 // 566  # Discord shows a taller picture smaller, because it is never over 350 pixels high


def week_pages(sections):
    """The sections, split over pictures that Discord shows at full width (see MAX_HEIGHT)."""
    return [sections[:3], sections[3:]]


def render_week(sections):
    """PNG of one page of week_tiles: a panel per section, under the title and the two wide boxes on the first page."""
    side, gap, wide, panel = 24, 12, 100, 198
    top = sections[0][1] if sections[0][0] is None else None
    rest = sections[1:] if top else sections
    first = 70 if top else side
    height = first + (wide + gap if top else 0) + len(rest) * (panel + gap) - gap + (18 if top else side)
    canvas = _Canvas(height)
    label_face, note_face = board_font(*LABEL_FONT), board_font(*NOTE_FONT)

    def panel_box(y, height, columns):
        canvas.box(side, y, WIDTH - side, y + height, 16, BOARD_ROW)
        width = (WIDTH - 2 * side) / columns
        return [side + width * column for column in range(columns)], width

    def divider(x, y0, y1):
        canvas.box(x - 0.5, y0, x + 0.5, y1, 0, BOARD_LINE)

    canvas.box(0, 0, WIDTH, 4, 0, BOARD_GOLD)
    y = first
    if top:
        canvas.text(side, 38, "THIS WEEK", board_font(42), BOARD_TEXT, "lm")
        canvas.text(WIDTH - side, 40, "compared with the week before", board_font(24, 600), BOARD_MUTED, "rm")
        columns, width = panel_box(y, wide, 2)
        for x, (label, value, change, colour, direction, note) in zip(columns, top):
            if x != columns[0]:
                divider(x, y + 16, y + wide - 16)
            right = x + width - CELL_PAD
            canvas.text(x + CELL_PAD, y + 26, label, label_face, BOARD_MUTED, "lm")
            canvas.text(right, y + 26, note, note_face, BOARD_MUTED, "rm")
            canvas.text(x + CELL_PAD, y + 68, value, board_font(42), BOARD_TEXT, "lm")
            _change(canvas, right - change_width(canvas, change, direction, colour), y + 69, change, colour, direction)
        y += wide + gap
    for title, tiles, *detail in rest:
        columns, _ = panel_box(y, panel, len(tiles))
        canvas.box(side + CELL_PAD, y + 16, side + CELL_PAD + 5, y + 36, 2, BOARD_GOLD)
        canvas.text(side + CELL_PAD + 16, y + 27, title, board_font(24), BOARD_TEXT, "lm")
        for line in detail:
            canvas.text(WIDTH - side - CELL_PAD, y + 27, line, note_face, BOARD_MUTED, "rm")
        for x, (label, value, change, colour, direction, note) in zip(columns, tiles):
            if x != columns[0]:
                divider(x, y + 54, y + panel - 18)
            x += CELL_PAD
            canvas.text(x, y + 62, label, label_face, BOARD_MUTED, "lm")
            canvas.text(x, y + 101, value, board_font(50), BOARD_TEXT if value != "Soon" else BOARD_MUTED, "lm")
            canvas.text(x, y + 137, note, note_face, BOARD_MUTED, "lm")
            _change(canvas, x, y + 170, change, colour, direction)
        y += panel + gap
    return canvas.png()


def describe_week(sections):
    """The picture in words, for screen readers."""
    return ("This week. " if sections[0][0] is None else "") + " ".join(
        (f"{title.capitalize()}, " if title else "") + ", ".join(
            f"{label} {value} ({change})" for label, value, change, *_ in tiles) + "."
        for title, tiles, *_ in sections)[:1000]
