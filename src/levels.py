"""
Level system for DuckHunt Bot
Manages player levels and difficulty scaling
"""

import json
import logging
import os
from typing import Any, Dict, Optional

from .effects import (
    DEFAULT_MIN_ACCURACY,
    accuracy_delta_from_effects,
    jam_delta_from_effects,
    reconcile_temporary_effects,
)


# Historical player_defaults.jam_chance. Saved player records stored an absolute
# jam percentage (15 untouched, lower after a Gun Brush). Level tables later became
# the base jam rate, but brushes kept writing the old absolute field. The delta
# from this baseline is the permanent modifier so already-purchased brushes still
# count, and an untouched 15 does not add jam on top of the level.
LEGACY_JAM_BASELINE = 15


def legacy_jam_modifier(player: Dict[str, Any]) -> int:
    """Permanent jam adjustment implied by a pre-modifier player record.

    Returns 0 when the record has no legacy absolute (or it is still the
    historical baseline). A stored 0 — the floor a brush can reach — is -15,
    i.e. the brushes that player already paid for.
    """
    if not isinstance(player, dict):
        return 0
    if "jam_chance" not in player or player.get("jam_chance") is None:
        return 0
    try:
        legacy = int(float(player.get("jam_chance")))
    except (TypeError, ValueError):
        return 0
    legacy = max(0, min(100, legacy))
    return max(-100, min(100, legacy - LEGACY_JAM_BASELINE))


def coerce_jam_modifier(player: Dict[str, Any]) -> int:
    """Return the player's permanent jam modifier, migrating the legacy field once."""
    if not isinstance(player, dict):
        return 0
    if "jam_modifier" in player:
        try:
            modifier = int(float(player.get("jam_modifier")))
        except (TypeError, ValueError):
            modifier = 0
    else:
        modifier = legacy_jam_modifier(player)
        player["jam_modifier"] = modifier
    modifier = max(-100, min(100, modifier))
    player["jam_modifier"] = modifier
    return modifier


class LevelManager:
    """Manages the DuckHunt level system and difficulty scaling"""

    def __init__(
        self, levels_file: str = "levels.json", min_accuracy: int = DEFAULT_MIN_ACCURACY
    ):
        self.levels_file = levels_file
        self.levels_data = {}
        self.logger = logging.getLogger("DuckHuntBot.Levels")
        try:
            self.min_accuracy = int(min_accuracy)
        except (TypeError, ValueError):
            self.min_accuracy = DEFAULT_MIN_ACCURACY
        self.load_levels()

    def load_levels(self):
        """Load level definitions from JSON file"""
        try:
            if os.path.exists(self.levels_file):
                with open(self.levels_file, "r", encoding="utf-8") as f:
                    self.levels_data = json.load(f)
                    level_count = len(self.levels_data.get("levels", {}))
                    self.logger.info(
                        f"Loaded {level_count} levels from {self.levels_file}"
                    )
            else:
                # Fallback levels if file doesn't exist
                self.levels_data = self._get_default_levels()
                self.logger.warning(
                    f"{self.levels_file} not found, using default levels"
                )
        except Exception as e:
            self.logger.error(f"Error loading levels: {e}, using defaults")
            self.levels_data = self._get_default_levels()

    def _get_default_levels(self) -> Dict[str, Any]:
        """Default fallback level system"""
        return {
            "level_calculation": {
                "method": "xp",
                "description": "Level based on XP earned",
            },
            "levels": {
                "1": {
                    "name": "Duck Novice",
                    "min_xp": 0,
                    "max_xp": 49,
                    "befriend_success_rate": 85,
                    "accuracy_modifier": 5,
                    "duck_spawn_speed_modifier": 1.0,
                    "description": "Just starting out",
                },
                "2": {
                    "name": "Duck Hunter",
                    "min_xp": 50,
                    "max_xp": 299,
                    "befriend_success_rate": 75,
                    "accuracy_modifier": 0,
                    "duck_spawn_speed_modifier": 0.8,
                    "description": "Getting experienced",
                },
            },
        }

    def calculate_player_level(self, player: Dict[str, Any]) -> int:
        """Calculate a player's current level based on their stats"""
        method = self.levels_data.get("level_calculation", {}).get("method", "xp")

        if method == "xp":
            player_xp = player.get("xp", 0)
        elif method == "total_ducks":
            # Fallback to duck-based calculation if specified
            total_ducks = player.get("ducks_shot", 0) + player.get(
                "ducks_befriended", 0
            )
            player_xp = total_ducks  # Use duck count as if it were XP
        else:
            player_xp = player.get("xp", 0)

        # Find the appropriate level
        levels = self.levels_data.get("levels", {})
        for level_num in sorted(levels.keys(), key=int, reverse=True):
            level_data = levels[level_num]
            # Check for XP-based thresholds first, fallback to duck-based
            min_threshold = level_data.get("min_xp", level_data.get("min_ducks", 0))
            if player_xp >= min_threshold:
                return int(level_num)

        return 1  # Default to level 1

    def get_level_data(self, level: int) -> Optional[Dict[str, Any]]:
        """Get level data for a specific level"""
        return self.levels_data.get("levels", {}).get(str(level))

    def get_player_level_info(self, player: Dict[str, Any]) -> Dict[str, Any]:
        """Get complete level information for a player"""
        level = self.calculate_player_level(player)
        level_data = self.get_level_data(level)

        if not level_data:
            return {
                "level": 1,
                "name": "Duck Novice",
                "description": "Default level",
                "befriend_success_rate": 75,
                "accuracy_modifier": 0,
                "duck_spawn_speed_modifier": 1.0,
                "magazines": 3,
                "bullets_per_magazine": 6,
            }

        method = self.levels_data.get("level_calculation", {}).get("method", "xp")
        if method == "xp":
            current_value = player.get("xp", 0)
            value_type = "xp"
        else:
            current_value = player.get("ducks_shot", 0) + player.get(
                "ducks_befriended", 0
            )
            value_type = "ducks"

        # Calculate progress to next level
        next_level_data = self.get_level_data(level + 1)
        if next_level_data:
            threshold_key = f"min_{value_type}" if value_type == "xp" else "min_ducks"
            next_threshold = next_level_data.get(threshold_key, 0)
            needed_for_next = next_threshold - current_value
            next_level_name = next_level_data.get("name", f"Level {level + 1}")
        else:
            needed_for_next = 0
            next_level_name = "Max Level"

        return {
            "level": level,
            "name": level_data.get("name", f"Level {level}"),
            "description": level_data.get("description", ""),
            "befriend_success_rate": level_data.get("befriend_success_rate", 75),
            "accuracy_modifier": level_data.get("accuracy_modifier", 0),
            "duck_spawn_speed_modifier": level_data.get(
                "duck_spawn_speed_modifier", 1.0
            ),
            "magazines": level_data.get("magazines", 3),
            "bullets_per_magazine": level_data.get("bullets_per_magazine", 6),
            "current_xp": player.get("xp", 0),
            "total_ducks": player.get("ducks_shot", 0)
            + player.get("ducks_befriended", 0),
            "needed_for_next": max(0, needed_for_next),
            "next_level_name": next_level_name,
            "value_type": value_type,
        }

    def get_modified_accuracy(self, player: Dict[str, Any]) -> int:
        """Get player's accuracy modified by their level and active sabotage.

        Temporary accuracy reductions apply here while they are active, so the
        stored ``accuracy`` field stays the hunter's real stat. The result is
        clamped to ``min_accuracy`` (default 30) so a high-level hunter who
        drops near the floor still has a playable hit chance.
        """
        if isinstance(player, dict):
            reconcile_temporary_effects(player)
        try:
            base_accuracy = int(player.get("accuracy", 75))
        except (TypeError, ValueError, AttributeError):
            base_accuracy = 75
        base_accuracy += accuracy_delta_from_effects(player)
        level_info = self.get_player_level_info(player)
        modifier = level_info.get("accuracy_modifier", 0)

        modified_accuracy = base_accuracy + modifier
        floor = (
            self.min_accuracy
            if isinstance(self.min_accuracy, int)
            else DEFAULT_MIN_ACCURACY
        )
        if floor < 1:
            floor = 1
        if floor > 100:
            floor = 100
        return max(floor, min(100, modified_accuracy))

    def get_modified_befriend_rate(
        self, player: Dict[str, Any], base_rate: float = 75.0
    ) -> float:
        """Get player's befriend success rate modified by their level"""
        level_info = self.get_player_level_info(player)
        level_rate = level_info.get("befriend_success_rate", base_rate)

        # Return as percentage (0-100) - these will be configurable later if bot reference is available
        return max(5.0, min(95.0, level_rate))

    def get_jam_chance(self, player: Dict[str, Any]) -> float:
        """Effective jam chance used for both the !bang roll and stat display.

        Level tables supply the base chance. Gun brushes and jam resistance
        persist as ``jam_modifier`` (a percentage-point delta, negative when
        the gun is cleaner). Active jam sabotage adds on top of that while the
        effect lasts. The roll clamps at 0, so 0 means the gun cannot jam.
        The modifier is kept in full when the current level's base is already
        lower than the brush, so it still applies after leveling.
        """
        player = player if isinstance(player, dict) else {}
        if player:
            reconcile_temporary_effects(player)
        level_info = self.get_player_level_info(player)
        level_data = self.get_level_data(level_info["level"])
        has_level_jam = isinstance(level_data, dict) and "jam_chance" in level_data

        if not has_level_jam:
            # No level base: the stored absolute (legacy field) is the whole chance.
            try:
                absolute = float(player.get("jam_chance", 5))
            except (TypeError, ValueError):
                absolute = 5.0
            return max(0.0, min(100.0, absolute + jam_delta_from_effects(player)))

        try:
            base = float(level_data["jam_chance"])
        except (TypeError, ValueError):
            base = 0.0
        modifier = coerce_jam_modifier(player)
        return max(0.0, min(100.0, base + modifier + jam_delta_from_effects(player)))

    def get_duck_spawn_modifier(self, player_levels: list) -> float:
        """Speed factor for the channel's highest level.

        The spawn loop divides the rolled wait by this value. 1.0 leaves the
        wait alone. 0.4 makes that wait 2.5 times longer. Bread progress is
        applied afterwards, one second at a time.
        """
        if not player_levels:
            return 1.0

        # Highest level in the channel sets the pace for everyone there.
        max_level = max(player_levels)
        level_data = self.get_level_data(max_level)

        if level_data:
            return level_data.get("duck_spawn_speed_modifier", 1.0)

        return 1.0

    def reload_levels(self) -> int:
        """Reload levels from file and return count"""
        old_count = len(self.levels_data.get("levels", {}))
        self.load_levels()
        new_count = len(self.levels_data.get("levels", {}))
        self.logger.info(f"Levels reloaded: {old_count} -> {new_count} levels")
        return new_count

    def update_player_magazines(
        self, player: Dict[str, Any], full_reload: bool = False
    ) -> Dict[str, Any]:
        """Update player's magazine count based on their current level.

        If `full_reload` is True, skip carrying over existing ammo and just give the
        player a full magazine plus all spare magazines at their level's capacity. This
        is for rearm-style flows (admin `!rearm`, auto-rearm-on-duck-shot) that are meant
        to fully restore the player's loadout, as opposed to a level-up recalculation
        (the default/prorated behavior below), which must never grant free ammo by
        rounding a partial carry-over up to a full magazine.
        """
        level_info = self.get_player_level_info(player)
        level_magazines = level_info.get("magazines", 3)
        level_bullets_per_mag = level_info.get("bullets_per_magazine", 6)

        # Get current magazine status
        current_magazines = player.get("magazines", 3)
        current_ammo = player.get("current_ammo", 6)
        current_bullets_per_mag = player.get("bullets_per_magazine", 6)

        # Calculate total bullets they currently have
        total_current_bullets = (
            current_ammo + max(0, current_magazines - 1) * current_bullets_per_mag
        )

        # Update magazine system to level requirements
        player["bullets_per_magazine"] = level_bullets_per_mag

        if full_reload:
            player["magazines"] = level_magazines
            player["current_ammo"] = level_bullets_per_mag
            return {
                "old_magazines": current_magazines,
                "new_magazines": level_magazines,
                "old_total_bullets": total_current_bullets,
                "new_total_bullets": level_magazines * level_bullets_per_mag,
                "current_ammo": player["current_ammo"],
            }

        # Redistribute bullets across new magazine system
        max_total_bullets = level_magazines * level_bullets_per_mag
        new_total_bullets = min(total_current_bullets, max_total_bullets)

        # Calculate how to distribute bullets. `new_magazines` is the TOTAL magazine count
        # (including the currently-loaded one), derived from how many bullets the player
        # actually carries over - it must never be rounded UP past that, or leveling up
        # would silently grant free ammo in the form of extra full "spare" magazines the
        # player never earned.
        if new_total_bullets <= 0:
            player["current_ammo"] = 0
            new_magazines = 1
        elif new_total_bullets <= level_bullets_per_mag:
            # All bullets fit in current magazine; no full spare magazines earned
            player["current_ammo"] = new_total_bullets
            new_magazines = 1
        else:
            # Fill current magazine, then only count *full* spare magazines from the
            # remainder (floor division - never round partial magazines up to a full one)
            player["current_ammo"] = level_bullets_per_mag
            remaining_after_current = new_total_bullets - level_bullets_per_mag
            spare_full_magazines = remaining_after_current // level_bullets_per_mag
            new_magazines = 1 + spare_full_magazines

        new_magazines = max(1, min(new_magazines, level_magazines))
        player["magazines"] = new_magazines

        return {
            "old_magazines": current_magazines,
            "new_magazines": new_magazines,
            "old_total_bullets": total_current_bullets,
            "new_total_bullets": new_total_bullets,
            "current_ammo": player["current_ammo"],
        }
