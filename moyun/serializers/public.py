from django.conf import settings
from rest_framework import serializers
from moyun.models import DailyPoemCard, GuideArticle, HanziEntry, PresetWordlist, ReadingWork


def _media_url(rel: str) -> str | None:
    if not rel:
        return None
    if rel.startswith("admin_staging/"):
        return None
    media_base = settings.MEDIA_URL.rstrip("/")
    if not media_base.startswith(("http://", "https://")):
        origin = getattr(settings, "MOYUN_PUBLIC_MEDIA_ORIGIN", "").rstrip("/")
        media_base = f"{origin}/{media_base.lstrip('/')}" if origin else f"/{media_base.lstrip('/')}"
    return f"{media_base}/{rel.lstrip('/')}"


def _work_href(w) -> str:
    return f"/poetry/{w.slug}/" if w.channel == "poetry" else f"/mengxue/{w.series_slug or 'san-zi-jing'}/{w.slug}/"


class ReadingWorkListSerializer(serializers.ModelSerializer):
    content_type = serializers.SerializerMethodField()
    summary = serializers.CharField(source="summary_en", read_only=True)
    has_audio = serializers.SerializerMethodField()
    has_commentary = serializers.SerializerMethodField()
    illustration_thumb_url = serializers.SerializerMethodField()

    class Meta:
        model = ReadingWork
        fields = (
            "id", "content_type", "channel", "series_slug", "slug",
            "tradition", "literary_form",
            "cipai_hans", "cipai_hant", "cipai_en",
            "subtitle_hans", "subtitle_hant", "subtitle_en",
            "title_hans", "title_hant", "title_en",
            "author_hans", "author_hant", "author_en",
            "dynasty_hans", "dynasty_hant", "dynasty_en",
            "theme_tags_json", "difficulty_tier", "sort_order",
            "char_count", "first_line_hans", "first_line_hant",
            "has_audio", "has_commentary",
            "illustration_url", "illustration_thumb_url",
            "illustration_alt_en", "illustration_caption_zh", "illustration_focal_point",
            "summary_en", "summary", "translations_json", "published_at", "updated_at",
        )

    def get_content_type(self, obj):
        return obj.channel

    def get_has_audio(self, obj):
        return bool(_media_url(obj.audio_normal_path) or _media_url(obj.audio_slow_path))

    def get_has_commentary(self, obj):
        cmap = obj.commentary_audio_map_json or {}
        if not isinstance(cmap, dict):
            return False
        return any(
            isinstance(meta, dict) and bool(_media_url(str(meta.get("path") or "")))
            for meta in cmap.values()
        )

    def get_illustration_thumb_url(self, obj):
        url = (obj.illustration_url or "").strip()
        if url.startswith(("/images/poetry/", "/images/mengxue/")) and url.endswith(".webp") and not url.endswith("-thumb.webp"):
            return f"{url[:-5]}-thumb.webp"
        return url or None


def _project_title_translations(tr):
    if not isinstance(tr, dict):
        return {}
    out = {}
    for loc in ("zh-Hans", "zh-Hant"):
        bucket = tr.get(loc)
        if isinstance(bucket, dict) and isinstance(bucket.get("title"), str) and bucket["title"].strip():
            out[loc] = {"title": bucket["title"].strip()}
    return out


class ReadingWorkDetailSerializer(ReadingWorkListSerializer):
    audio_normal_url = serializers.SerializerMethodField()
    audio_slow_url = serializers.SerializerMethodField()
    commentary_chapters = serializers.SerializerMethodField()
    pdf_urls = serializers.SerializerMethodField()
    related_hanzi = serializers.SerializerMethodField()
    related_works = serializers.SerializerMethodField()
    related_courses = serializers.SerializerMethodField()

    class Meta(ReadingWorkListSerializer.Meta):
        fields = ReadingWorkListSerializer.Meta.fields + (
            "preface_hans", "preface_hant", "preface_en",
            "summary_zh", "reading_card_json", "lines_json",
            "literal_translation_json", "modern_translation_en",
            "cultural_story_json", "cultural_note_json", "faq_json",
            "academic_extension_json", "pronunciation_dict_json",
            "source_edition", "provenance_json", "asset_version",
            "audio_normal_url", "audio_slow_url", "commentary_chapters", "pdf_urls",
            "related_hanzi", "related_works", "related_courses",
        )

    def get_audio_normal_url(self, obj):
        return _media_url(obj.audio_normal_path)

    def get_audio_slow_url(self, obj):
        return _media_url(obj.audio_slow_path)

    def get_commentary_chapters(self, obj):
        scripts = obj.commentary_scripts_json or []
        cmap = obj.commentary_audio_map_json or {}
        if not isinstance(scripts, list) or not isinstance(cmap, dict):
            return []
        result = []
        for entry in scripts:
            if not isinstance(entry, dict):
                continue
            ch_key = str(entry.get("chapter_key") or "").strip()
            if not ch_key:
                continue
            zh_meta = cmap.get(f"{ch_key}:zh") if isinstance(cmap.get(f"{ch_key}:zh"), dict) else {}
            en_meta = cmap.get(f"{ch_key}:en") if isinstance(cmap.get(f"{ch_key}:en"), dict) else {}
            audio_zh_url = _media_url(str(zh_meta.get("path") or ""))
            audio_en_url = _media_url(str(en_meta.get("path") or ""))
            if not audio_zh_url and not audio_en_url:
                continue
            segs = entry.get("segments_en") or []
            script_en = str(entry.get("script_en") or "").strip()
            if not script_en and isinstance(segs, list):
                script_en = " ".join(
                    str(s.get("text") or "").strip()
                    for s in segs
                    if isinstance(s, dict) and str(s.get("text") or "").strip()
                )
            result.append({
                "chapter_key": ch_key,
                "title_en": str(entry.get("title_en") or ch_key),
                "title_zh": str(entry.get("title_zh") or ch_key),
                "title_hant": str(entry.get("title_hant") or "").strip(),
                "line_indices": [
                    i for i in (entry.get("line_indices") or []) if isinstance(i, int) and not isinstance(i, bool)
                ],
                "script_zh": str(entry.get("script_zh") or "").strip(),
                "script_hant": str(entry.get("script_hant") or "").strip(),
                "script_en": script_en,
                "audio_zh_url": audio_zh_url,
                "audio_en_url": audio_en_url,
                "duration_zh_ms": zh_meta.get("duration_ms") if audio_zh_url else None,
                "duration_en_ms": en_meta.get("duration_ms") if audio_en_url else None,
            })
        return result

    def get_pdf_urls(self, obj):
        variants = (
            ("hans-letter", "pdf_hans_letter_path"),
            ("hans-a4", "pdf_hans_a4_path"),
            ("hant-letter", "pdf_hant_letter_path"),
            ("hant-a4", "pdf_hant_a4_path"),
        )
        return {
            key: _media_url(getattr(obj, attr, "") or "") or None
            for key, attr in variants
        }

    def get_related_hanzi(self, obj):
        return [
            {"codepoint_hex": h.codepoint_hex, "char_hans": h.char_hans, "char_hant": h.char_hant}
            for h in obj.related_hanzi.filter(tenant_id=obj.tenant_id, status="published")
        ]

    def get_related_works(self, obj):
        return [
            {
                "title": w.title_en or w.title_hans,
                "title_hans": w.title_hans,
                "title_hant": w.title_hant,
                "translations_json": _project_title_translations(w.translations_json),
                "href": _work_href(w),
            }
            for w in obj.related_works.filter(tenant_id=obj.tenant_id, status="published")
        ]

    def get_related_courses(self, obj):
        lessons = (
            obj.linked_course_lessons.filter(
                tenant_id=obj.tenant_id, status="published", level__status="published"
            )
            .select_related("level")
            .order_by("level__hsk_band", "lesson_order")
        )
        return [
            {
                "title_en": ls.title_en,
                "title_hans": ls.title_hans,
                "title_hant": ls.title_hant,
                "level_slug": ls.level.slug,
                "lesson_slug": ls.slug,
                "href": f"/courses/{ls.level.slug}/{ls.slug}/",
            }
            for ls in lessons
        ]


class HanziListSerializer(serializers.ModelSerializer):
    content_type = serializers.SerializerMethodField()
    summary = serializers.CharField(source="summary_en", read_only=True)

    class Meta:
        model = HanziEntry
        fields = (
            "id", "content_type", "codepoint_hex", "char_hans", "char_hant",
            "primary_pinyin", "primary_zhuyin", "stroke_available", "summary_en", "summary", "translations_json",
        )

    def get_content_type(self, obj):
        return "hanzi"


class HanziDetailSerializer(HanziListSerializer):
    related_works = serializers.SerializerMethodField()

    class Meta(HanziListSerializer.Meta):
        fields = HanziListSerializer.Meta.fields + (
            "readings_json", "ancient_modern_meanings_json", "components_json",
            "stroke_note", "etymology_json", "cultural_note_en", "cultural_note_zh", "related_works",
        )

    def get_related_works(self, obj):
        return [
            {
                "title": w.title_en or w.title_hans,
                "title_hans": w.title_hans,
                "title_hant": w.title_hant,
                "translations_json": _project_title_translations(w.translations_json),
                "href": _work_href(w),
            }
            for w in obj.related_works.filter(tenant_id=obj.tenant_id, status="published")
        ]


class GuideListSerializer(serializers.ModelSerializer):
    content_type = serializers.SerializerMethodField()
    summary = serializers.CharField(source="summary_en", read_only=True)

    class Meta:
        model = GuideArticle
        fields = ("id", "content_type", "slug", "title_en", "title_zh", "summary_en", "summary", "translations_json", "published_at")

    def get_content_type(self, obj):
        return "guide"


class GuideDetailSerializer(GuideListSerializer):
    related_guides = serializers.SerializerMethodField()

    class Meta(GuideListSerializer.Meta):
        fields = GuideListSerializer.Meta.fields + ("body_markdown", "related_guides")

    def get_related_guides(self, obj):
        return [
            {
                "title": g.title_en,
                "title_zh": g.title_zh,
                "translations_json": _project_title_translations(g.translations_json),
                "href": f"/guides/{g.slug}/",
            }
            for g in obj.related_guides.filter(tenant_id=obj.tenant_id, status="published")
        ]


class PresetWordlistSerializer(serializers.ModelSerializer):
    class Meta:
        model = PresetWordlist
        fields = (
            "id", "textbook_name", "volume_name", "unit_name", "code", "scope_label",
            "characters_text", "unique_char_count", "missing_stroke_chars_json",
            "is_available", "unavailable_reason", "sort_order",
        )
