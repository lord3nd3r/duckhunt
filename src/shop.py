"""
Shop system for DuckHunt Bot
Handles loading items, purchasing, and item effects including player-vs-player actions
"""

import json
import logging
import os
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from .effects import (
    DEFAULT_MIN_ACCURACY,
    effective_base_accuracy,
    reconcile_temporary_effects,
)
from .levels import coerce_jam_modifier


class ShopManager:
    """Manages the DuckHunt shop system"""

    # Known legacy item definitions so existing inventories preserve real names
    # instead of displaying generic numbers like 'Item #6'.
    LEGACY_ITEMS: Dict[int, Dict[str, Any]] = {
        3: {"name": "Sand", "type": "sabotage_jam", "amount": 15},
        6: {
            "name": "Hunter's Insurance",
            "type": "insurance",
            "duration": 86400,
            "protection": "friendly_fire",
        },
        8: {"name": "Bucket of Water", "type": "splash_water"},
        9: {"name": "Dry Clothes", "type": "dry_clothes"},
        10: {
            "name": "4-Leaf Clover",
            "type": "clover_luck",
            "duration": 600,
            "min_hit_chance": 0.95,
            "min_befriend_chance": 0.95,
        },
        11: {"name": "Binoculars", "type": "reveal_duck"},
        12: {
            "name": "Hunting Dog",
            "type": "second_chance",
            "duration": 43200,
        },
        15: {"name": "Decoy Trap", "type": "trap", "duration": 1800},
        16: {"name": "Mystery Box", "type": "mystery"},
    }

    def __init__(
        self, shop_file: str = "shop.json", levels_manager=None, config=None
    ):
        self.shop_file = shop_file
        self.levels = levels_manager
        self.items = {}
        self.logger = logging.getLogger("DuckHuntBot.Shop")
        # The bot passes the config it already loaded (cwd config.json). Reading a
        # second config.json from the repo root made shop limits disagree with the
        # bot whenever the process was not started in the repo directory.
        self._config = config if isinstance(config, dict) else None
        # Load inventory limits once at startup instead of on every purchase
        self.max_per_item = 99
        self.max_total_items = 20
        self._load_inventory_limits()
        self.load_items()

    def _load_inventory_limits(self):
        """Load inventory limit config once at startup (avoids per-purchase disk reads)."""
        config = self._config
        if not isinstance(config, dict):
            return
        try:
            limits = config.get("limits", {})
            if not isinstance(limits, dict):
                return
            self.max_total_items = limits.get(
                "max_inventory_items", self.max_total_items
            )
            self.max_per_item = limits.get("max_per_item_type", self.max_per_item)
        except Exception:
            # Defaults already set in __init__; silently keep them
            pass

    def load_items(self):
        """Load shop items from JSON file"""
        try:
            if os.path.exists(self.shop_file):
                with open(self.shop_file, "r", encoding="utf-8") as f:
                    shop_data = json.load(f)
                    # Convert string keys to integers for easier handling
                    self.items = {
                        int(k): v for k, v in shop_data.get("items", {}).items()
                    }
                    self.logger.info(
                        f"Loaded {len(self.items)} shop items from {self.shop_file}"
                    )
            else:
                # Fallback items if file doesn't exist
                self.items = self._get_default_items()
                self.logger.warning(f"{self.shop_file} not found, using default items")
        except Exception as e:
            self.logger.error(f"Error loading shop items: {e}, using defaults")
            self.items = self._get_default_items()

    def _get_default_items(self) -> Dict[int, Dict[str, Any]]:
        """Default fallback shop items matching shop.json"""
        return {
            1: {
                "name": "Single Bullet",
                "price": 5,
                "description": "1 extra bullet",
                "type": "ammo",
                "amount": 1,
            },
            2: {
                "name": "Magazine",
                "price": 15,
                "description": "1 extra magazine",
                "type": "magazine",
                "amount": 1,
            },
            4: {
                "name": "Gun Brush",
                "price": 20,
                "description": "Clean your gun - decreases jam chance by 10%",
                "type": "clean_gun",
                "amount": -10,
            },
            5: {
                "name": "Bread",
                "price": 50,
                "description": "Attract ducks - increases duck spawn rate for 20 minutes",
                "type": "attract_ducks",
                "duration": 1200,
                "spawn_multiplier": 2.0,
            },
            7: {
                "name": "Buy Gun Back",
                "price": 40,
                "description": "Get your confiscated gun back with the same ammo it had when taken",
                "type": "buy_gun_back",
            },
            13: {
                "name": "Scope",
                "price": 60,
                "description": "Precision scope: +20% accuracy for your next 5 shots",
                "type": "temporary_accuracy",
                "amount": 20,
                "shots": 5,
                "duration": 43200,
            },
            14: {
                "name": "Body Armor",
                "price": 100,
                "description": "Absorbs your next XP loss event (misfire penalty, etc.)",
                "type": "xp_shield",
                "duration": 86400,
            },
        }

    def get_items(self) -> Dict[int, Dict[str, Any]]:
        """Get all shop items"""
        return self.items.copy()

    def get_item(self, item_id: Any) -> Optional[Dict[str, Any]]:
        """Get a specific shop item by ID (checks active shop items, then legacy items)."""
        try:
            iid = int(item_id)
        except (ValueError, TypeError):
            return None
        if iid in self.items:
            return self.items[iid]
        return self.LEGACY_ITEMS.get(iid)

    def get_item_name(self, item_id: Any) -> Optional[str]:
        """Get the human-readable name of an item by ID, or None if unknown."""
        item = self.get_item(item_id)
        if item and "name" in item:
            return item["name"]
        return None

    @staticmethod
    def _name_words(name: str) -> List[str]:
        cleaned = []
        for ch in name.lower():
            cleaned.append(ch if ch.isalnum() else " ")
        return [w for w in "".join(cleaned).split(" ") if w]

    def _iter_catalog(self):
        """Active items first, then legacy definitions not currently for sale."""
        for iid, item in self.items.items():
            yield iid, item
        for iid, item in self.LEGACY_ITEMS.items():
            if iid not in self.items:
                yield iid, item

    def _word_match(self, query: str, name: str) -> bool:
        """True when every query word is a full word of the item name, in order."""
        q_words = self._name_words(query)
        n_words = self._name_words(name)
        if not q_words or not n_words or len(q_words) > len(n_words):
            return False
        if len(q_words) == 1:
            return q_words[0] in n_words
        for i in range(len(n_words) - len(q_words) + 1):
            if n_words[i : i + len(q_words)] == q_words:
                return True
        return False

    def find_item(self, query: Any) -> Optional[Tuple[int, Dict[str, Any]]]:
        """Find an item by id, exact name/type, or an unambiguous full-word name.

        Substring matches are intentionally not used: ``a`` is contained in
        ``Magazine`` and ``gun`` is contained in both ``Gun Brush`` and
        ``Buy Gun Back``. A query that matches more than one item returns None
        so the caller does not buy or use the wrong thing.
        """
        if query is None:
            return None
        if isinstance(query, bool):
            return None
        if isinstance(query, int):
            item = self.get_item(query)
            return (query, item) if item else None

        q_str = str(query).strip()
        if not q_str:
            return None

        # ASCII digits only. str.isdigit() is true for superscripts such as "²",
        # and int() then raises ValueError.
        if q_str.isascii() and q_str.isdigit():
            iid = int(q_str)
            item = self.get_item(iid)
            if item:
                return (iid, item)
            return None

        q_lower = q_str.lower()
        catalog = list(self._iter_catalog())

        for iid, item in catalog:
            if item.get("name", "").lower() == q_lower:
                return (iid, item)

        type_hits = [
            (iid, item)
            for iid, item in catalog
            if item.get("type", "").lower() == q_lower
        ]
        if len(type_hits) == 1:
            return type_hits[0]
        if len(type_hits) > 1:
            return None

        word_hits = [
            (iid, item)
            for iid, item in catalog
            if self._word_match(q_lower, item.get("name", ""))
        ]
        if len(word_hits) == 1:
            return word_hits[0]
        return None

    def get_all_valid_ids(self) -> Set[str]:
        """Return all valid item IDs (active and legacy) as strings."""
        return {str(k) for k in self.items.keys()} | {
            str(k) for k in self.LEGACY_ITEMS.keys()
        }

    def is_valid_item(self, item_id: int) -> bool:
        """Check if item ID exists"""
        return item_id in self.items

    def can_afford(self, player_xp: int, item_id: int) -> bool:
        """Check if player can afford an item"""
        item = self.get_item(item_id)
        if not item:
            return False
        return player_xp >= item["price"]

    def _check_item_usable(
        self, item: Dict[str, Any], affected_player: Dict[str, Any]
    ) -> Optional[str]:
        """Check if an item would actually do something useful for the affected player.

        Returns None if the item is usable, or an error message string if it would be wasted.
        This is called BEFORE consuming inventory items or deducting XP.
        """
        item_type = item.get("type", "unknown")

        if item_type == "ammo":
            current_ammo = affected_player.get("current_ammo", 0)
            bullets_per_mag = affected_player.get("bullets_per_magazine", 6)
            if current_ammo >= bullets_per_mag:
                return (
                    f"Magazine is already full ({bullets_per_mag}/{bullets_per_mag})!"
                )

        elif item_type == "magazine":
            if self.levels:
                current_magazines = affected_player.get("magazines", 1)
                level_info = self.levels.get_player_level_info(affected_player)
                max_magazines = level_info.get("magazines", 3)
                if current_magazines >= max_magazines:
                    return f"Already at maximum magazines ({max_magazines}) for current level!"

        elif item_type == "accuracy":
            current_accuracy = effective_base_accuracy(affected_player)
            if current_accuracy >= 100:
                return "Accuracy is already at 100%!"

        elif item_type == "clean_gun":
            if self._effective_jam(affected_player) <= 0:
                return "Gun jam chance is already at 0% — no need to clean!"

        elif item_type == "jam_resistance":
            if self._effective_jam(affected_player) <= 0:
                return "Gun jam chance is already at 0%!"

        elif item_type == "critical_hit":
            current_crit = affected_player.get("critical_chance", 0)
            if current_crit >= 25:
                return "Critical hit chance is already at maximum (25%)!"

        elif item_type == "sabotage_jam":
            if isinstance(affected_player, dict):
                reconcile_temporary_effects(affected_player)
            if self._effective_jam(affected_player) >= 50:
                return "Target's jam chance is already at maximum (50%)!"

        elif item_type == "sabotage_accuracy":
            if isinstance(affected_player, dict):
                reconcile_temporary_effects(affected_player)
            current_acc = effective_base_accuracy(affected_player)
            min_accuracy = self._min_accuracy()
            if current_acc <= min_accuracy:
                return f"Target's accuracy is already at minimum ({min_accuracy}%)!"

        elif item_type == "buy_gun_back":
            if not affected_player.get("gun_confiscated", False):
                return "Gun isn't confiscated — no need to buy it back!"

        elif item_type == "dry_clothes":
            effects = affected_player.get("temporary_effects", [])
            is_wet = any(
                e.get("type") == "wet_clothes" for e in effects if isinstance(e, dict)
            )
            if not is_wet:
                return "Not wet — no need to change clothes!"

        return None  # Item is usable

    def _min_accuracy(self) -> int:
        """Floor used by sabotage_accuracy checks. Config override is honored."""
        config = self._config if isinstance(self._config, dict) else {}
        gameplay = config.get("gameplay", {}) if isinstance(config, dict) else {}
        raw = DEFAULT_MIN_ACCURACY
        if isinstance(gameplay, dict) and "min_accuracy" in gameplay:
            raw = gameplay.get("min_accuracy", DEFAULT_MIN_ACCURACY)
        try:
            value = int(raw)
        except (TypeError, ValueError):
            value = DEFAULT_MIN_ACCURACY
        return max(1, min(100, value))

    def _effective_jam(self, player: Dict[str, Any]) -> float:
        """Jam chance the shot roll actually uses, when a level table is available."""
        if self.levels is not None and hasattr(self.levels, "get_jam_chance"):
            try:
                return float(self.levels.get_jam_chance(player))
            except (TypeError, ValueError):
                return 0.0
        try:
            return max(0.0, min(100.0, float(player.get("jam_chance", 5))))
        except (TypeError, ValueError):
            return 5.0

    def _adjust_jam_modifier(self, player: Dict[str, Any], delta: int) -> Tuple[float, float]:
        """Apply a permanent jam delta. Returns (previous effective, new effective)."""
        before = self._effective_jam(player)
        modifier = coerce_jam_modifier(player)
        player["jam_modifier"] = max(-100, min(100, modifier + int(delta)))
        after = self._effective_jam(player)
        # Keep the legacy absolute field aligned with what players see, so a later
        # migration cannot treat a displayed 0 as another full brush.
        player["jam_chance"] = int(round(after))
        return before, after

    def purchase_item(
        self,
        player: Dict[str, Any],
        item_id: int,
        target_player: Optional[Dict[str, Any]] = None,
        store_in_inventory: bool = False,
    ) -> Dict[str, Any]:
        """
        Purchase an item and either store in inventory or apply immediately
        Returns a result dictionary with success status and details
        """
        if item_id not in self.items:
            return {
                "success": False,
                "error": "invalid_id",
                "message": "Invalid item ID",
            }
        item = self.items[item_id]

        # If storing in inventory and item requires a target, that's invalid
        if store_in_inventory and item.get("target_required", False):
            return {
                "success": False,
                "error": "invalid_storage",
                "message": f"{item['name']} cannot be stored - it targets other players",
                "item_name": item["name"],
            }

        # Check if item requires a target (only when not storing)
        if (
            not store_in_inventory
            and item.get("target_required", False)
            and not target_player
        ):
            return {
                "success": False,
                "error": "target_required",
                "message": f"{item['name']} requires a target player",
                "item_name": item["name"],
            }

        player_xp = player.get("xp", 0)
        if player_xp < item["price"]:
            return {
                "success": False,
                "error": "insufficient_xp",
                "message": f"Need {item['price']} XP, have {player_xp} XP",
                "item_name": item["name"],
                "price": item["price"],
                "current_xp": player_xp,
            }

        # Pre-purchase checks — don't take XP if the item won't do anything
        if not store_in_inventory:
            affected = target_player if target_player else player
            usable_error = self._check_item_usable(item, affected)
            if usable_error:
                return {
                    "success": False,
                    "error": "item_not_usable",
                    "message": usable_error,
                    "item_name": item["name"],
                    "price": item["price"],
                    "current_xp": player_xp,
                }

        if store_in_inventory:
            # Add to inventory with bounds checking (limits loaded once at startup)
            inventory = player.get("inventory", {})
            item_id_str = str(item_id)
            current_count = inventory.get(item_id_str, 0)

            # Check individual item limit
            if current_count >= self.max_per_item:
                return {
                    "success": False,
                    "error": "item_limit_reached",
                    "message": f"Cannot hold more than {self.max_per_item} {item['name']}s",
                    "item_name": item["name"],
                }

            # Check total inventory size limit
            total_items = sum(inventory.values())
            if total_items >= self.max_total_items:
                return {
                    "success": False,
                    "error": "inventory_full",
                    "message": f"Inventory full! (max {self.max_total_items} items)",
                    "item_name": item["name"],
                }

            # Deduct XP after limits are checked
            player["xp"] = player_xp - item["price"]
            # Track total XP spent for High Roller achievement
            player["total_xp_spent"] = player.get("total_xp_spent", 0) + item["price"]

            inventory[item_id_str] = current_count + 1
            player["inventory"] = inventory

            return {
                "success": True,
                "item_name": item["name"],
                "price": item["price"],
                "remaining_xp": player["xp"],
                "stored_in_inventory": True,
                "inventory_count": inventory[item_id_str],
            }
        else:
            # Apply the effect BEFORE committing the XP deduction, so a bug/exception in
            # _apply_item_effect can never cost the player XP for nothing (previously XP
            # was deducted first with no rollback on failure).
            if item.get("target_required", False) and target_player:
                try:
                    effect_result = self._apply_item_effect(
                        target_player, item, buyer=player
                    )
                except Exception as e:
                    self.logger.error(f"Error applying effect for item {item_id}: {e}")
                    return {
                        "success": False,
                        "error": "effect_failed",
                        "message": f"Failed to apply {item['name']}'s effect - no XP was charged",
                        "item_name": item["name"],
                    }

                player["xp"] = player_xp - item["price"]
                player["total_xp_spent"] = (
                    player.get("total_xp_spent", 0) + item["price"]
                )

                return {
                    "success": True,
                    "item_name": item["name"],
                    "price": item["price"],
                    "remaining_xp": player["xp"],
                    "effect": effect_result,
                    "target_affected": True,
                }
            else:
                # A target was named but this item isn't targetable at purchase time.
                # Reject instead of silently applying the effect to the buyer (who
                # believes they just gifted it) - gifting goes through !give.
                if target_player is not None and target_player is not player:
                    return {
                        "success": False,
                        "error": "cannot_target",
                        "message": f"{item['name']} cannot be bought for another player",
                        "item_name": item["name"],
                    }
                # Apply effect to purchaser
                try:
                    effect_result = self._apply_item_effect(player, item)
                except Exception as e:
                    self.logger.error(f"Error applying effect for item {item_id}: {e}")
                    return {
                        "success": False,
                        "error": "effect_failed",
                        "message": f"Failed to apply {item['name']}'s effect - no XP was charged",
                        "item_name": item["name"],
                    }

                player["xp"] = player_xp - item["price"]
                player["total_xp_spent"] = (
                    player.get("total_xp_spent", 0) + item["price"]
                )

                return {
                    "success": True,
                    "item_name": item["name"],
                    "price": item["price"],
                    "remaining_xp": player["xp"],
                    "effect": effect_result,
                    "target_affected": False,
                }

    def _apply_item_effect(
        self,
        player: Dict[str, Any],
        item: Dict[str, Any],
        buyer: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Apply the effect of an item to a player.

        `player` is whoever the effect is applied to (the purchaser for untargeted
        items, or the target for `target_required` items). `buyer` is only passed - and
        only differs from `player` - for targeted items, so effects like `steal_ammo`
        that need to credit the purchaser as well as affect the target have access to
        both.
        """
        item_type = item.get("type", "unknown")
        amount = item.get("amount", 0)

        if item_type == "ammo":
            # Add bullets to current magazine
            current_ammo = player.get("current_ammo", 0)
            bullets_per_mag = player.get("bullets_per_magazine", 6)
            new_ammo = min(current_ammo + amount, bullets_per_mag)
            added_bullets = new_ammo - current_ammo
            player["current_ammo"] = new_ammo
            return {
                "type": "ammo",
                "added": added_bullets,
                "new_total": new_ammo,
                "max": bullets_per_mag,
            }

        elif item_type == "magazine":
            # Add magazines (limit checking is done before this function is called)
            current_magazines = player.get("magazines", 1)

            if self.levels:
                level_info = self.levels.get_player_level_info(player)
                max_magazines = level_info.get("magazines", 3)
                # Don't exceed maximum magazines for level
                magazines_to_add = min(amount, max_magazines - current_magazines)
            else:
                # Fallback if levels not available
                magazines_to_add = amount

            new_magazines = current_magazines + magazines_to_add
            player["magazines"] = new_magazines
            return {
                "type": "magazine",
                "added": magazines_to_add,
                "new_total": new_magazines,
            }

        elif item_type == "accuracy":
            # Increase accuracy up to 100%
            current_accuracy = player.get("accuracy", 75)
            new_accuracy = min(current_accuracy + amount, 100)
            player["accuracy"] = new_accuracy
            return {
                "type": "accuracy",
                "added": new_accuracy - current_accuracy,
                "new_total": new_accuracy,
            }

        elif item_type == "luck":
            # Stored points. Combat applies at most +/-10 of them to hit and befriend.
            current_luck = player.get("luck_bonus", 0)
            new_luck = min(
                max(current_luck + amount, -50), 100
            )  # Bounded between -50 and +100
            player["luck_bonus"] = new_luck
            return {
                "type": "luck",
                "added": new_luck - current_luck,
                "new_total": new_luck,
            }

        elif item_type == "jam_resistance":
            # Reduce gun jamming chance (lower is better). `amount` is positive.
            before, after = self._adjust_jam_modifier(player, -int(amount or 0))
            return {
                "type": "jam_resistance",
                "reduced": before - after,
                "new_total": after,
            }

        elif item_type == "duck_attraction":
            # Permanent spawn-progress bonus for this player's channel, capped in game.py.
            current_attraction = player.get("duck_attraction", 0)
            new_attraction = current_attraction + amount
            player["duck_attraction"] = new_attraction
            return {
                "type": "duck_attraction",
                "added": amount,
                "new_total": new_attraction,
            }

        elif item_type == "critical_hit":
            # Chance for critical hits (double XP)
            current_crit = player.get("critical_chance", 0)
            new_crit = min(current_crit + amount, 25)  # Max 25% crit chance
            player["critical_chance"] = new_crit
            return {
                "type": "critical_hit",
                "added": new_crit - current_crit,
                "new_total": new_crit,
            }

        elif item_type == "sabotage_jam":
            # Temporary jam: stored jam_modifier stays put. The shot roll and
            # stats add this effect while it is active, then drop it on expiry.
            reconcile_temporary_effects(player)
            before = self._effective_jam(player)
            jam_delta = int(amount or 0)
            if "temporary_effects" not in player or not isinstance(
                player.get("temporary_effects"), list
            ):
                player["temporary_effects"] = []

            effect = {
                "type": "jam_increase",
                "amount": jam_delta,
                "applied": jam_delta,
                "dynamic": True,
                "expires_at": time.time()
                + item.get("duration", 5) * 60,  # duration in minutes
            }
            player["temporary_effects"].append(effect)
            after = self._effective_jam(player)
            if after > 50:
                overflow = after - 50
                jam_delta = int(round(jam_delta - overflow))
                effect["applied"] = jam_delta
                after = self._effective_jam(player)

            return {
                "type": "sabotage_jam",
                "added": after - before,
                "new_total": after,
                "duration": item.get("duration", 5),
            }

        elif item_type == "sabotage_accuracy":
            # Temporary accuracy: stored accuracy stays put. Hit rolls and
            # stats add this effect while it is active, then drop it on expiry.
            reconcile_temporary_effects(player)
            current_acc = effective_base_accuracy(player)
            min_accuracy = self._min_accuracy()
            new_acc = max(current_acc + amount, min_accuracy)  # amount is negative
            applied = new_acc - current_acc

            if "temporary_effects" not in player or not isinstance(
                player.get("temporary_effects"), list
            ):
                player["temporary_effects"] = []

            effect = {
                "type": "accuracy_reduction",
                "amount": amount,
                "applied": applied,
                "dynamic": True,
                "expires_at": time.time() + item.get("duration", 3) * 60,
            }
            player["temporary_effects"].append(effect)

            return {
                "type": "sabotage_accuracy",
                "reduced": current_acc - new_acc,
                "new_total": new_acc,
                "duration": item.get("duration", 3),
            }

        elif item_type == "steal_ammo":
            # Steal ammo from the target (`player`) and credit it to the buyer.
            # Requires a distinct `buyer` (passed by `purchase_item` for target_required
            # items) - previously this only ever removed ammo from the target and never
            # credited anyone, since the function had no way to reference the buyer at all.
            current_ammo = player.get("current_ammo", 0)
            stolen = min(amount, current_ammo)
            player["current_ammo"] = max(current_ammo - stolen, 0)

            credited = 0
            if buyer is not None and buyer is not player and stolen > 0:
                buyer_ammo = buyer.get("current_ammo", 0)
                buyer_mag_cap = buyer.get("bullets_per_magazine", 6)
                new_buyer_ammo = min(buyer_ammo + stolen, buyer_mag_cap)
                credited = new_buyer_ammo - buyer_ammo
                buyer["current_ammo"] = new_buyer_ammo

            return {
                "type": "steal_ammo",
                "stolen": stolen,
                "credited": credited,
                "remaining": player["current_ammo"],
            }

        elif item_type == "clean_gun":
            # `amount` is negative (Gun Brush is -10): a permanent modifier on top
            # of the level's base jam, not a second absolute jam stat.
            before, after = self._adjust_jam_modifier(player, int(amount or 0))
            return {
                "type": "clean_gun",
                "reduced": before - after,
                "new_total": after,
            }

        elif item_type == "attract_ducks":
            # Add bread effect to increase duck spawn rate
            if "temporary_effects" not in player:
                player["temporary_effects"] = []

            duration = item.get("duration", 600)  # 10 minutes default
            spawn_multiplier = item.get(
                "spawn_multiplier", 2.0
            )  # 2x spawn rate default

            effect = {
                "type": "attract_ducks",
                "spawn_multiplier": spawn_multiplier,
                "expires_at": time.time() + duration,
            }
            player["temporary_effects"].append(effect)

            return {
                "type": "attract_ducks",
                "spawn_multiplier": spawn_multiplier,
                "duration": duration // 60,  # return duration in minutes
            }

        elif item_type == "clover_luck":
            # Temporarily boost hit + befriend success rates
            if "temporary_effects" not in player or not isinstance(
                player.get("temporary_effects"), list
            ):
                player["temporary_effects"] = []

            duration = item.get("duration", 600)  # seconds
            try:
                duration = int(duration)
            except (ValueError, TypeError):
                duration = 600
            duration = max(30, min(duration, 86400))

            try:
                min_hit = float(item.get("min_hit_chance", 0.95))
            except (ValueError, TypeError):
                min_hit = 0.95
            try:
                min_bef = float(item.get("min_befriend_chance", 0.95))
            except (ValueError, TypeError):
                min_bef = 0.95
            min_hit = max(0.0, min(min_hit, 1.0))
            min_bef = max(0.0, min(min_bef, 1.0))

            now = time.time()
            expires_at = now + duration

            # If an existing clover effect is active, extend it instead of stacking.
            for effect in player["temporary_effects"]:
                if (
                    isinstance(effect, dict)
                    and effect.get("type") == "clover_luck"
                    and effect.get("expires_at", 0) > now
                ):
                    effect["expires_at"] = (
                        max(effect.get("expires_at", now), now) + duration
                    )
                    effect["min_hit_chance"] = max(
                        float(effect.get("min_hit_chance", 0.0) or 0.0), min_hit
                    )
                    effect["min_befriend_chance"] = max(
                        float(effect.get("min_befriend_chance", 0.0) or 0.0), min_bef
                    )
                    return {
                        "type": "clover_luck",
                        "duration": duration // 60,
                        "min_hit_chance": min_hit,
                        "min_befriend_chance": min_bef,
                        "extended": True,
                    }

            effect = {
                "type": "clover_luck",
                "min_hit_chance": min_hit,
                "min_befriend_chance": min_bef,
                "expires_at": expires_at,
            }
            player["temporary_effects"].append(effect)

            return {
                "type": "clover_luck",
                "duration": duration // 60,
                "min_hit_chance": min_hit,
                "min_befriend_chance": min_bef,
                "extended": False,
            }

        elif item_type == "insurance":
            # Add insurance protection against friendly fire
            if "temporary_effects" not in player:
                player["temporary_effects"] = []

            duration = item.get("duration", 86400)  # 24 hours default
            protection_type = item.get("protection", "friendly_fire")

            effect = {
                "type": "insurance",
                "protection": protection_type,
                "expires_at": time.time() + duration,
                "name": "Hunter's Insurance",
            }
            player["temporary_effects"].append(effect)

            return {
                "type": "insurance",
                "protection": protection_type,
                "duration": duration // 3600,  # return duration in hours
            }

        elif item_type == "buy_gun_back":
            # Restore confiscated gun with original ammo
            was_confiscated = player.get("gun_confiscated", False)

            if was_confiscated:
                player["gun_confiscated"] = False
                # Restore original ammo and magazines from when gun was confiscated
                restored_ammo = player.get("confiscated_ammo", 0)
                restored_magazines = player.get("confiscated_magazines", 1)
                player["current_ammo"] = restored_ammo
                player["magazines"] = restored_magazines
                # Clean up the stored values
                player.pop("confiscated_ammo", None)
                player.pop("confiscated_magazines", None)

                return {
                    "type": "buy_gun_back",
                    "restored": True,
                    "ammo_restored": restored_ammo,
                    "magazines_restored": restored_magazines,
                }
            else:
                return {
                    "type": "buy_gun_back",
                    "restored": False,
                    "message": "Your gun is not confiscated",
                }

        elif item_type == "dry_clothes":
            # Remove wet clothes effect

            # Remove any wet clothes effects
            if "temporary_effects" in player:
                original_count = len(player["temporary_effects"])
                player["temporary_effects"] = [
                    effect
                    for effect in player["temporary_effects"]
                    if effect.get("type") != "wet_clothes"
                ]
                new_count = len(player["temporary_effects"])
                was_wet = original_count > new_count
            else:
                was_wet = False

            return {
                "type": "dry_clothes",
                "was_wet": was_wet,
                "message": "You changed into dry clothes!"
                if was_wet
                else "You weren't wet!",
            }

        elif item_type == "reveal_duck":
            return self._handle_reveal_duck(item)

        elif item_type == "second_chance":
            return self._handle_second_chance(player, item)

        elif item_type == "temporary_accuracy":
            return self._handle_temporary_accuracy(player, item)

        elif item_type == "trap":
            return self._handle_trap(player, item)

        elif item_type == "mystery":
            return self._handle_mystery_box(player, item)

        elif item_type == "xp_shield":
            return self._handle_xp_shield(player, item)

        else:
            self.logger.warning(f"Unknown item type: {item_type}")
            return {"type": "unknown", "message": f"Unknown effect type: {item_type}"}

    # -------------------------------------------------------------------
    # New item type handlers
    # -------------------------------------------------------------------

    def _handle_reveal_duck(self, item: dict) -> dict:
        """Binoculars. The command handler reports the current duck, or that none is up."""
        return {"type": "reveal_duck", "reveal": True}

    def _handle_second_chance(self, player: dict, item: dict) -> dict:
        """Hunting dog — retrieves the next duck that flies away."""
        if "temporary_effects" not in player:
            player["temporary_effects"] = []
        duration = int(item.get("duration", 3600))  # 1h default
        effect = {
            "type": "second_chance",
            "name": "Hunting Dog",
            "expires_at": time.time() + duration,
        }
        player["temporary_effects"].append(effect)
        return {"type": "second_chance", "duration": duration // 60}

    def _handle_temporary_accuracy(self, player: dict, item: dict) -> dict:
        """Scope — grants accuracy bonus for next N shots."""
        if "temporary_effects" not in player:
            player["temporary_effects"] = []
        duration = int(item.get("duration", 600))
        accuracy_bonus = int(item.get("amount", 20))
        shots = int(item.get("shots", 5))
        effect = {
            "type": "temporary_accuracy",
            "name": "Scope",
            "accuracy_bonus": accuracy_bonus,
            "shots_remaining": shots,
            "expires_at": time.time() + duration,
        }
        player["temporary_effects"].append(effect)
        return {
            "type": "temporary_accuracy",
            "accuracy_bonus": accuracy_bonus,
            "shots": shots,
        }

    def _handle_trap(self, player: dict, item: dict, set_by: str = "") -> dict:
        """Decoy trap — target's next !bef fails with XP penalty."""
        if "temporary_effects" not in player:
            player["temporary_effects"] = []
        duration = int(item.get("duration", 1800))  # 30m default
        effect = {
            "type": "trap",
            "name": "Trap",
            "set_by": set_by,
            "expires_at": time.time() + duration,
        }
        player["temporary_effects"].append(effect)
        return {"type": "trap", "duration": duration // 60, "set_by": set_by}

    def _handle_mystery_box(self, player: dict, item: dict) -> dict:
        """Mystery box — randomly applies one item effect from a weighted pool."""
        import random

        pool = item.get("mystery_pool", [])
        if not pool:
            # Fallback pool using existing item IDs 1-3 if none configured
            pool = [
                {"item_id": 1, "weight": 50},
                {"item_id": 2, "weight": 30},
                {"item_id": 4, "weight": 20},
            ]
        weights = [e.get("weight", 1) for e in pool]
        chosen = random.choices(pool, weights=weights, k=1)[0]
        chosen_item = self.get_item(chosen.get("item_id", 0))
        if chosen_item:
            inner_result = self._apply_item_effect(player, chosen_item)
            return {
                "type": "mystery",
                "inner_item": chosen_item.get("name", "?"),
                "inner_effect": inner_result,
            }
        return {"type": "mystery", "inner_item": "nothing", "inner_effect": {}}

    def _handle_xp_shield(self, player: dict, item: dict) -> dict:
        """Body armor — absorbs the next XP loss event."""
        if "temporary_effects" not in player:
            player["temporary_effects"] = []
        duration = int(item.get("duration", 86400))  # 24h default
        effect = {
            "type": "xp_shield",
            "name": "Body Armor",
            "expires_at": time.time() + duration,
        }
        player["temporary_effects"].append(effect)
        return {"type": "xp_shield", "duration": duration // 3600}

    def _apply_splash_water_effect(
        self, target_player: Dict[str, Any], item: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Apply splash water effect to target player"""
        # Load config directly without import issues
        config_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json"
        )
        try:
            with open(config_path, "r") as f:
                config = json.load(f)
            wet_duration = config.get("gameplay", {}).get(
                "wet_clothes_duration", 300
            )  # 5 minutes default
        except Exception:
            wet_duration = 300  # Default 5 minutes

        if "temporary_effects" not in target_player:
            target_player["temporary_effects"] = []

        # Add wet clothes effect
        wet_effect = {"type": "wet_clothes", "expires_at": time.time() + wet_duration}
        target_player["temporary_effects"].append(wet_effect)

        return {
            "type": "splash_water",
            "target_soaked": True,
            "duration": wet_duration // 60,  # return duration in minutes
        }

    def use_inventory_item(
        self,
        player: Dict[str, Any],
        item_id: int,
        target_player: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Use an item from player's inventory
        Returns a result dictionary with success status and details
        """
        item = self.get_item(item_id)
        if not item:
            return {
                "success": False,
                "error": "invalid_id",
                "message": "Invalid item ID",
            }

        inventory = player.get("inventory", {})
        item_id_str = str(item_id)

        if item_id_str not in inventory or inventory[item_id_str] <= 0:
            return {
                "success": False,
                "error": "not_in_inventory",
                "message": f"You don't have any {item['name']} in your inventory",
                "item_name": item["name"],
            }

        # Special restrictions: Some items require targets, bread cannot have targets
        if item["type"] == "attract_ducks" and target_player:
            return {
                "success": False,
                "error": "bread_no_target",
                "message": "Bread affects everyone in the channel - you cannot target a specific player",
                "item_name": item["name"],
            }

        # Items that must have targets when used (but can be stored in inventory).
        # trap is included so `!use` without a target can't trap the user themselves.
        target_required_items = [
            "sabotage_jam",
            "sabotage_accuracy",
            "splash_water",
            "steal_ammo",
            "trap",
        ]
        if item["type"] in target_required_items and not target_player:
            return {
                "success": False,
                "error": "target_required",
                "message": f"{item['name']} requires a target player to use",
                "item_name": item["name"],
            }

        # Check if item would actually do something before consuming it
        affected_player = target_player if target_player else player
        usable_error = self._check_item_usable(item, affected_player)
        if usable_error:
            return {
                "success": False,
                "error": "item_not_usable",
                "message": usable_error,
                "item_name": item["name"],
            }

        # Remove item from inventory
        inventory[item_id_str] -= 1
        if inventory[item_id_str] <= 0:
            del inventory[item_id_str]
        player["inventory"] = inventory

        # Determine who gets the effect
        if target_player:
            # Special handling for harmful effects - applied to the target and never
            # marked as a gift. steal_ammo also needs the user passed as `buyer` so
            # the stolen ammo actually gets credited to them.
            harmful_types = {"sabotage_jam", "sabotage_accuracy", "steal_ammo", "trap"}
            if item["type"] == "splash_water":
                effect_result = self._apply_splash_water_effect(target_player, item)
                target_affected = True
            elif item["type"] in harmful_types:
                effect_result = self._apply_item_effect(
                    target_player, item, buyer=player
                )
                target_affected = True
            else:
                # Beneficial items - give to target (gifting)
                effect_result = self._apply_item_effect(target_player, item)
                target_affected = True
                # Mark as gift in the result
                effect_result["is_gift"] = True

            return {
                "success": True,
                "item_name": item["name"],
                "effect": effect_result,
                "target_affected": target_affected,
                "remaining_in_inventory": inventory.get(item_id_str, 0),
            }
        else:
            # Apply effect to user (no target specified)
            effect_result = self._apply_item_effect(player, item)

            return {
                "success": True,
                "item_name": item["name"],
                "effect": effect_result,
                "target_affected": False,
                "remaining_in_inventory": inventory.get(item_id_str, 0),
            }

    def get_inventory_display(self, player: Dict[str, Any]) -> Dict[str, Any]:
        """
        Get formatted inventory display for a player
        Returns dict with inventory info
        """
        inventory = player.get("inventory", {})
        if not inventory:
            return {"empty": True, "message": "Your inventory is empty"}

        items = []
        for item_id_str, quantity in inventory.items():
            item_id = int(item_id_str)
            item = self.get_item(item_id)
            if item:
                items.append(
                    {
                        "id": item_id,
                        "name": item["name"],
                        "quantity": quantity,
                        "description": item.get("description", "No description"),
                    }
                )

        return {"empty": False, "items": items, "total_items": len(items)}

    def reload_items(self) -> int:
        """Reload items and config limits from file; return new item count."""
        old_count = len(self.items)
        self._load_inventory_limits()  # Re-read limits in case config changed
        self.load_items()
        new_count = len(self.items)
        self.logger.info(f"Shop reloaded: {old_count} -> {new_count} items")
        return new_count

    def get_shop_display(self, player, message_manager):
        """Get formatted shop display"""
        items = []
        for item_id, item in self.get_items().items():
            item_text = message_manager.get(
                "shop_item_format", id=item_id, name=item["name"], price=item["price"]
            )
            items.append(item_text)

        shop_text = message_manager.get(
            "shop_display", items=" | ".join(items), xp=player.get("xp", 0)
        )

        return shop_text
