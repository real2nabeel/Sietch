from io import BytesIO
from types import SimpleNamespace
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import discord
from PIL import Image, ImageDraw

from cogs.server_management import ServerManagement
from utils.leaderboard_image import SCALE, fit_name, render_places, render_podium
from utils.server_management import member_profile


class ImageTests(TestCase):
    def rows(self, count, name="لاعب عربي " + "Long name " * 20):
        return [{"position": i, "name": name, "avatar": "a", "kills": 11566 - i, "deaths": 5019, "score": 1627 - i,
                 "place": i, "ranked": 241, "rounds": 60, "min_rounds": 50} for i in range(1, count + 1)]

    def test_pictures_are_valid_bounded_pngs_for_any_number_of_players(self):
        for render, count, height in ((render_podium, 1, 402), (render_podium, 2, 402), (render_podium, 3, 402),
                                      (render_places, 1, 97), (render_places, 12, 614)):
            data = render(self.rows(count), {"a": b"not a picture"})
            self.assertLess(len(data), 4 * 1024 * 1024)
            image = Image.open(BytesIO(data))
            self.assertEqual(image.size, (1000 * SCALE, height * SCALE))
            image.verify()

    def test_steam_picture_is_drawn(self):
        picture = BytesIO()
        Image.new("RGB", (184, 184), (255, 0, 0)).save(picture, format="JPEG")
        board = Image.open(BytesIO(render_podium(self.rows(1), {"a": picture.getvalue()})))
        red, green, _ = board.getpixel((500 * SCALE, 100 * SCALE))
        self.assertGreater(red, 240)
        self.assertLess(green, 20)

    def test_long_name_is_fitted_to_its_column(self):
        draw = ImageDraw.Draw(Image.new("RGB", (400, 100)))
        name, face = fit_name(draw, "Long name " * 40, 29, 300)
        self.assertLessEqual(draw.textlength(name, font=face), 300 * SCALE)
        self.assertTrue(name.endswith("..."))
        name, face = fit_name(draw, "لاعب عربي " * 40, 29, 300)
        self.assertLessEqual(draw.textlength(name, font=face), 300 * SCALE)

    def test_full_width_signs_and_empty_names_can_be_drawn(self):
        draw = ImageDraw.Draw(Image.new("RGB", (400, 100)))
        self.assertEqual(fit_name(draw, "`KeN\uff03", 29, 300)[0], "`KeN#")
        self.assertEqual(fit_name(draw, "\u200b ", 29, 300)[0], "Unknown")

    def test_departed_member_keeps_a_named_profile_link(self):
        link = member_profile(SimpleNamespace(id=123, display_name="Nabeel"))
        self.assertEqual(link, "[Nabeel](https://discord.com/users/123)")


class RoleLogTests(IsolatedAsyncioTestCase):
    async def test_position_only_update_is_silent_but_permissions_still_log(self):
        cog = ServerManagement(SimpleNamespace())
        cog.send_log = AsyncMock()
        common = dict(id=1, name="Member", colour=discord.Colour.default(),
                      hoist=False, mentionable=False, guild=SimpleNamespace(id=100))
        before = SimpleNamespace(**common, position=10, permissions=discord.Permissions.none())
        after = SimpleNamespace(**common, position=11, permissions=discord.Permissions.none())
        await cog.on_guild_role_update(before, after)
        cog.send_log.assert_not_awaited()
        after.permissions = discord.Permissions(manage_messages=True)
        await cog.on_guild_role_update(before, after)
        cog.send_log.assert_awaited_once()
