import base64
import hashlib
import hmac
import re
import secrets
from urllib.parse import urlsplit
from cryptography.fernet import Fernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

_SAFE_NEXT_PATH_RE = re.compile(r"^/[a-zA-Z0-9/_-]*$")


def _get_pepper() -> bytes:
    pepper = getattr(settings, "MOYUN_TOKEN_PEPPER", "")
    if not pepper:
        raise ImproperlyConfigured("MOYUN_TOKEN_PEPPER must be configured.")
    return pepper.encode("utf-8")


def _get_fernet() -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(_get_pepper()).digest())
    return Fernet(key)


def generate_opaque_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hmac_token_hash(raw: str) -> str:
    return hmac.new(_get_pepper(), raw.encode("utf-8"), hashlib.sha256).hexdigest()


def encrypt_token(raw: str) -> str:
    """Symmetrically encrypt bearer download token for idempotent replay (PRD FR-STATE-05)."""
    return _get_fernet().encrypt(raw.encode("utf-8")).decode("ascii")


def decrypt_token(token_enc: str) -> str:
    return _get_fernet().decrypt(token_enc.encode("ascii")).decode("utf-8")


def validate_safe_next_path(next_path: str | None, fallback: str = "/account/") -> str:
    if not next_path or not isinstance(next_path, str):
        return fallback
    candidate = next_path.strip()
    if len(candidate) > 200:
        return fallback
    if any(ord(c) < 32 or ord(c) == 127 for c in candidate):
        return fallback
    if candidate.startswith("//") or "\\" in candidate:
        return fallback
    if ":" in candidate.split("?", 1)[0]:
        return fallback
    parts = urlsplit(candidate)
    if parts.scheme or parts.netloc:
        return fallback
    if not _SAFE_NEXT_PATH_RE.match(parts.path):
        return fallback
    if parts.query and ("//" in parts.query or "\\" in parts.query):
        return fallback
    return candidate


def mask_email(email: str) -> str:
    if not email or "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    if not local:
        return f"***@{domain}"
    return f"{local[0]}***@{domain}"
