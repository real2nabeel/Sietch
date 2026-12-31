"""The community's settings: the shipped example, what is required, and what blank values leave out."""
import importlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import clips.settings as clip_settings
from utils import constants
from utils.status_image import MAPS, map_picture

EXAMPLE = Path(__file__).parent.parent / "examples" / "arabian-servers" / "community.env"


class SettingsTests(unittest.TestCase):
    def load(self, values):
        """utils.constants as it reads with only these variables set."""
        with patch.dict(os.environ, values, clear=True), patch("dotenv.load_dotenv"):
            return dict(vars(importlib.reload(constants)))

    def tearDown(self):
        importlib.reload(constants)

    def test_example_community(self):
        c = self.load(clip_settings.read_env(EXAMPLE))
        self.assertEqual(c["COMMUNITY_NAME"], "Arabian Servers")
        self.assertEqual(c["SERVER_ADDRESS"], ("151.80.47.182", 27015))
        self.assertEqual(c["CONNECT_ADDRESS"], "cs.arabian-servers.com:27015")
        self.assertEqual(c["SPECTATOR_BOT_NAMES"], {"arabian-servers.com", "commands /skins /sp /stats"})
        self.assertEqual(c["DONATE_LINK"], "Any amount helps keep it online, even €1.\n"
                         "[arabian-servers.com/donate](https://arabian-servers.com/donate?from=discord)")
        self.assertEqual(c["DB_CONFIG_BOT"]["db"], "arabianbot")
        self.assertIn("Arabian Servers · Dust2 since 2013\nJoin us", c["CLIPS_CAPTION"])

    def test_only_a_name_and_an_address(self):
        c = self.load({"COMMUNITY_NAME": "Example", "SERVER_IP": "192.0.2.1"})
        self.assertEqual(c["SERVER_LABEL"], "Example")
        self.assertEqual(c["CONNECT_ADDRESS"], "192.0.2.1:27015")
        self.assertEqual((c["DONATE_LINK"], c["WEBSITE_URL"], c["LEADERBOARD_URL"]), ("", "", ""))
        self.assertEqual(c["SPECTATOR_BOT_NAMES"], set())
        self.assertNotIn("Arabian", repr(c["CLIPS_CAPTION"]))

    def test_missing_settings_are_named(self):
        with patch.dict(os.environ, {"DISCORD_TOKEN": "x", "COMMUNITY_NAME": " ", "SERVER_IP": "192.0.2.1"}, clear=True):
            self.assertEqual(constants.missing_settings(), ["COMMUNITY_NAME", "DB_NAME_BOT"])

    def test_clip_job_reads_the_bots_env_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, ".env")
            path.write_text("# a comment\nCOMMUNITY_NAME=Example\nCLIPS_HASHTAGS='#one #two'\n", encoding="utf8")
            env = clip_settings.read_env(path)
        with patch.object(clip_settings, "_ENV", env), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(clip_settings.setting("COMMUNITY_NAME"), "Example")
            self.assertEqual(clip_settings.setting("CLIPS_HASHTAGS"), "#one #two")
            os.environ["COMMUNITY_NAME"] = "From the environment"
            self.assertEqual(clip_settings.setting("COMMUNITY_NAME"), "From the environment")

    def test_map_pictures(self):
        self.assertEqual(map_picture("de_dust2"), MAPS / "dust2.jpg")
        self.assertEqual(map_picture("de_dust2_winter16"), MAPS / "winter-dust2.jpg")
        self.assertEqual(map_picture("de_inferno"), MAPS / "dust2.jpg")
        self.assertEqual(map_picture("../fonts/x"), MAPS / "dust2.jpg")
        with tempfile.TemporaryDirectory() as folder, patch("utils.status_image.MAPS", Path(folder)):
            Path(folder, "de_inferno.jpg").touch()
            self.assertEqual(map_picture("de_inferno"), Path(folder, "de_inferno.jpg"))


if __name__ == "__main__":
    unittest.main()
