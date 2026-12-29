"""
Framework-agnostic Google OIDC ID token verifier (RS256 via Google JWKS).
"""
import json
import logging
import re
from typing import Optional
from urllib.parse import urlparse
import jwt
import requests
from django.conf import settings
from django.core.cache import cache

from users.utils import normalize_email, sanitize_nickname

logger = logging.getLogger(__name__)

GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS: tuple[str, ...] = ("https://accounts.google.com", "accounts.google.com")
JWKS_CACHE_KEY = "google_oauth:jwks_v3"
JWKS_REFRESH_COOLDOWN_KEY = "google_oauth:jwks_v3:refresh_cooldown"
JWKS_REFRESH_COOLDOWN_SECONDS = 60
MAX_ID_TOKEN_LENGTH = 8192
_MAX_AGE_RE = re.compile(r"max-age=(\d+)", re.IGNORECASE)


class GoogleAuthError(Exception):
    """Domain error raised during Google ID token verification or member resolution."""

    def __init__(self, code: str, message: str, status_code: int = 401):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _parse_jwks_ttl(cache_control: str | None) -> int:
    if not cache_control:
        return 3600
    match = _MAX_AGE_RE.search(cache_control)
    if not match:
        return 3600
    try:
        ttl = int(match.group(1))
    except ValueError:
        return 3600
    return max(300, min(ttl, 86400))


def fetch_google_jwks(force_refresh: bool = False) -> dict[str, dict]:
    """
    Fetch Google's public JWK set indexed by `kid`, cached via Django cache.
    Enforces a 60s refresh cooldown so random unknown `kid` floods cannot DoS Google JWKS.
    """
    cached = cache.get(JWKS_CACHE_KEY)
    if not force_refresh and isinstance(cached, dict) and cached:
        return cached
    if force_refresh and isinstance(cached, dict) and cached:
        if not cache.add(JWKS_REFRESH_COOLDOWN_KEY, 1, timeout=JWKS_REFRESH_COOLDOWN_SECONDS):
            return cached

    try:
        resp = requests.get(GOOGLE_JWKS_URL, timeout=5)
        resp.raise_for_status()
        body = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning(f"Failed to fetch Google JWKS: {exc}")
        raise GoogleAuthError(
            "JWKS_UNAVAILABLE",
            "Unable to verify Google credentials right now.",
            status_code=503,
        ) from exc

    raw_keys = body.get("keys") if isinstance(body, dict) else None
    if not isinstance(raw_keys, list) or not raw_keys:
        raise GoogleAuthError(
            "JWKS_UNAVAILABLE",
            "Unable to verify Google credentials right now.",
            status_code=503,
        )

    indexed = {
        str(k["kid"]): k
        for k in raw_keys
        if isinstance(k, dict)
        and k.get("kid")
        and k.get("kty") == "RSA"
        and k.get("use", "sig") == "sig"
        and k.get("alg", "RS256") == "RS256"
    }
    if not indexed:
        raise GoogleAuthError(
            "JWKS_UNAVAILABLE",
            "Unable to verify Google credentials right now.",
            status_code=503,
        )

    ttl = _parse_jwks_ttl(resp.headers.get("Cache-Control"))
    cache.set(JWKS_CACHE_KEY, indexed, timeout=ttl)
    return indexed


def _resolve_safe_picture(raw_picture: object) -> str:
    pic = str(raw_picture or "").strip()
    if not pic or len(pic) > 200 or any(ch.isspace() or ord(ch) < 32 for ch in pic):
        return ""
    try:
        parsed = urlparse(pic)
    except ValueError:
        return ""
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return ""
    if host != "googleusercontent.com" and not host.endswith(".googleusercontent.com"):
        return ""
    return pic


def verify_google_id_token(
    id_token: str,
    allowed_client_ids: Optional[list[str]] = None,
) -> dict[str, str]:
    """
    Cryptographically verify a Google Identity Services ID token (RS256).
    Returns normalized identity dict: {"sub", "email", "name", "picture"}.
    """
    audiences = (
        allowed_client_ids
        if allowed_client_ids is not None
        else list(getattr(settings, "GOOGLE_OAUTH_CLIENT_IDS", []))
    )
    if not audiences:
        raise GoogleAuthError(
            "GOOGLE_NOT_CONFIGURED",
            "Google sign-in is not configured on this server.",
            status_code=503,
        )

    if not isinstance(id_token, str) or not id_token.strip() or len(id_token) > MAX_ID_TOKEN_LENGTH:
        raise GoogleAuthError("INVALID_TOKEN", "Invalid Google credential.", status_code=401)
    token = id_token.strip()

    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError as exc:
        raise GoogleAuthError("INVALID_TOKEN", "Invalid Google credential.", status_code=401) from exc

    if header.get("alg") != "RS256" or not header.get("kid"):
        raise GoogleAuthError("INVALID_TOKEN", "Invalid Google credential.", status_code=401)

    kid = str(header["kid"])
    keys = fetch_google_jwks(force_refresh=False)
    jwk = keys.get(kid)
    if jwk is None:
        # Handle key rotation once
        keys = fetch_google_jwks(force_refresh=True)
        jwk = keys.get(kid)
    if jwk is None:
        raise GoogleAuthError("INVALID_TOKEN", "Invalid Google credential.", status_code=401)

    try:
        public_key = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(jwk))
        payload = jwt.decode(
            token,
            key=public_key,
            algorithms=["RS256"],
            audience=audiences,
            leeway=10,
            options={"require": ["exp", "iat", "sub", "aud", "iss", "email"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise GoogleAuthError("TOKEN_EXPIRED", "Google credential has expired.", status_code=401) from exc
    except jwt.InvalidTokenError as exc:
        raise GoogleAuthError("INVALID_TOKEN", "Invalid Google credential.", status_code=401) from exc

    if payload.get("iss") not in GOOGLE_ISSUERS:
        raise GoogleAuthError("INVALID_TOKEN", "Invalid Google credential.", status_code=401)

    aud_claim = payload.get("aud")
    azp = payload.get("azp")
    if isinstance(aud_claim, list) and len(aud_claim) > 1:
        if not azp or azp not in audiences:
            raise GoogleAuthError("INVALID_TOKEN", "Invalid Google credential.", status_code=401)
    elif azp is not None and azp not in audiences:
        raise GoogleAuthError("INVALID_TOKEN", "Invalid Google credential.", status_code=401)

    if payload.get("email_verified") is not True:
        raise GoogleAuthError(
            "EMAIL_NOT_VERIFIED",
            "Google account email is not verified.",
            status_code=400,
        )

    email = normalize_email(payload.get("email"))
    if not email:
        raise GoogleAuthError("INVALID_TOKEN", "Google credential missing email.", status_code=400)

    sub = str(payload.get("sub") or "").strip()
    if not sub:
        raise GoogleAuthError("INVALID_TOKEN", "Google credential missing subject.", status_code=401)

    return {
        "sub": sub,
        "email": email,
        "name": sanitize_nickname(payload.get("name"))[:30],
        "picture": _resolve_safe_picture(payload.get("picture")),
    }
