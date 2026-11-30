"""
Utility functions for DuckHunt Bot
"""

import json
import os
import random
import re
from typing import Any, Dict, List, Optional, Tuple


class MessageManager:
    """Manages customizable IRC messages with color support"""

    def __init__(self, messages_file: str = "messages.json", command_prefix: str = "!"):
        self.messages_file = messages_file
        self.command_prefix = command_prefix if command_prefix else "!"
        self.messages = {}
        self.load_messages()

    def load_messages(self):
        """Load messages from JSON file"""
        try:
            if os.path.exists(self.messages_file):
                with open(self.messages_file, "r", encoding="utf-8") as f:
                    self.messages = json.load(f)
            else:
                # Fallback messages if file doesn't exist
                self.messages = self._get_default_messages()
        except Exception as e:
            print(f"Error loading messages: {e}, using defaults")
            self.messages = self._get_default_messages()

    def _get_default_messages(self) -> Dict[str, Any]:
        """Default fallback messages without colors"""
        return {
            "duck_spawn": [
                "・゜゜・。。・゜゜\\_o< QUACK! A duck has appeared! Type {prefix}bang to shoot it!",
                "・゜゜・。。・゜゜\\_o< *flap flap* A wild duck landed! Use {prefix}bang to hunt it!",
                "A duck swoops into view! Quick, type {prefix}bang before it escapes!",
                "・゜゜・。。・゜゜\\_o< Quack quack! Fresh duck spotted! {prefix}bang to bag it!",
                "*rustling* A duck waddles out from the bushes! Fire with {prefix}bang!",
                "・゜゜・。。・゜゜\\_o< Splash! A duck surfaces! Shoot it with {prefix}bang!",
            ],
            "duck_flies_away": "The duck flies away. ·°'`'°-.,¸¸.·°'`",
            "bang_hit": "{nick} > *BANG* You shot the duck! [+{xp_gained} xp] [Total ducks: {ducks_shot}]",
            "bang_miss": "{nick} > *BANG* You missed the duck!",
            "bang_no_duck": "{nick} > *BANG* What did you shoot at? There is no duck in the area... [GUN CONFISCATED]",
            "bang_no_ammo": "{nick} > *click* You're out of ammo! Use {prefix}reload",
            "bang_not_armed": "{nick} > You are not armed.",
            "reload_success": "{nick} > *click* Reloaded! [Ammo: {ammo}/{max_ammo}] [Chargers: {chargers}]",
            "reload_already_loaded": "{nick} > Your gun is already loaded!",
            "reload_no_chargers": "{nick} > You have no spare magazines. Use {prefix}shop to buy one.",
            "reload_not_armed": "{nick} > You are not armed.",
            "shop_display": "DuckHunt Shop: {items} | You have {xp} XP",
            "shop_item_format": "({id}) {name} - {price} XP",
            "help_header": "DuckHunt Commands:",
            "help_user_commands": "{prefix}bang - Shoot at ducks | {prefix}reload - Reload your gun | {prefix}shop - View the shop",
            "help_help_command": "{prefix}duckhelp - Show this help",
            "help_admin_commands": "Admin: {prefix}dh <on|off|status> [#channel] | {prefix}rearm <player> | {prefix}disarm <player> | {prefix}ignore <player> | {prefix}unignore <player> | {prefix}ducklaunch",
            "admin_rearm_player": "[ADMIN] {target} has been rearmed by {admin}",
            "admin_rearm_all": "[ADMIN] All players have been rearmed by {admin}",
            "admin_disarm": "[ADMIN] {target} has been disarmed by {admin}",
            "admin_ignore": "[ADMIN] {target} is now ignored by {admin}",
            "admin_unignore": "[ADMIN] {target} is no longer ignored by {admin}",
            "admin_ducklaunch": "[ADMIN] A duck has been launched by {admin}",
            "admin_ducklaunch_not_enabled": "[ADMIN] This channel is not enabled for duckhunt",
            "usage_rearm": "Usage: {prefix}rearm <player>",
            "usage_disarm": "Usage: {prefix}disarm <player>",
            "usage_ignore": "Usage: {prefix}ignore <player>",
            "usage_unignore": "Usage: {prefix}unignore <player>",
        }

    def get(self, key: str, **kwargs) -> str:
        """Get a formatted message by key with enhanced error handling"""
        try:
            if key not in self.messages:
                return f"[Missing message: {key}]"

            message = self.messages[key]

            # If message is an array, randomly select one
            if isinstance(message, list):
                if not message:
                    return f"[Empty message array: {key}]"
                message = random.choice(message)

            # Ensure message is a string
            if not isinstance(message, str):
                return f"[Invalid message type: {key}]"

            # Replace color placeholders with IRC codes
            if "colours" in self.messages and isinstance(
                self.messages["colours"], dict
            ):
                for color_name, color_code in self.messages["colours"].items():
                    placeholder = "{" + color_name + "}"
                    message = message.replace(placeholder, color_code)

            # Replace the command-prefix placeholder so message text (help/usage
            # strings etc.) always reflects the configured prefix instead of a
            # hardcoded "!".
            message = message.replace("{prefix}", self.command_prefix)

            # Sanitize kwargs to prevent injection and ensure all values are safe
            safe_kwargs = {}
            for k, v in kwargs.items():
                try:
                    # Sanitize key and value
                    safe_key = str(k)[:50] if k is not None else "unknown"
                    if isinstance(v, (int, float)):
                        safe_kwargs[safe_key] = v
                    elif v is None:
                        safe_kwargs[safe_key] = ""
                    else:
                        # Sanitize string values
                        safe_value = str(v)[
                            :4000
                        ]  # Limit length (increased to allow long shop lists)
                        safe_value = safe_value.replace("\r", "").replace(
                            "\n", " "
                        )  # Remove newlines
                        safe_kwargs[safe_key] = safe_value
                except Exception:
                    safe_kwargs[str(k)] = "[error]"

            # Format with provided variables using safe formatting
            try:
                return message.format(**safe_kwargs)
            except KeyError as e:
                # Try to identify missing keys and provide defaults
                missing_key = str(e).strip("'\"")

                # Common defaults for missing keys
                defaults = {
                    "nick": "Player",
                    "xp_gained": 0,
                    "ducks_shot": 0,
                    "ducks_befriended": 0,
                    "hp_remaining": 0,
                    "ammo": 0,
                    "max_ammo": 0,
                    "magazines": 0,
                    "target": "Unknown",
                    "victim": "someone",
                    "xp_lost": 0,
                    "xp": 0,
                }

                # Add default for missing key
                if missing_key in defaults:
                    safe_kwargs[missing_key] = defaults[missing_key]
                else:
                    safe_kwargs[missing_key] = f"[{missing_key}]"

                try:
                    return message.format(**safe_kwargs)
                except Exception:
                    return f"[Format error in {key}: missing {missing_key}]"

            except ValueError as e:
                return f"[Format error in {key}: {e}]"
            except Exception as e:
                return f"[Message error in {key}: {e}]"

        except Exception as e:
            return f"[Critical message error: {e}]"

    def get_choice(
        self, key: str, match: str = None, index: int = None, **kwargs
    ) -> str:
        """Select a message deterministically from a list by matching substring or index.

        If `match` is provided, returns the first list entry containing the substring.
        If `index` is provided, returns the entry at that index (if valid).
        Falls back to random choice when neither match nor index resolve.
        The returned message is formatted the same as `get`.
        """
        try:
            if key not in self.messages:
                return f"[Missing message: {key}]"

            message = self.messages[key]

            if isinstance(message, list):
                chosen = None
                if match:
                    for entry in message:
                        if match in (entry or ""):
                            chosen = entry
                            break
                if chosen is None and index is not None:
                    try:
                        chosen = message[index]
                    except Exception:
                        chosen = None
                if chosen is None:
                    chosen = (
                        random.choice(message)
                        if message
                        else f"[Empty message array: {key}]"
                    )
                message = chosen

            # Delegate to existing formatting behavior by re-using get's internals
            # We temporarily insert the resolved message into a small dict and call format logic.
            # Replace color placeholders
            if "colours" in self.messages and isinstance(
                self.messages["colours"], dict
            ):
                for color_name, color_code in self.messages["colours"].items():
                    placeholder = "{" + color_name + "}"
                    message = message.replace(placeholder, color_code)

            safe_kwargs = {}
            for k, v in kwargs.items():
                try:
                    safe_key = str(k)[:50] if k is not None else "unknown"
                    if isinstance(v, (int, float)):
                        safe_kwargs[safe_key] = v
                    elif v is None:
                        safe_kwargs[safe_key] = ""
                    else:
                        safe_value = str(v)[:4000]
                        safe_value = safe_value.replace("\r", "").replace("\n", " ")
                        safe_kwargs[safe_key] = safe_value
                except Exception:
                    safe_kwargs[str(k)] = "[error]"

            try:
                return message.format(**safe_kwargs)
            except Exception as e:
                return f"[Format error in {key}: {e}]"
        except Exception as e:
            return f"[Critical message error: {e}]"

    def reload(self):
        """Reload messages from file"""
        self.load_messages()


class InputValidator:
    """Input validation utilities"""

    @staticmethod
    def validate_nickname(nick: str) -> bool:
        """Validate IRC nickname format"""
        if not nick or len(nick) > 30:
            return False
        pattern = r"^[a-zA-Z\[\]\\`_^{|}][a-zA-Z0-9\[\]\\`_^{|}\-]*$"
        return bool(re.match(pattern, nick))

    @staticmethod
    def validate_channel(channel: str) -> bool:
        """Validate IRC channel format"""
        if not channel or len(channel) > 50:
            return False
        return channel.startswith("#") and " " not in channel

    @staticmethod
    def validate_numeric_input(
        value: str, min_val: Optional[int] = None, max_val: Optional[int] = None
    ) -> Optional[int]:
        """Safely parse and validate numeric input"""
        try:
            num = int(value)
            if min_val is not None and num < min_val:
                return None
            if max_val is not None and num > max_val:
                return None
            return num
        except (ValueError, TypeError):
            return None

    @staticmethod
    def sanitize_message(message: str) -> str:
        """Sanitize user input message"""
        if not message:
            return ""
        sanitized = "".join(
            char for char in message if ord(char) >= 32 or char in "\t\n"
        )
        return sanitized[:500]


def split_irc_text(text: str, max_bytes: int) -> List[str]:
    """Split text so each piece encodes to at most ``max_bytes`` UTF-8 bytes.

    IRC line length is 512 bytes including CRLF, not 512 characters. A 400-character
    message of non-ASCII text overflows that. Words longer than the budget are
    hard-wrapped on character boundaries that stay valid UTF-8.
    """
    if not isinstance(text, str) or not text:
        return []
    if max_bytes < 8:
        max_bytes = 8
    parts: List[str] = []
    current: List[str] = []
    size = 0

    def flush() -> None:
        nonlocal current, size
        if current:
            parts.append("".join(current))
            current = []
            size = 0

    def hard_wrap(word: str) -> None:
        nonlocal current, size
        flush()
        buf = bytearray()
        chars: List[str] = []
        for ch in word:
            encoded = ch.encode("utf-8")
            if len(encoded) > max_bytes:
                continue
            if len(buf) + len(encoded) > max_bytes:
                parts.append("".join(chars))
                buf = bytearray()
                chars = []
            buf.extend(encoded)
            chars.append(ch)
        if chars:
            current = ["".join(chars)]
            size = len(buf)

    for word in text.split(" "):
        word_len = len(word.encode("utf-8"))
        if word_len > max_bytes:
            hard_wrap(word)
            continue
        extra = word_len if size == 0 else size + 1 + word_len
        if size and extra > max_bytes:
            flush()
        if current:
            current.append(" ")
            size += 1
        current.append(word)
        size += word_len
    flush()
    return parts


def parse_irc_message(line: str) -> Tuple[str, str, List[str], str]:
    """Parse IRC message format with comprehensive error handling"""
    try:
        # Validate input
        if not isinstance(line, str):
            raise ValueError(f"Expected string, got {type(line)}")

        # Handle empty or whitespace-only lines
        if not line or not line.strip():
            return "", "", [], ""

        line = line.strip()

        # Initialize return values
        prefix = ""
        trailing = ""
        command = ""
        params = []

        # Handle prefix (starts with :)
        if line.startswith(":"):
            try:
                if " " in line[1:]:
                    prefix, line = line[1:].split(" ", 1)
                else:
                    # Handle malformed IRC line with no space after prefix
                    prefix = line[1:]
                    line = ""
            except ValueError:
                # If split fails, treat entire line as prefix
                prefix = line[1:]
                line = ""

        # Handle trailing parameter (starts with ' :')
        if line and " :" in line:
            try:
                line, trailing = line.split(" :", 1)
            except ValueError:
                # If split fails, keep line as is
                pass

        # Parse command and parameters
        if line:
            try:
                parts = line.split()
                command = parts[0] if parts else ""
                params = parts[1:] if len(parts) > 1 else []
            except Exception:
                # If parsing fails, try to extract at least the command
                command = line.split()[0] if line.split() else ""
                params = []

        # Validate that we have at least a command
        if not command and not prefix:
            raise ValueError(
                f"No valid command or prefix found in line: {line[:50]}..."
            )

        return prefix, command, params, trailing

    except Exception as e:
        # Log the error but return safe defaults to prevent crashes
        import logging

        logger = logging.getLogger(__name__)
        logger.warning(f"Error parsing IRC message '{line[:50]}...': {e}")
        return "", "UNKNOWN", [], ""
