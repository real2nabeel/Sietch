"""/summarize <player>: a player's record as one short paragraph, for one Discord user only (SUMMARY_USER_ID).

The numbers come from the rank databases and are written up by Gemini (utils/summary.py). Replies are only visible to
that user. Without SUMMARY_USER_ID and GEMINI_API_KEY the command does not exist.
"""

import logging
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands

from utils.constants import DB_NAME_BANS, GEMINI_API_KEY, GEMINI_MODEL, SUMMARY_USER_ID
from utils.embeds import make_embed
from utils.summary import SummaryError, ask_gemini, ban_ids, build_facts, put_names, record_line

logger = logging.getLogger(__name__)


def marks(values):
    """One %s per value: a list cannot be a query value itself."""
    return ", ".join(["%s"] * len(values))


class PickPlayer(discord.ui.Select):
    """Shown when several players fit the name."""

    def __init__(self, cog, names):
        super().__init__(placeholder="Which player?",
                         options=[discord.SelectOption(label=n[:100], value=str(i)) for i, n in enumerate(names)])
        self.cog, self.names = cog, names

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != SUMMARY_USER_ID:
            return
        await interaction.response.edit_message(content="Writing the summary…", view=None)
        await self.cog.answer(interaction, self.names[int(self.values[0])])


class Summary(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="summarize", description="Short summary of a player")
    @app_commands.describe(player="Nickname, or something close to it")
    @app_commands.default_permissions(manage_guild=True)   # hides it from members; the ID check below decides
    async def summarize(self, interaction: discord.Interaction, player: str):
        if interaction.user.id != SUMMARY_USER_ID:
            await interaction.response.send_message("You are not allowed to do this.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await self.answer(interaction, player)

    @summarize.autocomplete("player")
    async def player_choices(self, interaction: discord.Interaction, current: str):
        if interaction.user.id != SUMMARY_USER_ID:
            return []
        try:
            names = await self.bot.db_history.search_players(current)
        except Exception:
            return []
        return [app_commands.Choice(name=n[:100], value=n[:100]) for n in names]

    async def answer(self, interaction, name):
        key, found, mode = await self.bot.db_history.resolve_player(name)
        if mode == 1:
            view = discord.ui.View(timeout=300)
            view.add_item(PickPlayer(self, list(dict.fromkeys(n for n in found if n and n.strip()))))
            await interaction.edit_original_response(content="Several players fit that name:", view=view)
            return
        embed = await self.build(key, found) if mode == 0 else None
        if embed is None:
            await interaction.edit_original_response(content="No player with a name like that.", view=None)
            return
        await interaction.edit_original_response(content=None, embed=embed, view=None)

    async def build(self, key, nick):
        career = await self.bot.db_history.fetch_one("SELECT * FROM rank_system WHERE `Player` = %s LIMIT 1", (key,))
        if not career:
            return None
        season = await self.bot.db_live.fetch_one("SELECT * FROM rank_system WHERE `Player` = %s LIMIT 1", (key,))
        weapons = await self.bot.db_history.get_top_weapons(key, limit=3)
        average = await self.bot.db_history.fetch_one(
            "SELECT SUM(`Kills`) AS kills, SUM(`Deaths`) AS deaths, SUM(`Headshots`) AS headshots "
            "FROM rank_system WHERE `Played Time` >= 36000")
        ids = ban_ids(career)
        record = record_line(await self.bans(ids), await self.reports(key, ids))

        name = discord.utils.escape_markdown(nick)
        facts = build_facts(career, season, weapons, average, datetime.now())
        try:
            text = put_names(await ask_gemini(facts, GEMINI_API_KEY, GEMINI_MODEL), name, weapons)
            footer = "Written by AI from the rank database"
        except SummaryError as e:
            logger.warning("/summarize: %s", e)
            text, footer = put_names(facts, name, weapons), f"Plain numbers: {e}"
        embed = make_embed(section="Player summary", title=name[:256],
                           description=f"{text}\n\n{discord.utils.escape_markdown(record)}")
        embed.set_footer(text=footer)
        return embed

    async def bans(self, ids):
        """Newest first, or None when they could not be read."""
        if not ids:
            return None
        try:
            return await self.bot.db_players.fetch_all(
                f"SELECT ban_reason, ban_created FROM `{DB_NAME_BANS}`.amx_bans WHERE player_id IN ({marks(ids)}) "
                "ORDER BY ban_created DESC", tuple(ids))
        except Exception as e:
            logger.warning("/summarize: bans not read (%s)", type(e).__name__)
            return None

    async def reports(self, key, ids):
        ids = ids or [key]
        try:
            row = await self.bot.db_players.fetch_one(
                "SELECT COUNT(*) AS n FROM call_reports WHERE status <> 'false' "
                f"AND (target_key = %s OR target_auth IN ({marks(ids)}))", (key, *ids))
            return row["n"]
        except Exception as e:
            logger.warning("/summarize: reports not read (%s)", type(e).__name__)
            return 0


async def setup(bot):
    if SUMMARY_USER_ID and GEMINI_API_KEY:
        await bot.add_cog(Summary(bot))
