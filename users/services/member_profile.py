"""
Modular service helpers for Member self-service profile, avatar validation/storage,
and safe avatar URL resolution (zero database migrations required).
"""
import logging
import os
import uuid
from django.conf import settings
from PIL import Image, UnidentifiedImageError

from common.utils.image_url import add_domain_to_image_url

logger = logging.getLogger(__name__)

MEMBER_SELF_EDITABLE_FIELDS = (
    "nick_name",
    "phone",
    "first_name",
    "last_name",
    "wechat_id",
)

MEMBER_SELF_BLOCKED_FIELDS = (
    "username",
    "email",
    "tenant",
    "parent",
    "status",
    "is_active",
    "is_deleted",
    "avatar",
)

ALLOWED_AVATAR_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")

ALLOWED_AVATAR_FORMATS = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "GIF": ".gif",
    "WEBP": ".webp",
    "BMP": ".bmp",
}

MAX_AVATAR_BYTES = 10 * 1024 * 1024
MAX_AVATAR_DIMENSION = 4096


class AvatarValidationError(Exception):
    """Raised when an uploaded member avatar fails type, size, or image checks."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def resolve_member_avatar_url(member, request=None) -> str:
    """
    Resolve a Member/User avatar value into a safe displayable URL.
    Preserves external http(s) URLs (e.g. Google profile photos) even when request is None.
    """
    raw = (getattr(member, "avatar", None) or "").strip()
    if not raw:
        return ""
    if raw.startswith(("http://", "https://")):
        return raw
    if request is not None:
        return add_domain_to_image_url(request, raw)
    base_url = getattr(settings, "BASE_URL", "http://localhost:8000").rstrip("/")
    path = raw if raw.startswith("/") else f"/{raw}"
    return f"{base_url}{path}"


def safe_remove_local_avatar(old_avatar: str) -> None:
    """
    Safely remove a previously uploaded local avatar stored under MEDIA_ROOT/avatars/.
    Ignores external URLs and prevents directory traversal outside MEDIA_ROOT/avatars/.
    """
    raw = (old_avatar or "").strip()
    if not raw or raw.startswith(("http://", "https://")):
        return

    rel = raw.lstrip("/")
    media_prefix = (getattr(settings, "MEDIA_URL", "/media/") or "/media/").lstrip("/")
    if not media_prefix.endswith("/"):
        media_prefix = f"{media_prefix}/"
    avatars_prefix = f"{media_prefix}avatars/"
    if not rel.startswith(avatars_prefix):
        return

    sub_path = rel[len(media_prefix):]
    avatars_root = os.path.realpath(os.path.join(settings.MEDIA_ROOT, "avatars"))
    target = os.path.realpath(os.path.join(settings.MEDIA_ROOT, sub_path))
    try:
        if os.path.commonpath([avatars_root, target]) != avatars_root:
            logger.warning("Blocked unsafe avatar cleanup path outside avatars directory")
            return
    except ValueError:
        return

    if os.path.isfile(target):
        try:
            os.remove(target)
            logger.info(f"Removed old member avatar file: {os.path.basename(target)}")
        except OSError as exc:
            logger.warning(f"Failed to remove old member avatar file: {exc}")


def validate_and_save_member_avatar(member, avatar_file, request=None) -> str:
    """
    Validate an uploaded avatar (extension, size, real Pillow image signature & dimensions),
    persist it under MEDIA_ROOT/avatars/ using a canonical extension and UUID filename,
    update member.avatar, clean up any prior local avatar, and return the resolved URL.
    """
    if not avatar_file:
        raise AvatarValidationError("未提供头像文件")

    ext = os.path.splitext(avatar_file.name or "")[1].lower()
    if ext not in ALLOWED_AVATAR_EXTENSIONS:
        raise AvatarValidationError(
            "不支持的文件类型，请上传JPG、PNG、GIF、WEBP或BMP格式的图片"
        )

    configured_max = getattr(settings, "DATA_UPLOAD_MAX_MEMORY_SIZE", MAX_AVATAR_BYTES)
    max_size = min(int(configured_max), MAX_AVATAR_BYTES) if configured_max else MAX_AVATAR_BYTES
    if avatar_file.size > max_size:
        max_size_mb = max_size / (1024 * 1024)
        raise AvatarValidationError(f"文件太大，头像大小不能超过{max_size_mb:.0f}MB")

    try:
        avatar_file.seek(0)
        with Image.open(avatar_file) as img:
            img.verify()

        avatar_file.seek(0)
        with Image.open(avatar_file) as img:
            img_format = (img.format or "").upper()
            if img_format not in ALLOWED_AVATAR_FORMATS:
                raise AvatarValidationError("Invalid or unsupported image file.")
            width, height = img.size
            if width <= 0 or height <= 0 or width > MAX_AVATAR_DIMENSION or height > MAX_AVATAR_DIMENSION:
                raise AvatarValidationError(
                    f"Image dimensions must not exceed {MAX_AVATAR_DIMENSION}x{MAX_AVATAR_DIMENSION} pixels."
                )
            safe_ext = ALLOWED_AVATAR_FORMATS[img_format]
    except AvatarValidationError:
        raise
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError):
        raise AvatarValidationError("Invalid or unsupported image file.")

    avatar_dir = os.path.join(settings.MEDIA_ROOT, "avatars")
    os.makedirs(avatar_dir, exist_ok=True)
    unique_filename = f"{uuid.uuid4()}{safe_ext}"
    file_path = os.path.join(avatar_dir, unique_filename)

    avatar_file.seek(0)
    with open(file_path, "wb+") as destination:
        for chunk in avatar_file.chunks():
            destination.write(chunk)

    old_avatar = member.avatar or ""
    relative_url = f"media/avatars/{unique_filename}"
    try:
        member.avatar = relative_url
        member.save(update_fields=["avatar"])
    except Exception:
        try:
            if os.path.isfile(file_path):
                os.remove(file_path)
        except OSError:
            pass
        raise

    safe_remove_local_avatar(old_avatar)
    return resolve_member_avatar_url(member, request)
