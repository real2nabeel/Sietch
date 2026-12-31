from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from cogs.cs import CsLogic


DONATE = "[example.com/donate](https://example.com/donate?from=discord)"


class OnlineTests(IsolatedAsyncioTestCase):
    async def card(self, players, donate=DONATE):
        interaction = SimpleNamespace(response=AsyncMock(), followup=AsyncMock())
        with patch("cogs.cs.a2s.aplayers", AsyncMock(return_value=players)), patch("cogs.cs.DONATE_LINK", donate):
            await CsLogic.online.callback(None, interaction)
        return interaction.followup.send.await_args.kwargs["embed"]

    def assert_donate_link(self, embed):
        self.assertIn(DONATE, [f.value for f in embed.fields if "Support" in f.name][0])

    async def test_player_list_links_to_the_donate_page(self):
        embed = await self.card([SimpleNamespace(name="Asha", score=12, duration=600.0)])
        self.assertIn("Asha", embed.description)
        self.assert_donate_link(embed)

    async def test_empty_server_links_to_the_donate_page(self):
        embed = await self.card([])
        self.assertIn("No players", embed.description)
        self.assert_donate_link(embed)

    async def test_no_donate_field_without_a_donate_page(self):
        embed = await self.card([], donate="")
        self.assertFalse([f for f in embed.fields if "Support" in f.name])
