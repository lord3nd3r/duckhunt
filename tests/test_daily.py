"""Offline tests for !daily XP, streak bonuses, caps, and milestones.

These tests never open a network socket and never touch a real duckhunt.json.
"""

import asyncio
import datetime
import os
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.duckhuntbot import DuckHuntBot


def _bot(config=None):
    bot = object.__new__(DuckHuntBot)
    bot.config = {} if config is None else config
    bot.get_config = DuckHuntBot.get_config.__get__(bot, DuckHuntBot)
    bot.sent = []
    bot.send_message = lambda channel, msg: bot.sent.append((channel, msg))
    bot.game = type(
        "G", (), {"_check_achievements": staticmethod(lambda player, event: [])}
    )()
    bot.db = type("D", (), {"save_database": staticmethod(lambda: True)})()
    return bot


class TestDailyRewardFormula(unittest.TestCase):
    def test_defaults_when_daily_section_is_omitted(self):
        bot = _bot({})
        settings = bot._daily_reward_settings()
        self.assertEqual(settings["xp_min"], 15)
        self.assertEqual(settings["xp_max"], 30)
        self.assertEqual(settings["streak_bonus_per_day"], 5)
        self.assertEqual(settings["streak_bonus_cap"], 250)
        self.assertEqual(settings["weekly_milestone_bonus"], 25)
        self.assertEqual(settings["monthly_milestone_bonus"], 100)

    def test_day_one_is_base_xp_only(self):
        bot = _bot({})
        reward = bot.compute_daily_reward(1, base_xp=20)
        self.assertEqual(reward["base_xp"], 20)
        self.assertEqual(reward["streak_bonus"], 0)
        self.assertEqual(reward["weekly_bonus"], 0)
        self.assertEqual(reward["monthly_bonus"], 0)
        self.assertEqual(reward["total"], 20)

    def test_nineteen_day_streak_uses_new_per_day_bonus(self):
        bot = _bot({})
        low = bot.compute_daily_reward(19, base_xp=15)
        high = bot.compute_daily_reward(19, base_xp=30)
        self.assertEqual(low["streak_bonus"], 90)
        self.assertEqual(low["total"], 105)
        self.assertEqual(high["total"], 120)
        self.assertFalse(low["capped"])

    def test_config_overrides_replace_defaults(self):
        bot = _bot(
            {
                "daily": {
                    "xp_min": 4,
                    "xp_max": 6,
                    "streak_bonus_per_day": 3,
                    "streak_bonus_cap": 9,
                    "weekly_milestone_bonus": 8,
                    "monthly_milestone_bonus": 11,
                }
            }
        )
        settings = bot._daily_reward_settings()
        self.assertEqual(settings["xp_min"], 4)
        self.assertEqual(settings["xp_max"], 6)
        self.assertEqual(settings["streak_bonus_per_day"], 3)
        self.assertEqual(settings["streak_bonus_cap"], 9)
        self.assertEqual(settings["weekly_milestone_bonus"], 8)
        self.assertEqual(settings["monthly_milestone_bonus"], 11)

        # Day 7: base 5 + min((7-1)*3, 9) + weekly 8 = 5 + 9 + 8
        reward = bot.compute_daily_reward(7, base_xp=5)
        self.assertEqual(reward["streak_bonus"], 9)
        self.assertTrue(reward["capped"])
        self.assertEqual(reward["weekly_bonus"], 8)
        self.assertEqual(reward["total"], 22)

    def test_partial_daily_section_keeps_other_defaults(self):
        bot = _bot({"daily": {"xp_min": 18}})
        settings = bot._daily_reward_settings()
        self.assertEqual(settings["xp_min"], 18)
        self.assertEqual(settings["xp_max"], 30)
        self.assertEqual(settings["streak_bonus_per_day"], 5)
        self.assertEqual(settings["streak_bonus_cap"], 250)

    def test_streak_bonus_is_capped_at_default_250(self):
        bot = _bot({})
        # Day 51 is the first day the uncapped bonus would be 250.
        at_cap = bot.compute_daily_reward(51, base_xp=15)
        self.assertEqual(at_cap["streak_bonus"], 250)
        self.assertFalse(at_cap["capped"])

        over = bot.compute_daily_reward(80, base_xp=15)
        self.assertEqual((80 - 1) * 5, 395)
        self.assertEqual(over["streak_bonus"], 250)
        self.assertTrue(over["capped"])
        self.assertEqual(over["total"], 15 + 250)

    def test_cap_zero_means_uncapped(self):
        bot = _bot({"daily": {"streak_bonus_cap": 0}})
        self.assertIsNone(bot._daily_reward_settings()["streak_bonus_cap"])
        reward = bot.compute_daily_reward(80, base_xp=15)
        self.assertEqual(reward["streak_bonus"], 395)
        self.assertFalse(reward["capped"])
        self.assertEqual(reward["total"], 15 + 395)

    def test_cap_null_means_uncapped(self):
        bot = _bot({"daily": {"streak_bonus_cap": None}})
        self.assertIsNone(bot._daily_reward_settings()["streak_bonus_cap"])
        reward = bot.compute_daily_reward(80, base_xp=20)
        self.assertEqual(reward["streak_bonus"], 395)
        self.assertFalse(reward["capped"])
        self.assertEqual(reward["total"], 20 + 395)

    def test_seven_day_milestones(self):
        bot = _bot({})
        day7 = bot.compute_daily_reward(7, base_xp=15)
        self.assertEqual(day7["weekly_bonus"], 25)
        self.assertEqual(day7["monthly_bonus"], 0)
        self.assertEqual(day7["streak_bonus"], 30)
        self.assertEqual(day7["total"], 15 + 30 + 25)

        day14 = bot.compute_daily_reward(14, base_xp=15)
        self.assertEqual(day14["weekly_bonus"], 25)
        self.assertEqual(day14["total"], 15 + 65 + 25)

        day8 = bot.compute_daily_reward(8, base_xp=15)
        self.assertEqual(day8["weekly_bonus"], 0)

    def test_thirty_day_milestones(self):
        bot = _bot({})
        day30 = bot.compute_daily_reward(30, base_xp=15)
        self.assertEqual(day30["monthly_bonus"], 100)
        self.assertEqual(day30["weekly_bonus"], 0)
        self.assertEqual(day30["streak_bonus"], 145)
        self.assertEqual(day30["total"], 15 + 145 + 100)

        day60 = bot.compute_daily_reward(60, base_xp=15)
        self.assertEqual(day60["monthly_bonus"], 100)
        # 59*5 = 295, capped at 250
        self.assertEqual(day60["streak_bonus"], 250)
        self.assertEqual(day60["total"], 15 + 250 + 100)

        day31 = bot.compute_daily_reward(31, base_xp=15)
        self.assertEqual(day31["monthly_bonus"], 0)

    def test_day_divisible_by_seven_and_thirty_pays_both(self):
        bot = _bot({})
        reward = bot.compute_daily_reward(210, base_xp=15)
        self.assertEqual(reward["weekly_bonus"], 25)
        self.assertEqual(reward["monthly_bonus"], 100)
        self.assertEqual(reward["streak_bonus"], 250)
        self.assertEqual(reward["total"], 15 + 250 + 25 + 100)

    def test_randint_uses_configured_base_range(self):
        bot = _bot({})
        with patch("random.randint", return_value=22) as mocked:
            reward = bot.compute_daily_reward(1)
        mocked.assert_called_once_with(15, 30)
        self.assertEqual(reward["base_xp"], 22)
        self.assertEqual(reward["total"], 22)


class TestDailyClaimMessage(unittest.TestCase):
    def test_day_one_message_has_no_bonus_or_milestone(self):
        bot = _bot({})
        reward = bot.compute_daily_reward(1, base_xp=18)
        msg = bot.format_daily_claim_message("Peorth", reward)
        self.assertEqual(
            msg,
            "Peorth > Daily bonus claimed! +18 XP (1-day streak!) Come back tomorrow!",
        )
        self.assertNotIn("milestone", msg)
        self.assertNotIn("Bonus XP included!", msg)

    def test_streak_message_mentions_bonus_xp(self):
        bot = _bot({})
        reward = bot.compute_daily_reward(19, base_xp=20)
        msg = bot.format_daily_claim_message("Peorth", reward)
        self.assertEqual(
            msg,
            "Peorth > Daily bonus claimed! +110 XP (19-day streak! Bonus XP included!) Come back tomorrow!",
        )

    def test_seven_day_message_calls_out_milestone(self):
        bot = _bot({})
        reward = bot.compute_daily_reward(7, base_xp=15)
        msg = bot.format_daily_claim_message("Peorth", reward)
        self.assertIn("+70 XP", msg)
        self.assertIn("7-day streak!", msg)
        self.assertIn("7-day milestone +25 XP!", msg)
        self.assertNotIn("30-day milestone", msg)

    def test_thirty_day_message_calls_out_milestone(self):
        bot = _bot({})
        reward = bot.compute_daily_reward(30, base_xp=15)
        msg = bot.format_daily_claim_message("Peorth", reward)
        self.assertIn("+260 XP", msg)
        self.assertIn("30-day milestone +100 XP!", msg)
        self.assertNotIn("7-day milestone", msg)

    def test_combined_milestone_message_names_both(self):
        bot = _bot({})
        reward = bot.compute_daily_reward(210, base_xp=15)
        msg = bot.format_daily_claim_message("Peorth", reward)
        self.assertIn("7-day milestone +25 XP!", msg)
        self.assertIn("30-day milestone +100 XP!", msg)


class TestHandleDaily(unittest.TestCase):
    def _claim(self, bot, player, today, base_xp=20):
        class FrozenDate(datetime.date):
            @classmethod
            def today(cls):
                return today

        with patch("datetime.date", FrozenDate), patch(
            "random.randint", return_value=base_xp
        ), patch("time.time", return_value=1_700_000_000.0):
            asyncio.run(bot.handle_daily("Peorth", "#pond", player))

    def test_existing_player_record_without_daily_config_uses_new_defaults(self):
        bot = _bot({})
        yesterday = datetime.date(2026, 12, 18)
        today = datetime.date(2026, 12, 19)
        player = {
            "xp": 40,
            "last_daily": 1_700_000_000.0 - 90000,
            "daily_streak": 18,
            "last_daily_date": yesterday.isoformat(),
        }
        self._claim(bot, player, today, base_xp=20)
        self.assertEqual(player["daily_streak"], 19)
        self.assertEqual(player["xp"], 40 + 110)
        self.assertEqual(player["last_daily_date"], today.isoformat())
        self.assertEqual(len(bot.sent), 1)
        self.assertEqual(bot.sent[0][0], "#pond")
        self.assertIn("+110 XP", bot.sent[0][1])
        self.assertIn("19-day streak!", bot.sent[0][1])

    def test_handle_daily_seven_day_message(self):
        bot = _bot({})
        yesterday = datetime.date(2026, 12, 18)
        today = datetime.date(2026, 12, 19)
        player = {
            "xp": 0,
            "last_daily": 0,
            "daily_streak": 6,
            "last_daily_date": yesterday.isoformat(),
        }
        self._claim(bot, player, today, base_xp=15)
        self.assertEqual(player["daily_streak"], 7)
        self.assertEqual(player["xp"], 70)
        self.assertIn("7-day milestone +25 XP!", bot.sent[0][1])

    def test_handle_daily_thirty_day_message(self):
        bot = _bot({})
        yesterday = datetime.date(2026, 12, 18)
        today = datetime.date(2026, 12, 19)
        player = {
            "xp": 5,
            "last_daily": 0,
            "daily_streak": 29,
            "last_daily_date": yesterday.isoformat(),
        }
        self._claim(bot, player, today, base_xp=15)
        self.assertEqual(player["daily_streak"], 30)
        self.assertEqual(player["xp"], 5 + 260)
        self.assertIn("30-day milestone +100 XP!", bot.sent[0][1])

    def test_cooldown_still_blocks_a_second_claim(self):
        bot = _bot({})
        player = {
            "xp": 10,
            "last_daily": time.time(),
            "daily_streak": 3,
            "last_daily_date": datetime.date.today().isoformat(),
        }
        asyncio.run(bot.handle_daily("Peorth", "#pond", player))
        self.assertEqual(player["xp"], 10)
        self.assertIn("Daily already claimed!", bot.sent[0][1])

    def test_legacy_player_missing_daily_fields_starts_at_day_one(self):
        bot = _bot({})
        today = datetime.date(2026, 12, 19)
        player = {"xp": 7}
        self._claim(bot, player, today, base_xp=16)
        self.assertEqual(player["daily_streak"], 1)
        self.assertEqual(player["xp"], 23)
        self.assertEqual(
            bot.sent[0][1],
            "Peorth > Daily bonus claimed! +16 XP (1-day streak!) Come back tomorrow!",
        )


if __name__ == "__main__":
    unittest.main()
