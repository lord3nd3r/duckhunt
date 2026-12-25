# Changelog

## 2026-12-25

- Each player record now stores `best_daily_streak`, the all-time longest `!daily` run. Loading or sanitizing an older save copies the live `daily_streak` into that field when it is higher, so an existing 25-day streak stays the personal best after a missed day resets the live streak to 1.
- `!daily` updates `best_daily_streak` and, when the new streak is longer than 1 and beats every other stored daily streak, the claim message calls out a new all-time daily streak record.
- `!dailytop` shows the top 5 all-time daily streaks across every channel. Each hunter appears once, at the channel where they set their best. Ignored players and the `__pm__` bucket are left out. Ties go to the higher still-active streak, then the more recent claim, then nick.
- `!profile` shows the live daily streak and the all-time best. `!duckhelp` lists `{p}dailytop`.

## 2026-12-24

- Temporary accuracy sabotage (`sabotage_accuracy` / `accuracy_reduction`) and jam sabotage (`sabotage_jam` / `jam_increase`) no longer rewrite stored `accuracy` or `jam_modifier`. The penalty applies while the effect is active and disappears when it expires, including after a restart. `!duckstats`, `!profile`, and `!effects` show the live values. Other temporary effects (bread, clover, insurance, wet clothes, hunting dog, scope, trap, body armor) already applied only while active; expiry still just drops those markers.
- Saves that still have an old sabotage marker get the stored stat restored once on load. If that marker was already cleaned, the old permanent change cannot be reconstructed from `duckhunt.json`.
- Default `gameplay.accuracy_loss_on_miss` is 1 (was 2), matching `accuracy_gain_on_hit`. Default `gameplay.min_accuracy` is 30 (was 10). Hit chance after the level modifier uses the same floor, so a Level 7 hunter at the floor shoots at 30% rather than 10%. An existing `config.json` that already sets those keys keeps its values; update them if you want the new defaults.

## 2026-12-19

- `!daily` XP is configurable under a `daily` section. Omitted keys keep the new defaults, so an existing `config.json` does not need an edit. Existing `last_daily`, `daily_streak`, and `last_daily_date` player fields are unchanged.
- Default base XP is now 15–30 (was 10–25). Each streak day after day 1 adds 5 XP (was 2). The streak bonus is capped at 250 XP by default; `daily.streak_bonus_cap` of `0` or `null` leaves it uncapped.
- Milestone bonuses: +25 XP every 7 days (7, 14, 21, ...) and +100 XP every 30 days (30, 60, 90, ...). A day that is both pays both. The claim message names the milestone bonus when one is awarded.
- A 19-day streak now awards 105–120 XP (base 15–30 plus 90 streak XP). The old formula gave about 46–61 XP.

## 2026-11-29

- Missing or invalid `admins` no longer falls back to the nick `colby`. Admin commands stay unavailable until `admins` is a list. `is_admin` keeps checking later entries for the same nick instead of stopping at the first hostmask miss.
- Save flush waits out `concurrent.futures.TimeoutError` on Python 3.8–3.10 as well as the builtin `TimeoutError`.
- SASL logs through `DuckHuntBot.SASL` so only one rotator writes `logs/duckhunt.log`.
- Legacy shop stats now do something small. `critical_chance` (capped at 25%) can double XP from a hit. `luck_bonus` shifts hit and befriend by at most 10 points. `duck_attraction` adds spawn progress at 0.01 per point, capped at +0.5 for the channel, on top of bread. Binoculars (`reveal_duck`) report the current duck, or that none is there.
- `duck_spawn_speed_modifier` lengthens the spawn wait for the channel's highest level (wait divided by the modifier, floored at 0.1). Bread's per-second progress is unchanged and still stacks on that longer wait.
- The duplicate admin PM `!reload` branch inside command execution is gone. PM restart still goes through the private-command path.
- `PASS` strips CR, LF, and surrounding whitespace before it is sent.
- `reload_no_chargers` now says there are no spare magazines.
- `duckhunt.py` loads `config.json` from the repo root and no longer puts `src/` on `sys.path`. `src` is a regular package. `pyproject.toml` allows Python 3.8 and names setuptools as the build backend.
- `!dh on` tracks the spawn task the same way as other background tasks.
- Code fallbacks for a missing fast-duck chance and ninja XP match `config.json.example` (0.25 and 15). A config that already sets those keys is unchanged.
- Docs, `!duckhelp`, and example comments match this behavior: no default admin nick, level spawn slowdown, bread credit that survives expiry, and the small legacy shop effects.

## 2026-11-14

Bread (2x spawn rate for 20 minutes) now shortens the wait that is already running. Each second adds the current multiplier, so those 20 minutes count double and that credit remains after the effect expires. The old wait compared elapsed time to `base_wait / multiplier` and snapped back to the full wait when bread ended first, which is what happened on a 3305-second wait when bread ran from about 3 minutes in until it expired.

## 2026-11-06

Fixes on top of the 2026-11-05 source snapshot. Nothing here was deployed, and no live database was opened. Restart the bot yourself after you copy these files in.

### Gun jam and Gun Brush

`!bang` rolled the level's jam chance and ignored the jam value Gun Brush writes. `!duckstats` and `!profile` showed that stored value, so a hunter could read 0% and still jam.

The level table is the base chance. Brushes and jam resistance are a permanent `jam_modifier` (percentage points, negative when the gun is cleaner). The 2026-12-24 entry makes jam sabotage temporary again. The number shown in stats is the number the shot rolls. 0 does not roll, so it cannot jam.

Existing saves are migrated once:

- A stored jam of 15 (the old default, never brushed) becomes modifier 0. The hunter jams at the level rate. Level 1 is 0%, level 6 is 5%, level 8 is 8%.
- Each point the stored value sits below 15 is kept. A Gun Brush is -10, so one brush zeros every current level (the highest base is 8). A stored 0, the old clamp after cleaning, becomes -15 and also jams at 0%.
- After `jam_modifier` is saved, later writes of the displayed percentage do not get migrated again.

Using a Gun Brush while effective jam is already 0% is refused, and the brush stays in inventory. Buying one into inventory is not that check. A brush that is used while there is jam to remove keeps the full -10 across level-ups and restarts, even when the current level cannot show all 10 points.

### Other corrections

- `!duckhelp` no longer sleeps inside the read loop. Outgoing chat is still paced, and the pending chat queue stops at 100 messages. PING, PONG, JOIN, and QUIT are not part of that queue.
- `!profile`, `!achievements`, `!topduck`, `!globaltop`, `!duckstats`, `!duckhelp`, `!inv`, `!effects`, `!give`, and `!daily` use the same rate limit as `!bang` and `!shop`. A denied command sends one slow-down notice per refill window.
- Startup no longer treats "stat failed" as "file missing". An unreadable or directory path is left in place and saves are refused. A missing file is still created, with `O_EXCL`, for a first run. Corrupt JSON is copied aside, then `.bak` and `.bak.1` are tried. A new empty file replaces the primary only after that copy succeeded.
- Saves keep the newest snapshot when the disk is slow, write it through a unique temp file, and publish `.bak` by rename. The previous backup is kept as `.bak.1`. A directory fsync is attempted and ignored when the filesystem rejects it.
- `get_player` updates the existing player dict instead of swapping it out. Unknown small fields are kept. Temporary effects keep the newest 20, so a purchase at the cap is not dropped on the next save.
- Admin hostmasks keep `~` and `/`. Channel targets keep `.` (`#foo.bar`). Controls, spaces, commas, and colons are still stripped.
- `!use` / `!shop` match an id, the full name, or one unambiguous whole word. `!shop buy a` no longer buys a Magazine. `!use gun brush` uses the brush. `!use gun brush bob` still takes a target. `find_item("²")` does not raise.
- Shop inventory limits come from the config object the bot already loaded.
- On disconnect, joined channels are remembered and then cleared, spawn loops stop, and ducks from the dead connection are dropped. Reconnect delay goes back to the initial delay only after a session that received `001`. A TCP connect that dies during registration backs off.
- Spawn and duck-timeout loops log a bad iteration and continue. Cancellation still stops them.
- A hunter is "active" only with XP, shots, ducks, or shop spend. Having `current_ammo` on every saved record no longer counts. This is not an account-age rule.
- The bot's own `NICK` updates `current_nick`. `PING` without a colon is echoed. A replacement rejoin task is not removed by the task it cancelled.
- Outgoing IRC text is split on UTF-8 bytes so a line stays within 512 bytes. Notices are split the same way instead of being cut at 400 characters.
- `!duckstats` keeps the colour number (green stays colour 3).
- `!give` no longer prefixes the nick twice when the target is missing.
- Private messages reply to the sender. `!bang`, `!shop`, and the other game commands in PM are refused and do not create a `__pm__` player. `!duckhelp` and the existing admin PM commands still run.
- A multi-line `CAP LS` is collected before deciding SASL is missing. Numeric `907` does not send `NICK`/`USER` again when the bot is already registered.
- A second shutdown signal does not cancel tasks that are already flushing the database.

### Reviewed and not changed

- `duck_spawn_speed_modifier` was unused on this date. The 2026-11-29 entry applies it by dividing the spawn wait by the highest level's modifier.

## 2026-11-06 — Item drops for every duck type

A killing shot rolls one item drop. Normal, fast, golden, and ninja keep the drop chance and table in config when that type has a non-empty `*_duck_drops` list (`config.json.example`: normal 15%, fast 25%, ninja 30%, golden 50%). Flock members have no table. Each member you kill uses the normal duck's chance and `normal_duck_drops`. Any other type without a table does the same, so a missing table is not a silent 0% drop. `drop_chance` 0 skips ordinary rolls; it is not absolute, because the check is `random > chance`.

Misses, ninja dodges, befriends, fly-aways, and a golden duck's non-killing hits do not drop. One flock is not one shared roll: each member is one shot and at most one item. The same inventory total cap as before still applies. No config edit is required for a bot whose config already has normal duck drops. `drop_chance` 0 on a type that has a table skips ordinary rolls. The comparison is `random > chance`, so a roll of exactly 0.0 would still drop.

### Still unchanged

- `!daily` remains a 24 hour cooldown. The streak still uses the local calendar date. The 2026-12-19 entry raises the streak bonus and adds a default cap. The help text already says 24 hours.
- Nicks and channels still use `str.lower()`. RFC 1459 casemapping would risk merging or splitting saved names, so there is no automatic rewrite.
- No player-count check was added to block saves. A small or empty database can be legitimate.

### Saved fields

New players store `jam_modifier: 0` next to the old `jam_chance`. After the first load of an old record, `jam_modifier` is the value that matters. `jam_chance` may also be rewritten to the effective percentage when a brush or sabotage is used. Do not delete `jam_modifier` from `duckhunt.json`.
