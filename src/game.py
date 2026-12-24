"""
Game mechanics for DuckHunt Bot
Handles duck spawning, shooting, befriending, and other game actions
"""

import asyncio
import logging
import random
import time

from .effects import reconcile_temporary_effects

# ---------------------------------------------------------------------------
# Achievement definitions
# ---------------------------------------------------------------------------
ACHIEVEMENTS = {
    "first_blood": {"name": "First Blood", "description": "Shot your first duck"},
    "century_hunter": {"name": "Century Hunter", "description": "Shot 100 ducks"},
    "legendary": {"name": "Legendary Hunter", "description": "Shot 500 ducks"},
    "duck_whisperer": {"name": "Duck Whisperer", "description": "Befriended 50 ducks"},
    "sharpshooter": {
        "name": "Sharpshooter",
        "description": "Hit 10 ducks in a row without missing",
    },
    "golden_slayer": {"name": "Golden Slayer", "description": "Killed a golden duck"},
    "ninja_slayer": {"name": "Ninja Slayer", "description": "Shot a ninja duck"},
    "trigger_happy": {
        "name": "Trigger Happy",
        "description": "Got your gun confiscated 10 times",
    },
    "high_roller": {"name": "High Roller", "description": "Spent 500 XP in the shop"},
    "daily_devotee": {
        "name": "Daily Devotee",
        "description": "Claimed daily bonus 7 days in a row",
    },
    "survivor": {"name": "Survivor", "description": "Was protected by body armor"},
    "flock_master": {
        "name": "Flock Master",
        "description": "Shot during a flock event",
    },
    "mystery_lover": {
        "name": "Mystery Lover",
        "description": "Opened a mystery box",
    },
}


class DuckGame:
    """Game mechanics for DuckHunt - shooting, befriending, reloading"""

    def __init__(self, bot, db):
        self.bot = bot
        self.db = db
        self.ducks = {}  # {channel_key: [duck_dict, ...]}
        self.logger = logging.getLogger("DuckHuntBot.Game")
        self.spawn_task = None
        self.timeout_task = None
        # Per-channel spawn tasks: {channel_key: asyncio.Task}
        self._channel_spawn_tasks = {}

    @staticmethod
    def _channel_key(channel: str) -> str:
        """Normalize channel keys (IRC channels are case-insensitive)."""
        if not isinstance(channel, str):
            return ""
        channel = channel.strip()
        if channel.startswith("#") or channel.startswith("&"):
            return channel.lower()
        return channel

    def _apply_level_spawn_modifier(self, channel, base_wait):
        """Lengthen the wait using the highest-level player's spawn modifier.

        The table stores a speed (1.0 at level 1, 0.4 at level 8). Dividing the
        wait by that speed makes higher levels wait longer. Bread still adds
        its multiplier on top of this longer target.
        """
        levels_mgr = getattr(self.bot, "levels", None)
        if levels_mgr is None or not hasattr(levels_mgr, "get_duck_spawn_modifier"):
            return base_wait
        player_levels = []
        try:
            getter = getattr(self.db, "get_players_for_channel", None)
            players = getter(channel) if getter else {}
            if isinstance(players, dict) and hasattr(levels_mgr, "calculate_player_level"):
                for pdata in players.values():
                    if isinstance(pdata, dict):
                        player_levels.append(levels_mgr.calculate_player_level(pdata))
        except Exception:
            self.logger.debug("Could not read channel levels for spawn timing")
            return base_wait
        try:
            modifier = float(levels_mgr.get_duck_spawn_modifier(player_levels))
        except (TypeError, ValueError):
            modifier = 1.0
        if modifier < 0.1:
            modifier = 0.1
        adjusted = int(base_wait / modifier)
        if adjusted < 1:
            adjusted = 1
        return adjusted

    def _spawn_tick_rate(self, channel):
        """Progress added for one second: bread multiplier plus attraction.

        Bread is at least 1. Stored duck_attraction adds 0.01 per point, and
        the channel bonus stops at +0.5 so a stacked legacy stat cannot run away.
        """
        bread = self._get_active_spawn_multiplier(channel)
        try:
            bread = float(bread)
        except (TypeError, ValueError):
            bread = 1.0
        if bread < 1.0:
            bread = 1.0
        bonus = 0.0
        try:
            getter = getattr(self.db, "get_players_for_channel", None)
            players = getter(channel) if getter else {}
            total = 0.0
            if isinstance(players, dict):
                for pdata in players.values():
                    if not isinstance(pdata, dict):
                        continue
                    try:
                        total += float(pdata.get("duck_attraction", 0) or 0)
                    except (TypeError, ValueError):
                        continue
            if total > 0:
                bonus = total / 100.0
                if bonus > 0.5:
                    bonus = 0.5
        except Exception:
            bonus = 0.0
        return bread + bonus

    @staticmethod
    def _luck_points(player):
        """Hit and befriend adjustment from luck_bonus, clamped to +/-10 points."""
        try:
            luck = float(player.get("luck_bonus", 0) or 0)
        except (TypeError, ValueError):
            return 0.0
        if luck > 10.0:
            return 10.0
        if luck < -10.0:
            return -10.0
        return luck

    def _critical_xp_multiplier(self, player):
        """2.0 when a critical-hit roll succeeds, otherwise 1.0. Cap is 25%."""
        try:
            crit = float(player.get("critical_chance", 0) or 0)
        except (TypeError, ValueError):
            return 1.0
        if crit <= 0:
            return 1.0
        if crit > 25.0:
            crit = 25.0
        if random.random() < crit / 100.0:
            return 2.0
        return 1.0

    # -----------------------------------------------------------------------
    # Game loops
    # -----------------------------------------------------------------------

    async def start_game_loops(self):
        """Start all game loops"""
        self.spawn_task = asyncio.create_task(self._spawn_manager_loop())
        self.timeout_task = asyncio.create_task(self.duck_timeout_loop())
        try:
            await asyncio.gather(self.spawn_task, self.timeout_task)
        except asyncio.CancelledError:
            self.logger.info("Game loops cancelled")
            for task in (self.spawn_task, self.timeout_task):
                if task and not task.done():
                    task.cancel()
            raise

    def pause_for_disconnect(self):
        """Stop per-channel spawn loops and drop ducks from a dead connection.

        Ducks that spawn or time out while the socket is down are announced into
        the void and then reappear after reconnect. Clearing them here matches
        the fact that the channel never saw them.
        """
        for task in list(self._channel_spawn_tasks.values()):
            if task and not task.done():
                task.cancel()
        self._channel_spawn_tasks.clear()
        self.ducks.clear()

    def _spawn_channel_still_joined(self, channel_key: str) -> bool:
        joined = getattr(self.bot, "channels_joined", None)
        if joined is None:
            return True
        return channel_key in joined

    # -----------------------------------------------------------------------
    # Per-channel spawn configuration
    # -----------------------------------------------------------------------

    def _get_channel_spawn_config(self, channel: str) -> tuple:
        """Return (spawn_min, spawn_max) for a channel.

        Checks ``channel_overrides.<channel_key>.duck_spawning`` first,
        then falls back to the global ``duck_spawning`` values.
        """
        ck = self._channel_key(channel)
        # Try channel-specific override
        override_min = self.bot.get_config(
            f"channel_overrides.{ck}.duck_spawning.spawn_min"
        )
        override_max = self.bot.get_config(
            f"channel_overrides.{ck}.duck_spawning.spawn_max"
        )
        global_min = self.bot.get_config("duck_spawning.spawn_min", 300)
        global_max = self.bot.get_config("duck_spawning.spawn_max", 900)
        spawn_min = override_min if override_min is not None else global_min
        spawn_max = override_max if override_max is not None else global_max
        return int(spawn_min), int(spawn_max)

    # -----------------------------------------------------------------------
    # Spawn manager – maintains one task per joined channel
    # -----------------------------------------------------------------------

    async def _spawn_manager_loop(self):
        """Reconcile per-channel spawn tasks with the current set of joined and enabled channels."""
        try:
            while True:
                try:
                    current_channels = set(self.bot.channels_joined)
                    is_enabled = getattr(self.bot, "is_channel_enabled", lambda c: True)
                    enabled_channels = {ch for ch in current_channels if is_enabled(ch)}
                    # Start tasks for newly joined and enabled channels
                    for ch in enabled_channels:
                        ck = self._channel_key(ch)
                        if (
                            ck not in self._channel_spawn_tasks
                            or self._channel_spawn_tasks[ck].done()
                        ):
                            self.logger.info(f"Starting spawn task for {ck}")
                            self._channel_spawn_tasks[ck] = asyncio.create_task(
                                self._channel_spawn_loop(ch)
                            )
                    # Cancel tasks for channels we've left or that are disabled
                    enabled_keys = {self._channel_key(c) for c in enabled_channels}
                    for ck, task in list(self._channel_spawn_tasks.items()):
                        if ck not in enabled_keys:
                            self.logger.info(
                                f"Stopping spawn task for {ck} (no longer in channel or disabled)"
                            )
                            task.cancel()
                            del self._channel_spawn_tasks[ck]
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self.logger.exception("Spawn manager iteration failed")
                await asyncio.sleep(5)  # Re-check every 5 seconds
        except asyncio.CancelledError:
            # Shut down all per-channel tasks
            for task in self._channel_spawn_tasks.values():
                task.cancel()
            self._channel_spawn_tasks.clear()
            self.logger.info("Spawn manager loop cancelled")
            raise

    async def _channel_spawn_loop(self, channel: str):
        """Independent spawn loop for a single channel."""
        channel_key = self._channel_key(channel)
        try:
            while True:
              try:
                is_enabled = getattr(self.bot, "is_channel_enabled", lambda c: True)
                if not is_enabled(channel):
                    self.logger.info(
                        f"Spawn loop for {channel_key} stopped (channel disabled)"
                    )
                    break
                min_wait, max_wait = self._get_channel_spawn_config(channel)
                # Ensure min <= max
                if min_wait > max_wait:
                    min_wait, max_wait = max_wait, min_wait
                base_wait = random.randint(min_wait, max(min_wait, max_wait))
                base_wait = self._apply_level_spawn_modifier(channel, base_wait)
                self.logger.debug(
                    f"Next spawn in {channel_key} in {base_wait}s (range {min_wait}-{max_wait})"
                )
                # Each second adds the live bread multiplier (at least 1) to
                # progress, and the duck spawns when progress reaches base_wait.
                # Twenty minutes at 2x is 2400s of progress and stays counted
                # after the effect expires. Comparing elapsed time to
                # base_wait/multiplier threw that credit away: on a 3305s wait,
                # bread from ~3 minutes in until 20 minutes later expired at
                # elapsed ~1378, still under the halved mark 1652, and the next
                # duck arrived on the full wait.
                progress = 0.0
                logged_boost = False
                while progress < base_wait:
                    if not is_enabled(channel):
                        self.logger.info(
                            f"Spawn loop for {channel_key} stopped (channel disabled)"
                        )
                        return
                    if not self._spawn_channel_still_joined(channel_key):
                        self.logger.info(
                            f"Spawn loop for {channel_key} stopped (disconnected)"
                        )
                        return
                    spawn_multiplier = self._spawn_tick_rate(channel)
                    if spawn_multiplier > 1.0 and not logged_boost:
                        self.logger.debug(
                            f"Bread is speeding the next spawn in {channel_key} "
                            f"(x{spawn_multiplier:g})"
                        )
                        logged_boost = True
                    await asyncio.sleep(1)
                    progress += spawn_multiplier
                if not self._spawn_channel_still_joined(channel_key):
                    self.logger.info(
                        f"Spawn loop for {channel_key} stopped (disconnected)"
                    )
                    return
                await self.spawn_duck(channel)
              except asyncio.CancelledError:
                raise
              except Exception:
                self.logger.exception(f"Spawn loop for {channel_key} failed")
                await asyncio.sleep(5)
        except asyncio.CancelledError:
            self.logger.info(f"Spawn loop for {channel_key} cancelled")
            raise

    async def duck_timeout_loop(self):
        """Remove expired ducks, trigger hunting dog, clean effects"""
        try:
            while True:
                await asyncio.sleep(2)
                try:
                    self._expire_ducks()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self.logger.exception("Duck timeout iteration failed")
        except asyncio.CancelledError:
            self.logger.info("Duck timeout loop cancelled")
            raise

    def _expire_ducks(self):
        """One pass of duck expiry, fly-away messages, and effect cleanup."""
        current_time = time.time()
        channels_to_clear = []

        for channel, ducks in list(self.ducks.items()):
            ducks_to_remove = []
            for duck in ducks:
                duck_type = duck.get("duck_type", "normal")
                effective_timeout = self.bot.get_config(
                    f"duck_types.{duck_type}.timeout", 60
                )
                if current_time - duck["spawn_time"] > effective_timeout:
                    ducks_to_remove.append(duck)

            flock_flyaways = 0
            for duck in ducks_to_remove:
                ducks.remove(duck)
                duck_type = duck.get("duck_type", "normal")
                if self._trigger_hunting_dog(channel, duck):
                    continue  # Dog retrieved it — no fly-away message
                if duck_type == "flock":
                    # A flock expires all at once; collapse into one message
                    # below instead of spamming one line per duck.
                    flock_flyaways += 1
                    continue
                msg_keys = {
                    "golden": "golden_duck_flies_away",
                    "fast": "fast_duck_flies_away",
                    "ninja": "ninja_duck_flies_away",
                }
                msg_key = msg_keys.get(duck_type, "duck_flies_away")
                self.bot.send_message(channel, self.bot.messages.get(msg_key))

            if flock_flyaways == 1:
                self.bot.send_message(
                    channel, self.bot.messages.get("duck_flies_away")
                )
            elif flock_flyaways > 1:
                msg = self.bot.messages.get(
                    "duck_flock_flies_away", count=flock_flyaways
                )
                if msg.startswith("[Missing"):
                    msg = f"The flock of {flock_flyaways} ducks flies away. ·°'`'°-.,¸¸.·°'`"
                self.bot.send_message(channel, msg)

            if not ducks:
                channels_to_clear.append(channel)

        for channel in channels_to_clear:
            if channel in self.ducks and not self.ducks[channel]:
                del self.ducks[channel]

        self._clean_expired_effects()

    # -----------------------------------------------------------------------
    # Duck factory helpers
    # -----------------------------------------------------------------------

    def _make_duck(self, duck_type, channel, channel_key, t, **extra):
        prefix = duck_type
        base = {
            "id": f"{prefix}_duck_{int(t)}_{random.randint(1000, 9999)}",
            "spawn_time": t,
            "channel": channel,
            "duck_type": duck_type,
            "max_hp": 1,
            "current_hp": 1,
        }
        base.update(extra)
        return base

    # -----------------------------------------------------------------------
    # Duck spawning
    # -----------------------------------------------------------------------

    async def spawn_duck(self, channel):
        """Spawn a duck (or flock) in the channel"""
        channel_key = self._channel_key(channel)
        if channel_key not in self.ducks:
            self.ducks[channel_key] = []
        if self.ducks[channel_key]:
            return

        t = time.time()
        flock_chance = self.bot.get_config("duck_spawning.flock_chance", 0.08)
        if random.random() < flock_chance:
            await self._spawn_flock(channel, channel_key, t)
            return

        golden_chance = self.bot.get_config(
            "duck_types.golden.chance", self.bot.get_config("golden_duck_chance", 0.15)
        )
        fast_chance = self.bot.get_config(
            "duck_types.fast.chance", self.bot.get_config("fast_duck_chance", 0.25)
        )
        ninja_chance = self.bot.get_config("duck_types.ninja.chance", 0.10)

        rand = random.random()
        cumulative = 0

        def _hit(chance):
            nonlocal cumulative
            cumulative += chance
            return rand < cumulative

        if _hit(golden_chance):
            min_hp = int(
                self.bot.get_config(
                    "duck_types.golden.min_hp",
                    self.bot.get_config("golden_duck_min_hp", 3),
                )
            )
            max_hp = int(
                self.bot.get_config(
                    "duck_types.golden.max_hp",
                    self.bot.get_config("golden_duck_max_hp", 5),
                )
            )
            hp = random.randint(min_hp, max_hp)
            duck = self._make_duck(
                "golden", channel, channel_key, t, max_hp=hp, current_hp=hp
            )
            self.logger.info(f"Golden duck spawned in {channel_key} with {hp} HP")
        elif _hit(fast_chance):
            duck = self._make_duck("fast", channel, channel_key, t)
            self.logger.info(f"Fast duck spawned in {channel_key}")
        elif _hit(ninja_chance):
            dodge = float(self.bot.get_config("duck_types.ninja.dodge_chance", 0.35))
            duck = self._make_duck("ninja", channel, channel_key, t, dodge_chance=dodge)
            self.logger.info(f"Ninja duck spawned in {channel_key}")
        else:
            duck = self._make_duck("normal", channel, channel_key, t)
            self.logger.info(f"Normal duck spawned in {channel_key}")

        self.ducks[channel_key].append(duck)
        msg = self.bot.messages.get_choice("duck_spawn", match="·.¸¸.·´¯`·.¸¸.·´¯`·.")
        self.bot.send_message(channel, msg)

    async def _spawn_flock(self, channel, channel_key, t):
        """Spawn a flock of 2-4 normal ducks."""
        flock_size = random.randint(2, 4)
        for i in range(flock_size):
            duck = {
                "id": f"flock_duck_{int(t)}_{i}_{random.randint(100, 999)}",
                "spawn_time": t,
                "channel": channel,
                "duck_type": "flock",
                "max_hp": 1,
                "current_hp": 1,
                "is_flock": True,
            }
            self.ducks[channel_key].append(duck)
        msg = self.bot.messages.get("duck_flock", count=flock_size)
        if msg.startswith("[Missing"):
            msg = f"A flock of {flock_size} ducks has landed! Type !bang to pick them off!"
        self.bot.send_message(channel, msg)
        self.logger.info(f"Flock of {flock_size} ducks spawned in {channel_key}")

    # -----------------------------------------------------------------------
    # Shooting
    # -----------------------------------------------------------------------

    def shoot_duck(self, nick, channel, player):
        """Handle !bang command"""
        channel_key = self._channel_key(channel)

        # Bang cooldown
        cooldown = float(self.bot.get_config("gameplay.bang_cooldown", 1.5) or 1.5)
        if time.time() - player.get("last_bang_time", 0) < cooldown:
            return {
                "success": False,
                "message_key": "bang_cooldown",
                "message_args": {"nick": nick},
            }
        player["last_bang_time"] = time.time()

        # Pre-shot checks
        if player.get("gun_confiscated", False):
            return {
                "success": False,
                "message_key": "bang_not_armed",
                "message_args": {"nick": nick},
            }
        if self._is_player_wet(player):
            return {
                "success": False,
                "message_key": "bang_wet_clothes",
                "message_args": {"nick": nick},
            }
        if player.get("current_ammo", 0) <= 0:
            return {
                "success": False,
                "message_key": "bang_no_ammo",
                "message_args": {"nick": nick},
            }

        # Gun jam check. A chance of 0 never rolls, so a cleaned gun cannot jam
        # even when the RNG returns 0.0 (0.0 < 0 is false, but skipping the call
        # keeps the rule obvious).
        base_jam = self.bot.levels.get_jam_chance(player)
        if base_jam > 0 and random.random() < max(0.0, min(100.0, base_jam)) / 100.0:
            player["current_ammo"] = player.get("current_ammo", 1) - 1
            self.db.save_database()
            return {
                "success": False,
                "message_key": "bang_gun_jammed",
                "message_args": {"nick": nick},
            }

        # Wild shot (no duck)?
        if channel_key not in self.ducks or not self.ducks[channel_key]:
            player["shots_fired"] = player.get("shots_fired", 0) + 1
            player["shots_missed"] = player.get("shots_missed", 0) + 1
            player["confiscated_ammo"] = player.get("current_ammo", 0)
            player["confiscated_magazines"] = player.get("magazines", 0)
            player["current_ammo"] = 0
            player["gun_confiscated"] = True
            player["gun_confiscated_count"] = player.get("gun_confiscated_count", 0) + 1
            player["current_streak"] = 0
            self.db.save_database()
            result = {
                "success": False,
                "message_key": "bang_no_duck",
                "message_args": {"nick": nick},
            }
            new_ach = self._check_achievements(player, "confiscated")
            if new_ach:
                result["new_achievements"] = new_ach
            return result

        duck = self.ducks[channel_key][0]
        duck_type = duck.get("duck_type", "normal")

        player["current_ammo"] = player.get("current_ammo", 1) - 1
        player["shots_fired"] = player.get("shots_fired", 0) + 1

        # Accuracy calculation
        base_acc = self.bot.levels.get_modified_accuracy(player)
        scope_bonus = self._apply_scope_effect(player)
        hit_chance = max(5, min(100, base_acc + scope_bonus + self._luck_points(player))) / 100.0

        clover = self._get_active_effect(player, "clover_luck")
        if clover:
            try:
                min_hit = float(clover.get("min_hit_chance", 0.0) or 0.0)
            except (ValueError, TypeError):
                min_hit = 0.0
            hit_chance = max(hit_chance, max(0.0, min(min_hit, 1.0)))

        # Ninja dodge
        if duck_type == "ninja":
            dodge = float(duck.get("dodge_chance", 0.35))
            if random.random() < dodge:
                player["shots_missed"] = player.get("shots_missed", 0) + 1
                player["xp"] = max(0, player.get("xp", 0) - 1)
                player["current_streak"] = 0
                self.db.save_database()
                return {
                    "success": True,
                    "hit": False,
                    "message_key": "bang_ninja_dodge",
                    "message_args": {"nick": nick},
                }

        if random.random() < hit_chance:
            return self._process_hit(
                nick, channel, channel_key, player, duck, duck_type
            )
        else:
            return self._process_miss(nick, channel, channel_key, player)

    def _process_hit(self, nick, channel, channel_key, player, duck, duck_type):
        """Handle a successful shot."""
        xp_mod = self._critical_xp_multiplier(player)
        is_flock = duck.get("is_flock", False)

        # Boss duck — multi-contributor logic removed; boss duck no longer spawns.
        # Golden duck — multi-hit
        if duck_type == "golden":
            duck["current_hp"] -= 1
            xp_gained = int(
                self.bot.get_config(
                    "duck_types.golden.xp", self.bot.get_config("golden_duck_xp", 15)
                )
                * xp_mod
            )
            if duck["current_hp"] > 0:
                player["accuracy"] = min(
                    player.get("accuracy", 75)
                    + self.bot.get_config("gameplay.accuracy_gain_on_hit", 1),
                    self.bot.get_config("gameplay.max_accuracy", 100),
                )
                # Grant this hit's XP immediately so the balance matches what the
                # 'bang_hit_golden' message displays (previously this was silently
                # withheld until the killing blow, which then granted xp_gained * max_hp
                # in one lump sum - making every earlier "+xp" message a lie).
                player["xp"] = player.get("xp", 0) + xp_gained
                self.db.save_database()
                return {
                    "success": True,
                    "hit": True,
                    "message_key": "bang_hit_golden",
                    "message_args": {
                        "nick": nick,
                        "hp_remaining": duck["current_hp"],
                        "xp_gained": xp_gained,
                        "ducks_shot": player.get("ducks_shot", 0),
                    },
                }
            # Killed golden duck. Earlier hits already granted their own xp_gained above,
            # so the killing blow only grants xp_gained for this one hit (via the common
            # "Apply XP / stats" block below) - not xp_gained * max_hp, which would double
            # up the XP already credited for prior hits on the same duck.
            self.ducks[channel_key].pop(0)
            message_key = "bang_hit_golden_killed"
        elif duck_type in ("fast",):
            self.ducks[channel_key].pop(0)
            xp_gained = int(
                self.bot.get_config(
                    "duck_types.fast.xp", self.bot.get_config("fast_duck_xp", 12)
                )
                * xp_mod
            )
            message_key = "bang_hit_fast"
        elif duck_type == "ninja":
            self.ducks[channel_key].pop(0)
            xp_gained = int(self.bot.get_config("duck_types.ninja.xp", 15) * xp_mod)
            message_key = "bang_hit_ninja"
        elif duck_type == "flock":
            self.ducks[channel_key].pop(0)
            xp_gained = int(
                self.bot.get_config(
                    "duck_types.normal.xp", self.bot.get_config("normal_duck_xp", 10)
                )
                * xp_mod
            )
            message_key = "bang_hit_flock"
        else:  # normal
            self.ducks[channel_key].pop(0)
            xp_gained = int(
                self.bot.get_config(
                    "duck_types.normal.xp", self.bot.get_config("normal_duck_xp", 10)
                )
                * xp_mod
            )
            message_key = "bang_hit"

        # Apply XP / stats
        old_level = self.bot.levels.calculate_player_level(player)
        player["xp"] = player.get("xp", 0) + xp_gained
        player["ducks_shot"] = player.get("ducks_shot", 0) + 1
        player["current_streak"] = player.get("current_streak", 0) + 1
        if player["current_streak"] > player.get("best_streak", 0):
            player["best_streak"] = player["current_streak"]
        player["accuracy"] = min(
            player.get("accuracy", 75)
            + self.bot.get_config("gameplay.accuracy_gain_on_hit", 1),
            self.bot.get_config("gameplay.max_accuracy", 100),
        )
        new_level = self.bot.levels.calculate_player_level(player)
        if new_level != old_level:
            self.bot.levels.update_player_magazines(player)
        if self.bot.get_config("duck_spawning.rearm_on_duck_shot", False):
            self._rearm_all_disarmed_players(channel)

        dropped_item = self._check_item_drop(player, duck_type)
        new_ach = self._check_achievements(player, "duck_shot", duck_type=duck_type)
        self.db.save_database()

        # Global announcement for golden duck kill
        if duck_type == "golden" and message_key == "bang_hit_golden_killed":
            if self.bot.get_config("gameplay.global_announcements", False):
                for ch in list(self.bot.channels_joined):
                    if self._channel_key(ch) != self._channel_key(channel):
                        self.bot.send_message(
                            ch,
                            f"[Global] {nick} just slayed a Golden Duck in {channel}!",
                        )

        result = {
            "success": True,
            "hit": True,
            "message_key": message_key,
            "message_args": {
                "nick": nick,
                "xp_gained": xp_gained,
                "ducks_shot": player["ducks_shot"],
            },
        }
        if is_flock or duck_type == "flock":
            result["message_args"]["remaining_flock"] = len(
                self.ducks.get(channel_key, [])
            )
        if dropped_item:
            result["dropped_item"] = dropped_item
        if new_ach:
            result["new_achievements"] = new_ach
        return result

    def _process_miss(self, nick, channel, channel_key, player):
        """Handle a miss."""
        player["shots_missed"] = player.get("shots_missed", 0) + 1
        player["current_streak"] = 0

        # Check body armor before applying XP loss
        if self._consume_body_armor(player):
            self.db.save_database()
            new_ach = self._check_achievements(player, "armor_used")
            result = {
                "success": True,
                "hit": False,
                "message_key": "bang_miss_armored",
                "message_args": {"nick": nick},
            }
            if new_ach:
                result["new_achievements"] = new_ach
            return result

        player["xp"] = max(0, player.get("xp", 0) - 1)
        accuracy_loss = self.bot.get_config("gameplay.accuracy_loss_on_miss", 1)
        min_accuracy = self.bot.get_config("gameplay.min_accuracy", 30)
        player["accuracy"] = max(
            player.get("accuracy", 75) - accuracy_loss, min_accuracy
        )

        # Friendly fire chance
        friendly_fire_chance = 0.15
        if random.random() < friendly_fire_chance:
            armed_players = [
                (n, p)
                for n, p in self.db.get_players_for_channel(channel).items()
                if str(n).lower() != nick.lower()
                and not p.get("gun_confiscated", False)
                and p.get("current_ammo", 0) > 0
            ]
            if armed_players:
                victim_nick, victim_player = random.choice(armed_players)
                if self._check_insurance_protection(player, "friendly_fire"):
                    self.db.save_database()
                    return {
                        "success": True,
                        "hit": False,
                        "friendly_fire": True,
                        "victim": victim_nick,
                        "message_key": "bang_friendly_fire_insured",
                        "message_args": {"nick": nick, "victim": victim_nick},
                    }
                xp_loss = min(player.get("xp", 0) // 4, 25)
                player["xp"] = max(0, player.get("xp", 0) - xp_loss)
                player["confiscated_ammo"] = player.get("current_ammo", 0)
                player["confiscated_magazines"] = player.get("magazines", 0)
                player["current_ammo"] = 0
                player["gun_confiscated"] = True
                player["gun_confiscated_count"] = (
                    player.get("gun_confiscated_count", 0) + 1
                )
                self.db.save_database()
                return {
                    "success": True,
                    "hit": False,
                    "friendly_fire": True,
                    "victim": victim_nick,
                    "message_key": "bang_friendly_fire_penalty",
                    "message_args": {
                        "nick": nick,
                        "victim": victim_nick,
                        "xp_lost": xp_loss,
                    },
                }

        self.db.save_database()
        return {
            "success": True,
            "hit": False,
            "message_key": "bang_miss",
            "message_args": {"nick": nick},
        }

    # -----------------------------------------------------------------------
    # Befriending
    # -----------------------------------------------------------------------

    def befriend_duck(self, nick, channel, player):
        """Handle !bef command"""
        channel_key = self._channel_key(channel)

        if channel_key not in self.ducks or not self.ducks[channel_key]:
            return {
                "success": False,
                "message_key": "bef_no_duck",
                "message_args": {"nick": nick},
            }

        duck = self.ducks[channel_key][0]
        duck_type = duck.get("duck_type", "normal")

        # Trap effect on player: !bef fails, XP penalty
        trap = self._get_active_effect(player, "trap")
        if trap:
            player["temporary_effects"] = [
                e for e in player.get("temporary_effects", []) if e is not trap
            ]
            xp_loss = int(self.bot.get_config("duck_types.trap.xp_penalty", 5))
            player["xp"] = max(0, player.get("xp", 0) - xp_loss)
            self.db.save_database()
            return {
                "success": False,
                "message_key": "bef_trapped",
                "message_args": {
                    "nick": nick,
                    "xp_lost": xp_loss,
                    # `set_by` may exist as an empty string (the purchase path never
                    # fills it in), so `or` rather than a .get default.
                    "set_by": trap.get("set_by") or "someone",
                },
            }

        base_rate = self.bot.get_config("gameplay.befriend_success_rate", 75)
        try:
            base_rate = float(base_rate) if base_rate is not None else 75.0
        except (ValueError, TypeError):
            base_rate = 75.0
        level_modified_rate = self.bot.levels.get_modified_befriend_rate(
            player, base_rate
        )
        success_rate = (level_modified_rate + self._luck_points(player)) / 100.0
        success_rate = max(0.05, min(0.95, success_rate))

        clover = self._get_active_effect(player, "clover_luck")
        if clover:
            try:
                min_bef = float(clover.get("min_befriend_chance", 0.0) or 0.0)
            except (ValueError, TypeError):
                min_bef = 0.0
            success_rate = max(success_rate, max(0.0, min(min_bef, 1.0)))

        if random.random() < success_rate:
            xp_gained = self.bot.get_config("gameplay.befriend_xp", 5)

            if duck_type == "golden":
                # Golden ducks require multiple successful befriend rolls to fully tame,
                # mirroring !bang's multi-hit HP mechanic. Previously a single successful
                # roll instantly befriended the duck regardless of its remaining HP.
                duck["current_hp"] = duck.get("current_hp", 1) - 1
                if duck["current_hp"] > 0:
                    player["xp"] = player.get("xp", 0) + xp_gained
                    self.db.save_database()
                    return {
                        "success": True,
                        "befriended": False,
                        "message_key": "bef_success_golden",
                        "message_args": {
                            "nick": nick,
                            "xp_gained": xp_gained,
                            "hp_remaining": duck["current_hp"],
                        },
                    }

            self.ducks[channel_key].pop(0)
            old_level = self.bot.levels.calculate_player_level(player)
            player["xp"] = player.get("xp", 0) + xp_gained
            player["ducks_befriended"] = player.get("ducks_befriended", 0) + 1
            player["current_streak"] = player.get("current_streak", 0) + 1
            if player["current_streak"] > player.get("best_streak", 0):
                player["best_streak"] = player["current_streak"]
            new_level = self.bot.levels.calculate_player_level(player)
            if new_level != old_level:
                self.bot.levels.update_player_magazines(player)
            if self.bot.get_config("duck_spawning.rearm_on_duck_shot", False):
                self._rearm_all_disarmed_players(channel)
            new_ach = self._check_achievements(
                player, "duck_befriended", duck_type=duck_type
            )
            self.db.save_database()
            result = {
                "success": True,
                "befriended": True,
                "message_key": "bef_success",
                "message_args": {
                    "nick": nick,
                    "xp_gained": xp_gained,
                    "ducks_befriended": player["ducks_befriended"],
                },
            }
            if new_ach:
                result["new_achievements"] = new_ach
            return result
        else:
            player["current_streak"] = 0
            self.db.save_database()
            return {
                "success": True,
                "befriended": False,
                "message_key": "bef_failed",
                "message_args": {"nick": nick},
            }

    # -----------------------------------------------------------------------
    # Reloading
    # -----------------------------------------------------------------------

    def reload_gun(self, nick, channel, player):
        """Handle !reload command"""
        if player.get("gun_confiscated", False):
            return {
                "success": False,
                "message_key": "reload_not_armed",
                "message_args": {"nick": nick},
            }
        current_ammo = player.get("current_ammo", 0)
        bullets_per_mag = player.get("bullets_per_magazine", 6)
        if current_ammo >= bullets_per_mag:
            return {
                "success": False,
                "message_key": "reload_already_loaded",
                "message_args": {"nick": nick},
            }

        # Check if we need to auto-use a magazine from inventory
        if player.get("magazines", 1) <= 1:
            inventory = player.get("inventory", {})
            magazine_item_id = None
            if hasattr(self.bot, "shop") and self.bot.shop:
                for item_id_str, qty in inventory.items():
                    if qty > 0:
                        try:
                            item = self.bot.shop.get_item(int(item_id_str))
                            if item and item.get("type") == "magazine":
                                magazine_item_id = item_id_str
                                break
                        except ValueError:
                            pass

            if magazine_item_id:
                # Auto consume 1 magazine item
                inventory[magazine_item_id] -= 1
                if inventory[magazine_item_id] <= 0:
                    del inventory[magazine_item_id]
                player["inventory"] = inventory

                item_amount = self.bot.shop.get_item(int(magazine_item_id)).get(
                    "amount", 1
                )
                player["magazines"] = player.get("magazines", 1) + item_amount
            else:
                return {
                    "success": False,
                    "message_key": "reload_no_chargers",
                    "message_args": {"nick": nick},
                }

        player["current_ammo"] = bullets_per_mag
        player["magazines"] = player.get("magazines", 1) - 1

        # Count spare magazines after reload: level-slots + inventory Magazine items (by count, not amount)
        active_spares = max(0, player.get("magazines", 1) - 1)
        inv_mags = 0
        if hasattr(self.bot, "shop") and self.bot.shop:
            inventory = player.get("inventory", {})
            for item_id_str, qty in inventory.items():
                if qty > 0:
                    try:
                        item = self.bot.shop.get_item(int(item_id_str))
                        if item and item.get("type") == "magazine":
                            inv_mags += qty
                    except ValueError:
                        pass
        total_spares = active_spares + inv_mags

        self.db.save_database()
        return {
            "success": True,
            "message_key": "reload_success",
            "message_args": {
                "nick": nick,
                "ammo": player["current_ammo"],
                "max_ammo": bullets_per_mag,
                "chargers": total_spares,
            },
        }

    # -----------------------------------------------------------------------
    # Achievement system
    # -----------------------------------------------------------------------

    def _check_achievements(self, player, event: str, **context) -> list:
        """Check and award any newly earned achievements. Returns list of new achievement dicts."""
        earned_ids = {
            a["id"] for a in player.get("achievements", []) if isinstance(a, dict)
        }
        new_achievements = []

        def _award(ach_id):
            if ach_id not in earned_ids and ach_id in ACHIEVEMENTS:
                ach = dict(ACHIEVEMENTS[ach_id])
                ach["id"] = ach_id
                ach["earned_at"] = time.time()
                player.setdefault("achievements", []).append(ach)
                earned_ids.add(ach_id)
                new_achievements.append(ach)
                self.logger.info(
                    f"Achievement unlocked for {player.get('nick', '?')}: {ach['name']}"
                )

        ducks_shot = player.get("ducks_shot", 0)
        ducks_befriended = player.get("ducks_befriended", 0)
        streak = player.get("current_streak", 0)
        confiscations = player.get("gun_confiscated_count", 0)
        xp_spent = player.get("total_xp_spent", 0)
        daily_streak = player.get("daily_streak", 0)
        duck_type = context.get("duck_type", "")

        if event == "duck_shot":
            if ducks_shot >= 1:
                _award("first_blood")
            if ducks_shot >= 100:
                _award("century_hunter")
            if ducks_shot >= 500:
                _award("legendary")
            if streak >= 10:
                _award("sharpshooter")
            if duck_type == "golden":
                _award("golden_slayer")
            if duck_type == "ninja":
                _award("ninja_slayer")
            if duck_type in ("flock",):
                _award("flock_master")
        elif event == "duck_befriended":
            if ducks_befriended >= 50:
                _award("duck_whisperer")
        elif event == "confiscated":
            if confiscations >= 10:
                _award("trigger_happy")
        elif event == "xp_spent":
            if xp_spent >= 500:
                _award("high_roller")
        elif event == "daily":
            if daily_streak >= 7:
                _award("daily_devotee")
        elif event == "armor_used":
            _award("survivor")
        elif event == "mystery_box":
            _award("mystery_lover")

        return new_achievements

    # -----------------------------------------------------------------------
    # Hunting dog
    # -----------------------------------------------------------------------

    def _trigger_hunting_dog(self, channel: str, duck: dict) -> bool:
        """
        Check if any player in the channel has a hunting dog effect active.
        If so, consume one use and immediately re-spawn the duck.
        Returns True if the dog retrieved the duck (caller skips fly-away msg).
        """
        try:
            current_time = time.time()
            for _nick, player_data in self.db.get_players_for_channel(channel).items():
                effects = player_data.get("temporary_effects", [])
                for effect in effects:
                    if (
                        effect.get("type") == "second_chance"
                        and effect.get("expires_at", 0) > current_time
                    ):
                        # Consume the dog
                        player_data["temporary_effects"] = [
                            e for e in effects if e is not effect
                        ]
                        # Re-add the duck to the channel
                        channel_key = self._channel_key(channel)
                        if channel_key not in self.ducks:
                            self.ducks[channel_key] = []
                        new_duck = dict(duck)
                        new_duck["spawn_time"] = current_time  # Reset timeout
                        self.ducks[channel_key].append(new_duck)
                        msg = self.bot.messages.get("hunting_dog_retrieves")
                        if msg.startswith("[Missing"):
                            msg = "A hunting dog fetches the duck back! It's still out there!"
                        self.bot.send_message(channel, msg)
                        return True
        except Exception as e:
            self.logger.error(f"Error checking hunting dog: {e}")
        return False

    # -----------------------------------------------------------------------
    # Effect helpers
    # -----------------------------------------------------------------------

    def _apply_scope_effect(self, player) -> int:
        """Return scope accuracy bonus and decrement shots_remaining."""
        effect = self._get_active_effect(player, "temporary_accuracy")
        if not effect:
            return 0
        bonus = int(effect.get("accuracy_bonus", 20))
        shots_left = effect.get("shots_remaining", 0) - 1
        if shots_left <= 0:
            player["temporary_effects"] = [
                e for e in player.get("temporary_effects", []) if e is not effect
            ]
        else:
            effect["shots_remaining"] = shots_left
        return bonus

    def _consume_body_armor(self, player) -> bool:
        """If player has active body armor, consume it and return True."""
        effect = self._get_active_effect(player, "xp_shield")
        if not effect:
            return False
        player["temporary_effects"] = [
            e for e in player.get("temporary_effects", []) if e is not effect
        ]
        return True

    def _get_active_spawn_multiplier(self, channel=None):
        """Get the current spawn rate multiplier from active bread effects.

        When *channel* is provided, only players in that channel are checked so
        that using bread in one channel doesn't speed up spawns everywhere.
        """
        max_multiplier = 1.0
        current_time = time.time()
        try:
            if channel:
                players = self.db.get_players_for_channel(channel)
                player_iter = players.values()
            else:
                player_iter = (
                    pd for _ch, _pn, pd in self.db.iter_all_players()
                )
            for player_data in player_iter:
                for effect in player_data.get("temporary_effects", []):
                    if (
                        effect.get("type") == "attract_ducks"
                        and effect.get("expires_at", 0) > current_time
                    ):
                        max_multiplier = max(
                            max_multiplier, effect.get("spawn_multiplier", 1.0)
                        )
        except Exception as e:
            self.logger.error(f"Error getting spawn multiplier: {e}")
        return max_multiplier

    def _is_player_wet(self, player):
        current_time = time.time()
        for effect in player.get("temporary_effects", []):
            if (
                effect.get("type") == "wet_clothes"
                and effect.get("expires_at", 0) > current_time
            ):
                return True
        return False

    def _check_insurance_protection(self, player, protection_type):
        current_time = time.time()
        try:
            for effect in player.get("temporary_effects", []):
                if (
                    effect.get("type") == "insurance"
                    and effect.get("protection") == protection_type
                    and effect.get("expires_at", 0) > current_time
                ):
                    return True
        except Exception as e:
            self.logger.error(f"Error checking insurance: {e}")
        return False

    def _clean_expired_effects(self):
        """Remove expired temporary effects from all players.

        Legacy accuracy/jam sabotages mutated stored stats. Reconcile restores
        those stats before the expired marker is dropped, including after a
        restart when the timeout loop is the first thing to touch the record.
        """
        current_time = time.time()
        try:
            max_accuracy = 100
            try:
                max_accuracy = int(
                    self.bot.get_config("gameplay.max_accuracy", 100) or 100
                )
            except (TypeError, ValueError, AttributeError):
                max_accuracy = 100
            for _ch, player_name, player_data in self.db.iter_all_players():
                if not isinstance(player_data, dict):
                    continue
                before = list(player_data.get("temporary_effects", []) or [])
                changed = reconcile_temporary_effects(
                    player_data, now=current_time, max_accuracy=max_accuracy
                )
                if changed:
                    after = player_data.get("temporary_effects", [])
                    if len(after) != len(before):
                        self.logger.debug(f"Cleaned expired effects for {player_name}")
        except Exception as e:
            self.logger.error(f"Error cleaning expired effects: {e}")

    def _get_active_effect(self, player, effect_type: str):
        """Return the first active effect matching effect_type, or None."""
        try:
            current_time = time.time()
            for effect in player.get("temporary_effects", []):
                if (
                    isinstance(effect, dict)
                    and effect.get("type") == effect_type
                    and effect.get("expires_at", 0) > current_time
                ):
                    return effect
        except Exception:
            pass
        return None

    # -----------------------------------------------------------------------
    # Item drops
    # -----------------------------------------------------------------------

    def _resolve_drop_settings(self, duck_type: str):
        """Return ``(drop_chance, drop_table)`` for one killing shot.

        A non-empty ``item_drops.<type>_duck_drops`` list is that type's loot,
        including an explicit ``drop_chance`` of 0. That zero skips ordinary
        rolls; the check is ``random > chance``, so an exact 0.0 still drops.
        When that type has no table, both values come from the normal duck.
        Flock members are normal ducks and have no table of their own, so they
        use this path. The same fallback covers any other type that was never
        given a table. Chance and table are not mixed: a type either has its
        own loot or it uses the normal duck's.
        """
        normal_chance = self.bot.get_config("duck_types.normal.drop_chance", 0.0)
        normal_table = self.bot.get_config("item_drops.normal_duck_drops", [])
        if not isinstance(normal_table, list):
            normal_table = []

        if not duck_type or duck_type == "normal":
            return normal_chance, normal_table

        table = self.bot.get_config(f"item_drops.{duck_type}_duck_drops", None)
        if isinstance(table, list) and table:
            chance = self.bot.get_config(
                f"duck_types.{duck_type}.drop_chance", normal_chance
            )
            return chance, table

        return normal_chance, normal_table

    def _check_item_drop(self, player, duck_type):
        """Check for item drops and add to player inventory. Returns drop info or None.

        Called once per killing shot. Misses, ninja dodges, befriends, fly-aways,
        and a golden duck's non-killing hits do not call this.
        """
        try:
            drop_chance, drop_table = self._resolve_drop_settings(duck_type)
            try:
                drop_chance = float(drop_chance)
            except (TypeError, ValueError):
                return None
            if random.random() > drop_chance:
                return None
            if not drop_table:
                return None
            total_weight = sum(item.get("weight", 1) for item in drop_table)
            if total_weight <= 0:
                return None
            random_weight = random.randint(1, total_weight)
            current_weight = 0
            for drop_item in drop_table:
                current_weight += drop_item.get("weight", 1)
                if random_weight <= current_weight:
                    item_id = drop_item.get("item_id")
                    if item_id:
                        item_info = (
                            self.bot.shop.get_item(item_id)
                            if hasattr(self.bot, "shop") and self.bot.shop
                            else None
                        )
                        if not item_info or not item_info.get("name"):
                            self.logger.warning(
                                f"Drop table for {duck_type} contains item_id {item_id} with no valid shop item name; skipping drop."
                            )
                            return None
                        inventory = player.get("inventory", {})
                        # Respect inventory limits (same caps the shop enforces)
                        max_total = int(
                            self.bot.get_config("limits.max_inventory_items", 20)
                        )
                        if sum(inventory.values()) >= max_total:
                            self.logger.debug(
                                f"Inventory full for {player.get('nick', '?')}, drop discarded"
                            )
                            return None
                        inventory[str(item_id)] = inventory.get(str(item_id), 0) + 1
                        player["inventory"] = inventory
                        item_name = item_info["name"]
                        self.logger.info(
                            f"Duck dropped {item_name} for {player.get('nick', '?')}"
                        )
                        return {
                            "item_id": item_id,
                            "item_name": item_name,
                            "duck_type": duck_type,
                        }
                    break
        except Exception as e:
            self.logger.error(f"Error in _check_item_drop: {e}")
        return None

    # -----------------------------------------------------------------------
    # Misc helpers
    # -----------------------------------------------------------------------

    def _rearm_all_disarmed_players(self, channel):
        try:
            rearmed = 0
            for _pn, player_data in self.db.get_players_for_channel(channel).items():
                if player_data.get("gun_confiscated", False):
                    player_data["gun_confiscated"] = False
                    self.bot.levels.update_player_magazines(
                        player_data, full_reload=True
                    )
                    player_data["current_ammo"] = player_data.get(
                        "bullets_per_magazine", 6
                    )
                    rearmed += 1
            if rearmed > 0:
                self.logger.info(f"Auto-rearmed {rearmed} players after duck shot")
        except Exception as e:
            self.logger.error(f"Error in _rearm_all_disarmed_players: {e}")
