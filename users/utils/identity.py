"""
Framework-agnostic identity normalization and defaults for user/member registration.
"""
import hashlib
from typing import Callable, Optional
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError as DjangoValidationError

from users.utils.nickname import generate_random_english_nickname, sanitize_nickname

_username_validator = UnicodeUsernameValidator()
MAX_USERNAME_LENGTH = 150


class IdentityValidationError(Exception):
    """Raised when registration identity fields violate invariants."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


def normalize_email(raw_email: str | None) -> str:
    """Strip whitespace and lowercase an email address."""
    return (raw_email or "").strip().lower()


def _safe_fallback_username(normalized_email: str) -> str:
    """Deterministic ASCII username fallback for valid RFC emails rejected by UnicodeUsernameValidator or >150 chars."""
    digest = hashlib.sha256(normalized_email.encode("utf-8")).hexdigest()[:16]
    return f"m_{digest}"


def resolve_registration_username(
    raw_username: str | None,
    normalized_email: str,
) -> tuple[str, bool]:
    """
    Return (username, derived_from_email).
    - When raw_username is omitted or blank, default username identically to normalized_email
      (falling back to a deterministic ASCII handle only when email exceeds 150 chars or fails
      Django's UnicodeUsernameValidator, e.g. containing apostrophe or '!').
    - When raw_username contains '@', reject mismatches against normalized_email to prevent
      hijacking or blocking another user's email login identifier.
    """
    cleaned = (raw_username or "").strip()
    if cleaned:
        if "@" in cleaned:
            if cleaned.lower() != normalized_email:
                raise IdentityValidationError(
                    "username",
                    "Custom username cannot look like a different email address.",
                )
            return normalized_email, True
        return cleaned, False

    if not normalized_email:
        raise IdentityValidationError("email", "Email address is required.")
    if len(normalized_email) <= MAX_USERNAME_LENGTH:
        try:
            _username_validator(normalized_email)
            return normalized_email, True
        except DjangoValidationError:
            pass
    return _safe_fallback_username(normalized_email), True


def resolve_registration_nickname(
    raw_nickname: str | None,
    existing_checker: Optional[Callable[[str], bool]] = None,
) -> str:
    """Return sanitized nickname when provided, otherwise generate a random English one."""
    cleaned = sanitize_nickname(raw_nickname)
    if cleaned:
        return cleaned[:30]
    return generate_random_english_nickname(existing_checker=existing_checker)
