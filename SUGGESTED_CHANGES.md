# Suggested changes from the read-only review

This file records the findings of a read-only review of the repository at commit
`32b0297`. Nothing in the project was modified while reviewing; this document is
the only file added.

**Checks that were run**

| Check | Result |
|---|---|
| `python3 -m unittest discover -s tests` | 87 tests, OK |
| `python3 -m py_compile src/*.py duckhunt.py` | clean |
| `pyflakes duckhunt.py src/*.py tests/*.py` | 12 findings, all cosmetic (see §14) |

**Not verified:** a live IRC session and Python 3.9/3.10 runtime behaviour, so the
SASL handshake, reconnect/backoff timing, and item 4 below are code-level
conclusions only.

Items are ordered by severity. Each entry gives the location, why it matters, and
a concrete suggested change. Numbering is only for reference — they are
independent fixes.

---

## 1. Remove the hardcoded fallback admin nick `colby`

**File:** `src/duckhuntbot.py:126-128`

```python
admins_list = self.get_config("admins", ["colby"]) or ["colby"]
if not isinstance(admins_list, list):
    admins_list = ["colby"]
```

**Why:** if `admins` is missing, empty, or the wrong type, the bot grants admin
to whoever holds the nick `colby` — a nick-only identity with no hostmask. A
config typo therefore produces a silent, unauthenticated admin rather than an
inert bot. The startup warning does fire, but the default itself is the problem.

**Suggested change:** default to an empty list so admin commands stay dead until
they are configured. `self.admins` is already consulted through `is_admin()`, and
an empty list makes that return `False` for everyone.

```python
admins_list = self.get_config("admins", [])
if not isinstance(admins_list, list):
    self.logger.warning(
        "admins in config.json is not a list; treating it as empty. "
        "Admin commands will be unavailable."
    )
    admins_list = []
if not admins_list:
    self.logger.warning(
        "No admins configured; !dh, !rearm, !disarm, !ignore and the other "
        "admin commands will be ignored until admins are added."
    )
```

---

## 2. Use one channel test for `#` **and** `&` channels

**Files:** `src/duckhuntbot.py` lines 2353 (`handle_rearm`), 2463
(`handle_disarm`), 2544 (`_send_admin_usage_or_execute`), 2599
(`handle_ducklaunch`), 2727/2739 (`handle_join_channel`), 2769/2781
(`handle_part_channel`)

All seven use:

```python
is_private_msg = not channel.startswith("#")
```

`handle_command` (`duckhuntbot.py:1087`) and `handle_dh` (`duckhuntbot.py:2812`)
already accept both prefixes:

```python
is_channel_context = safe_channel.startswith("#") or safe_channel.startswith("&")
```

**Why:** inside an `&local` channel the game commands are treated as channel
commands, but the admin handlers think the message arrived in a PM:

- `!rearm bob` prints the PM usage string instead of rearming `bob`.
- `!ducklaunch golden` treats `golden` as the target channel and answers
  "Channel golden is not available for duckhunt".
- `!disarm bob` / `!ignore bob` reply to the invoking nick with the PM wording.

**Suggested change:** add one helper next to `_channel_key` and use it in all of
the handlers above (and in `handle_dh`, replacing its inline check):

```python
@staticmethod
def _is_channel_target(target: str) -> bool:
    """True when an IRC target is a channel rather than a nick.

    Both '#' and '&' are channel prefixes; '&' channels are local to the server.
    """
    return isinstance(target, str) and target.startswith(("#", "&"))
```

then replace each `not channel.startswith("#")` with:

```python
is_private_msg = not self._is_channel_target(channel)
```

and the two `if not target_channel.startswith("#"):` validations with:

```python
if not self._is_channel_target(target_channel):
```

Note that `handle_rearm` and `handle_disarm` also build `reply_target` from the
same flag, so the repair is a one-line change per handler.

---

## 3. Decide what friendly fire actually does to the victim

**File:** `src/game.py:687-730` (`_process_miss`)

```python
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
            ...
```

**Why:** `victim_player` is selected and then never used. The victim loses no
ammo, XP, accuracy, or gun; only the shooter can be penalised, and the insurance
that waives that penalty is checked on the shooter. So "You missed and hit
{victim}" is decorative, while the shop text ("Protected from friendly fire
penalties") describes protection the buyer would expect against *being* shot.
`pyflakes` reports the unused local.

**Suggested change:** pick one behaviour and make the code say it.

*Option A — the victim is the one protected (matches the item description):*
use `victim_player` for the insurance check and give the victim a token
consequence when they are not insured, for example losing the loaded round.

```python
victim_nick, victim_player = random.choice(armed_players)
if self._check_insurance_protection(victim_player, "friendly_fire"):
    self.db.save_database()
    return {
        "success": True,
        "hit": False,
        "friendly_fire": True,
        "victim": victim_nick,
        "message_key": "bang_friendly_fire_insured",
        "message_args": {"nick": nick, "victim": victim_nick},
    }
victim_player["current_ammo"] = max(0, victim_player.get("current_ammo", 0) - 1)
```

*Option B — the current penalty design is intended:* keep the shooter-side check
and drop the unused variable, so the code matches the behaviour.

```python
victim_nick, _victim_player = random.choice(armed_players)
```

Either way, add a sentence to the README's gameplay section and to the
`use_insurance` text so the rule is discoverable.

---

## 4. Catch `concurrent.futures.TimeoutError` when flushing saves

**File:** `src/db.py:952` (`flush_pending_saves`)

```python
if active and future is not None and not future.done():
    remaining = max(0.05, deadline - time.monotonic())
    try:
        future.result(timeout=remaining)
    except TimeoutError:
        continue
```

**Why:** `concurrent.futures.TimeoutError` only became an alias of the builtin
`TimeoutError` in Python 3.11 (Python docs: "Changed in version 3.11: This class
was made an alias of `TimeoutError`"). `pyproject.toml` declares
`requires-python = ">=3.9"`. On 3.9 and 3.10 the raised class is different, so it
misses this clause, reaches the outer `except Exception`, logs
"Error flushing pending database saves", and **stops waiting before the
deadline** — the opposite of what shutdown needs.

**Suggested change:** import the futures module once and catch both names.

```python
import concurrent.futures
...
    try:
        future.result(timeout=remaining)
    except (TimeoutError, concurrent.futures.TimeoutError):
        continue
```

---

## 5. Stop two rotating handlers writing the same log file

**Files:** `src/duckhuntbot.py:22` (`setup_logger("DuckHuntBot")`),
`src/sasl.py` (`setup_logger("SASL")`), `src/logging_utils.py`
(`main_log_handler`)

**Why:** `setup_logger` always attaches its own `RotatingFileHandler` for
`logs/duckhunt.log` and sets `logger.propagate = False`. Two independent rotators
on one path can interleave partial lines and race during rollover (one truncates
while the other is writing). Health/performance loggers would add a third.

**Suggested change (preferred):** register `SASL` as a child of the main logger
and let it use the parent's handlers, so only one rotator exists.

```python
# src/sasl.py
# self.logger = setup_logger("SASL")
self.logger = logging.getLogger("DuckHuntBot.SASL")
```

The main `DuckHuntBot` logger is always created first (in `DuckHuntBot.__init__`),
so `propagate` reaches its handler. This also matches the names used elsewhere
(`DuckHuntBot.Game`, `DuckHuntBot.DB`, `DuckHuntBot.Shop`).

**Alternative:** keep a separate logger but give it its own file, e.g.
`setup_logger("SASL", log_filename="sasl.log")`, which requires adding a
`log_filename` parameter to `setup_logger`.

---

## 6. Remove or implement the effect types that do nothing

**Files:** `src/shop.py` (`luck`, `critical_hit`, `duck_attraction`,
`reveal_duck`), `src/duckhuntbot.py` (`handle_use`)

**Why:** `luck_bonus`, `critical_chance`, and `duck_attraction` are written by
`_apply_item_effect` and preserved by the database, but nothing in `game.py`
reads them. Legacy Binoculars (`_handle_reveal_duck`, `shop.py:935`) return
`{"type": "reveal_duck", "reveal": True}`, and `handle_use` has no branch for that
type, so `!use binoculars` consumes the item and prints "You used Binoculars!"
with no reveal. No active `shop.json` item is affected today, but legacy items can
still be in saved inventories.

**Suggested change:** pick one:

- delete the `luck`, `critical_hit`, and `duck_attraction` branches from
  `_apply_item_effect` (and the three fields from `_sanitize_player_data`'s
  whitelist), or
- implement them in `shoot_duck` / `spawn_duck` where the values are meant to be
  consumed.

For Binoculars, either implement the reveal in `handle_use`:

```python
elif effect_type == "reveal_duck":
    ducks = self.game.ducks.get(self.game._channel_key(channel), [])
    if ducks:
        duck = ducks[0]
        message = self.messages.get(
            "use_reveal_duck",
            nick=nick,
            duck_type=duck.get("duck_type", "normal").title(),
            hp_remaining=duck.get("current_hp", 1),
        )
    else:
        message = f"{nick} > You see no duck nearby."
```

(add the matching `use_reveal_duck` string to `messages.json`), or return a clear
refusal from `_check_item_usable` so the item is not consumed for nothing.

---

## 7. Retire `duck_spawn_speed_modifier` or apply it to spawn timing

**Files:** `levels.json`, `src/levels.py:262` (`get_duck_spawn_modifier`)

**Why:** the level tables give every level a `duck_spawn_speed_modifier`
(1.0 down to 0.4), `LevelManager` exposes a helper to read it, and the
descriptions say higher levels "see fewer ducks" — but nothing calls the helper,
so spawn timing is unchanged. The CHANGELOG already records this under "Reviewed
and not changed", which is good, but the config still implies behaviour the bot
does not have.

**Suggested change:** either delete the key from `levels.json`, the helper, and the
`duck_spawn_speed_modifier` lines in the README, or apply it in
`_channel_spawn_loop` where `base_wait` is computed:

```python
modifier = self.bot.levels.get_duck_spawn_modifier(levels_in_channel)
base_wait = int(base_wait / max(0.1, modifier))
```

Note this changes the game's difficulty curve, so it should be a deliberate
balance decision rather than a silent cleanup.

---

## 8. Drop the unreachable PM `!reload` branch

**File:** `src/duckhuntbot.py:1246` (`_execute_command_safely`)

```python
# Special case: admin PM-only bot restart uses !reload.
# In channels, !reload remains the gameplay reload command.
if cmd == "reload" and not channel.startswith("#") and self.is_admin(user):
```

**Why:** `_handle_private_command` handles every PM command before
`_execute_command_safely` is reached, and it already routes an admin `!reload` to
`handle_reloadbot`. The branch is dead code that suggests a second restart path.

**Suggested change:** delete the block (keep the comment if it explains
`_handle_private_command` instead).

---

## 9. Let `is_admin` consider every configured entry for a nick

**File:** `src/duckhuntbot.py` (`is_admin`, hostmask branch)

```python
elif isinstance(admin_entry, dict):
    if admin_entry.get("nick", "").lower() == nick:
        required_pattern = admin_entry.get("hostmask")
        if required_pattern:
            ...
            else:
                self.logger.warning(...)
                return False
```

**Why:** the `return False` on a hostmask mismatch stops the loop, so a later
entry with the same nick and a correct mask (for example a second network's
hostmask, or an operator added after a typo'd entry) is never considered.

**Suggested change:** remember the mismatch and keep scanning; only deny after
every entry has been checked.

```python
mask_mismatch = False
for admin_entry in admin_config:
    if isinstance(admin_entry, str):
        if admin_entry.lower() == nick:
            ...  # unchanged: nick-only grant
    elif isinstance(admin_entry, dict):
        if admin_entry.get("nick", "").lower() != nick:
            continue
        required_pattern = admin_entry.get("hostmask")
        if not required_pattern:
            ...  # unchanged: nick-only grant
            continue
        if fnmatch.fnmatch(user.lower(), str(required_pattern).lower()):
            self.logger.info(f"Admin access granted via hostmask: {user}")
            return True
        mask_mismatch = True

if mask_mismatch:
    self.logger.warning(f"Admin nick match but no hostmask matched: {user}")
return False
```

---

## 10. Sanitize the server password before sending `PASS`

**File:** `src/duckhuntbot.py` (`send_server_password`)

```python
password = self.get_config("connection.password")
if password and password != "your_iline_password_here":
    self.logger.info("Sending server password")
    self.send_raw(f"PASS {password}")
```

**Why:** `send_raw` appends `\r\n` to whatever it is given. A password containing
a newline (copy/paste accident, unusual secret manager) injects an extra IRC
command. Credentials are correctly never logged — this is only about line
injection.

**Suggested change:** strip CR/LF and whitespace before use.

```python
password = str(password).replace("\r", "").replace("\n", "").strip()
if password and password != "your_iline_password_here":
```

The same treatment is worth applying to `AUTHENTICATE PLAIN` input if you ever
move away from base64 (base64 output is already line-safe).

---

## 11. Fix the "out of ammo" wording on an empty magazine rack

**Files:** `messages.json` (`reload_no_chargers`), `src/game.py` (`reload_gun`)

**Why:** `reload_gun` returns `reload_no_chargers` when the player has no spare
magazine slot *and* no Magazine item — the player may still have a loaded round.
The message says "You're out of ammo!", which sends players looking for ammo
instead of a magazine.

**Suggested change:** in `messages.json`:

```json
"reload_no_chargers": "{nick} > You have no spare magazines. Use {prefix}shop to buy one."
```

Keep the key name (tests and code reference it).

---

## 12. Tighten the entry point and packaging

**Files:** `duckhunt.py`, `pyproject.toml`, `src/`

**Why:**

- `duckhunt.py:11` inserts `<repo>/src` on `sys.path`, but line 13 imports
  `src.duckhuntbot`, which is resolved from the repo root — the insert is
  redundant and makes top-level modules in `src/` (e.g. `import utils`)
  importable in a state where their relative imports fail.
- `config.json` is read from the process CWD (`duckhunt.py`), while `db.py`,
  `levels.py`, `shop.py` and `logging_utils.py` resolve everything from the
  project root. Running the bot from another directory fails at startup with
  "config.json not found", but if a config.json happens to exist there, the bot
  and the logger will disagree about which one they loaded.
- `src/` has no `__init__.py`; it works as a PEP 420 namespace package, but that
  is implicit for a project that also ships `pyproject.toml`.
- `pyproject.toml` has no `[build-system]`, so `pip install .` fails.

**Suggested change:** resolve the config path from the repo root, matching the
other modules, and drop the unused `sys.path` insert:

```python
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
config_file = os.path.join(PROJECT_ROOT, "config.json")
```

Add an empty `src/__init__.py`, and either add a build backend or state in the
README that the bot runs from source only:

```toml
[build-system]
requires = ["setuptools>=61"]
build-backend = "setuptools.build_meta"
```

---

## 13. Track the spawn task started by `!dh on`

**File:** `src/duckhuntbot.py` (`handle_dh`, the `action == "on"` branch)

```python
self.game._channel_spawn_tasks[target_key] = asyncio.create_task(
    self.game._channel_spawn_loop(target_channel)
)
```

**Why:** every other fire-and-forget task goes through `_track_task`, which keeps
a strong reference so the loop cannot garbage-collect it mid-flight. This one is
stored in the spawn-task map, so it survives in practice, but it bypasses the
convention and the done-callback bookkeeping.

**Suggested change:** use the same pattern the rest of the class uses, keeping the
map entry for cancellation:

```python
task = self._track_task(self.game._channel_spawn_loop(target_channel))
self.game._channel_spawn_tasks[target_key] = task
```

`_spawn_manager_loop` already replaces finished entries, and `_dh off` and
`pause_for_disconnect` cancel whatever is in the map.

---

## 14. Clear the `pyflakes` findings

**Files and lines as reported:**

```
src/duckhuntbot.py:482   f-string is missing placeholders
src/duckhuntbot.py:715   f-string is missing placeholders
src/duckhuntbot.py:1542  local variable 'blue' is assigned to but never used
src/duckhuntbot.py:1543  local variable 'yellow' is assigned to but never used
src/duckhuntbot.py:1560  local variable 'total_ducks_encountered' is assigned to but never used
src/duckhuntbot.py:1986  local variable 'shots_missed' is assigned to but never used
src/error_handling.py:10 'typing.Union' imported but unused
src/game.py:362          `nonlocal rand` is unused
src/levels.py:9          'typing.Tuple' imported but unused
src/shop.py:10           'typing.Union' imported but unused
src/shop.py:288          local variable 'amount' is assigned to but never used
```

**Why:** none of these change behaviour; they are noise that hides the next real
warning. `total_ducks_encountered` and `shots_missed` in `handle_duckstats` look
like leftover statistics that were meant to be displayed.

**Suggested change:** remove the unused imports and locals; in `spawn_duck`'s
nested `_hit` helper, drop `rand` from `nonlocal cumulative, rand` (it is only
read there, never rebound); and remove the `f` prefix from the two literal
strings.

---

## 15. Re-sync the example config with the code fallbacks

**Files:** `config.json.example`, `src/game.py`

| Key | Example | Code fallback |
|---|---|---|
| `duck_types.ninja.xp` | 15 | 14 (`get_config("duck_types.ninja.xp", 14)`) |
| `duck_types.fast.chance` | 0.25 | 0.20 (`get_config("duck_types.fast.chance", …0.20)`) |

**Why:** harmless while the example is used, but a config that omits either key
silently behaves differently from the documented one, and the numbers drift
further apart with each edit.

**Suggested change:** pick one value per key and use it in both places — the
example should be the source of truth, with the code fallbacks matching it.

---

## Not defects, worth knowing

These are deliberate designs confirmed during the review; they are listed so they
are not "fixed" by mistake:

- `drop_chance` uses `random() > chance`, so a roll of exactly `0.0` drops even
  when the chance is 0. The README and CHANGELOG both document it.
- `!daily` XP has no per-day cap, and the streak bonus grows without bound.
- Channel and nick keys use `str.lower()` rather than RFC 1459 casemapping, so
  `[]\~` variants are treated as distinct users. Documented in the CHANGELOG.
- The jam model is `level base + jam_modifier`, with one-time migration from the
  legacy absolute `jam_chance`. `jam_modifier` must not be removed from
  `duckhunt.json`.
- `features.shop_enabled`, `features.inventory_enabled` and
  `features.auto_rearm_enabled` are not read by any code path, matching the
  README's note.
