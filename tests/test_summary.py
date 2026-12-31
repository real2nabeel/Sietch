from datetime import datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from aiohttp import web

from cogs import summary as cog_module
from utils import summary as s

WEAPONS = [{"AK47": 120}, {"Knife": 9}]
NOW = datetime(2026, 12, 31, 12, 0, 0)
OWNER = 42


def row(**changes):
    return {"Player": "STEAM_0:1:5", "Nick": "Test_Player", "Steam ID": "76561197960265739", "IP": "192.0.2.1",
            "Kills": 200, "Deaths": 100, "Headshots": 50, "Assists": 10, "Shots": 1000, "Hits": 250, "MVP": 5,
            "Rounds Won": 40, "Planted": 3, "Defused": 2, "Played Time": 7200, "First Login": "12/01/2026 - 12:00:00",
            "Last Login": "12/29/2026 - 12:00:00", "Online": 0, "Player Level": 4, "Tier Place": 1, "Tier Players": 100,
            "Ranked Rounds": 50, "Tier Min Rounds": 10, **changes}


class TextTests(TestCase):
    def test_facts(self):
        facts = s.build_facts(row(), row(), WEAPONS, {"kills": 100, "deaths": 100, "headshots": 30}, NOW)
        for part in ("kill/death ratio 2.0", "accuracy 25.0%", "First seen: 30 days ago", "Last seen: 2 days ago", "playtime 2 hours",
                     "Legend, place 1 of 100", "headshots 30.0%", "WEAPON_A 120, WEAPON_B 9"):
            self.assertIn(part, facts)

    def test_facts_hold_no_name_or_id(self):
        facts = s.build_facts(row(), row(), WEAPONS, None, NOW)
        for secret in ("Test_Player", "STEAM", "7656119", "192.0.2.1", "AK47", "Knife"):
            self.assertNotIn(secret, facts)

    def test_missing_values(self):
        empty = {k: None for k in row()}
        facts = s.build_facts(empty, {**empty}, [], {"kills": None}, NOW)
        self.assertIn("Unranked", facts)
        self.assertIn("has not played", s.build_facts(row(), None, [], None, NOW))

    def test_ban_ids(self):
        self.assertEqual(s.ban_ids(row()), ["STEAM_0:1:5"])
        self.assertEqual(s.ban_ids(row(Player="ACCOUNT:1")), ["STEAM_0:1:5"])
        self.assertEqual(s.ban_ids(row(Player="ACCOUNT:1", **{"Steam ID": ""})), [])

    def test_record_line(self):
        ban = {"ban_reason": "High ping", "ban_created": 1798000000}
        self.assertEqual(s.record_line([], 0), "No bans on record.")
        self.assertIn("Banned once (High ping, ", s.record_line([ban], 1))
        self.assertIn("Banned 2 times (last: High ping", s.record_line([ban, ban], 3))
        self.assertIn("could not be checked", s.record_line(None, 0))

    def test_name_is_put_in_as_written(self):
        self.assertEqual(s.put_names("PLAYER plays. PLAYER's PLAYERS", r"a\1b", []), r"a\1b plays. a\1b's PLAYERS")


    def test_weapons_are_put_in(self):
        self.assertEqual(s.put_names("PLAYER uses WEAPON_A and weapon B, a weapon a lot like it.", "WEAPON_B", WEAPONS),
                         "WEAPON_B uses AK47 and Knife, a weapon a lot like it.")
        for wrong in ("WEAPON_C", "weapons A and B"):
            with self.assertRaises(s.SummaryError):
                s.put_names(wrong, "x", WEAPONS)


class GeminiTests(IsolatedAsyncioTestCase):
    """Against a stand-in on this computer, with a made-up key."""

    async def asyncSetUp(self):
        self.status, self.reply, self.seen = 200, {}, None

        async def handle(request):
            self.seen = (request.path, request.headers.get("x-goog-api-key"), await request.json())
            return web.json_response(self.reply, status=self.status)

        app = web.Application()
        app.router.add_post("/{tail:.*}", handle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        self.addAsyncCleanup(self.runner.cleanup)

    def answer(self, *parts, finish="STOP"):
        self.reply = {"candidates": [{"finishReason": finish, "content": {"parts": list(parts)}}]}

    async def test_reply(self):
        self.answer({"text": "hm", "thought": True}, {"text": "PLAYER plays\noften."})
        self.assertEqual(await s.ask_gemini("Kills: 1", "fake-key", "some-model", self.url), "PLAYER plays often.")
        path, key, body = self.seen
        self.assertEqual((path, key), ("/some-model:generateContent", "fake-key"))
        self.assertEqual(body["contents"][0]["parts"][0]["text"], "Kills: 1")

    async def test_failures(self):
        async def fails():
            with self.assertRaises(s.SummaryError) as caught:
                await s.ask_gemini("x", "fake-key", "m", self.url)
            self.assertNotIn("fake-key", str(caught.exception))

        await fails()                                   # no candidates
        self.answer({"text": "cut"}, finish="MAX_TOKENS")
        await fails()
        self.status = 429
        await fails()
        self.url = "http://127.0.0.1:1"
        await fails()


class CommandTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.history = SimpleNamespace(
            resolve_player=AsyncMock(return_value=("STEAM_0:1:5", "Test_Player", 0)),
            get_top_weapons=AsyncMock(return_value=WEAPONS),
            search_players=AsyncMock(return_value=["Test_Player"]),
            fetch_one=AsyncMock(side_effect=lambda q, *a: row() if "SELECT *" in q else None))
        self.players = SimpleNamespace(fetch_all=AsyncMock(return_value=[]), fetch_one=AsyncMock(return_value={"n": 0}))
        self.cog = cog_module.Summary(SimpleNamespace(
            db_history=self.history, db_players=self.players, db_live=SimpleNamespace(fetch_one=AsyncMock(return_value=None))))
        for name, value in (("SUMMARY_USER_ID", OWNER), ("GEMINI_API_KEY", "fake-key")):
            p = patch.object(cog_module, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.gemini = AsyncMock(return_value="PLAYER is good with WEAPON_A.")
        p = patch.object(cog_module, "ask_gemini", self.gemini)
        p.start()
        self.addCleanup(p.stop)

    def interaction(self, user_id=OWNER):
        return SimpleNamespace(user=SimpleNamespace(id=user_id), edit_original_response=AsyncMock(),
                               response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), edit_message=AsyncMock()))

    async def run_command(self, i):
        await self.cog.summarize.callback(self.cog, i, "test")

    async def test_others_are_refused(self):
        i = self.interaction(7)
        await self.run_command(i)
        self.assertTrue(i.response.send_message.await_args.kwargs["ephemeral"])
        self.assertEqual(await self.cog.player_choices(i, "te"), [])
        self.history.resolve_player.assert_not_awaited()
        self.history.search_players.assert_not_awaited()
        self.gemini.assert_not_awaited()

    async def test_answer_is_private(self):
        i = self.interaction()
        await self.run_command(i)
        i.response.defer.assert_awaited_once_with(ephemeral=True)
        text = i.edit_original_response.await_args.kwargs["embed"].description
        self.assertIn(r"Test\_Player is good with AK47.", text)
        self.assertIn("No bans on record.", text)

    async def test_lookups_pass_single_values(self):
        await self.cog.bans(["STEAM_0:1:5", "VALVE_0:1:5"])
        await self.cog.reports("ACCOUNT:1", [])
        for call in (self.players.fetch_all.await_args, self.players.fetch_one.await_args):
            query, args = call.args
            self.assertEqual(query.count("%s"), len(args))
            self.assertTrue(all(isinstance(a, str) for a in args))

    async def test_plain_numbers_when_gemini_fails(self):
        self.gemini.side_effect = s.SummaryError("the free Gemini limit is used up for now")
        i = self.interaction()
        await self.run_command(i)
        embed = i.edit_original_response.await_args.kwargs["embed"]
        self.assertIn("200 kills", embed.description)
        self.assertIn("AK47 120", embed.description)
        self.assertIn("limit", embed.footer.text)

    async def test_unknown_and_ambiguous_names(self):
        i = self.interaction()
        self.history.resolve_player.return_value = (None, None, -1)
        await self.run_command(i)
        self.assertIn("No player", i.edit_original_response.await_args.kwargs["content"])
        self.history.resolve_player.return_value = (None, ["Aa", "Ab", "Aa"], 1)
        await self.run_command(i)
        picker = i.edit_original_response.await_args.kwargs["view"].children[0]
        self.assertEqual([o.label for o in picker.options], ["Aa", "Ab"])

        self.history.resolve_player.return_value = ("STEAM_0:1:5", "Ab", 0)
        picker._values = ["1"]
        with patch.object(type(picker), "values", ["1"]):
            await picker.callback(self.interaction(7))
            self.assertEqual(self.history.resolve_player.await_count, 2)
            await picker.callback(i)
        self.history.resolve_player.assert_awaited_with("Ab")

    async def test_off_without_settings(self):
        bot = SimpleNamespace(add_cog=AsyncMock())
        with patch.object(cog_module, "GEMINI_API_KEY", ""):
            await cog_module.setup(bot)
        bot.add_cog.assert_not_awaited()
        await cog_module.setup(bot)
        bot.add_cog.assert_awaited_once()
