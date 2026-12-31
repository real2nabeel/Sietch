"""Pure helpers for the server activity graph and the admin activity table.

No Discord or database access here: the cog feeds in samples and rows, and
these functions decide what is credited and what is drawn.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw, ImageFont

from utils.leaderboard_image import (
    BOARD_BG as BACKGROUND, BOARD_GOLD as GOLD, BOARD_LINE as GRID, BOARD_MUTED as MUTED, BOARD_ROW as SURFACE,
    BOARD_TEXT as TEXT, FONTS, SCALE, WIDTH, _Canvas, board_font,
)

PEAK = "#5f9be6"
OFFLINE = "#d9534f"
RETURNING = "#7d6a33"  # the quieter half of a month's bar
RELEASE = "#6f786d"
RELEASE_GAP = 150  # pixels a release name needs

HOUR, DAY = 3600, 86400


def font(size, bold=False):
    """The scoreboard's font, drawn a little larger because its letters are small."""
    return ImageFont.truetype(str(FONTS / f"rajdhani-{700 if bold else 600}.woff"), round(size * 1.2),
                              layout_engine=ImageFont.Layout.BASIC)


@dataclass(frozen=True)
class Period:
    key: str
    label: str  # shown on the image
    option: str  # shown in the period dropdown
    seconds: int
    bucket: int  # seconds per plotted point
    tick_format: str
    tick_seconds: int = 0  # x-axis label spacing, or…
    tick_months: int = 0  # …every N calendar months

    @property
    def hourly(self):
        """Hour-aligned buckets read the kept-forever hourly table; finer ones read raw samples."""
        return self.bucket % HOUR == 0


PERIODS = {p.key: p for p in (
    Period("24h", "LAST 24 HOURS", "24 hours", DAY, 900, "%H:%M", tick_seconds=3 * HOUR),
    Period("7d", "LAST 7 DAYS", "7 days", 7 * DAY, HOUR, "%a %d", tick_seconds=DAY),
    Period("1m", "LAST MONTH", "1 month", 30 * DAY, 6 * HOUR, "%d %b", tick_seconds=5 * DAY),
    Period("3m", "LAST 3 MONTHS", "3 months", 91 * DAY, DAY, "%d %b", tick_seconds=14 * DAY),
    Period("6m", "LAST 6 MONTHS", "6 months", 182 * DAY, DAY, "%b", tick_months=1),
    Period("1y", "LAST YEAR", "1 year", 365 * DAY, 3 * DAY, "%b %Y", tick_months=2),
    Period("3y", "LAST 3 YEARS", "3 years", 1095 * DAY, 7 * DAY, "%b %Y", tick_months=6),
)}
MAX_KEY = "max"
PERIOD_OPTIONS = [(p.key, p.option) for p in PERIODS.values()] + [(MAX_KEY, "Max (all time)")]


def period_for(key, first_ts, end):
    """A fixed period, or for "max" one spanning everything recorded so far."""
    if key != MAX_KEY:
        return PERIODS[key]
    span = max(DAY, end - first_ts) if first_ts else DAY
    if span <= 2 * DAY:
        bucket = 900
    else:
        bucket = next((b for b in (HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR, DAY, 2 * DAY, 3 * DAY,
                                   7 * DAY, 14 * DAY) if span / b <= 200), 30 * DAY)
    seconds = -(-int(span) // bucket) * bucket
    if span <= 2 * DAY:
        ticks = {"tick_seconds": 3 * HOUR, "tick_format": "%H:%M"}
    elif span <= 10 * DAY:
        ticks = {"tick_seconds": DAY, "tick_format": "%a %d"}
    elif span <= 60 * DAY:
        ticks = {"tick_seconds": 7 * DAY, "tick_format": "%d %b"}
    elif span <= 200 * DAY:
        ticks = {"tick_months": 1, "tick_format": "%b"}
    elif span <= 800 * DAY:
        ticks = {"tick_months": 3, "tick_format": "%b %Y"}
    else:
        ticks = {"tick_months": 12, "tick_format": "%Y"}
    return Period(MAX_KEY, "ALL TIME", "Max (all time)", seconds, bucket, **ticks)


def tick_times(start, end, period, offset_hours):
    """X-axis label moments on whole local hours/days, or on the 1st of every N months."""
    if period.tick_months:
        zone = local_zone(offset_hours)
        moment = datetime.fromtimestamp(start, zone).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        year, month = moment.year, moment.month
        ticks = []
        while True:
            if (month - 1) % period.tick_months == 0:
                ts = datetime(year, month, 1, tzinfo=zone).timestamp()
                if ts >= end:
                    return ticks
                if ts >= start:
                    ticks.append(ts)
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    step = period.tick_seconds
    tick = start - (start + offset_hours * HOUR) % step
    if tick < start:
        tick += step
    ticks = []
    while tick < end:
        ticks.append(tick)
        tick += step
    return ticks


def local_zone(offset_hours):
    return timezone(timedelta(hours=offset_hours))


def zone_label(offset_hours):
    return "UTC" if offset_hours == 0 else f"UTC{offset_hours:+d}"


def day_key(wall_time, offset_hours):
    """The local calendar day a moment belongs to."""
    return datetime.fromtimestamp(wall_time, local_zone(offset_hours)).date()


@dataclass
class AdminTracker:
    """Credit time to admins seen online at two consecutive polls.

    A session is undercounted by at most one poll interval, but time is never
    credited across an outage, a failed query or a gap longer than max_gap.
    """
    max_gap: float
    last_time: float | None = None
    last_online: set = field(default_factory=set)

    def observe(self, online, now):
        if online is None:
            self.last_time, self.last_online = None, set()
            return 0, set()
        online = set(online)
        seconds, credited = 0, set()
        if self.last_time is not None and 0 < now - self.last_time <= self.max_gap:
            seconds = round(now - self.last_time)
            credited = online & self.last_online
        self.last_time, self.last_online = now, online
        return (seconds, credited) if credited else (0, set())


def build_series(rows, period, end, offset_hours):
    """Turn per-bucket DB aggregates into one point per bucket.

    ``rows`` maps bucket index -> {"avg", "peak", "samples"} where samples is the
    number of successful polls. A bucket with rows but no successful poll was an
    outage; a bucket with no rows at all is missing data (bot not running).
    Returns (start_ts, [point or None]) where point is (avg, peak) or "offline".
    """
    offset = offset_hours * 3600
    last = (int(end) + offset) // period.bucket
    first = last - period.seconds // period.bucket + 1
    points = []
    for index in range(first, last + 1):
        row = rows.get(index)
        if row is None:
            points.append(None)
        elif not row["samples"]:
            points.append("offline")
        else:
            points.append((float(row["avg"]), int(row["peak"])))
    return first * period.bucket - offset, points


def summarize(points):
    online = [p for p in points if isinstance(p, tuple)]
    if not online:
        return None
    peak_index = max(range(len(points)), key=lambda i: points[i][1] if isinstance(points[i], tuple) else -1)
    return {
        "peak": points[peak_index][1],
        "peak_index": peak_index,
        "average": sum(p[0] for p in online) / len(online),
    }


def nice_ceiling(value):
    for step in (4, 8, 12, 16, 20, 24, 32, 40, 48, 64):
        if value <= step:
            return step
    return ((int(value) + 15) // 16) * 16


def draw_releases(draw, marks, top, bottom, right):
    """A dashed line per release, named above the graph; ones too close together share a name ("v1.38.0 +2")."""
    face, groups = font(26), []
    drawn = None
    for x, version in marks:
        if drawn is None or x - drawn > 6:
            drawn = x
            for y in range(top, bottom, 16):
                draw.line((x, y, x, min(y + 5, bottom)), fill=RELEASE, width=2)
        if groups and min(x, right - 120) - groups[-1][0] < RELEASE_GAP:  # a late name moves left to stay inside
            groups[-1][1].append(version)
        else:
            groups.append((x, [version]))
    for x, versions in groups:
        name = versions[0] + (f" +{len(versions) - 1}" if len(versions) > 1 else "")
        draw.text((min(x, right - draw.textlength(name, font=face)), top - 8), name, font=face, fill=RELEASE, anchor="ls")


def render_activity_graph(points, start, period, updated_at, offset_hours, server_name="GAME", first_ts=None,
                          releases=()):
    """1800x880 PNG of average and peak human players per bucket.

    ``first_ts`` is the first recorded sample; when it falls inside the period
    the image says when recording started, so an empty left side isn't read as
    an empty server. ``releases`` are (ts, version), drawn as thin lines on spans up to six months.
    """
    zone = local_zone(offset_hours)
    image = Image.new("RGB", (1800, 880), BACKGROUND)
    draw = ImageDraw.Draw(image)
    small, body = font(33), font(36)  # Discord shows this at a third of its size
    draw.rectangle((0, 0, 1800, 7), fill=GOLD)
    draw.text((50, 72), f"{server_name} · SERVER ACTIVITY", font=font(60, True), fill=TEXT, anchor="lm")
    draw.text((1750, 76), period.label.lower(), font=body, fill=MUTED, anchor="rm")

    stats = summarize(points)
    if stats:
        peak_time = datetime.fromtimestamp(start + stats["peak_index"] * period.bucket, zone)
        if period.seconds <= DAY:
            peak_format = "at %H:%M"
        elif period.bucket < DAY:
            peak_format = "%a %d %b, %H:%M"
        elif period.bucket == DAY:
            peak_format = "%d %b %Y"
        elif period.bucket == 7 * DAY:
            peak_format = "week of %d %b %Y"
        else:
            peak_format = "around %d %b %Y"
        # The two numbers name the graph's colours too, so it needs no separate key for them.
        x = 50
        for colour, label, value, note in ((GOLD, "Average", f"{stats['average']:.1f}", "players while online"),
                                           (PEAK, "Peak", f"{stats['peak']}", peak_time.strftime(peak_format))):
            draw.rounded_rectangle((x, 142, x + 26, 168), radius=7, fill=colour)
            for text, face, fill, space in ((label, body, MUTED, 16), (value, font(48, True), TEXT, 14),
                                            (note, small, MUTED, 80)):
                x += 42 if face is body else 0
                draw.text((x, 170), text, font=face, fill=fill, anchor="ls")
                x += draw.textlength(text, font=face) + space

    left, top, right, bottom = 120, 262, 1750, 740
    top_value = nice_ceiling(stats["peak"] if stats else 0)
    for step in range(5):
        value = top_value * step // 4
        y = bottom - (bottom - top) * step / 4
        draw.line((left, y, right, y), fill=GRID, width=2)
        draw.text((left - 20, y), str(value), font=small, fill=MUTED, anchor="rm")

    count = len(points)
    width = (right - left) / count

    def x_of(i):
        return left + (i + 0.5) * width

    def y_of(value):
        return bottom - (bottom - top) * min(value, top_value) / top_value

    end = start + count * period.bucket
    if period.bucket > HOUR:  # over more than ten days, only the bigger releases
        releases = [(ts, version) for ts, version in releases if version.endswith(".0")]
    marks = [] if period.bucket > DAY else [(left + (ts - start) / period.bucket * width, version)
                                            for ts, version in releases if start <= ts < end]
    draw_releases(draw, marks, top, bottom, right)

    # Average as a filled area and peak as a line, both broken at gaps.
    runs, run = [], []
    for i, point in enumerate(points):
        if isinstance(point, tuple):
            run.append(i)
        elif run:
            runs.append(run)
            run = []
    if run:
        runs.append(run)

    def draw_smooth(colour, shape, strength=255):
        """Paste what ``shape(draw, scale)`` draws, made at twice the size so its edges are smooth."""
        mask = Image.new("L", (image.width * 2, image.height * 2), 0)
        shape(ImageDraw.Draw(mask), 2)
        mask = mask.resize(image.size, Image.LANCZOS)
        if isinstance(strength, Image.Image):
            mask = ImageChops.multiply(mask, strength)
        elif strength < 255:
            mask = mask.point(lambda value: value * strength // 255)
        image.paste(Image.new("RGB", image.size, colour), mask=mask)

    def area(pen, scale):
        for run in runs:
            if len(run) == 1:
                corners = [(x_of(run[0]) - width / 2, y_of(points[run[0]][0])), (x_of(run[0]) + width / 2, bottom)]
                pen.rectangle([(x * scale, y * scale) for x, y in corners], fill=255)
                continue
            outline = [(x_of(run[0]), bottom), *((x_of(i), y_of(points[i][0])) for i in run), (x_of(run[-1]), bottom)]
            pen.polygon([(x * scale, y * scale) for x, y in outline], fill=255)

    def line(which, thick):
        def shape(pen, scale):
            for run in runs:
                pen.line([(x_of(i) * scale, y_of(points[i][which]) * scale) for i in run], fill=255,
                         width=thick * scale, joint="curve")
        return shape

    # The area fades towards the bottom.
    fade = Image.new("L", (1, image.height))
    fade.putdata([round(30 + 95 * max(0, min(1, (bottom - y) / (bottom - top)))) for y in range(image.height)])
    draw_smooth(GOLD, area, fade.resize(image.size))
    draw_smooth(PEAK, line(1, 3), 190)
    draw_smooth(GOLD, line(0, 4))
    offline = False
    for i, point in enumerate(points):
        if point == "offline":
            offline = True
            draw.rectangle((left + i * width, bottom - 10, left + (i + 1) * width, bottom), fill=OFFLINE)
    draw.line((left, bottom, right, bottom), fill=RELEASE, width=2)

    for tick in tick_times(start, end, period, offset_hours):
        x = left + (tick - start) / period.bucket * width
        draw.line((x, bottom, x, bottom + 8), fill=RELEASE, width=2)
        label = datetime.fromtimestamp(tick, zone).strftime(period.tick_format)
        half = draw.textlength(label, font=small) / 2
        draw.text((min(x, 1790 - half), bottom + 16), label, font=small, fill=MUTED, anchor="ma")

    if not stats:
        draw.rounded_rectangle((500, 440, 1300, 560), radius=16, fill=SURFACE)
        draw.text((900, 500), "No player data recorded yet.", font=body, fill=TEXT, anchor="mm")

    y, x = 838, 50
    if marks:
        for dash in range(y - 16, y + 16, 11):
            draw.line((x + 4, dash, x + 4, dash + 6), fill=MUTED, width=3)
        draw.text((x + 22, y), "Release", font=small, fill=MUTED, anchor="lm")
        x += 190
    if offline:
        draw.rounded_rectangle((x, y - 7, x + 26, y + 7), radius=4, fill=OFFLINE)
        draw.text((x + 40, y), "Server offline", font=small, fill=MUTED, anchor="lm")
        x += 300
    if first_ts and start < first_ts < end:
        draw.text((x, y), f"Recording since {datetime.fromtimestamp(first_ts, zone):%d %b %Y}",
                  font=small, fill=MUTED, anchor="lm")
    draw.text((1750, y), f"Updated {updated_at.astimezone(zone):%d %b, %H:%M} {zone_label(offset_hours)}",
              font=small, fill=MUTED, anchor="rm")
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def month_key(wall_time, offset_hours):
    """The local calendar month a moment belongs to, as "YYYY-MM"."""
    return datetime.fromtimestamp(wall_time, local_zone(offset_hours)).strftime("%Y-%m")


def shift_month(month, by):
    year, mon = int(month[:4]), int(month[5:7])
    index = year * 12 + mon - 1 + by
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def valid_month(month):
    return (isinstance(month, str) and len(month) == 7 and month[4] == "-"
            and month[:4].isdigit() and month[5:].isdigit() and 1 <= int(month[5:]) <= 12)


def month_readings(first_counts, last_counts, saved, now_month):
    """What to save from one look at the all-seasons ranking.

    ``first_counts`` / ``last_counts``: month -> players whose First / Last
    Login falls in it. ``saved``: month -> {"players", ...} already stored.

    A player's Last Login is overwritten each time they play, so counting it
    gives the number of different players only for the latest month. That
    month is saved on every look; the month before it keeps being looked at
    while its last players' logins move on (time zone slack), and the stored
    count never goes down. Earlier months can't be counted this way and stay
    empty. New players (First Login, never overwritten) are exact for every
    month. Months later than next month are bad dates and are ignored.
    """
    limit = shift_month(now_month, 1)
    first = {m: n for m, n in first_counts.items() if valid_month(m) and m <= limit}
    last = {m: n for m, n in last_counts.items() if valid_month(m) and m <= limit}
    rows = {m: [None, n] for m, n in first.items()}
    if last:
        latest = max(last)
        months = [latest]
        previous = shift_month(latest, -1)
        if (saved.get(previous) or {}).get("players") is not None:
            months.append(previous)
        for month in months:
            rows.setdefault(month, [None, None])[0] = last.get(month, 0)
    return sorted((month, players, new) for month, (players, new) in rows.items())


def format_count(value):
    return "–" if value is None else f"{int(value):,}"


def render_player_months(saved, now_month, limit=6):
    """(PNG, description) of the latest recorded months as bars, newest first; None before any are saved."""
    months = sorted((m for m in saved if valid_month(m)), reverse=True)[:limit]
    if not months:
        return None
    side, first, row_height = 24, 146, 52
    canvas = _Canvas(first + row_height * len(months) + 66)
    canvas.box(0, 0, WIDTH, 4, 0, GOLD)
    canvas.text(side, 48, "PLAYERS PER MONTH", board_font(38), TEXT, "lm")
    label, number = board_font(22, 600), board_font(26)
    canvas.box(side, 80, WIDTH - side, first + row_height * len(months) + 8, 16, SURFACE)
    left, right, columns = 170, 610, ((720, "new"), (854, "returning"), (956, "total"))
    for x, title in columns:
        if title != "total":
            canvas.box(x - canvas.draw.textlength(title, font=label) / SCALE - 20, 107, x - canvas.draw.textlength(
                title, font=label) / SCALE - 8, 119, 3, GOLD if title == "new" else RETURNING)
        canvas.text(x, 113, title, label, MUTED, "rm")
    most = max(max(saved[m].get("players") or 0, saved[m].get("new_players") or 0) for m in months) or 1
    words = []
    for index, month in enumerate(months):
        y = first + row_height * (index + 0.5) - 8
        total, new = saved[month].get("players"), saved[month].get("new_players")
        returning = None if total is None or new is None else max(0, total - new)
        name = datetime(int(month[:4]), int(month[5:]), 1).strftime("%b %Y")
        canvas.text(side + 20, y, name, board_font(24, 600), TEXT, "lm")
        x = left
        for value, colour in ((new, GOLD), (returning, RETURNING)):
            if value:
                length = max(6, (right - left) * value / most)
                canvas.box(x, y - 10, x + length, y + 10, 4, colour)
                x += length + 2
        for (x, title), value in zip(columns, (new, returning, total)):
            if value is not None:
                canvas.text(x, y, f"{value:,}", number, TEXT if title == "total" else MUTED, "rm")
        known = [f"{value:,} {title}" for (_, title), value in zip(columns, (new, returning, total)) if value is not None]
        words.append(f"{name} {', '.join(known)}")
    counted = [m for m in saved if valid_month(m) and saved[m].get("players") is not None]
    notes = []
    if counted and min(counted) > months[-1]:
        since = datetime(int(min(counted)[:4]), int(min(counted)[5:]), 1)
        notes.append(f"Returning players are counted since {since:%B %Y}")
    if months[0] == now_month:
        notes.append(f"{datetime(int(now_month[:4]), int(now_month[5:]), 1):%B} is not over yet")
    canvas.text(side, first + row_height * len(months) + 38, " and ".join(notes), label, MUTED, "lm")
    return canvas.png(), ("Players per month. " + "; ".join(words))[:1000]


def format_player_months(saved, limit=6):
    """(table, footnote) for the latest recorded months, newest first; None before any are saved."""
    months = sorted((m for m in saved if valid_month(m)), reverse=True)[:limit]
    if not months:
        return None
    lines = [f"{'MONTH':<9} {'TOTAL':>7} {'NEW':>7} {'RETURNING':>10}"]
    for month in months:
        row = saved[month]
        label = datetime(int(month[:4]), int(month[5:]), 1).strftime("%b %Y")
        total, new = row.get("players"), row.get("new_players")
        returning = None if total is None or new is None else max(0, total - new)
        lines.append(f"{label:<9} {format_count(total):>7} {format_count(new):>7} {format_count(returning):>10}")
    counted = [m for m in saved if valid_month(m) and saved[m].get("players") is not None]
    since = datetime(int(min(counted)[:4]), int(min(counted)[5:]), 1).strftime("%b %Y") if counted else None
    note = "Total: different players that month (new + returning)" + (f", counted since {since}" if since else "")
    return "\n".join(lines), note + ". New: never played here before."


def format_hours(seconds):
    hours = (seconds or 0) / 3600
    if hours == 0:
        return "0h"
    if hours < 99.95:
        return f"{hours:.1f}h"
    return f"{hours:,.0f}h"


def format_ago(last_seen, now):
    if not last_seen:
        return "—"  # not seen since the bot started recording
    delta = max(0, now - last_seen)
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 86400:
        return f"{int(delta // 3600)}h ago"
    return f"{int(delta // 86400)}d ago"


def short_name(name, limit=20):
    name = " ".join(str(name or "Unknown").split())
    return name if len(name) <= limit else name[:limit - 1] + "…"


def admin_rows(admins, activity, now):
    """Merge current admins (live rank table) with recorded activity.

    ``admins``: dicts with steam_id, nick, online, season_seconds.
    ``activity``: steam_id -> {"week", "month", "last_seen"}.
    Sorted by the last 7 days, then 30 days, then season time.
    """
    rows = []
    for admin in admins:
        record = activity.get(admin["steam_id"], {})
        rows.append({
            "nick": admin["nick"],
            "online": admin["online"],
            "week": int(record.get("week") or 0),
            "month": int(record.get("month") or 0),
            "season": int(admin["season_seconds"] or 0),
            "seen": "online now" if admin["online"] else format_ago(record.get("last_seen"), now),
        })
    rows.sort(key=lambda r: (-r["week"], -r["month"], -r["season"], r["nick"].lower()))
    return rows


def format_admin_table(rows):
    """Fixed-width table for a Discord code block; names last so RTL text cannot break columns."""
    lines = [f"{'7 DAYS':>7} {'30 DAYS':>8} {'SEASON':>7}  {'LAST SEEN':<10}  ADMIN"]
    for row in rows:
        lines.append(f"{format_hours(row['week']):>7} {format_hours(row['month']):>8} "
                     f"{format_hours(row['season']):>7}  {row['seen']:<10}  {short_name(row['nick'])}")
    return "\n".join(lines)
