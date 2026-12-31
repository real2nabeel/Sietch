"""Population boundary, outage, delivery, and role subscription checks."""
import asyncio
import json
from types import SimpleNamespace
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands
from discord.http import handle_message_parameters

from utils.server_monitor import ActivityWindow, human_count
from cogs.server_monitor import ServerMonitor, SERVER_KEY


class PopulationTests(TestCase):
    def test_humans_exclude_bots_and_invalid_counts_are_unknown(self):
        self.assertEqual(human_count(SimpleNamespace(player_count=22, bot_count=7, max_players=32)), 15)
        for info in (None, SimpleNamespace(player_count=15),
                     SimpleNamespace(player_count=14, bot_count=15, max_players=32),
                     SimpleNamespace(player_count=35, bot_count=0, max_players=32)):
            self.assertIsNone(human_count(info))

    def observe(self, window, humans, now, armed=True, last_alert=0):
        return window.observe(humans, now=now, wall_time=10000 + now,
                              armed=armed, last_alert=last_alert)

    def test_exact_fifteen_and_two_minutes(self):
        window = ActivityWindow()
        for now in (0, 30, 60, 90):
            self.assertIsNone(self.observe(window, 15, now))
        self.assertEqual(self.observe(window, 15, 120), "alert")

    def test_drop_resets_sustain(self):
        window = ActivityWindow()
        for humans, now in ((15, 0), (15, 30), (14, 60), (15, 90), (15, 120), (15, 150), (15, 180)):
            self.assertIsNone(self.observe(window, humans, now))
        self.assertEqual(self.observe(window, 15, 210), "alert")

    def test_failed_query_or_long_gap_does_not_count_as_sustain(self):
        for middle in (None, 15):
            window = ActivityWindow()
            self.observe(window, 15, 0)
            self.observe(window, middle, 30)
            self.assertIsNone(self.observe(window, 15, 150))

    def test_rearm_is_strictly_below_four_for_five_minutes(self):
        window = ActivityWindow()
        for now in range(0, 330, 30):
            self.assertIsNone(self.observe(window, 4, now, armed=False))
        for now in range(330, 630, 30):
            self.assertIsNone(self.observe(window, 3, now, armed=False))
        self.assertEqual(self.observe(window, 3, 630, armed=False), "rearm")

    def test_outage_does_not_rearm(self):
        window = ActivityWindow()
        for now in range(0, 360, 30):
            self.assertIsNone(self.observe(window, None, now, armed=False))

    def test_busy_session_never_repeats_and_restart_keeps_cooldown(self):
        window = ActivityWindow()
        for now in range(0, 360, 30):
            self.assertIsNone(self.observe(window, 20, now, armed=False))
        window = ActivityWindow()  # restart: timers reset, DB cooldown retained
        for now in range(0, 150, 30):
            self.assertIsNone(self.observe(window, 15, now, last_alert=10000))

    def test_cooldown_boundary_after_rearm(self):
        window = ActivityWindow()
        for now in (0, 30, 60, 90):
            self.assertIsNone(self.observe(window, 15, now, last_alert=2920))
        self.assertEqual(self.observe(window, 15, 120, last_alert=2920), "alert")


COMMUNITY = {
    "SPECTATOR_BOT_NAMES": {"recorder", "advert bot"}, "SERVER_LABEL": "Main", "JOIN_HINT": "Join from your game console",
    "CONNECT_ADDRESS": "play.example.com:27015", "WEBSITE_URL": "https://example.com",
    "DONATE_URL": "https://example.com/donate", "DONATE_NOTE": "Any donation is appreciated.",
    "LEADERBOARD_URL": "https://example.com/top",
}


class MonitorTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for name, value in COMMUNITY.items():
            patcher = patch(f"cogs.server_monitor.{name}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.db = SimpleNamespace(claim_server_alert=AsyncMock(return_value=True),
                                  set_monitor_message=AsyncMock())
        self.bot = SimpleNamespace(db_bot=self.db, user=SimpleNamespace(id=88))
        self.cog = ServerMonitor(self.bot)

    async def test_claim_precedes_targeted_ping(self):
        role = SimpleNamespace(id=55, mention="<@&55>", mentionable=False, is_default=lambda: False)
        guild = SimpleNamespace(me=Mock(), get_role=Mock(return_value=role))
        channel = SimpleNamespace(guild=guild, send=AsyncMock(), permissions_for=Mock(
            return_value=discord.Permissions.all()))
        self.cog.channel = Mock(return_value=channel)
        self.cog.window.observe = Mock(return_value="alert")
        info = SimpleNamespace(map_name="de_dust2", player_count=22, max_players=32)
        with patch("cogs.server_monitor.GUILD_ID", 100):
            await self.cog.activity({"armed": 1, "last_alert": 0}, info, 15, 120)
            kwargs = channel.send.call_args.kwargs
            self.assertEqual(kwargs["content"], "<@&55>")
            self.assertEqual(kwargs["allowed_mentions"].to_dict()["roles"], [55])
            self.assertEqual(kwargs["allowed_mentions"].to_dict()["parse"], [])
            channel.send.reset_mock()
            self.db.claim_server_alert.return_value = False
            await self.cog.activity({"armed": 1, "last_alert": 0}, info, 15, 120)
            channel.send.assert_not_awaited()

    async def test_enabled_extension_starts_and_unloads_without_network(self):
        async with commands.Bot(command_prefix="!", intents=discord.Intents.none()) as bot:
            bot.db_bot = SimpleNamespace(ensure_server_monitor_schema=AsyncMock(), ensure_leaderboard_schema=AsyncMock(),
                                         ensure_activity_schema=AsyncMock(),
                                         ensure_player_months_schema=AsyncMock())
            with patch("cogs.server_monitor.GUILD_ID", 100), \
                 patch("cogs.server_monitor.DASHBOARD_CHANNEL_ID", 99), \
                 patch("cogs.server_monitor.LEADERBOARD_CHANNEL_ID", 98), \
                 patch("cogs.server_monitor.ACTIVITY_ALERT_CHANNEL_ID", 0):
                cog = ServerMonitor(bot)
                await bot.add_cog(cog)
                bot.db_bot.ensure_server_monitor_schema.assert_awaited_once()
                self.assertTrue(cog.poll.is_running())
                self.assertFalse(hasattr(cog, "view"))
                await bot.remove_cog("ServerMonitor")
                await asyncio.sleep(0)
                self.assertTrue(cog.poll.get_task().cancelled())

    INFO = SimpleNamespace(map_name="de_dust2", player_count=13, bot_count=0, max_players=32)
    ROW = {"dashboard_id": 77}

    def online(self, *names):
        return patch("cogs.server_monitor.a2s.aplayers", AsyncMock(
            return_value=[SimpleNamespace(name=n) for n in names]))

    def dashboard_channel(self, **changes):
        self.payloads = []

        async def upload(**kwargs):
            # Exercise the library's actual multipart serializer.
            with handle_message_parameters(**kwargs) as params:
                self.payloads.append(json.loads(params.multipart[0]["value"]))
            return message

        message = SimpleNamespace(id=77, author=self.bot.user, pinned=True, edit=AsyncMock(side_effect=upload))
        channel = SimpleNamespace(**{"fetch_message": AsyncMock(return_value=message),
                                     "send": AsyncMock(side_effect=upload), **changes})
        self.cog.channel = Mock(return_value=channel)
        return message, channel

    async def test_old_embed_card_is_edited_into_the_new_one(self):
        message, channel = self.dashboard_channel()
        with self.online("recorder", "advert bot", "Falcon"):
            await self.cog.count_spectators()
            await self.cog.update_dashboard(self.ROW, self.INFO, 0)
        message.edit.assert_awaited_once()
        channel.send.assert_not_awaited()
        payload = self.payloads[0]
        self.assertIsNone(payload["content"])
        self.assertEqual(payload["embeds"], [])
        self.assertTrue(payload["flags"] & (1 << 15))
        self.assertEqual([a["filename"] for a in payload["attachments"]], ["server-status.jpg"])
        title, picture, connect, _, donate, _, updated, buttons = payload["components"][0]["components"]
        self.assertEqual(title["content"], "## 🎮 Main Server")
        self.assertEqual(picture["items"][0]["media"]["url"], "attachment://server-status.jpg")
        self.assertEqual(picture["items"][0]["description"], "Online, Dust2, 11 of 32 players")
        self.assertIn("connect play.example.com:27015", connect["content"])
        self.assertIn("Any donation", donate["components"][0]["content"])
        self.assertEqual(donate["accessory"]["url"], "https://example.com/donate")
        self.assertRegex(updated["content"], r"^-# Updated <t:\d+:R>$")
        self.assertEqual([b["url"] for b in buttons["components"]], ["https://example.com"])

    async def test_card_leaves_out_links_that_are_not_set(self):
        self.dashboard_channel()
        with patch("cogs.server_monitor.DONATE_URL", ""), patch("cogs.server_monitor.WEBSITE_URL", ""), self.online():
            await self.cog.update_dashboard(self.ROW, self.INFO, 0)
        card = json.dumps(self.payloads[0]["components"])
        self.assertIn("connect play.example.com:27015", card)
        self.assertNotIn("Donate", card)
        self.assertNotIn("website", card)

    async def test_card_is_only_edited_on_changes_or_when_it_gets_old(self):
        message, _ = self.dashboard_channel()
        with self.online():
            for now, edits in ((0, 1), (60, 1), (540, 1), (600, 2)):
                await self.cog.update_dashboard(self.ROW, self.INFO, now)
                self.assertEqual(message.edit.await_count, edits)
            await self.cog.update_dashboard(self.ROW, SimpleNamespace(**{**vars(self.INFO), "player_count": 14}), 660)
            self.assertEqual(message.edit.await_count, 3)

    async def test_failed_edit_is_tried_again(self):
        message, _ = self.dashboard_channel()
        message.edit.side_effect = RuntimeError("Discord is down")
        with self.online():
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    await self.cog.update_dashboard(self.ROW, self.INFO, 0)
        self.assertEqual(message.edit.await_count, 2)

    async def test_unknown_player_list_keeps_the_last_count(self):
        failing = patch("cogs.server_monitor.a2s.aplayers", AsyncMock(side_effect=TimeoutError))
        with failing:
            await self.cog.count_spectators()
        self.assertEqual(await self.cog.status(self.INFO), ("de_dust2", 11, 32))  # both are expected after a restart
        with self.online("recorder", "Falcon"):
            await self.cog.count_spectators()
        with failing:
            await self.cog.count_spectators()
        self.assertEqual(await self.cog.status(self.INFO), ("de_dust2", 12, 32))
        self.assertEqual(await self.cog.status(None), ("", None, 0))

    async def test_missing_dashboard_is_recreated_and_saved(self):
        response = SimpleNamespace(status=404, reason="Not found")
        _, channel = self.dashboard_channel(
            fetch_message=AsyncMock(side_effect=discord.NotFound(response, "missing")))
        await self.cog.update_dashboard({"dashboard_id": 70}, None, 0)
        channel.send.assert_awaited_once()
        self.assertEqual(self.db.set_monitor_message.call_args.args[1:], (SERVER_KEY, "dashboard_id", 77))

    async def test_old_panel_deleted_and_cleared(self):
        message = SimpleNamespace(author=self.bot.user, delete=AsyncMock())
        self.cog.channel = Mock(return_value=SimpleNamespace(fetch_message=AsyncMock(return_value=message)))
        with patch("cogs.server_monitor.ACTIVITY_ALERT_CHANNEL_ID", 99):
            await self.cog.remove_old_panel({"panel_id": 77})
        message.delete.assert_awaited_once()
        self.assertEqual(self.db.set_monitor_message.call_args.args[-2:], ("panel_id", None))

    def board(self, *boards):
        self.db.get_leaderboard_message = AsyncMock(return_value=None)
        self.db.set_leaderboard_message = AsyncMock()
        self.bot.db_live = SimpleNamespace(get_season_board=AsyncMock(side_effect=boards))
        self.cog.avatars = SimpleNamespace(get=AsyncMock(return_value={}))

    def players(self, count, kills=100):
        return [{"position": i, "name": f"Falcon {i}", "avatar": None, "kills": kills, "deaths": 10, "score": 1600,
                 "place": i, "ranked": 241, "rounds": 60, "min_rounds": 50} for i in range(1, count + 1)]

    async def test_scoreboard_is_posted_once_then_edited_only_on_changes(self):
        first = self.players(15)
        self.board(first, first, self.players(15, kills=101))
        payloads = []

        async def upload(**kwargs):
            # Exercise the library's actual multipart serializer.
            with handle_message_parameters(**kwargs) as params:
                payloads.append(json.loads(params.multipart[0]["value"]))
            return message

        message = SimpleNamespace(id=77, author=self.bot.user, edit=AsyncMock(side_effect=upload))
        channel = SimpleNamespace(fetch_message=AsyncMock(return_value=message), send=AsyncMock(side_effect=upload))
        self.cog.channel = Mock(return_value=channel)
        with patch("cogs.server_monitor.SEASON_NAME", "Season 1"):
            for _ in range(3):
                await self.cog.update_leaderboard()
        channel.send.assert_awaited_once()
        message.edit.assert_awaited_once()
        self.assertEqual(self.db.set_leaderboard_message.call_args.args[-1], 77)
        for payload in payloads:
            self.assertTrue(payload["flags"] & (1 << 15))
            self.assertEqual([a["filename"] for a in payload["attachments"]], ["season-top-3.png", "season-places.png"])
            title, top, places, updated, buttons = payload["components"][0]["components"]
            self.assertEqual(title["content"], "## 🏆 Season 1 · Top 15")
            self.assertEqual(top["items"][0]["media"]["url"], "attachment://season-top-3.png")
            self.assertEqual(places["items"][0]["media"]["url"], "attachment://season-places.png")
            self.assertRegex(updated["content"], r"^-# Updated <t:\d+:R>$")
            self.assertEqual(buttons["components"][0]["label"], "Full leaderboard")

    async def test_scoreboard_with_few_or_no_ranked_players(self):
        self.board(self.players(2), [])
        message = SimpleNamespace(id=77, author=self.bot.user, edit=AsyncMock())
        channel = SimpleNamespace(fetch_message=AsyncMock(return_value=message), send=AsyncMock(return_value=message))
        self.cog.channel = Mock(return_value=channel)
        await self.cog.update_leaderboard()
        self.assertEqual(len(channel.send.call_args.kwargs["files"]), 1)
        await self.cog.update_leaderboard()
        self.assertEqual(message.edit.call_args.kwargs["attachments"], [])

    async def test_scoreboard_moves_out_of_the_dashboard_channel(self):
        self.board(self.players(3))
        self.db.get_leaderboard_message.return_value = {"message_id": 70}
        old = SimpleNamespace(id=70, author=self.bot.user, delete=AsyncMock())
        new = SimpleNamespace(id=77, author=self.bot.user)
        missing = discord.NotFound(SimpleNamespace(status=404, reason="Not found"), "missing")
        channels = {99: SimpleNamespace(fetch_message=AsyncMock(return_value=old)),
                    98: SimpleNamespace(fetch_message=AsyncMock(side_effect=missing), send=AsyncMock(return_value=new))}
        self.cog.channel = channels.get
        with patch("cogs.server_monitor.DASHBOARD_CHANNEL_ID", 99), \
             patch("cogs.server_monitor.LEADERBOARD_CHANNEL_ID", 98):
            await self.cog.update_leaderboard()
        channels[98].send.assert_awaited_once()
        old.delete.assert_awaited_once()
        self.assertEqual(self.db.set_leaderboard_message.call_args.args[-1], 77)

    async def test_offline_card_does_not_show_stale_map_or_count(self):
        self.dashboard_channel()
        self.cog.last_success = 10000
        self.cog.dashboard_state = ("de_dust2", 11, 32)
        await self.cog.update_dashboard(self.ROW, None, 0)
        container = self.payloads[0]["components"][0]
        self.assertNotIn("Dust2", json.dumps(container))
        self.assertEqual(container["components"][1]["items"][0]["description"], "The server can't be reached right now")
        self.assertIn("Last online <t:10000:R>", container["components"][6]["content"])
