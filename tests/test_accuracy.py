"""Accuracy sabotage expiry, jam sabotage expiry, and the accuracy floor.

Offline only. Never opens duckhunt.json or config.json from the repo root.
"""

import asyncio
import json
import logging
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.db import DuckDB
from src.duckhuntbot import DuckHuntBot
from src.effects import (
    effective_base_accuracy,
    reconcile_temporary_effects,
)
from src.game import DuckGame
from src.levels import LevelManager
from src.shop import ShopManager

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEVELS = os.path.join(PROJECT_ROOT, "levels.json")
SHOP = os.path.join(PROJECT_ROOT, "shop.json")
EXAMPLE = os.path.join(PROJECT_ROOT, "config.json.example")


def _levels(min_accuracy=30):
    return LevelManager(LEVELS, min_accuracy=min_accuracy)


def _shop(config=None):
    return ShopManager(SHOP, _levels(), config=config)


def _player(**extra):
    player = {
        "nick": "Peorth",
        "xp": 2000,
        "accuracy": 75,
        "jam_chance": 15,
        "jam_modifier": 0,
        "current_ammo": 6,
        "gun_confiscated": False,
        "last_bang_time": 0,
        "inventory": {},
        "temporary_effects": [],
        "shots_fired": 0,
        "shots_missed": 0,
        "ducks_shot": 0,
        "ducks_befriended": 0,
        "current_streak": 0,
        "best_streak": 0,
        "achievements": [],
        "magazines": 1,
        "bullets_per_magazine": 6,
    }
    player.update(extra)
    return player


class TestSabotageAccuracy(unittest.TestCase):
    def setUp(self):
        self.shop = _shop()
        self.levels = _levels()
        self.item = {
            "name": "Fog",
            "type": "sabotage_accuracy",
            "amount": -20,
            "duration": 3,
        }

    def test_applies_during_duration_without_mutating_stored_accuracy(self):
        player = _player(accuracy=75)
        result = self.shop._apply_item_effect(player, self.item)
        self.assertEqual(player["accuracy"], 75)
        self.assertEqual(result["reduced"], 20)
        self.assertEqual(result["new_total"], 55)
        self.assertEqual(effective_base_accuracy(player), 55)
        effect = player["temporary_effects"][0]
        self.assertEqual(effect["type"], "accuracy_reduction")
        self.assertTrue(effect["dynamic"])
        self.assertGreater(effect["expires_at"], time.time())
        # Level 7 modifier is -25, so 55 - 25 = 30, which is also the floor.
        self.assertEqual(self.levels.get_modified_accuracy(player), 30)

    def test_expires_back_to_normal(self):
        player = _player(accuracy=75)
        self.shop._apply_item_effect(player, self.item)
        player["temporary_effects"][0]["expires_at"] = time.time() - 1
        reconcile_temporary_effects(player)
        self.assertEqual(player["temporary_effects"], [])
        self.assertEqual(player["accuracy"], 75)
        self.assertEqual(effective_base_accuracy(player), 75)
        self.assertEqual(self.levels.get_modified_accuracy(player), 50)

    def test_usable_check_sees_active_reduction(self):
        player = _player(accuracy=40)
        self.shop._apply_item_effect(player, self.item)
        self.assertEqual(player["accuracy"], 40)
        err = self.shop._check_item_usable(self.item, player)
        self.assertIsNotNone(err)
        self.assertIn("30%", err)

    def test_legacy_save_restores_accuracy_while_effect_is_active(self):
        player = _player(
            accuracy=55,
            temporary_effects=[
                {
                    "type": "accuracy_reduction",
                    "amount": -20,
                    "expires_at": time.time() + 120,
                }
            ],
        )
        self.assertEqual(self.levels.get_modified_accuracy(player), 30)
        self.assertEqual(player["accuracy"], 75)
        self.assertTrue(player["temporary_effects"][0]["dynamic"])
        self.assertEqual(effective_base_accuracy(player), 55)

    def test_legacy_expired_marker_restores_accuracy_on_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "duckhunt.json")
            payload = {
                "channels": {
                    "#pond": {
                        "players": {
                            "peorth": {
                                "nick": "peorth",
                                "xp": 2000,
                                "accuracy": 55,
                                "temporary_effects": [
                                    {
                                        "type": "accuracy_reduction",
                                        "amount": -20,
                                        "expires_at": time.time() - 5,
                                    }
                                ],
                            }
                        }
                    }
                }
            }
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            db = DuckDB(db_file=path)
            loaded = db.get_player("peorth", "#pond")
            self.assertEqual(loaded["accuracy"], 75)
            self.assertEqual(loaded.get("temporary_effects"), [])


class TestSabotageJam(unittest.TestCase):
    def setUp(self):
        self.shop = _shop()
        self.levels = _levels()
        self.item = {
            "name": "Sand",
            "type": "sabotage_jam",
            "amount": 15,
            "duration": 5,
        }

    def test_applies_during_duration_without_mutating_jam_modifier(self):
        player = _player(xp=2000, jam_modifier=0)
        before = self.levels.get_jam_chance(player)
        result = self.shop._apply_item_effect(player, self.item)
        self.assertEqual(player["jam_modifier"], 0)
        self.assertEqual(result["added"], 15)
        self.assertEqual(self.levels.get_jam_chance(player), before + 15)
        self.assertTrue(player["temporary_effects"][0]["dynamic"])

    def test_expires_back_to_normal(self):
        player = _player(xp=2000, jam_modifier=0)
        before = self.levels.get_jam_chance(player)
        self.shop._apply_item_effect(player, self.item)
        player["temporary_effects"][0]["expires_at"] = time.time() - 1
        reconcile_temporary_effects(player)
        self.assertEqual(player["temporary_effects"], [])
        self.assertEqual(player["jam_modifier"], 0)
        self.assertEqual(self.levels.get_jam_chance(player), before)

    def test_legacy_jam_marker_is_reversed(self):
        player = _player(
            xp=2000,
            jam_modifier=15,
            jam_chance=21,
            temporary_effects=[
                {
                    "type": "jam_increase",
                    "amount": 15,
                    "expires_at": time.time() + 60,
                }
            ],
        )
        self.assertEqual(self.levels.get_jam_chance(player), 21)
        self.assertEqual(player["jam_modifier"], 0)
        self.assertTrue(player["temporary_effects"][0]["dynamic"])


class TestOtherTemporaryEffects(unittest.TestCase):
    def test_bread_clover_and_scope_do_not_mutate_base_stats(self):
        shop = _shop()
        player = _player(accuracy=75, jam_modifier=0)
        shop._apply_item_effect(
            player,
            {
                "type": "attract_ducks",
                "duration": 1200,
                "spawn_multiplier": 2.0,
            },
        )
        shop._apply_item_effect(
            player,
            {
                "type": "clover_luck",
                "duration": 600,
                "min_hit_chance": 0.95,
                "min_befriend_chance": 0.95,
            },
        )
        shop._apply_item_effect(
            player,
            {
                "type": "temporary_accuracy",
                "amount": 20,
                "shots": 5,
                "duration": 600,
            },
        )
        self.assertEqual(player["accuracy"], 75)
        self.assertEqual(player["jam_modifier"], 0)
        for effect in player["temporary_effects"]:
            effect["expires_at"] = time.time() - 1
        reconcile_temporary_effects(player)
        self.assertEqual(player["temporary_effects"], [])
        self.assertEqual(player["accuracy"], 75)
        self.assertEqual(player["jam_modifier"], 0)


class TestAccuracyDefaultsAndFloor(unittest.TestCase):
    def _game(self, config=None):
        game = object.__new__(DuckGame)
        game.logger = logging.getLogger("test.accuracy")
        game.ducks = {}
        game.bot = type("B", (), {})()
        game.bot.levels = _levels(
            min_accuracy=(config or {}).get("gameplay", {}).get("min_accuracy", 30)
            if config
            else 30
        )
        lookup = config or {}

        def get_config(path, default=None):
            value = lookup
            for key in path.split("."):
                if isinstance(value, dict) and key in value:
                    value = value[key]
                else:
                    return default
            return value

        game.bot.get_config = get_config
        game.db = type("D", (), {"save_database": lambda self: True})()
        return game

    def test_example_config_uses_new_defaults(self):
        with open(EXAMPLE, encoding="utf-8") as handle:
            example = json.load(handle)
        self.assertEqual(example["gameplay"]["accuracy_loss_on_miss"], 1)
        self.assertEqual(example["gameplay"]["min_accuracy"], 30)
        self.assertEqual(example["gameplay"]["accuracy_gain_on_hit"], 1)

    def test_code_defaults_when_config_omits_keys(self):
        game = self._game({})
        player = _player(accuracy=40, xp=0)
        game.ducks["#pond"] = [
            {
                "id": "n1",
                "duck_type": "normal",
                "spawn_time": time.time(),
                "channel": "#pond",
                "max_hp": 1,
                "current_hp": 1,
            }
        ]
        with patch("src.game.random.random", return_value=0.99):
            result = game.shoot_duck("Peorth", "#pond", player)
        self.assertEqual(result["message_key"], "bang_miss")
        self.assertEqual(player["accuracy"], 39)

        player["accuracy"] = 30
        player["last_bang_time"] = 0
        game.ducks["#pond"] = [
            {
                "id": "n2",
                "duck_type": "normal",
                "spawn_time": time.time(),
                "channel": "#pond",
                "max_hp": 1,
                "current_hp": 1,
            }
        ]
        with patch("src.game.random.random", return_value=0.99):
            game.shoot_duck("Peorth", "#pond", player)
        self.assertEqual(player["accuracy"], 30)

    def test_explicit_config_override_is_honored(self):
        game = self._game(
            {"gameplay": {"accuracy_loss_on_miss": 2, "min_accuracy": 10}}
        )
        player = _player(accuracy=12, xp=0)
        game.ducks["#pond"] = [
            {
                "id": "n1",
                "duck_type": "normal",
                "spawn_time": time.time(),
                "channel": "#pond",
                "max_hp": 1,
                "current_hp": 1,
            }
        ]
        with patch("src.game.random.random", return_value=0.99):
            game.shoot_duck("Peorth", "#pond", player)
        self.assertEqual(player["accuracy"], 10)

        player["last_bang_time"] = 0
        game.ducks["#pond"] = [
            {
                "id": "n2",
                "duck_type": "normal",
                "spawn_time": time.time(),
                "channel": "#pond",
                "max_hp": 1,
                "current_hp": 1,
            }
        ]
        with patch("src.game.random.random", return_value=0.99):
            game.shoot_duck("Peorth", "#pond", player)
        self.assertEqual(player["accuracy"], 10)

    def test_level_seven_floor_is_playable_at_default(self):
        levels = _levels()
        trapped = _player(xp=2000, accuracy=10)
        self.assertEqual(levels.calculate_player_level(trapped), 7)
        self.assertEqual(levels.get_modified_accuracy(trapped), 30)

        old_floor = _levels(min_accuracy=10)
        self.assertEqual(old_floor.get_modified_accuracy(trapped), 10)

    def test_hit_raises_stored_accuracy_by_one(self):
        game = self._game({})
        player = _player(accuracy=40, xp=0)
        game.ducks["#pond"] = [
            {
                "id": "n1",
                "duck_type": "normal",
                "spawn_time": time.time(),
                "channel": "#pond",
                "max_hp": 1,
                "current_hp": 1,
            }
        ]
        with patch("src.game.random.random", return_value=0.0):
            result = game.shoot_duck("Peorth", "#pond", player)
        self.assertTrue(result.get("hit"))
        self.assertEqual(player["accuracy"], 41)


class TestStatsReflectSabotage(unittest.TestCase):
    def _bot(self):
        bot = object.__new__(DuckHuntBot)
        bot.command_prefix = "!"
        bot.levels = _levels()
        bot.shop = _shop()
        bot.messages = type("M", (), {"messages": {}})()
        bot.get_config = lambda key, default=None: default
        bot.sent = []
        bot.send_message = lambda ch, msg: bot.sent.append((ch, msg))
        return bot

    def test_duckstats_profile_and_effects_show_active_sabotage(self):
        shop = _shop()
        player = _player(accuracy=75, inventory={})
        shop._apply_item_effect(
            player,
            {
                "name": "Fog",
                "type": "sabotage_accuracy",
                "amount": -20,
                "duration": 3,
            },
        )
        bot = self._bot()
        asyncio.run(bot.handle_duckstats("Peorth", "#pond", player))
        stats = bot.sent[-1][1]
        self.assertIn("55% accuracy", stats)
        self.assertIn("accuracy_reduction", stats)

        asyncio.run(bot.handle_profile("Peorth", "#pond", player))
        profile = " ".join(msg for _ch, msg in bot.sent)
        self.assertIn("Accuracy: 55%", profile)

        asyncio.run(bot.handle_effects("Peorth", "#pond", player))
        effects = bot.sent[-1][1]
        self.assertIn("Accuracy Reduction", effects)
        self.assertIn("-20 accuracy", effects)

        player["temporary_effects"][0]["expires_at"] = time.time() - 1
        bot.sent.clear()
        asyncio.run(bot.handle_duckstats("Peorth", "#pond", player))
        self.assertIn("75% accuracy", bot.sent[-1][1])
        asyncio.run(bot.handle_effects("Peorth", "#pond", player))
        self.assertIn("No active effects", bot.sent[-1][1])
