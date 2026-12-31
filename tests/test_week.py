"""The "This week" picture, the numbers out of the server's logs, admin cover and the GameTracker rank."""
from datetime import date, timedelta
from io import BytesIO
import json
import os
import tempfile
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image
from discord.http import handle_message_parameters

from cogs.server_monitor import SERVER_KEY, ServerMonitor
from utils.activity import DAY, HOUR
from utils.leaderboard_image import BOARD_MUTED, SCALE, _Canvas, board_font
from utils.week import (
    CELL, CELL_PAD, LABEL_FONT, MAX_HEIGHT, NOTE_FONT, busy_weeks, change_width, clock, cover_weeks, donate_weeks, log_weeks, ordinal, parse_gametracker, player_weeks, render_week, week_pages, week_tiles,
)

NOW = 1_798_329_600  # 27 December 2026, 00:00 UTC
TODAY = date(2026, 12, 27)
PAGE = ("<div>Game Server Rank:&nbsp;</div>".replace("&nbsp;", " ") + "<b>1,478<sup>th</sup></b>\n (89<sup>th</sup> Percentile)"
        "<p>Highest (past month): <i>458th</i> &nbsp; Lowest (past month):\n 1,544th</p>").replace("<sup>th</sup>", "th")


def logged(age, **changes):
    values = {"players": 200, "seconds": 600_000, "joined": 20, "left_early": 8, "returned": 5, "tried": 25, "stuck": 5,
              "map_end": 100, "map_stay": 95, "maps": 8, "one_sided": 2, "regulars": 190, "new_regulars": 30}
    return TODAY - timedelta(days=age), {**values, **changes}


class NumberTests(TestCase):
    def test_weeks_compare_average_and_evening(self):
        rows = [{"hour_ts": NOW - (h + 1) * HOUR, "samples": 60, "humans_sum": 60 * (28 if h < 24 else 4)}
                for h in range(14 * 24)]
        rows.append({"hour_ts": NOW - 2 * HOUR, "samples": 0, "humans_sum": 0})  # an outage changes nothing
        this, last = player_weeks(rows, NOW, 3)
        self.assertAlmostEqual(this["average"], (28 + 6 * 4) / 7)
        self.assertAlmostEqual(this["evening"], (28 + 6 * 4) / 7)
        self.assertEqual(last["average"], 4)
        self.assertEqual(player_weeks([], NOW, 3)[0], {"average": None, "evening": None})

    def test_busy_hours_run_past_midnight(self):
        buckets, noon = {}, (NOW + 3 * HOUR - DAY // 2) // DAY * 96 + 48  # the day going on now
        for day in range(1, 15):
            first = noon - day * 96
            buckets.update({first + i: 3 for i in range(96)})
            buckets[first + 4] = 12  # 13:00, a short peak
            buckets.update({first + i: 20 for i in range(32 if day > 7 else 24, 60)})  # from 20:00, this week from 18:00
            buckets[first + 40] = 8  # a short dip at 22:00
        this, last = busy_weeks(buckets, NOW, 3)
        self.assertEqual([clock(m) for m in (*this, *last)], ["18:00", "03:00", "20:00", "03:00"])
        for i in range(96):
            buckets[noon - 96 + i] = 0
        self.assertIsNone(busy_weeks(buckets, NOW, 3)[0])

    def test_numbers_from_the_logs(self):
        numbers = dict(logged(age) for age in range(8, 22))
        numbers.update(logged(age, players=210, joined=10, stuck=0, regulars=198, returned=None) for age in range(1, 8))
        this, last = log_weeks(numbers, TODAY)
        self.assertEqual((this["players"], this["joined"], this["left_early"], this["stuck"]), (210, 70, 0.8, 0))
        self.assertEqual((this["regulars"], last["regulars"], this["maps"], this["one_sided"]), (198, 190, 56, 0.25))
        self.assertEqual((this["returned"], last["returned"]), (0.25, 0.25))  # about those new in the week before
        self.assertEqual((last["minutes"], last["stay"]), (50, 0.95))

    def test_numbers_from_the_logs_need_every_day_and_get_old(self):
        numbers = dict(logged(age) for age in range(1, 15))
        self.assertIsNone(log_weeks(numbers, TODAY)[1]["returned"])
        del numbers[TODAY - timedelta(days=3)]
        this, last = log_weeks(numbers, TODAY)
        self.assertIsNone(this["players"])
        self.assertEqual(last["players"], 200)
        self.assertIsNone(log_weeks(numbers, TODAY + timedelta(days=5))[1]["players"])
        self.assertIsNone(log_weeks({}, TODAY)[0]["regulars"])

    def test_admin_cover(self):
        rows = [{"hour_ts": NOW - HOUR, "polls": 1200, "covered": 900},
                {"hour_ts": NOW - 8 * DAY, "polls": 1000, "covered": 0}]
        self.assertEqual(cover_weeks(rows, NOW), [0.75, 0])
        self.assertEqual(cover_weeks([{**rows[0], "polls": 2, "covered": 2}], NOW), [None, None])  # just started
        self.assertEqual(cover_weeks([], NOW), [None, None])

    def test_gametracker_page(self):
        self.assertEqual(parse_gametracker(PAGE), (1478, 458, 1544))
        self.assertIsNone(parse_gametracker("<html>Just a moment...</html>"))
        self.assertEqual([ordinal(n) for n in (1, 2, 3, 11, 112, 478, 1021)],
                         ["1st", "2nd", "3rd", "11th", "112th", "478th", "1,021st"])


class CardTests(TestCase):
    PLAYERS = [{"average": 8.3, "evening": 18.0}, {"average": 7.6, "evening": 20.0}]
    BUSY = [(1145, 1640), (1245, 1645)]

    def tiles(self, *args):
        return {t[0]: t[1:] for _, tiles, *_ in week_tiles(*args) for t in tiles}

    def logs(self):
        numbers = dict(logged(age) for age in range(8, 22))
        numbers.update(logged(age, left_early=9, stuck=4) for age in range(1, 8))
        return log_weeks(numbers, TODAY)

    def test_arrows_and_colours(self):
        tiles = self.tiles(self.PLAYERS, self.logs(), [None, None], self.BUSY, {"rank": 478, "best": 458, "before": 500})
        self.assertEqual(tiles["Average"][:4], ("8.3", "from 7.6", "#58c26b", 1))
        self.assertEqual(tiles["Evening average"][2:4], ("#e0605a", -1))
        self.assertEqual(tiles["Regulars"][1::3], ("same as before", "8+ days a month, 30 new"))
        self.assertEqual(tiles["Admin cover"][:2], ("Soon", "counting from now"))
        self.assertEqual(tiles["Never got in"][:4], ("16%", "from 20%", "#58c26b", -1))  # fewer is better
        self.assertEqual(tiles["Left early"][2:4], ("#e0605a", 1))
        self.assertEqual(tiles["GameTracker rank"][:4], ("478th", "from 500th", "#58c26b", -1))
        self.assertEqual(tiles["Busy hours"][:3], ("19:05 to 03:20", "was 20:45 to 03:25", "#58c26b"))

    def visits(self, times=1):
        def row(age, what, size, came, n, people):
            return {"day": TODAY - timedelta(days=age), "what": what, "size": size, "came": came,
                    "times": n * times, "people": people * times}
        return [row(0, "open", "", "game", 5, 4), row(6, "open", "", "discord", 3, 3), row(1, "click", "5", "game", 2, 1),
                row(2, "click", "any", "website", 1, 1), row(7, "open", "", "website", 9, 9), row(7, "click", "1", "game", 1, 1)]

    def test_donate_page(self):
        args = self.PLAYERS, self.logs(), [0.5, 0.4], self.BUSY, None
        self.assertNotIn("Page opened", self.tiles(*args))
        tiles = self.tiles(*args, donate_weeks(self.visits(), TODAY))
        self.assertEqual(tiles["Page opened"], ("8", "first week", BOARD_MUTED, 0, "by 7 visitors"))
        self.assertEqual([tiles[name][0] for name in ("€1", "€5", "€20", "Own amount")], ["0", "2", "0", "1"])
        older = [{**self.visits()[0], "day": TODAY - timedelta(days=13)}]
        tiles = self.tiles(*args, donate_weeks(self.visits() + older, TODAY))
        self.assertEqual(tiles["Page opened"][:2], ("8", "from 14"))
        self.assertEqual([tiles[name][1] for name in ("€1", "€5", "€20")], ["from 1", "from 0", "same as before"])
        self.assertEqual(self.tiles(*args, donate_weeks([], TODAY))["Page opened"][0], "0")
        self.assertEqual(week_tiles(*args, donate_weeks(self.visits(), TODAY))[-1][2],
                         "4 from the game,  3 from Discord")

    def test_picture_with_and_without_numbers(self):
        nothing = [{"average": None, "evening": None}] * 2, log_weeks({}, TODAY), [None, None], [None, None], None
        full = self.PLAYERS, self.logs(), [0.5, 0.4], self.BUSY, None
        for args, last in ((full, 1), (nothing, 1), ((*full, donate_weeks(self.visits(), TODAY)), 2)):
            pages = week_pages(week_tiles(*args))
            self.assertEqual([len(page) for page in pages], [3, last])
            for page in pages:
                with Image.open(BytesIO(render_week(page))) as picture:
                    self.assertEqual(picture.width, 2000)
                    self.assertLessEqual(picture.height, MAX_HEIGHT * SCALE)

    def test_texts_fit_their_boxes(self):
        canvas = _Canvas(10)
        for args in ((self.PLAYERS, self.logs(), [0.5, 0.4], self.BUSY, None),
                     (self.PLAYERS, log_weeks({}, TODAY), [None, None], [None, None], None, donate_weeks([], TODAY)),
                     (self.PLAYERS, self.logs(), [0.5, 0.4], self.BUSY, None, donate_weeks(self.visits(321), TODAY))):
            def length(text, face):
                return canvas.draw.textlength(text, font=board_font(*face)) / SCALE
            (_, wide), *sections = week_tiles(*args)
            for title, tiles, *detail in sections:
                for line in detail:
                    self.assertLess(length(title, (24, 700)) + length(line, NOTE_FONT), 4 * CELL - 100, line)
                for label, _, change, colour, direction, note in tiles:
                    for text, size in ((label, length(label, LABEL_FONT)), (note, length(note, NOTE_FONT)),
                                       (change, change_width(canvas, change, direction, colour))):
                        self.assertLessEqual(size, 4 * CELL / len(tiles) - CELL_PAD - 8, text)
            for label, value, change, colour, direction, note in wide:
                self.assertLess(length(value, (42, 700)) + change_width(canvas, change, direction, colour),
                                2 * CELL - 2 * CELL_PAD, label)


class CogTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = AsyncMock()
        self.db.get_gametracker_ranks.return_value = {}
        self.db.get_player_months.return_value = {"2026-12": {"players": 9, "new_players": 5}}
        self.db.get_monitor_message_id.return_value = None
        self.cog = ServerMonitor(SimpleNamespace(db_bot=self.db, db_history=AsyncMock(), db_live=AsyncMock(),
                                                 user=SimpleNamespace(id=88)))
        self.cog.spectators = 2  # a recorder and an advert bot

    async def test_cover_counts_only_busy_polls(self):
        self.cog.bot.db_live.get_admins.return_value = [{"steam_id": "a", "nick": "A", "online": True}]
        for players, calls in ((11, 0), (12, 1)):  # the recorder and the advert bot are in the count
            info = SimpleNamespace(player_count=players, bot_count=0, max_players=32)
            await self.cog.record_admins(info, 1000, 0)
            self.assertEqual(self.db.add_admin_cover.await_count, calls)
        self.db.add_admin_cover.assert_awaited_with(SERVER_KEY, 1000, True)

    async def test_gametracker_is_read_once_an_hour(self):
        response = AsyncMock(raise_for_status=Mock(), text=AsyncMock(return_value=PAGE))
        session = Mock(get=Mock(return_value=AsyncMock(__aenter__=AsyncMock(return_value=response))))
        with patch("cogs.server_monitor.aiohttp.ClientSession",
                   return_value=AsyncMock(__aenter__=AsyncMock(return_value=session))):
            await self.cog.record_gametracker(NOW, 0)
            self.db.save_gametracker_rank.assert_awaited_once_with(SERVER_KEY, NOW, 1478, 458, 1544)
            await self.cog.record_gametracker(NOW, 60)
            session.get.assert_called_once()
            await self.cog.record_gametracker(NOW + 4000, 4000)
            self.assertEqual(self.db.save_gametracker_rank.await_count, 2)
            response.text.return_value = "nothing here"
            with self.assertRaises(ValueError):
                await self.cog.record_gametracker(NOW, 8000)

    async def test_rank_is_dropped_when_old(self):
        def day(age, rank):
            return NOW - int(age * DAY), {"rank": rank, "best": 458}
        self.db.get_gametracker_ranks.return_value = dict([day(0, 478), day(6.9, 490), day(7.1, 500), day(7.5, 510)])
        self.assertEqual((await self.cog.gametracker_rank(NOW))["before"], 500)
        self.db.get_gametracker_ranks.return_value = dict([day(0, 478), day(9, 500)])
        self.assertIsNone((await self.cog.gametracker_rank(NOW))["before"])
        self.db.get_gametracker_ranks.return_value = dict([day(4, 478)])
        self.assertIsNone(await self.cog.gametracker_rank(NOW))

    async def test_numbers_from_the_logs_are_saved_once_an_hour(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "server-days.json")
            with patch("cogs.server_monitor.SERVER_DAYS_FILE", path):
                await self.cog.record_server_days(0)
                self.db.save_server_days.assert_not_awaited()  # the job has not run yet
                with open(path, "w", encoding="utf-8") as file:
                    json.dump({"2026-12-26": {"players": 221}}, file)
                await self.cog.record_server_days(60)
                self.db.save_server_days.assert_not_awaited()
                await self.cog.record_server_days(3600)
        self.db.save_server_days.assert_awaited_once_with(SERVER_KEY, {"2026-12-26": {"players": 221}})

    async def test_message_has_all_pictures_and_survives_missing_numbers(self):
        payloads = []

        async def send(**kwargs):
            with handle_message_parameters(**kwargs) as params:
                payloads.append(json.loads(params.multipart[0]["value"]))
            return SimpleNamespace(id=66, author=self.cog.bot.user)

        self.cog.staff_channel = Mock(return_value=SimpleNamespace(send=send))
        self.cog.activity_png = AsyncMock(return_value=(b"png", SimpleNamespace(label="LAST 24 HOURS")))
        for method, empty in (("get_hourly_totals", []), ("get_admin_cover", []), ("get_server_days", {}),
                              ("get_activity_buckets", {})):
            getattr(self.db, method).return_value = empty
        self.cog.bot.db_live.get_donate_counts.side_effect = RuntimeError("no such table")  # the card comes without it
        with patch("cogs.server_monitor.time.time", return_value=NOW):
            await self.cog.post_activity_graph()
        self.assertEqual({a["filename"] for a in payloads[0]["attachments"]}, {"server-week-1.png", "server-week-2.png", "server-activity.png",
                                                                                  "server-months.png"})
        week, more, graph, _, months = payloads[0]["components"][0]["components"]
        self.assertEqual(week["items"][0]["media"]["url"], "attachment://server-week-1.png")
        self.assertEqual(more["items"][0]["media"]["url"], "attachment://server-week-2.png")
        self.assertEqual(graph["items"][0]["media"]["url"], "attachment://server-activity.png")
        self.assertEqual(months["items"][0]["media"]["url"], "attachment://server-months.png")
        self.cog.week_cards = []
        self.cog.message_ids.clear()
        self.db.get_hourly_totals.side_effect = RuntimeError("database down")
        with self.assertLogs("cogs.server_monitor", "ERROR"):
            await self.cog.post_activity_graph()
        self.assertEqual([a["filename"] for a in payloads[1]["attachments"]],
                         ["server-activity.png", "server-months.png"])
