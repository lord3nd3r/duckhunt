"""Offline tests for best_daily_streak tracking and the !dailytop leaderboard.

These tests never open a network socket and never touch a real duckhunt.json.
"""

import asyncio
import datetime
import json
import logging
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.db import DuckDB
from src.duckhuntbot import DuckHuntBot
from src.levels import LevelManager

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEVELS = os.path.join(PROJECT_ROOT, "levels.json")


def _bot(db=None):
    bot = object.__new__(DuckHuntBot)
    bot.config = {}
    bot.get_config = DuckHuntBot.get_config.__get__(bot, DuckHuntBot)
    bot.command_prefix = "!"
    bot.logger = logging.getLogger("test.dailytop")
    bot.messages = type("M", (), {"messages": {}})()
    bot.levels = LevelManager(LEVELS)
    bot.sent = []
    bot.send_message = lambda channel, msg: bot.sent.append((channel, msg))
    bot.game = type(
        "G", (), {"_check_achievements": staticmethod(lambda player, event: [])}
    )()
    bot.db = (
        db
        if db is not None
        else type("D", (), {"save_database": staticmethod(lambda: True)})()
    )
    return bot


def _put_player(db, channel, nick, **fields):
    players = db.get_players_for_channel(channel)
    player = db.create_player(nick)
    player.update(fields)
    players[nick.lower()] = player
    return player


def _claim(bot, nick, channel, player, today, base_xp=20):
    class FrozenDate(datetime.date):
        @classmethod
        def today(cls):
            return today

    with patch("datetime.date", FrozenDate), patch(
        "random.randint", return_value=base_xp
    ), patch("time.time", return_value=1_700_000_000.0):
        asyncio.run(bot.handle_daily(nick, channel, player))


class TestBestDailyStreakMigration(unittest.TestCase):
    def test_sanitize_seeds_best_from_live_daily_streak(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            sanitized = db._sanitize_player_data(
                {"nick": "Peorth", "daily_streak": 25, "last_daily_date": "2026-12-20"}
            )
            self.assertEqual(sanitized["daily_streak"], 25)
            self.assertEqual(sanitized["best_daily_streak"], 25)

    def test_sanitize_keeps_higher_stored_best(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            sanitized = db._sanitize_player_data(
                {
                    "nick": "Peorth",
                    "daily_streak": 1,
                    "best_daily_streak": 25,
                }
            )
            self.assertEqual(sanitized["daily_streak"], 1)
            self.assertEqual(sanitized["best_daily_streak"], 25)

    def test_load_migrates_existing_live_streak_into_best(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "legacy.json")
            payload = {
                "channels": {
                    "#pond": {
                        "players": {
                            "peorth": {
                                "nick": "Peorth",
                                "xp": 10,
                                "daily_streak": 25,
                                "last_daily_date": "2026-12-20",
                            }
                        }
                    }
                }
            }
            with open(db_path, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)

            db = DuckDB(db_file=db_path)
            player = db.get_player_if_exists("Peorth", "#pond")
            self.assertIsNotNone(player)
            self.assertEqual(player["daily_streak"], 25)
            self.assertEqual(player["best_daily_streak"], 25)
            db.flush_pending_saves(timeout=10.0)

    def test_new_player_defaults_best_daily_streak_to_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            player = db.create_player("Peorth")
            self.assertEqual(player["best_daily_streak"], 0)
            self.assertEqual(player["daily_streak"], 0)


class TestBestDailyStreakPersistence(unittest.TestCase):
    def test_best_survives_a_missed_day_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            bot = _bot(db)
            today = datetime.date(2026, 12, 25)
            missed = datetime.date(2026, 12, 22)
            player = _put_player(
                db,
                "#pond",
                "Peorth",
                xp=100,
                last_daily=0,
                daily_streak=25,
                best_daily_streak=25,
                last_daily_date=missed.isoformat(),
            )
            _claim(bot, "Peorth", "#pond", player, today, base_xp=16)
            self.assertEqual(player["daily_streak"], 1)
            self.assertEqual(player["best_daily_streak"], 25)
            self.assertTrue(db.save_database())
            db.flush_pending_saves(timeout=10.0)

            reloaded = DuckDB(db_file=os.path.join(tmp, "t.json"))
            saved = reloaded.get_player_if_exists("Peorth", "#pond")
            self.assertEqual(saved["daily_streak"], 1)
            self.assertEqual(saved["best_daily_streak"], 25)

    def test_legacy_live_streak_is_kept_when_daily_resets(self):
        bot = _bot()
        today = datetime.date(2026, 12, 25)
        player = {
            "xp": 40,
            "last_daily": 0,
            "daily_streak": 25,
            "last_daily_date": datetime.date(2026, 12, 20).isoformat(),
        }
        _claim(bot, "Peorth", "#pond", player, today, base_xp=16)
        self.assertEqual(player["daily_streak"], 1)
        self.assertEqual(player["best_daily_streak"], 25)


class TestDailyRecordCallout(unittest.TestCase):
    def test_new_all_time_record_is_called_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            _put_player(
                db,
                "#lake",
                "Alice",
                daily_streak=10,
                best_daily_streak=10,
                last_daily_date="2026-12-24",
            )
            player = _put_player(
                db,
                "#pond",
                "Peorth",
                xp=0,
                last_daily=0,
                daily_streak=10,
                best_daily_streak=10,
                last_daily_date="2026-12-24",
            )
            bot = _bot(db)
            _claim(
                bot,
                "Peorth",
                "#pond",
                player,
                datetime.date(2026, 12, 25),
                base_xp=15,
            )
            self.assertEqual(player["daily_streak"], 11)
            self.assertEqual(player["best_daily_streak"], 11)
            self.assertIn("New all-time daily streak record!", bot.sent[0][1])
            db.flush_pending_saves(timeout=10.0)

    def test_day_one_claim_is_not_a_record(self):
        bot = _bot()
        player = {"xp": 0, "last_daily": 0}
        _claim(bot, "Peorth", "#pond", player, datetime.date(2026, 12, 25), base_xp=16)
        self.assertEqual(player["daily_streak"], 1)
        self.assertNotIn("record", bot.sent[0][1].lower())

    def test_streak_that_does_not_beat_the_global_best_is_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            _put_player(
                db,
                "#lake",
                "Alice",
                daily_streak=20,
                best_daily_streak=20,
                last_daily_date="2026-12-24",
            )
            player = _put_player(
                db,
                "#pond",
                "Peorth",
                xp=0,
                last_daily=0,
                daily_streak=4,
                best_daily_streak=4,
                last_daily_date="2026-12-24",
            )
            bot = _bot(db)
            _claim(
                bot,
                "Peorth",
                "#pond",
                player,
                datetime.date(2026, 12, 25),
                base_xp=15,
            )
            self.assertEqual(player["daily_streak"], 5)
            self.assertNotIn("record", bot.sent[0][1].lower())
            db.flush_pending_saves(timeout=10.0)


class TestDailyTop(unittest.TestCase):
    def _run(self, db, nick="Viewer", channel="#pond"):
        bot = _bot(db)
        asyncio.run(bot.handle_dailytop(nick, channel))
        if hasattr(db, "flush_pending_saves"):
            db.flush_pending_saves(timeout=10.0)
        return bot.sent

    def test_empty_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            sent = self._run(db)
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][0], "#pond")
            self.assertIn("No daily streak data available yet!", sent[0][1])

    def test_aggregates_channels_and_deduplicates_to_best_channel(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            today = datetime.date.today().isoformat()
            _put_player(
                db,
                "#pond",
                "Peorth",
                daily_streak=8,
                best_daily_streak=8,
                last_daily_date=today,
            )
            _put_player(
                db,
                "#lake",
                "Peorth",
                daily_streak=12,
                best_daily_streak=12,
                last_daily_date=today,
            )
            _put_player(
                db,
                "#forest",
                "Alice",
                daily_streak=9,
                best_daily_streak=9,
                last_daily_date=today,
            )
            sent = self._run(db)
            line = sent[0][1]
            self.assertIn("Top Daily:", line)
            self.assertIn("#1 Peorth 12d #lake active", line)
            self.assertIn("#2 Alice 9d #forest active", line)
            self.assertEqual(line.count("Peorth"), 1)
            self.assertNotIn("#pond", line)

    def test_falls_back_to_live_streak_when_best_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            today = datetime.date.today().isoformat()
            players = db.get_players_for_channel("#pond")
            players["peorth"] = {
                "nick": "Peorth",
                "daily_streak": 7,
                "last_daily_date": today,
            }
            sent = self._run(db)
            self.assertIn("#1 Peorth 7d #pond active", sent[0][1])

    def test_excludes_pm_and_ignored_players(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            today = datetime.date.today().isoformat()
            _put_player(
                db,
                "#pond",
                "Peorth",
                daily_streak=5,
                best_daily_streak=5,
                last_daily_date=today,
            )
            _put_player(
                db,
                "__pm__",
                "Hidden",
                daily_streak=40,
                best_daily_streak=40,
                last_daily_date=today,
            )
            _put_player(
                db,
                "#pond",
                "Muted",
                daily_streak=30,
                best_daily_streak=30,
                last_daily_date=today,
                ignored=True,
            )
            db.set_global_ignored("Ghost", True)
            _put_player(
                db,
                "#lake",
                "Ghost",
                daily_streak=22,
                best_daily_streak=22,
                last_daily_date=today,
            )
            sent = self._run(db)
            line = sent[0][1]
            self.assertIn("Peorth", line)
            self.assertNotIn("Hidden", line)
            self.assertNotIn("Muted", line)
            self.assertNotIn("Ghost", line)
            self.assertNotIn("__pm__", line)

    def test_tie_break_prefers_active_streak_then_recent_date_then_nick(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            today = datetime.date.today()
            yesterday = (today - datetime.timedelta(days=1)).isoformat()
            older = (today - datetime.timedelta(days=4)).isoformat()
            recent = (today - datetime.timedelta(days=2)).isoformat()

            # Same best of 10. Cara still has the live streak; Bob does not.
            _put_player(
                db,
                "#pond",
                "Bob",
                daily_streak=3,
                best_daily_streak=10,
                last_daily_date=older,
            )
            _put_player(
                db,
                "#pond",
                "Cara",
                daily_streak=10,
                best_daily_streak=10,
                last_daily_date=yesterday,
            )
            # Same best and both inactive: newer last_daily_date wins.
            _put_player(
                db,
                "#lake",
                "Dana",
                daily_streak=2,
                best_daily_streak=6,
                last_daily_date=recent,
            )
            _put_player(
                db,
                "#lake",
                "Erin",
                daily_streak=2,
                best_daily_streak=6,
                last_daily_date=older,
            )
            line = self._run(db)[0][1]
            self.assertLess(line.index("Cara"), line.index("Bob"))
            self.assertLess(line.index("Dana"), line.index("Erin"))
            self.assertIn("Cara 10d #pond active", line)
            self.assertIn("Bob 10d #pond past", line)

    def test_tie_break_falls_back_to_alphabetical_nick(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            older = (datetime.date.today() - datetime.timedelta(days=4)).isoformat()
            _put_player(
                db,
                "#forest",
                "Zed",
                daily_streak=1,
                best_daily_streak=4,
                last_daily_date=older,
            )
            _put_player(
                db,
                "#forest",
                "Amy",
                daily_streak=1,
                best_daily_streak=4,
                last_daily_date=older,
            )
            line = self._run(db)[0][1]
            self.assertLess(line.index("Amy"), line.index("Zed"))

    def test_top_five_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = DuckDB(db_file=os.path.join(tmp, "t.json"))
            today = datetime.date.today().isoformat()
            for idx, nick in enumerate(
                ["Ann", "Bea", "Cal", "Dee", "Eve", "Fay"], start=1
            ):
                _put_player(
                    db,
                    "#pond",
                    nick,
                    daily_streak=idx,
                    best_daily_streak=idx,
                    last_daily_date=today,
                )
            line = self._run(db)[0][1]
            self.assertIn("#1 Fay 6d #pond active", line)
            self.assertIn("#5 Bea 2d #pond active", line)
            self.assertNotIn("Ann", line)
            self.assertNotIn("#6", line)


class TestProfileBestDailyStreak(unittest.TestCase):
    def test_profile_shows_live_and_best_daily_streak(self):
        bot = _bot()
        player = {
            "xp": 50,
            "ducks_shot": 1,
            "ducks_befriended": 0,
            "shots_fired": 2,
            "current_streak": 0,
            "best_streak": 1,
            "daily_streak": 4,
            "best_daily_streak": 25,
            "inventory": {},
            "achievements": [],
            "temporary_effects": [],
        }
        asyncio.run(bot.handle_profile("Peorth", "#pond", player))
        daily_lines = [msg for _ch, msg in bot.sent if "Daily   :" in msg]
        self.assertEqual(len(daily_lines), 1)
        self.assertEqual(daily_lines[0], "  Daily   : 4-day streak (best: 25d)")


class TestDailyTopHelp(unittest.TestCase):
    def test_duckhelp_lists_dailytop_with_configured_prefix(self):
        bot = _bot()
        bot.command_prefix = "@"
        asyncio.run(bot.handle_duckhelp("Peorth", "#pond", {}))
        help_text = "\n".join(msg for _ch, msg in bot.sent)
        self.assertIn("@dailytop - View all-time daily streak records", help_text)


if __name__ == "__main__":
    unittest.main()
