"""
Random English display-name generator and sanitizer for member/user registration.
"""
import re
import secrets
from typing import Callable, Optional

ADJECTIVES: tuple[str, ...] = (
    "Amber", "Autumn", "Azure", "Bright", "Calm", "Clear", "Cloud", "Coral",
    "Crisp", "Dawn", "Gentle", "Golden", "Hazel", "Ivory", "Jade", "Lunar",
    "Maple", "Misty", "Mossy", "Noble", "Olive", "Quiet", "River", "Rose",
    "Sage", "Serene", "Silver", "Soft", "Solar", "Still", "Velvet", "Warm",
)

NOUNS: tuple[str, ...] = (
    "Breeze", "Brook", "Cedar", "Crane", "Creek", "Crest", "Finch", "Forest",
    "Garden", "Grove", "Harbor", "Heron", "Hill", "Lake", "Lantern", "Leaf",
    "Lotus", "Meadow", "Moon", "Orchid", "Owl", "Peak", "Pine", "Pond",
    "Reed", "Ridge", "Robin", "Shore", "Star", "Stone", "Valley", "Willow",
)

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")


def sanitize_nickname(raw_nickname: str | None) -> str:
    """Strip ASCII control characters (including CR/LF) and trim whitespace."""
    if not raw_nickname:
        return ""
    return _CONTROL_CHARS_RE.sub(" ", str(raw_nickname)).strip()


def _compose_candidate(digits: int = 2) -> str:
    adj = secrets.choice(ADJECTIVES)
    noun = secrets.choice(NOUNS)
    if digits == 2:
        num = secrets.randbelow(90) + 10
    elif digits == 3:
        num = secrets.randbelow(900) + 100
    else:
        return f"{adj}{noun}{secrets.token_hex(2).upper()}"
    return f"{adj}{noun}{num}"


def generate_random_english_nickname(
    existing_checker: Optional[Callable[[str], bool]] = None,
    max_attempts: int = 5,
) -> str:
    """
    Generate a clean ASCII English display name (e.g. QuietWillow42).
    Retries with 2 digits, then 3 digits, then a 4-hex suffix on collision.
    Always stays well within BaseUserModel.nick_name max_length=30.
    """
    attempts = max(1, max_attempts)
    for digits in (2, 3):
        for _ in range(attempts):
            candidate = _compose_candidate(digits=digits)
            if existing_checker is None or not existing_checker(candidate):
                return candidate
    return _compose_candidate(digits=4)
