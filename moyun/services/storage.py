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
    # Check every ancestor component (not just the leaf) for symlinks before resolving.
    base_abs = os.path.normpath(os.path.abspath(base_dir))
    cand_abs = os.path.normpath(os.path.abspath(candidate_abs))
    if cand_abs != base_abs and cand_abs.startswith(base_abs + os.sep):
        rel = os.path.relpath(cand_abs, base_abs)
        cur = base_abs
        for part in rel.split(os.sep):
            if not part or part == ".":
                continue
            cur = os.path.join(cur, part)
            if os.path.islink(cur):
                raise ValueError("Symlinks are forbidden inside MOYUN media roots.")
    elif os.path.islink(candidate_abs):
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


def _atomic_copy(src: str, dst: str) -> None:
    """Copy src to dst atomically via sibling temp file + fsync + os.replace."""
    dst_dir = os.path.dirname(dst)
    os.makedirs(dst_dir, exist_ok=True)
    if os.path.islink(src) or os.path.islink(dst):
        raise ValueError("Symlinks are forbidden inside MOYUN media roots.")
    tmp_dst = f"{dst}.tmp-{uuid.uuid4().hex}"
    try:
        shutil.copy2(src, tmp_dst)
        with open(tmp_dst, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp_dst, dst)
    except Exception:
        if os.path.exists(tmp_dst):
            try:
                os.unlink(tmp_dst)
            except OSError:
                pass
        raise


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


def promote_entity_media_to_public(
    entity,
    *,
    staging_prefix: str = "admin_staging",
    public_prefix: str = "",
) -> str:
    """Copy staged assets into /media/moyun/public/[<public_prefix>/]<cat>/<id>/<version>/<file>; prune old dirs on_commit."""
    version = uuid.uuid4().hex[:12]
    staging_norm = staging_prefix.strip("/")
    pub_sub = public_prefix.strip("/")
    updates = {}
    for attr, cat, fname in _work_media_map(entity):
        cur = getattr(entity, attr) or ""
        if not cur:
            continue
        if cur.startswith(f"{staging_norm}/"):
            src = resolve_private_path(cur)
        elif cur.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"):
            rel_pub = cur[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :]
            src = resolve_public_path(rel_pub)
        else:
            continue
        if not os.path.isfile(src):
            continue
        rel_target = f"{pub_sub}/{cat}/{entity.id}/{version}/{fname}" if pub_sub else f"{cat}/{entity.id}/{version}/{fname}"
        dst = resolve_public_path(rel_target)
        _atomic_copy(src, dst)
        updates[attr] = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/{rel_target}"
    old_dirs: list[str] = []
    base_pub = os.path.join(public_media_root(), pub_sub) if pub_sub else public_media_root()
    for cat in ("audio", "pdf"):
        entity_pub_dir = os.path.join(base_pub, cat, str(entity.id))
        if os.path.isdir(entity_pub_dir):
            for entry in os.listdir(entity_pub_dir):
                if entry != version:
                    old_dirs.append(os.path.join(entity_pub_dir, entry))
    if updates:
        entity.asset_version = version
        for k, v in updates.items():
            setattr(entity, k, v)
        entity.save(update_fields=["asset_version", *updates.keys(), "updated_at"])
        if old_dirs:
            transaction.on_commit(lambda dirs=old_dirs: [remove_dir_safe(d) for d in dirs])
    return version


def demote_entity_media_to_staging(
    entity,
    *,
    staging_prefix: str = "admin_staging",
    public_prefix: str = "",
) -> None:
    """Copy public assets back into <staging_prefix>/<id>/ and remove public dirs strictly on_commit."""
    staging_norm = staging_prefix.strip("/")
    pub_sub = public_prefix.strip("/")
    updates = {}
    for attr, cat, fname in _work_media_map(entity):
        cur = getattr(entity, attr) or ""
        if not cur.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"):
            continue
        rel_pub = cur[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :]
        try:
            src = resolve_public_path(rel_pub)
        except ValueError:
            continue
        rel_staging = f"{staging_norm}/{entity.id}/{cat}-{fname}"
        dst = resolve_private_path(rel_staging)
        if os.path.isfile(src):
            _atomic_copy(src, dst)
            updates[attr] = rel_staging
    if updates:
        for k, v in updates.items():
            setattr(entity, k, v)
        entity.save(update_fields=[*updates.keys(), "updated_at"])
    base_pub = os.path.join(public_media_root(), pub_sub) if pub_sub else public_media_root()
    pub_dirs = [os.path.join(base_pub, cat, str(entity.id)) for cat in ("audio", "pdf")]
    transaction.on_commit(lambda dirs=pub_dirs: [remove_dir_safe(d) for d in dirs])


def promote_vocab_audio_map(lesson) -> int:
    """Promote staged content-addressed vocab MP3s into moyun/public/courses/vocab/<hash12>.mp3.

    Never unlinks admin_staging/course_vocab/ because it is shared across lessons.
    """
    vocab_map = dict(lesson.vocab_audio_map_json or {})
    if not vocab_map:
        return 0
    pub_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/courses/vocab/"
    staging_prefix = "admin_staging/course_vocab/"
    hash_re = re.compile(r"[0-9a-f]{12}\.mp3")
    promoted = 0
    changed = False
    for term, meta in list(vocab_map.items()):
        if not isinstance(meta, dict):
            continue
        cur = str(meta.get("path") or "").strip()
        if not cur:
            continue
        fname = os.path.basename(cur)
        if not hash_re.fullmatch(fname):
            continue
        try:
            if cur == f"{staging_prefix}{fname}":
                src = resolve_private_path(cur)
            elif cur == f"{pub_prefix}{fname}":
                src = resolve_public_path(f"courses/vocab/{fname}")
            else:
                continue
            dst_rel = f"courses/vocab/{fname}"
            dst = resolve_public_path(dst_rel)
        except ValueError:
            continue
        if not os.path.isfile(src):
            continue
        if os.path.realpath(src) != os.path.realpath(dst):
            _atomic_copy(src, dst)
        new_path = f"{pub_prefix}{fname}"
        if cur != new_path:
            updated_meta = dict(meta)
            updated_meta["path"] = new_path
            vocab_map[term] = updated_meta
            changed = True
        promoted += 1
    if changed:
        lesson.vocab_audio_map_json = vocab_map
        lesson.save(update_fields=["vocab_audio_map_json", "updated_at"])
    return promoted


def promote_coach_audio_map(lesson, version: str) -> int:
    """Promote per-lesson bilingual coach MP3s into moyun/public/courses/coach/<lesson_id>/<version>/<step_key>-<lang>.mp3."""
    coach_map = dict(lesson.coach_audio_map_json or {})
    if not coach_map:
        return 0
    pub_root_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
    staging_prefix = f"admin_staging/course_lessons/{lesson.id}/"
    coach_pub_prefix = f"courses/coach/{lesson.id}/"
    step_key_re = re.compile(r"step_[1-6]_[a-z]+")
    promoted = 0
    changed = False
    for key, meta in list(coach_map.items()):
        if not isinstance(meta, dict) or ":" not in str(key):
            continue
        step_key, lang = str(key).split(":", 1)
        if not step_key_re.fullmatch(step_key) or lang not in ("en", "zh"):
            continue
        cur = str(meta.get("path") or "").strip()
        if not cur:
            continue
        try:
            if cur.startswith(staging_prefix):
                src = resolve_private_path(cur)
            elif cur.startswith(f"{pub_root_prefix}{coach_pub_prefix}"):
                src = resolve_public_path(cur[len(pub_root_prefix):])
            else:
                continue
            dst_rel = f"{coach_pub_prefix}{version}/{step_key}-{lang}.mp3"
            dst = resolve_public_path(dst_rel)
        except ValueError:
            continue
        if not os.path.isfile(src):
            continue
        if os.path.realpath(src) != os.path.realpath(dst):
            _atomic_copy(src, dst)
        new_path = f"{pub_root_prefix}{dst_rel}"
        if cur != new_path:
            updated_meta = dict(meta)
            updated_meta["path"] = new_path
            coach_map[key] = updated_meta
            changed = True
        promoted += 1
    if changed:
        lesson.coach_audio_map_json = coach_map
        lesson.save(update_fields=["coach_audio_map_json", "updated_at"])
    old_coach_dirs: list[str] = []
    coach_lesson_dir = os.path.join(public_media_root(), "courses", "coach", str(lesson.id))
    if os.path.isdir(coach_lesson_dir):
        for entry in os.listdir(coach_lesson_dir):
            if entry != version:
                old_coach_dirs.append(os.path.join(coach_lesson_dir, entry))
    if old_coach_dirs:
        transaction.on_commit(lambda dirs=old_coach_dirs: [remove_dir_safe(d) for d in dirs])
    return promoted


def demote_coach_audio_map(lesson) -> int:
    """Copy public coach MP3s back into private staging and delete public coach dir strictly on_commit."""
    coach_map = dict(lesson.coach_audio_map_json or {})
    pub_root_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
    coach_pub_prefix = f"courses/coach/{lesson.id}/"
    step_key_re = re.compile(r"step_[1-6]_[a-z]+")
    demoted = 0
    changed = False
    for key, meta in list(coach_map.items()):
        if not isinstance(meta, dict) or ":" not in str(key):
            continue
        step_key, lang = str(key).split(":", 1)
        if not step_key_re.fullmatch(step_key) or lang not in ("en", "zh"):
            continue
        cur = str(meta.get("path") or "").strip()
        if not cur.startswith(f"{pub_root_prefix}{coach_pub_prefix}"):
            continue
        content_hash = str(meta.get("content_hash") or "").strip()[:12]
        suffix = f"-{content_hash}" if re.fullmatch(r"[0-9a-f]{12}", content_hash) else ""
        try:
            src = resolve_public_path(cur[len(pub_root_prefix):])
            rel_staging = f"admin_staging/course_lessons/{lesson.id}/coach-{step_key}-{lang}{suffix}.mp3"
            dst = resolve_private_path(rel_staging)
        except ValueError:
            continue
        if os.path.isfile(src):
            _atomic_copy(src, dst)
            updated_meta = dict(meta)
            updated_meta["path"] = rel_staging
            coach_map[key] = updated_meta
            changed = True
            demoted += 1
    if changed:
        lesson.coach_audio_map_json = coach_map
        lesson.save(update_fields=["coach_audio_map_json", "updated_at"])
    pub_coach_dir = os.path.join(public_media_root(), "courses", "coach", str(lesson.id))
    transaction.on_commit(lambda d=pub_coach_dir: remove_dir_safe(d))
    return demoted


def promote_work_commentary_audio_map(work, version: str) -> int:
    """Promote per-work bilingual commentary MP3s into moyun/public/commentary/<work_id>/<version>/<chapter_key>-<lang>.mp3."""
    cmap = dict(work.commentary_audio_map_json or {})
    if not cmap:
        return 0
    pub_root_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
    staging_prefix = f"admin_staging/{work.id}/"
    pub_prefix = f"commentary/{work.id}/"
    allowed_chapters = {"background", "meaning", "imagery"}
    promoted = 0
    changed = False
    for key, meta in list(cmap.items()):
        if not isinstance(meta, dict) or ":" not in str(key):
            continue
        ch_key, lang = str(key).split(":", 1)
        if ch_key not in allowed_chapters or lang not in ("en", "zh"):
            continue
        cur = str(meta.get("path") or "").strip()
        if not cur:
            continue
        try:
            if cur.startswith(staging_prefix):
                src = resolve_private_path(cur)
            elif cur.startswith(f"{pub_root_prefix}{pub_prefix}"):
                src = resolve_public_path(cur[len(pub_root_prefix):])
            else:
                continue
            dst_rel = f"{pub_prefix}{version}/{ch_key}-{lang}.mp3"
            dst = resolve_public_path(dst_rel)
        except ValueError:
            continue
        if not os.path.isfile(src):
            continue
        if os.path.realpath(src) != os.path.realpath(dst):
            _atomic_copy(src, dst)
        new_path = f"{pub_root_prefix}{dst_rel}"
        if cur != new_path:
            updated_meta = dict(meta)
            updated_meta["path"] = new_path
            cmap[key] = updated_meta
            changed = True
        promoted += 1
    if changed:
        work.commentary_audio_map_json = cmap
        work.save(update_fields=["commentary_audio_map_json", "updated_at"])
    old_dirs: list[str] = []
    work_dir = os.path.join(public_media_root(), "commentary", str(work.id))
    if os.path.isdir(work_dir):
        for entry in os.listdir(work_dir):
            if entry != version:
                old_dirs.append(os.path.join(work_dir, entry))
    if old_dirs:
        transaction.on_commit(lambda dirs=old_dirs: [remove_dir_safe(d) for d in dirs])
    return promoted


def demote_work_commentary_audio_map(work) -> int:
    """Copy public work commentary MP3s back into private staging and delete public dir strictly on_commit."""
    cmap = dict(work.commentary_audio_map_json or {})
    pub_root_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
    pub_prefix = f"commentary/{work.id}/"
    allowed_chapters = {"background", "meaning", "imagery"}
    demoted = 0
    changed = False
    for key, meta in list(cmap.items()):
        if not isinstance(meta, dict) or ":" not in str(key):
            continue
        ch_key, lang = str(key).split(":", 1)
        if ch_key not in allowed_chapters or lang not in ("en", "zh"):
            continue
        cur = str(meta.get("path") or "").strip()
        if not cur.startswith(f"{pub_root_prefix}{pub_prefix}"):
            continue
        content_hash = str(meta.get("content_hash") or "").strip()[:12]
        suffix = f"-{content_hash}" if re.fullmatch(r"[0-9a-f]{12}", content_hash) else ""
        try:
            src = resolve_public_path(cur[len(pub_root_prefix):])
            rel_staging = f"admin_staging/{work.id}/commentary-{ch_key}-{lang}{suffix}.mp3"
            dst = resolve_private_path(rel_staging)
        except ValueError:
            continue
        if os.path.isfile(src):
            _atomic_copy(src, dst)
            updated_meta = dict(meta)
            updated_meta["path"] = rel_staging
            cmap[key] = updated_meta
            changed = True
            demoted += 1
    if changed:
        work.commentary_audio_map_json = cmap
        work.save(update_fields=["commentary_audio_map_json", "updated_at"])
    pub_dir = os.path.join(public_media_root(), "commentary", str(work.id))
    transaction.on_commit(lambda d=pub_dir: remove_dir_safe(d))
    return demoted


def promote_work_media_to_public(work) -> str:
    version = promote_entity_media_to_public(work, staging_prefix="admin_staging", public_prefix="")
    if not version:
        version = getattr(work, "asset_version", "") or uuid.uuid4().hex[:12]
    promote_work_commentary_audio_map(work, version)
    return version


def demote_work_media_to_staging(work) -> None:
    demote_entity_media_to_staging(work, staging_prefix="admin_staging", public_prefix="")
    demote_work_commentary_audio_map(work)


def promote_lesson_media_to_public(lesson) -> str:
    version = promote_entity_media_to_public(
        lesson, staging_prefix="admin_staging/course_lessons", public_prefix="courses"
    )
    if not version:
        version = getattr(lesson, "asset_version", "") or uuid.uuid4().hex[:12]
    promote_vocab_audio_map(lesson)
    promote_coach_audio_map(lesson, version)
    return version


def _stratagem_media_map(stratagem) -> list[tuple[str, str, str]]:
    """Returns 8 assets (attr_name, category, target_filename) incl. .opus dual-encoding."""
    def _audio_name(path: str, stem: str, default_ext: str) -> str:
        ext = os.path.splitext(path or "")[1].lower()
        return f"{stem}{ext if ext in ('.mp3', '.m4a', '.opus', '.ogg') else default_ext}"

    return [
        ("audio_normal_path", "audio", _audio_name(stratagem.audio_normal_path, "normal", ".mp3")),
        ("audio_slow_path", "audio", _audio_name(stratagem.audio_slow_path, "slow", ".mp3")),
        ("audio_normal_opus_path", "audio", _audio_name(stratagem.audio_normal_opus_path, "normal", ".opus")),
        ("audio_slow_opus_path", "audio", _audio_name(stratagem.audio_slow_opus_path, "slow", ".opus")),
        ("pdf_hans_letter_path", "pdf", "hans-letter.pdf"),
        ("pdf_hans_a4_path", "pdf", "hans-a4.pdf"),
        ("pdf_hant_letter_path", "pdf", "hant-letter.pdf"),
        ("pdf_hant_a4_path", "pdf", "hant-a4.pdf"),
    ]


def promote_stratagem_vocab_audio_map(stratagem) -> int:
    """Promote staged content-addressed stratagem vocab MP3s into moyun/public/stratagems/vocab/<hash12>.mp3.

    Never unlinks shared vocab audio on unpublish so other stratagems stay intact.
    """
    vocab_map = dict(stratagem.vocab_audio_map_json or {})
    if not vocab_map:
        return 0
    pub_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/stratagems/vocab/"
    staging_prefix = "admin_staging/stratagems_vocab/"
    hash_re = re.compile(r"[0-9a-f]{12}\.mp3")
    promoted = 0
    changed = False
    for term, meta in list(vocab_map.items()):
        if not isinstance(meta, dict):
            continue
        cur = str(meta.get("path") or "").strip()
        if not cur:
            continue
        fname = os.path.basename(cur)
        if not hash_re.fullmatch(fname):
            continue
        if cur.startswith(pub_prefix):
            continue
        if not cur.startswith(staging_prefix):
            continue
        try:
            src = resolve_private_path(cur)
            rel_target = f"stratagems/vocab/{fname}"
            dst = resolve_public_path(rel_target)
        except ValueError:
            continue
        if os.path.isfile(src):
            _atomic_copy(src, dst)
            updated_meta = dict(meta)
            updated_meta["path"] = f"{pub_prefix}{fname}"
            vocab_map[term] = updated_meta
            changed = True
            promoted += 1
    if changed:
        stratagem.vocab_audio_map_json = vocab_map
        stratagem.save(update_fields=["vocab_audio_map_json", "updated_at"])
    return promoted


def promote_stratagem_commentary_audio_map(stratagem, version: str) -> int:
    """Promote per-stratagem bilingual commentary MP3s into moyun/public/stratagems/commentary/<id>/<version>/<ch>-<lang>.mp3."""
    cmap = dict(stratagem.commentary_audio_map_json or {})
    if not cmap:
        return 0
    pub_root_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
    staging_prefix = f"admin_staging/stratagems/{stratagem.id}/"
    pub_prefix = f"stratagems/commentary/{stratagem.id}/"
    allowed_chapters = {"origin", "text", "practice"}
    promoted = 0
    changed = False
    for key, meta in list(cmap.items()):
        if not isinstance(meta, dict) or ":" not in str(key):
            continue
        ch_key, lang = str(key).split(":", 1)
        if ch_key not in allowed_chapters or lang not in ("en", "zh"):
            continue
        cur = str(meta.get("path") or "").strip()
        if not cur:
            continue
        try:
            if cur.startswith(staging_prefix):
                src = resolve_private_path(cur)
            elif cur.startswith(f"{pub_root_prefix}{pub_prefix}"):
                src = resolve_public_path(cur[len(pub_root_prefix):])
            else:
                continue
            dst_rel = f"{pub_prefix}{version}/{ch_key}-{lang}.mp3"
            dst = resolve_public_path(dst_rel)
        except ValueError:
            continue
        if not os.path.isfile(src):
            continue
        if os.path.realpath(src) != os.path.realpath(dst):
            _atomic_copy(src, dst)
        new_path = f"{pub_root_prefix}{dst_rel}"
        if cur != new_path:
            updated_meta = dict(meta)
            updated_meta["path"] = new_path
            cmap[key] = updated_meta
            changed = True
        promoted += 1
    if changed:
        stratagem.commentary_audio_map_json = cmap
        stratagem.save(update_fields=["commentary_audio_map_json", "updated_at"])
    old_dirs: list[str] = []
    strat_dir = os.path.join(public_media_root(), "stratagems", "commentary", str(stratagem.id))
    if os.path.isdir(strat_dir):
        for entry in os.listdir(strat_dir):
            if entry != version:
                old_dirs.append(os.path.join(strat_dir, entry))
    if old_dirs:
        transaction.on_commit(lambda dirs=old_dirs: [remove_dir_safe(d) for d in dirs])
    return promoted


def demote_stratagem_commentary_audio_map(stratagem) -> int:
    """Copy public stratagem commentary MP3s back into private staging and delete public dir strictly on_commit."""
    cmap = dict(stratagem.commentary_audio_map_json or {})
    pub_root_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
    pub_prefix = f"stratagems/commentary/{stratagem.id}/"
    allowed_chapters = {"origin", "text", "practice"}
    demoted = 0
    changed = False
    for key, meta in list(cmap.items()):
        if not isinstance(meta, dict) or ":" not in str(key):
            continue
        ch_key, lang = str(key).split(":", 1)
        if ch_key not in allowed_chapters or lang not in ("en", "zh"):
            continue
        cur = str(meta.get("path") or "").strip()
        if not cur.startswith(f"{pub_root_prefix}{pub_prefix}"):
            continue
        content_hash = str(meta.get("content_hash") or "").strip()[:12]
        suffix = f"-{content_hash}" if re.fullmatch(r"[0-9a-f]{12}", content_hash) else ""
        try:
            src = resolve_public_path(cur[len(pub_root_prefix):])
            rel_staging = f"admin_staging/stratagems/{stratagem.id}/commentary-{ch_key}-{lang}{suffix}.mp3"
            dst = resolve_private_path(rel_staging)
        except ValueError:
            continue
        if os.path.isfile(src):
            _atomic_copy(src, dst)
            updated_meta = dict(meta)
            updated_meta["path"] = rel_staging
            cmap[key] = updated_meta
            changed = True
            demoted += 1
    if changed:
        stratagem.commentary_audio_map_json = cmap
        stratagem.save(update_fields=["commentary_audio_map_json", "updated_at"])
    pub_dir = os.path.join(public_media_root(), "stratagems", "commentary", str(stratagem.id))
    transaction.on_commit(lambda d=pub_dir: remove_dir_safe(d))
    return demoted


def promote_stratagem_media_to_public(stratagem) -> str:
    """Promote all 8 stratagem media assets (incl. .opus) + shared vocab MP3s + bilingual commentary MP3s."""
    version = uuid.uuid4().hex[:12]
    staging_norm = "admin_staging/stratagems"
    pub_sub = "stratagems"
    updates = {}
    for attr, cat, fname in _stratagem_media_map(stratagem):
        cur = getattr(stratagem, attr) or ""
        if not cur:
            continue
        if cur.startswith(f"{staging_norm}/"):
            src = resolve_private_path(cur)
        elif cur.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"):
            src = resolve_public_path(cur[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :])
        else:
            continue
        if not os.path.isfile(src):
            continue
        rel_target = f"{pub_sub}/{cat}/{stratagem.id}/{version}/{fname}"
        dst = resolve_public_path(rel_target)
        _atomic_copy(src, dst)
        updates[attr] = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/{rel_target}"
    old_dirs: list[str] = []
    base_pub = os.path.join(public_media_root(), pub_sub)
    for cat in ("audio", "pdf"):
        entity_pub_dir = os.path.join(base_pub, cat, str(stratagem.id))
        if os.path.isdir(entity_pub_dir):
            for entry in os.listdir(entity_pub_dir):
                if entry != version:
                    old_dirs.append(os.path.join(entity_pub_dir, entry))
    if updates:
        stratagem.asset_version = version
        for k, v in updates.items():
            setattr(stratagem, k, v)
        stratagem.save(update_fields=["asset_version", *updates.keys(), "updated_at"])
        if old_dirs:
            transaction.on_commit(lambda dirs=old_dirs: [remove_dir_safe(d) for d in dirs])
    elif stratagem.commentary_audio_map_json:
        version = getattr(stratagem, "asset_version", "") or version
        if not getattr(stratagem, "asset_version", ""):
            stratagem.asset_version = version
            stratagem.save(update_fields=["asset_version", "updated_at"])
    promote_stratagem_vocab_audio_map(stratagem)
    promote_stratagem_commentary_audio_map(stratagem, version)
    return version


def demote_stratagem_media_to_staging(stratagem) -> None:
    """Demote per-stratagem 8 assets & commentary audio to staging; keep shared moyun/public/stratagems/vocab/ intact."""
    staging_norm = "admin_staging/stratagems"
    updates = {}
    for attr, cat, fname in _stratagem_media_map(stratagem):
        cur = getattr(stratagem, attr) or ""
        if not cur.startswith(f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"):
            continue
        try:
            src = resolve_public_path(cur[len(settings.MOYUN_PUBLIC_MEDIA_SUBDIR) + 1 :])
        except ValueError:
            continue
        rel_staging = f"{staging_norm}/{stratagem.id}/{cat}-{fname}"
        dst = resolve_private_path(rel_staging)
        if os.path.isfile(src):
            _atomic_copy(src, dst)
            updates[attr] = rel_staging
    if updates:
        for k, v in updates.items():
            setattr(stratagem, k, v)
        stratagem.save(update_fields=[*updates.keys(), "updated_at"])
    base_pub = os.path.join(public_media_root(), "stratagems")
    pub_dirs = [os.path.join(base_pub, cat, str(stratagem.id)) for cat in ("audio", "pdf")]
    transaction.on_commit(lambda dirs=pub_dirs: [remove_dir_safe(d) for d in dirs])
    demote_stratagem_commentary_audio_map(stratagem)


def demote_lesson_media_to_staging(lesson) -> None:
    # Keep shared moyun/public/courses/vocab/ intact; demote only per-lesson media + coach audio.
    demote_entity_media_to_staging(
        lesson, staging_prefix="admin_staging/course_lessons", public_prefix="courses"
    )
    demote_coach_audio_map(lesson)
