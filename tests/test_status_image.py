from io import BytesIO
from unittest import TestCase

from PIL import Image

from utils.leaderboard_image import SCALE
from utils.status_image import HEIGHT, map_title, render_status


class StatusImageTests(TestCase):
    def test_map_names(self):
        for name, title in (("de_dust2", "Dust2"), ("de_dust2_winter16_arabian", "Winter Dust2"),
                            ("cs_office", "Office"), ("fy_iceworld", "Iceworld"), ("", "Unknown")):
            self.assertEqual(map_title(name), title)

    def test_pictures_are_valid_and_small(self):
        for state in (("de_dust2", 0, 32), ("de_dust2_winter16_arabian", 32, 32), ("cs_office", 3, 0), ("", None, 0)):
            data = render_status(*state)
            self.assertLess(len(data), 1024 * 1024)
            image = Image.open(BytesIO(data))
            self.assertEqual((image.format, image.size), ("JPEG", (1000 * SCALE, HEIGHT * SCALE)))

    def test_slot_bar_follows_the_player_count(self):
        image = Image.open(BytesIO(render_status("de_dust2", 16, 32)))
        first, last = (image.getpixel((x * SCALE, 288 * SCALE)) for x in (48, 950))
        self.assertGreater(first[0], 190)
        self.assertLess(last[0], 90)
