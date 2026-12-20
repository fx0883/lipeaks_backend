import errno
import hashlib
import os
import re
import shutil
import uuid
from urllib.parse import quote
from django.conf import settings
from django.http import FileResponse, HttpResponse

_FILENAME_BAD_RE = re.compile(r'[^a-zA-Z0-9\u4e00-\u9fff._\- ()]+')


def private_root() -> str:
    root = os.path.realpath(settings.MOYUN_PRIVATE_MEDIA_ROOT)
    os.makedirs(root, exist_ok=True)
    return root


def public_media_root() -> str:
    root = os.path.realpath(os.path.join(settings.MEDIA_ROOT, settings.MOYUN_PUBLIC_MEDIA_SUBDIR))
    os.makedirs(root, exist_ok=True)
    return root


def _ensure_within(base_dir: str, candidate_abs: str) -> str:
    base_real = os.path.realpath(base_dir)
    if os.path.islink(candidate_abs):
        raise ValueError("Symlinks are forbidden inside MOYUN media roots.")
    target_real = os.path.realpath(candidate_abs)
    if target_real != base_real and not target_real.startswith(base_real + os.sep):
        raise ValueError(f"Path traversal blocked: {candidate_abs}")
    return target_real


def resolve_private_path(rel_path: str) -> str:
    if not rel_path or rel_path.startswith("/") or "\\" in rel_path or "\x00" in rel_path:
        raise ValueError("Invalid relative path.")
    base = private_root()
    joined = os.path.join(base, rel_path)
    return _ensure_within(base, joined)


def resolve_public_path(rel_path: str) -> str:
    if not rel_path or rel_path.startswith("/") or "\\" in rel_path or "\x00" in rel_path:
        raise ValueError("Invalid public relative path.")
    base = public_media_root()
    joined = os.path.join(base, rel_path)
    return _ensure_within(base, joined)


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_pdf_magic(path_or_file) -> bool:
    if isinstance(path_or_file, (str, os.PathLike)):
        with open(path_or_file, "rb") as fh:
            return fh.read(5) == b"%PDF-"
    pos = path_or_file.tell()
    try:
        head = path_or_file.read(5)
    finally:
        path_or_file.seek(pos)
    return head == b"%PDF-"


def safe_atomic_move(src: str, dst: str) -> None:
    dst_dir = os.path.dirname(dst)
    os.makedirs(dst_dir, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        src_hash = sha256_file(src)
        tmp_dst = f"{dst}.tmp-{uuid.uuid4().hex}"
        try:
            with open(src, "rb") as rf, open(tmp_dst, "wb") as wf:
                shutil.copyfileobj(rf, wf, length=1024 * 1024)
                wf.flush()
                os.fsync(wf.fileno())
            if sha256_file(tmp_dst) != src_hash:
                raise IOError("EXDEV copy checksum mismatch.")
            os.replace(tmp_dst, dst)
            os.unlink(src)
        except Exception:
            if os.path.exists(tmp_dst):
                os.unlink(tmp_dst)
            raise


def sanitize_download_filename(name: str) -> str:
    base = os.path.basename((name or "file.pdf").replace("\\", "/"))
    cleaned = _FILENAME_BAD_RE.sub("_", base).strip(" ._")
    if not cleaned:
        cleaned = "file.pdf"
    return cleaned[:160]


def build_private_file_response(rel_path: str, filename: str, content_type: str) -> HttpResponse:
    abs_path = resolve_private_path(rel_path)
    if not os.path.isfile(abs_path):
        raise FileNotFoundError(abs_path)
    safe_name = sanitize_download_filename(filename)
    ascii_fallback = safe_name.encode("ascii", errors="ignore").decode("ascii").strip() or "download.bin"
    disposition = f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quote(safe_name)}"
    if getattr(settings, "MOYUN_USE_ACCEL_REDIRECT", False):
        prefix = settings.MOYUN_ACCEL_INTERNAL_PREFIX.rstrip("/")
        encoded_rel = "/".join(quote(seg, safe="") for seg in rel_path.lstrip("/").split("/"))
        resp = HttpResponse(b"", status=200, content_type=content_type)
        resp["X-Accel-Redirect"] = f"{prefix}/{encoded_rel}"
        resp["Content-Disposition"] = disposition
        resp["Content-Length"] = str(os.path.getsize(abs_path))
        resp["X-Content-Type-Options"] = "nosniff"
        resp["Cache-Control"] = "private, no-store"
        return resp
    fh = open(abs_path, "rb")
    resp = FileResponse(fh, content_type=content_type, as_attachment=True, filename=safe_name)
    resp["Content-Disposition"] = disposition
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp


def remove_dir_safe(abs_path: str) -> None:
    if os.path.exists(abs_path):
        shutil.rmtree(abs_path, ignore_errors=True)


def _work_media_map(work) -> list[tuple[str, str, str]]:
    """Returns (attr_name, category, target_filename)."""
    return [
        ("audio_normal_path", "audio", "normal.mp3"),
        ("audio_slow_path", "audio", "slow.mp3"),
        ("pdf_hans_letter_path", "pdf", "hans-letter.pdf"),
        ("pdf_hans_a4_path", "pdf", "hans-a4.pdf"),
        ("pdf_hant_letter_path", "pdf", "hant-letter.pdf"),
        ("pdf_hant_a4_path", "pdf", "hant-a4.pdf"),
    ]


def promote_work_media_to_public(work) -> str:
    """Copy/move staged assets into /media/moyun/public/<cat>/<work_id>/<asset_version>/<file>."""
    version = uuid.uuid4().hex[:12]
    updates = {}
    for attr, cat, fname in _work_media_map(work):
        cur = getattr(work, attr) or ""
        if not cur:
            continue
        if cur.startswith("admin_staging/"):
            src = resolve_private_path(cur)
        elif cur.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"):
            rel_pub = cur[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :]
            src = resolve_public_path(rel_pub)
        else:
            continue
        if not os.path.isfile(src):
            continue
        rel_target = f"{cat}/{work.id}/{version}/{fname}"
        dst = resolve_public_path(rel_target)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)
        updates[attr] = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/{rel_target}"
    # Clean previous public version dirs for this work
    for cat in ("audio", "pdf"):
        work_pub_dir = os.path.join(public_media_root(), cat, str(work.id))
        if os.path.isdir(work_pub_dir):
            for entry in os.listdir(work_pub_dir):
                if entry != version:
                    remove_dir_safe(os.path.join(work_pub_dir, entry))
    if updates:
        work.asset_version = version
        for k, v in updates.items():
            setattr(work, k, v)
        work.save(update_fields=["asset_version", *updates.keys()])
    return version


def demote_work_media_to_staging(work) -> None:
    """Move all public assets of an unpublished work back into admin_staging/<work_id>/."""
    updates = {}
    for attr, cat, fname in _work_media_map(work):
        cur = getattr(work, attr) or ""
        if not cur.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"):
            continue
        rel_pub = cur[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :]
        try:
            src = resolve_public_path(rel_pub)
        except ValueError:
            continue
        rel_staging = f"admin_staging/{work.id}/{cat}-{fname}"
        dst = resolve_private_path(rel_staging)
        if os.path.isfile(src):
            safe_atomic_move(src, dst)
        updates[attr] = rel_staging
    # Always delete public dirs so direct links immediately 404
    for cat in ("audio", "pdf"):
        remove_dir_safe(os.path.join(public_media_root(), cat, str(work.id)))
    if updates:
        for k, v in updates.items():
            setattr(work, k, v)
        work.save(update_fields=[*updates.keys()])
