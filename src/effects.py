"""Temporary player effects: dynamic sabotage, expiry, and save migration.

Accuracy and jam sabotage used to write the player's stored stats and leave a
``temporary_effects`` marker. Expiry only dropped the marker, so the debuff
stayed forever. New sabotages leave the stored stats alone and apply while the
effect is active. Saves that still carry the old markers are restored once.
"""

import time
from typing import Any, Dict, Iterable, List, Optional

DEFAULT_MIN_ACCURACY = 30
DEFAULT_MAX_ACCURACY = 100


def _now(now: Optional[float] = None) -> float:
    return time.time() if now is None else float(now)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def effect_is_active(effect: Any, now: Optional[float] = None) -> bool:
    """True when *effect* is a dict whose timer has not run out."""
    if not isinstance(effect, dict):
        return False
    try:
        expires_at = float(effect.get("expires_at", 0) or 0)
    except (TypeError, ValueError):
        return False
    return expires_at > _now(now)


def iter_effects(player: Any) -> List[Dict[str, Any]]:
    if not isinstance(player, dict):
        return []
    effects = player.get("temporary_effects", [])
    if not isinstance(effects, list):
        return []
    return [effect for effect in effects if isinstance(effect, dict)]


def iter_active_effects(
    player: Any, now: Optional[float] = None
) -> Iterable[Dict[str, Any]]:
    current = _now(now)
    for effect in iter_effects(player):
        if effect_is_active(effect, current):
            yield effect


def _legacy_mutating(effect: Dict[str, Any]) -> bool:
    """Old sabotages mutated stored stats and did not set ``dynamic``."""
    return not bool(effect.get("dynamic"))


def accuracy_delta_from_effects(player: Any, now: Optional[float] = None) -> int:
    """Sum of active accuracy sabotage amounts (usually negative)."""
    total = 0
    for effect in iter_active_effects(player, now):
        if effect.get("type") != "accuracy_reduction":
            continue
        if _legacy_mutating(effect):
            # Stored accuracy already includes this hit until migration runs.
            continue
        total += _as_int(effect.get("applied", effect.get("amount", 0)), 0)
    return total


def jam_delta_from_effects(player: Any, now: Optional[float] = None) -> int:
    """Sum of active jam sabotage amounts (usually positive)."""
    total = 0
    for effect in iter_active_effects(player, now):
        if effect.get("type") != "jam_increase":
            continue
        if _legacy_mutating(effect):
            continue
        total += _as_int(effect.get("applied", effect.get("amount", 0)), 0)
    return total


def stored_accuracy(player: Any, default: int = 75) -> int:
    if not isinstance(player, dict):
        return default
    return _as_int(player.get("accuracy", default), default)


def effective_base_accuracy(
    player: Any, default: int = 75, now: Optional[float] = None
) -> int:
    """Stored accuracy plus active temporary accuracy sabotage."""
    return stored_accuracy(player, default) + accuracy_delta_from_effects(player, now)


def _restore_legacy_accuracy(
    player: Dict[str, Any], effect: Dict[str, Any], max_accuracy: int
) -> None:
    applied = effect.get("applied")
    if applied is not None:
        restore = -_as_int(applied, 0)
    else:
        amount = _as_int(effect.get("amount", 0), 0)
        # Item amounts are negative. Reverse that amount, capped at max.
        # A floor clamp could have applied less than the item amount. Without
        # the original value we restore the item amount, which can overshoot
        # when the hunter was already near 10. That is preferable to leaving
        # a "temporary" debuff stuck on the save.
        restore = -amount if amount < 0 else amount
    player["accuracy"] = max(0, min(max_accuracy, stored_accuracy(player) + restore))
    effect["dynamic"] = True
    if "applied" not in effect:
        effect["applied"] = -restore if restore else _as_int(effect.get("amount", 0), 0)


def _restore_legacy_jam(player: Dict[str, Any], effect: Dict[str, Any]) -> None:
    applied = effect.get("applied")
    if applied is not None:
        delta = _as_int(applied, 0)
    else:
        delta = _as_int(effect.get("amount", 0), 0)
    modifier = _as_int(player.get("jam_modifier", 0), 0)
    player["jam_modifier"] = max(-100, min(100, modifier - delta))
    effect["dynamic"] = True
    if "applied" not in effect:
        effect["applied"] = delta


def reconcile_temporary_effects(
    player: Any,
    now: Optional[float] = None,
    max_accuracy: int = DEFAULT_MAX_ACCURACY,
    drop_expired: bool = True,
) -> bool:
    """Migrate legacy sabotages and optionally drop expired effects.

    Returns True when *player* was changed. Safe to call repeatedly: migrated
    effects are marked ``dynamic`` and are not restored a second time.
    """
    if not isinstance(player, dict):
        return False
    effects = player.get("temporary_effects", [])
    if not isinstance(effects, list):
        player["temporary_effects"] = []
        return True

    changed = False
    current = _now(now)
    kept: List[Any] = []
    for effect in effects:
        if not isinstance(effect, dict):
            changed = True
            continue
        effect_type = effect.get("type")
        if effect_type == "accuracy_reduction" and _legacy_mutating(effect):
            _restore_legacy_accuracy(player, effect, max_accuracy)
            changed = True
        elif effect_type == "jam_increase" and _legacy_mutating(effect):
            _restore_legacy_jam(player, effect)
            changed = True
        if drop_expired and not effect_is_active(effect, current):
            changed = True
            continue
        kept.append(effect)

    if kept != effects:
        player["temporary_effects"] = kept
        changed = True
    elif changed:
        player["temporary_effects"] = kept
    return changed
