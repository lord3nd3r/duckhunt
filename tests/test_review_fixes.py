"""Regressions for the 2026-11-29 review fixes. Offline only."""

import json
import logging
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.db import FuturesTimeoutError
from src.duckhuntbot import DuckHuntBot
from src.game import DuckGame
from src.levels import LevelManager

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class TestAdminDefaults(unittest.TestCase):
    def _bot(self, admins):
        bot = object.__new__(DuckHuntBot)
        bot.logger = logging.getLogger("test.admin")
        bot.get_config = lambda path, default=None: admins if path == "admins" else default
        return bot

    def test_missing_style_empty_list_does_not_grant_colby(self):
        bot = self._bot([])
        self.assertFalse(DuckHuntBot.is_admin(bot, "colby!user@host"))

    def test_non_list_admins_do_not_grant_anyone(self):
        bot = self._bot("colby")
        self.assertFalse(DuckHuntBot.is_admin(bot, "colby!user@host"))

    def test_later_hostmask_for_the_same_nick_still_matches(self):
        bot = self._bot(
            [
                {"nick": "peorth", "hostmask": "*!*@wrong.example"},
                {"nick": "peorth", "hostmask": "*!~peorth@example.com/duckhunt"},
            ]
        )
        self.assertTrue(
            DuckHuntBot.is_admin(bot, "Peorth!~peorth@example.com/duckhunt")
        )
        self.assertFalse(DuckHuntBot.is_admin(bot, "Peorth!~peorth@elsewhere.example"))


class TestPasswordAndMessages(unittest.TestCase):
    def test_pass_strips_line_breaks(self):
        bot = object.__new__(DuckHuntBot)
        bot.logger = logging.getLogger("test.pass")
        bot.get_config = lambda path, default=None: "secret\r\nNICK evil" if path == "connection.password" else default
        sent = []
        bot.send_raw = lambda msg: sent.append(msg) or True

        import asyncio

        asyncio.run(bot.send_server_password())
        self.assertEqual(sent, ["PASS secretNICK evil"])

    def test_reload_message_asks_for_a_magazine(self):
        with open(os.path.join(PROJECT_ROOT, "messages.json"), encoding="utf-8") as handle:
            messages = json.load(handle)
        text = messages["reload_no_chargers"]
        self.assertIn("spare magazines", text)
        self.assertNotIn("out of ammo", text.lower())


class TestLegacyShopEffects(unittest.TestCase):
    def test_luck_is_clamped_and_crit_doubles_only_on_a_roll(self):
        self.assertEqual(DuckGame._luck_points({"luck_bonus": 40}), 10.0)
        self.assertEqual(DuckGame._luck_points({"luck_bonus": -40}), -10.0)
        game = object.__new__(DuckGame)
        with patch("src.game.random.random", return_value=0.0):
            self.assertEqual(game._critical_xp_multiplier({"critical_chance": 25}), 2.0)
        with patch("src.game.random.random", return_value=0.5):
            self.assertEqual(game._critical_xp_multiplier({"critical_chance": 25}), 1.0)
        self.assertEqual(game._critical_xp_multiplier({"critical_chance": 0}), 1.0)

    def test_attraction_adds_a_capped_bonus(self):
        game = object.__new__(DuckGame)
        game.db = type(
            "D",
            (),
            {
                "get_players_for_channel": staticmethod(
                    lambda channel: {
                        "a": {"duck_attraction": 10, "temporary_effects": []},
                        "b": {"duck_attraction": 1000, "temporary_effects": []},
                    }
                )
            },
        )()
        game.bot = type("B", (), {})()
        game._get_active_spawn_multiplier = lambda channel: 1.0
        self.assertAlmostEqual(game._spawn_tick_rate("#pond"), 1.5)

    def test_level_modifier_lengthens_the_wait(self):
        game = object.__new__(DuckGame)
        game.logger = logging.getLogger("test.spawn")
        game.bot = type("B", (), {})()
        game.bot.levels = LevelManager(os.path.join(PROJECT_ROOT, "levels.json"))
        game.db = type(
            "D",
            (),
            {
                "get_players_for_channel": staticmethod(
                    lambda channel: {"deity": {"xp": 5000}}
                )
            },
        )()
        self.assertEqual(game._apply_level_spawn_modifier("#pond", 100), 250)

    def test_code_fallbacks_match_the_example(self):
        with open(os.path.join(PROJECT_ROOT, "config.json.example"), encoding="utf-8") as handle:
            example = json.load(handle)
        self.assertEqual(example["duck_types"]["fast"]["chance"], 0.25)
        self.assertEqual(example["duck_types"]["ninja"]["xp"], 15)
        source = open(os.path.join(PROJECT_ROOT, "src", "game.py"), encoding="utf-8").read()
        self.assertIn('get_config("fast_duck_chance", 0.25)', source)
        self.assertIn('get_config("duck_types.ninja.xp", 15)', source)


class TestEntryPoint(unittest.TestCase):
    def test_config_path_is_next_to_the_script(self):
        source = open(os.path.join(PROJECT_ROOT, "duckhunt.py"), encoding="utf-8").read()
        self.assertIn("PROJECT_ROOT", source)
        self.assertNotIn("sys.path.insert", source)
        self.assertTrue(os.path.isfile(os.path.join(PROJECT_ROOT, "src", "__init__.py")))


if __name__ == "__main__":
    unittest.main()
