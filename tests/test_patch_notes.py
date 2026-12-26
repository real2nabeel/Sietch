import json
from datetime import date
from io import BytesIO
from types import SimpleNamespace
from unittest import TestCase, IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import discord
from discord.http import handle_message_parameters
from PIL import Image

from utils import patch_notes
from utils.leaderboard_image import SCALE

TEXT = """# v1.41.0
date: 2026-12-27

## Weapons
- **AWP:** limit raised from 2 to 3 per team
- Added a gun

## Fixes
- Fixed a thing

## For admins
### Weapons
- Failed pickups: report it
"""


class NotesTests(TestCase):
    def test_notes_are_split_between_players_and_admins(self):
        notes = patch_notes.parse_notes(TEXT)
        self.assertEqual((notes.title, notes.day), ("v1.41.0", date(2026, 12, 27)))
        self.assertEqual([name for name, _ in notes.sections], ["Weapons", "Fixes"])
        self.assertEqual(notes.admin, [("Weapons", ["Failed pickups: report it"])])

    def test_mistakes_are_refused(self):
        for text in ("", "# v1\n## Fixes\n- a", "# v1\ndate: 2026-12-27", "# v1\ndate: 27 December\n## Fixes\n- a",
                     "# v1\ndate: 2026-12-27\n## Fixes", "# v1\ndate: 2026-12-27\n## Fixes\nno dash", "# v1\ndate: 2026-12-27\n## Fixes\n### Sub\n- a",
                     "# v1\ndate: 2026-12-27\n## For admins\n- no section", "# v1\ndate: 2026-12-27\n## Fixes\n- a\n## For admins"):
            with self.assertRaises(ValueError, msg=text):
                patch_notes.parse_notes(text)

    def test_too_long_notes_are_refused(self):
        with self.assertRaises(ValueError):
            patch_notes.build_card(patch_notes.parse_notes(TEXT + "- " + "x" * 4000), admin=True)

    def test_banner_fits_long_titles(self):
        for title in ("v1.41.0", "A very long title that would not fit " * 2):
            image = Image.open(BytesIO(patch_notes.render_banner(title, date(2026, 12, 27), admin=True)))
            self.assertEqual(image.size, (1000 * SCALE, patch_notes.HEIGHT * SCALE))


class PostTests(IsolatedAsyncioTestCase):
    def channel(self, base_view, own_view=None):
        self.payloads = []

        async def upload(**kwargs):
            # Exercise the library's actual multipart serializer.
            with handle_message_parameters(**kwargs) as params:
                self.payloads.append(json.loads(params.multipart[0]["value"]))
            return SimpleNamespace(jump_url="https://discord.com/x")

        async def history(limit):
            for message in self.old:
                yield message

        self.old = []
        overwrites = {discord.Object(id=1): discord.PermissionOverwrite(view_channel=own_view)}
        role = SimpleNamespace(id=1, permissions=discord.Permissions(view_channel=base_view))
        self.target = SimpleNamespace(guild=SimpleNamespace(id=1), overwrites=overwrites, history=history,
                                      send=AsyncMock(side_effect=upload))
        self.client = SimpleNamespace(
            user=SimpleNamespace(id=88), fetch_channel=AsyncMock(return_value=self.target),
            fetch_guild=AsyncMock(return_value=SimpleNamespace(fetch_roles=AsyncMock(return_value=[role]))))

    async def test_player_card(self):
        self.channel(base_view=True)
        await patch_notes.post_card(self.client, 5, patch_notes.parse_notes(TEXT))
        payload = self.payloads[0]
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        texts = [p["content"] for p in payload["components"][0]["components"] if "content" in p]
        self.assertEqual(texts[0], "**[ WEAPONS ]**\n- **AWP:** limit raised from 2 to 3 per team\n- Added a gun")
        self.assertIn("/patch", texts[-1])
        self.assertNotIn("Failed pickups", json.dumps(payload))

    async def test_admin_card_needs_a_private_channel(self):
        notes = patch_notes.parse_notes(TEXT)
        for base, own in ((True, None), (True, True), (False, True)):
            self.channel(base, own)
            with self.assertRaises(ValueError):
                await patch_notes.post_card(self.client, 5, notes, admin=True)
            self.target.send.assert_not_awaited()
        self.channel(True, False)
        await patch_notes.post_card(self.client, 5, notes, admin=True, player_url="https://discord.com/p")
        parts = self.payloads[0]["components"][0]["components"]
        self.assertEqual(parts[1]["content"], "**[ WEAPONS ]**\n- Failed pickups: report it")
        self.assertEqual(parts[2]["components"][0]["url"], "https://discord.com/p")

    async def test_the_same_notes_are_posted_once(self):
        self.channel(base_view=True)
        gallery = SimpleNamespace(items=[SimpleNamespace(description="Patch notes, v1.41.0, 27 December 2026")])
        self.old = [SimpleNamespace(author=self.client.user, jump_url="https://discord.com/old",
                                    components=[SimpleNamespace(children=[gallery])])]
        message = await patch_notes.post_card(self.client, 5, patch_notes.parse_notes(TEXT))
        self.assertEqual(message.jump_url, "https://discord.com/old")
        self.target.send.assert_not_awaited()

    async def test_a_version_marks_the_graph_and_other_notes_do_not(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        with patch.object(patch_notes, "PATCH_NOTES_CHANNEL_ID", 1), \
                patch.object(patch_notes, "ADMIN_PATCH_NOTES_CHANNEL_ID", 2), \
                patch.object(patch_notes.discord, "Client", return_value=client), \
                patch.object(patch_notes, "post_card", AsyncMock()) as post, \
                patch.object(patch_notes, "mark_release", AsyncMock(side_effect=OSError)) as mark:
            await patch_notes.send(patch_notes.parse_notes(TEXT))  # a database that is down stops nothing
            mark.assert_awaited_once_with("v1.41.0")
            self.assertEqual(post.await_count, 2)
            await patch_notes.send(patch_notes.parse_notes(TEXT.replace("# v1.41.0", "# Website update")))
            mark.assert_awaited_once()

    async def test_nothing_is_sent_without_both_channels(self):
        with patch.object(patch_notes, "PATCH_NOTES_CHANNEL_ID", 0), self.assertRaises(ValueError):
            await patch_notes.send(patch_notes.parse_notes(TEXT))
