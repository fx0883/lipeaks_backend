import errno
import hashlib
import os
import re
import shutil
import uuid
from urllib.parse import quote
from django.conf import settings
from django.db import transaction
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


def _copy_file_verified(src: str, dst: str) -> None:
    src_hash = sha256_file(src)
    with open(src, "rb") as rf, open(dst, "wb") as wf:
        shutil.copyfileobj(rf, wf, length=1024 * 1024)
        wf.flush()
        os.fsync(wf.fileno())
    if sha256_file(dst) != src_hash:
        raise IOError(f"EXDEV copy checksum mismatch for {src}")


def safe_atomic_move(src: str, dst: str) -> None:
    dst_dir = os.path.dirname(dst)
    os.makedirs(dst_dir, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        if os.path.isdir(src):
            tmp_dst = f"{dst}.tmp-{uuid.uuid4().hex}"
            try:
                os.makedirs(tmp_dst, exist_ok=False)
                for root, dirs, files in os.walk(src):
                    rel_root = os.path.relpath(root, src)
                    target_root = tmp_dst if rel_root == "." else os.path.join(tmp_dst, rel_root)
                    os.makedirs(target_root, exist_ok=True)
                    for d in dirs:
                        os.makedirs(os.path.join(target_root, d), exist_ok=True)
                    for fname in files:
                        _copy_file_verified(os.path.join(root, fname), os.path.join(target_root, fname))
                if os.path.isdir(dst) and not os.listdir(dst):
                    os.rmdir(dst)
                os.replace(tmp_dst, dst)
                shutil.rmtree(src)
            except Exception:
                remove_dir_safe(tmp_dst)
                raise
            return
        tmp_dst = f"{dst}.tmp-{uuid.uuid4().hex}"
        try:
            _copy_file_verified(src, tmp_dst)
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
        canonical_rel = os.path.relpath(abs_path, private_root()).replace(os.sep, "/")
        encoded_rel = "/".join(quote(seg, safe="") for seg in canonical_rel.lstrip("/").split("/"))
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
    """Returns (attr_name, category, target_filename), preserving audio extension (.mp3/.m4a)."""
    def _audio_name(path: str, stem: str) -> str:
        ext = os.path.splitext(path or "")[1].lower()
        return f"{stem}{ext if ext in ('.mp3', '.m4a') else '.mp3'}"

    return [
        ("audio_normal_path", "audio", _audio_name(work.audio_normal_path, "normal")),
        ("audio_slow_path", "audio", _audio_name(work.audio_slow_path, "slow")),
        ("pdf_hans_letter_path", "pdf", "hans-letter.pdf"),
        ("pdf_hans_a4_path", "pdf", "hans-a4.pdf"),
        ("pdf_hant_letter_path", "pdf", "hant-letter.pdf"),
        ("pdf_hant_a4_path", "pdf", "hant-a4.pdf"),
    ]


def promote_work_media_to_public(work) -> str:
    """Copy staged assets into /media/moyun/public/<cat>/<work_id>/<asset_version>/<file>; prune old dirs on_commit."""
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
    old_dirs: list[str] = []
    for cat in ("audio", "pdf"):
        work_pub_dir = os.path.join(public_media_root(), cat, str(work.id))
        if os.path.isdir(work_pub_dir):
            for entry in os.listdir(work_pub_dir):
                if entry != version:
                    old_dirs.append(os.path.join(work_pub_dir, entry))
    if updates:
        work.asset_version = version
        for k, v in updates.items():
            setattr(work, k, v)
        work.save(update_fields=["asset_version", *updates.keys()])
    if old_dirs:
        transaction.on_commit(lambda dirs=old_dirs: [remove_dir_safe(d) for d in dirs])
    return version


def demote_work_media_to_staging(work) -> None:
    """Copy public assets back into admin_staging/<work_id>/ and remove public dirs strictly on_commit."""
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
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        updates[attr] = rel_staging
    if updates:
        for k, v in updates.items():
            setattr(work, k, v)
        work.save(update_fields=[*updates.keys()])
    pub_dirs = [os.path.join(public_media_root(), cat, str(work.id)) for cat in ("audio", "pdf")]
    transaction.on_commit(lambda dirs=pub_dirs: [remove_dir_safe(d) for d in dirs])
