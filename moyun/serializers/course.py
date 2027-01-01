import re
from django.conf import settings
from django.db.models import Q
from rest_framework import serializers

from moyun.constants import COURSE_RESERVED_SLUGS
from moyun.models import CourseLesson, CourseLevel, CourseProgress, HanziEntry, PinyinAudioClip
from moyun.serializers.i18n import TranslationsJsonValidationMixin
from moyun.serializers.public import _media_url, _project_title_translations, _work_href
from moyun.services.tts_service import normalize_vocab_term

_LOWER_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _vocab_media_url(rel: str) -> str | None:
    prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/courses/vocab/"
    if not isinstance(rel, str) or not rel.startswith(prefix):
        return None
    return _media_url(rel)


def _coach_media_url(rel: str, lesson_id=None) -> str | None:
    prefix = (
        f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/courses/coach/{lesson_id}/"
        if lesson_id is not None
        else f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/courses/coach/"
    )
    if not isinstance(rel, str) or not rel.startswith(prefix):
        return None
    return _media_url(rel)


def _lesson_nav_dict(ls: CourseLesson | None) -> dict | None:
    if not ls:
        return None
    return {
        "level_slug": ls.level.slug,
        "slug": ls.slug,
        "title_en": ls.title_en,
        "title_hans": ls.title_hans,
        "title_hant": ls.title_hant,
        "translations_json": _project_title_translations(ls.translations_json),
        "unit_number": ls.unit_number,
        "lesson_order": ls.lesson_order,
    }


def _validate_course_slug(value: str, label: str = "slug") -> str:
    val = (value or "").strip()
    if not _LOWER_SLUG_RE.match(val):
        raise serializers.ValidationError(f"{label} must match ^[a-z0-9]+(?:-[a-z0-9]+)*$ (lowercase only).")
    if val in COURSE_RESERVED_SLUGS:
        raise serializers.ValidationError(f"{label} '{val}' is reserved.")
    return val


class CourseLevelPublicSerializer(serializers.ModelSerializer):
    published_lesson_count = serializers.IntegerField(read_only=True, default=0)
    published_lesson_ids = serializers.SerializerMethodField()

    class Meta:
        model = CourseLevel
        fields = (
            "id",
            "slug",
            "hsk_band",
            "title_en",
            "title_zh",
            "subtitle_en",
            "summary_en",
            "alignment_label",
            "syllabus_note_en",
            "target_vocab_count",
            "estimated_minutes",
            "sort_order",
            "published_lesson_count",
            "published_lesson_ids",
            "translations_json",
            "updated_at",
        )

    def get_published_lesson_ids(self, obj: CourseLevel) -> list[str]:
        prefetched = getattr(obj, "_published_lesson_ids", None)
        if prefetched is not None:
            return list(prefetched)
        return [
            str(uid)
            for uid in obj.lessons.filter(status="published")
            .order_by("unit_number", "lesson_order", "slug")
            .values_list("id", flat=True)
        ]


class CourseLessonSummarySerializer(serializers.ModelSerializer):
    level_slug = serializers.CharField(source="level.slug", read_only=True)
    vocab_count = serializers.SerializerMethodField()

    class Meta:
        model = CourseLesson
        fields = (
            "id",
            "level_slug",
            "unit_number",
            "unit_title_en",
            "lesson_order",
            "slug",
            "title_en",
            "title_hans",
            "title_hant",
            "summary_en",
            "estimated_minutes",
            "pedagogy_version",
            "vocab_count",
            "translations_json",
            "published_at",
            "updated_at",
        )

    def get_vocab_count(self, obj):
        return len(obj.vocab_json or [])


class CourseLessonDetailSerializer(CourseLessonSummarySerializer):
    level = CourseLevelPublicSerializer(read_only=True)
    audio_normal_url = serializers.SerializerMethodField()
    audio_slow_url = serializers.SerializerMethodField()
    pdf_urls = serializers.SerializerMethodField()
    linked_wordlist_code = serializers.SerializerMethodField()
    culture_bridge_works = serializers.SerializerMethodField()
    culture_bridge_hanzi = serializers.SerializerMethodField()
    review_vocab_json = serializers.SerializerMethodField()
    vocab_json = serializers.SerializerMethodField()
    support_vocab_json = serializers.SerializerMethodField()
    grammar_json = serializers.SerializerMethodField()
    writing_chars_json = serializers.SerializerMethodField()
    quiz_json = serializers.SerializerMethodField()
    coach_scripts_json = serializers.SerializerMethodField()
    prev_lesson = serializers.SerializerMethodField()
    next_lesson = serializers.SerializerMethodField()

    class Meta(CourseLessonSummarySerializer.Meta):
        fields = CourseLessonSummarySerializer.Meta.fields + (
            "level",
            "default_scaffold",
            "review_label_en",
            "objectives_json",
            "review_vocab_json",
            "vocab_json",
            "support_vocab_json",
            "lines_json",
            "grammar_json",
            "writing_chars_json",
            "quiz_json",
            "scene_media_json",
            "coach_scripts_json",
            "asset_version",
            "audio_normal_url",
            "audio_slow_url",
            "pdf_urls",
            "linked_wordlist_code",
            "culture_bridge_works",
            "culture_bridge_hanzi",
            "prev_lesson",
            "next_lesson",
        )

    def _inject_vocab_audio(self, obj, items):
        vmap = obj.vocab_audio_map_json or {}
        out = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            copy_item = dict(item)
            term = normalize_vocab_term(str(item.get("audio_term") or item.get("hans") or ""))
            meta = vmap.get(term) if term else None
            url = _vocab_media_url(meta.get("path")) if isinstance(meta, dict) else None
            copy_item["audio_url"] = url
            if isinstance(meta, dict) and meta.get("duration_ms"):
                copy_item["audio_duration_ms"] = meta["duration_ms"]
            if isinstance(item.get("collocations"), list):
                col_out = []
                for col in item.get("collocations") or []:
                    if not isinstance(col, dict):
                        continue
                    col_copy = dict(col)
                    cterm = normalize_vocab_term(str(col.get("audio_term") or col.get("hans") or ""))
                    cmeta = vmap.get(cterm) if cterm else None
                    col_copy["audio_url"] = (
                        _vocab_media_url(cmeta.get("path")) if isinstance(cmeta, dict) else None
                    )
                    if isinstance(cmeta, dict) and cmeta.get("duration_ms"):
                        col_copy["audio_duration_ms"] = cmeta["duration_ms"]
                    col_out.append(col_copy)
                copy_item["collocations"] = col_out
            out.append(copy_item)
        return out

    def get_review_vocab_json(self, obj):
        return self._inject_vocab_audio(obj, obj.review_vocab_json)

    def get_vocab_json(self, obj):
        return self._inject_vocab_audio(obj, obj.vocab_json)

    def get_support_vocab_json(self, obj):
        return self._inject_vocab_audio(obj, obj.support_vocab_json)

    def get_grammar_json(self, obj):
        vmap = obj.vocab_audio_map_json or {}
        out = []
        for g in obj.grammar_json or []:
            if not isinstance(g, dict):
                continue
            card = dict(g)
            if isinstance(g.get("examples"), list):
                ex_out = []
                for ex in g.get("examples") or []:
                    if not isinstance(ex, dict):
                        continue
                    ex_copy = dict(ex)
                    eterm = normalize_vocab_term(str(ex.get("hans") or ""))
                    emeta = vmap.get(eterm) if eterm else None
                    ex_copy["audio_url"] = (
                        _vocab_media_url(emeta.get("path")) if isinstance(emeta, dict) else None
                    )
                    if isinstance(emeta, dict) and emeta.get("duration_ms"):
                        ex_copy["audio_duration_ms"] = emeta["duration_ms"]
                    ex_out.append(ex_copy)
                card["examples"] = ex_out
            if isinstance(g.get("substitution_drill"), dict):
                drill = dict(g["substitution_drill"])
                slots_out = []
                for slot in drill.get("slots") or []:
                    if not isinstance(slot, dict):
                        continue
                    slot_copy = dict(slot)
                    opts_out = []
                    for opt in slot.get("options") or []:
                        if not isinstance(opt, dict):
                            continue
                        opt_copy = dict(opt)
                        oterm = normalize_vocab_term(str(opt.get("audio_term") or opt.get("hans") or ""))
                        ometa = vmap.get(oterm) if oterm else None
                        opt_copy["audio_url"] = (
                            _vocab_media_url(ometa.get("path")) if isinstance(ometa, dict) else None
                        )
                        if isinstance(ometa, dict) and ometa.get("duration_ms"):
                            opt_copy["audio_duration_ms"] = ometa["duration_ms"]
                        opts_out.append(opt_copy)
                    slot_copy["options"] = opts_out
                    slots_out.append(slot_copy)
                drill["slots"] = slots_out
                card["substitution_drill"] = drill
            out.append(card)
        return out

    def get_writing_chars_json(self, obj):
        vmap = obj.vocab_audio_map_json or {}
        items = obj.writing_chars_json or []
        chars = [str(it.get("char") or "").strip() for it in items if isinstance(it, dict) and it.get("char")]
        hex_map: dict[str, str] = {}
        if chars:
            rows = HanziEntry.objects.filter(
                tenant_id=obj.tenant_id, status="published", char_hans__in=chars
            ).values_list("char_hans", "codepoint_hex")
            for ch, hx in rows:
                hex_map[ch] = hx
        out = []
        for it in items:
            if not isinstance(it, dict):
                continue
            row = dict(it)
            ch = str(it.get("char") or "").strip()
            row["published_codepoint_hex"] = hex_map.get(ch)
            term = normalize_vocab_term(ch)
            meta = vmap.get(term) if term else None
            row["audio_url"] = (
                _vocab_media_url(meta.get("path")) if isinstance(meta, dict) else None
            )
            if isinstance(meta, dict) and meta.get("duration_ms"):
                row["audio_duration_ms"] = meta["duration_ms"]
            out.append(row)
        return out

    def get_quiz_json(self, obj):
        vmap = obj.vocab_audio_map_json or {}
        lines = obj.lines_json or []
        out = []
        for q in obj.quiz_json or []:
            if not isinstance(q, dict):
                continue
            item = dict(q)
            if q.get("audio_term"):
                term = normalize_vocab_term(str(q["audio_term"]))
                meta = vmap.get(term)
                item["audio_url"] = _vocab_media_url(meta.get("path")) if isinstance(meta, dict) else None
            if isinstance(q.get("audio_line_index"), int) and not isinstance(q.get("audio_line_index"), bool):
                lidx = q["audio_line_index"]
                if 0 <= lidx < len(lines) and isinstance(lines[lidx], dict):
                    item["audio_clip_ms"] = lines[lidx].get("timing") or None
            out.append(item)
        return out

    def get_coach_scripts_json(self, obj):
        cmap = obj.coach_audio_map_json or {}
        out = []
        for entry in obj.coach_scripts_json or []:
            if not isinstance(entry, dict):
                continue
            row = dict(entry)
            sk = str(entry.get("step_key") or "").strip()
            en_meta = cmap.get(f"{sk}:en")
            zh_meta = cmap.get(f"{sk}:zh")
            row["coach_audio_en_url"] = (
                _coach_media_url(en_meta.get("path"), obj.id) if isinstance(en_meta, dict) else None
            )
            row["coach_audio_zh_url"] = (
                _coach_media_url(zh_meta.get("path"), obj.id) if isinstance(zh_meta, dict) else None
            )
            row["coach_duration_ms_en"] = (
                int(en_meta.get("duration_ms") or 0) if isinstance(en_meta, dict) else 0
            )
            row["coach_duration_ms_zh"] = (
                int(zh_meta.get("duration_ms") or 0) if isinstance(zh_meta, dict) else 0
            )
            out.append(row)
        return out

    def _base_nav_qs(self, obj):
        return (
            CourseLesson.objects.select_related("level")
            .filter(tenant_id=obj.tenant_id, level_id=obj.level_id, status="published", level__status="published")
            .only(
                "slug",
                "title_en",
                "title_hans",
                "title_hant",
                "translations_json",
                "unit_number",
                "lesson_order",
                "level__slug",
            )
        )

    def get_prev_lesson(self, obj):
        cond = (
            Q(unit_number__lt=obj.unit_number)
            | Q(unit_number=obj.unit_number, lesson_order__lt=obj.lesson_order)
            | Q(unit_number=obj.unit_number, lesson_order=obj.lesson_order, slug__lt=obj.slug)
        )
        prev_obj = self._base_nav_qs(obj).filter(cond).order_by("-unit_number", "-lesson_order", "-slug").first()
        return _lesson_nav_dict(prev_obj)

    def get_next_lesson(self, obj):
        cond = (
            Q(unit_number__gt=obj.unit_number)
            | Q(unit_number=obj.unit_number, lesson_order__gt=obj.lesson_order)
            | Q(unit_number=obj.unit_number, lesson_order=obj.lesson_order, slug__gt=obj.slug)
        )
        next_obj = self._base_nav_qs(obj).filter(cond).order_by("unit_number", "lesson_order", "slug").first()
        return _lesson_nav_dict(next_obj)

    def get_audio_normal_url(self, obj):
        return _media_url(obj.audio_normal_path)

    def get_audio_slow_url(self, obj):
        return _media_url(obj.audio_slow_path)

    def get_pdf_urls(self, obj):
        return {
            "hans-letter": _media_url(getattr(obj, "pdf_hans_letter_path", "") or ""),
            "hans-a4": _media_url(getattr(obj, "pdf_hans_a4_path", "") or ""),
            "hant-letter": _media_url(getattr(obj, "pdf_hant_letter_path", "") or ""),
            "hant-a4": _media_url(getattr(obj, "pdf_hant_a4_path", "") or ""),
        }

    def get_linked_wordlist_code(self, obj):
        wl = obj.linked_wordlist
        if wl and wl.is_available:
            return wl.code
        return None

    def get_culture_bridge_works(self, obj):
        return [
            {
                "title": w.title_en or w.title_hans,
                "title_zh": w.title_hans,
                "title_hant": w.title_hant,
                "translations_json": _project_title_translations(w.translations_json),
                "href": _work_href(w),
            }
            for w in obj.culture_bridge_works.filter(tenant_id=obj.tenant_id, status="published")
        ]

    def get_culture_bridge_hanzi(self, obj):
        return [
            {"codepoint_hex": h.codepoint_hex, "char_hans": h.char_hans, "char_hant": h.char_hant}
            for h in obj.culture_bridge_hanzi.filter(tenant_id=obj.tenant_id, status="published")
        ]


class PinyinAudioClipPublicSerializer(serializers.ModelSerializer):
    audio_url = serializers.SerializerMethodField()

    class Meta:
        model = PinyinAudioClip
        fields = (
            "id",
            "canonical_syllable",
            "tone",
            "display_pinyin",
            "carrier_text",
            "category",
            "pair_group",
            "audio_url",
            "duration_ms",
        )

    def get_audio_url(self, obj):
        return _media_url(obj.audio_path)


class CourseProgressSerializer(serializers.ModelSerializer):
    level_slug = serializers.CharField(source="lesson.level.slug", read_only=True)
    level_title_en = serializers.CharField(source="lesson.level.title_en", read_only=True)
    level_hsk_band = serializers.IntegerField(source="lesson.level.hsk_band", read_only=True)
    unit_number = serializers.IntegerField(source="lesson.unit_number", read_only=True)
    lesson_order = serializers.IntegerField(source="lesson.lesson_order", read_only=True)
    lesson_slug = serializers.CharField(source="lesson.slug", read_only=True)
    lesson_title_en = serializers.CharField(source="lesson.title_en", read_only=True)
    lesson_title_hans = serializers.CharField(source="lesson.title_hans", read_only=True)
    completed_steps = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

    class Meta:
        model = CourseProgress
        fields = (
            "lesson_id",
            "level_slug",
            "level_title_en",
            "level_hsk_band",
            "unit_number",
            "lesson_order",
            "lesson_slug",
            "lesson_title_en",
            "lesson_title_hans",
            "completed_at",
            "current_step",
            "completed_steps",
            "completion_source",
            "best_quiz_score",
            "attempts",
            "status",
            "last_studied_at",
        )

    def get_completed_steps(self, obj: CourseProgress) -> list[int]:
        raw = obj.completed_steps_json
        if not isinstance(raw, list):
            return []
        cleaned = {
            int(s)
            for s in raw
            if isinstance(s, int) and not isinstance(s, bool) and 1 <= s <= 6
        }
        return sorted(cleaned)

    def get_status(self, obj: CourseProgress) -> str:
        if obj.completed_at is not None:
            return "completed"
        if obj.current_step > 1 or obj.attempts > 0 or bool(self.get_completed_steps(obj)):
            return "in_progress"
        return "not_started"


# --- Admin Serializers ---

class AdminCourseLevelSerializer(TranslationsJsonValidationMixin, serializers.ModelSerializer):
    class Meta:
        model = CourseLevel
        exclude = ("tenant",)
        read_only_fields = ("id", "status", "unpublish_reason", "published_at", "created_at", "updated_at")

    def validate_slug(self, value: str) -> str:
        return _validate_course_slug(value, "slug")


class AdminCourseLessonSerializer(TranslationsJsonValidationMixin, serializers.ModelSerializer):
    level_slug = serializers.CharField(source="level.slug", read_only=True)
    level_hsk_band = serializers.IntegerField(source="level.hsk_band", read_only=True)
    linked_wordlist_code = serializers.SerializerMethodField()

    class Meta:
        model = CourseLesson
        exclude = ("tenant",)
        read_only_fields = (
            "id",
            "status",
            "unpublish_reason",
            "audio_normal_path",
            "audio_slow_path",
            "pdf_hans_letter_path",
            "pdf_hans_a4_path",
            "pdf_hant_letter_path",
            "pdf_hant_a4_path",
            "vocab_audio_map_json",
            "coach_audio_map_json",
            "asset_version",
            "linked_wordlist",
            "published_at",
            "created_at",
            "updated_at",
        )

    def validate_slug(self, value: str) -> str:
        return _validate_course_slug(value, "slug")

    def validate_level(self, level):
        tenant = self.context.get("tenant")
        if tenant is not None and level.tenant_id != tenant.id:
            raise serializers.ValidationError("Level does not belong to MOYUN tenant.")
        return level

    def validate_culture_bridge_works(self, works):
        tenant = self.context.get("tenant")
        if tenant is not None:
            for w in works:
                if w.tenant_id != tenant.id:
                    raise serializers.ValidationError("Referenced reading work does not belong to MOYUN tenant.")
        return works

    def validate_culture_bridge_hanzi(self, entries):
        tenant = self.context.get("tenant")
        if tenant is not None:
            for h in entries:
                if h.tenant_id != tenant.id:
                    raise serializers.ValidationError("Referenced hanzi entry does not belong to MOYUN tenant.")
        return entries

    def get_linked_wordlist_code(self, obj):
        return obj.linked_wordlist.code if obj.linked_wordlist else None


class AdminPinyinAudioClipSerializer(serializers.ModelSerializer):
    class Meta:
        model = PinyinAudioClip
        exclude = ("tenant",)
        read_only_fields = ("id", "audio_path", "source_text_hash", "voice_id", "duration_ms")

    def validate_canonical_syllable(self, value: str) -> str:
        val = (value or "").strip()
        if not re.match(r"^[a-z]+$", val):
            raise serializers.ValidationError("canonical_syllable must contain only lowercase ASCII letters (a-z, ü->v).")
        return val
