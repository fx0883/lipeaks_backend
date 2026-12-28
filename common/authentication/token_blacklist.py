"""
JWT 黑名单与用户级令牌吊销模块（基于 Django Cache / Redis）
"""
import logging
import time
import jwt
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

JTI_PREFIX = "jwt:blacklist:jti:"
USER_REVOKE_PREFIX = "jwt:revoked_before:"


def get_model_type(user) -> str:
    try:
        from users.models import Member
        if isinstance(user, Member):
            return "member"
    except ImportError:
        pass
    return "user"


def get_user_revoked_before_ms(model_type: str, user_id: int) -> int | None:
    return cache.get(f"{USER_REVOKE_PREFIX}{model_type}:{user_id}")


def next_issued_at_ms(model_type: str, user_id: int) -> int:
    """
    返回严格大于当前用户吊销水位线的签发时间戳（毫秒），
    确保吊销后同毫秒内重新签发的新令牌不会被误判为已吊销。
    """
    prev_cutoff = get_user_revoked_before_ms(model_type, user_id) or 0
    return max(int(time.time() * 1000), prev_cutoff + 1)


def blacklist_token_jti(jti: str | None, exp_ts: int | float | None = None) -> None:
    """
    将指定 JWT 的 jti 加入黑名单，TTL 对齐令牌剩余有效期（含 60s 时钟缓冲）。
    """
    if not jti:
        return
    if isinstance(exp_ts, (int, float)):
        ttl = max(1, int(exp_ts - time.time()) + 60)
    else:
        ttl = settings.JWT_AUTH["JWT_REFRESH_EXPIRATION_DELTA"] + 60
    cache.set(f"{JTI_PREFIX}{jti}", 1, timeout=ttl)


def blacklist_raw_token(raw_token: str | None) -> None:
    """
    解析原始 JWT 字符串并加入黑名单；若令牌无效或已过期则静默跳过。
    """
    if not raw_token or not isinstance(raw_token, str):
        return
    try:
        payload = jwt.decode(
            raw_token,
            settings.JWT_AUTH["JWT_SECRET_KEY"],
            algorithms=[settings.JWT_AUTH["JWT_ALGORITHM"]],
        )
    except (jwt.ExpiredSignatureError, jwt.InvalidTokenError):
        return
    blacklist_token_jti(payload.get("jti"), payload.get("exp"))


def revoke_all_user_tokens(user) -> int:
    """
    吊销指定用户/成员此前签发的所有 JWT（用于退出登录、修改密码、重置密码）。
    """
    model_type = get_model_type(user)
    prev_cutoff = get_user_revoked_before_ms(model_type, user.id) or 0
    cutoff_ms = max(int(time.time() * 1000), prev_cutoff + 1)
    ttl = settings.JWT_AUTH["JWT_REFRESH_EXPIRATION_DELTA"] + 60
    cache.set(f"{USER_REVOKE_PREFIX}{model_type}:{user.id}", cutoff_ms, timeout=ttl)
    return cutoff_ms


def is_token_revoked(payload: dict) -> bool:
    """
    判断 JWT payload 是否已被单令牌黑名单或用户级吊销水位线作废。
    """
    jti = payload.get("jti")
    if jti and cache.get(f"{JTI_PREFIX}{jti}"):
        return True

    user_id = payload.get("user_id")
    model_type = payload.get("model_type", "user")
    if isinstance(user_id, int) and user_id > 0:
        cutoff_ms = get_user_revoked_before_ms(model_type, user_id)
        if cutoff_ms is not None:
            iat_ms = payload.get("iat_ms")
            if isinstance(iat_ms, (int, float)):
                return iat_ms <= cutoff_ms
            iat = payload.get("iat")
            if isinstance(iat, (int, float)):
                return int(iat * 1000) <= cutoff_ms
            # 遗留令牌无 iat/iat_ms，发生用户级吊销后一律视为已失效
            return True

    return False
