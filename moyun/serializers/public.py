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

    class Meta:
        model = ReadingWork
        fields = (
            "id", "content_type", "channel", "series_slug", "slug",
            "title_hans", "title_hant", "title_en",
            "author_hans", "author_hant", "author_en",
            "dynasty_hans", "dynasty_hant", "dynasty_en",
            "summary_en", "summary", "published_at",
        )

    def get_content_type(self, obj):
        return obj.channel


class ReadingWorkDetailSerializer(ReadingWorkListSerializer):
    audio_normal_url = serializers.SerializerMethodField()
    audio_slow_url = serializers.SerializerMethodField()
    pdf_urls = serializers.SerializerMethodField()
    related_hanzi = serializers.SerializerMethodField()
    related_works = serializers.SerializerMethodField()

    class Meta(ReadingWorkListSerializer.Meta):
        fields = ReadingWorkListSerializer.Meta.fields + (
            "summary_zh", "reading_card_json", "lines_json",
            "literal_translation_json", "modern_translation_en",
            "cultural_story_json", "cultural_note_json", "faq_json",
            "academic_extension_json", "asset_version",
            "audio_normal_url", "audio_slow_url", "pdf_urls", "related_hanzi", "related_works",
        )

    def get_audio_normal_url(self, obj):
        return _media_url(obj.audio_normal_path)

    def get_audio_slow_url(self, obj):
        return _media_url(obj.audio_slow_path)

    def get_pdf_urls(self, obj):
        return {
            "hans-letter": f"/api/bff/works/{obj.channel}/{obj.slug}/pdf/hans-letter/",
            "hans-a4": f"/api/bff/works/{obj.channel}/{obj.slug}/pdf/hans-a4/",
            "hant-letter": f"/api/bff/works/{obj.channel}/{obj.slug}/pdf/hant-letter/",
            "hant-a4": f"/api/bff/works/{obj.channel}/{obj.slug}/pdf/hant-a4/",
        }

    def get_related_hanzi(self, obj):
        return [
            {"codepoint_hex": h.codepoint_hex, "char_hans": h.char_hans, "char_hant": h.char_hant}
            for h in obj.related_hanzi.filter(status="published")
        ]

    def get_related_works(self, obj):
        return [
            {"title": w.title_en or w.title_hans, "href": _work_href(w)}
            for w in obj.related_works.filter(status="published")
        ]


class HanziListSerializer(serializers.ModelSerializer):
    content_type = serializers.SerializerMethodField()
    summary = serializers.CharField(source="summary_en", read_only=True)

    class Meta:
        model = HanziEntry
        fields = (
            "id", "content_type", "codepoint_hex", "char_hans", "char_hant",
            "primary_pinyin", "primary_zhuyin", "stroke_available", "summary_en", "summary",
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
            {"title": w.title_en or w.title_hans, "href": _work_href(w)}
            for w in obj.related_works.filter(status="published")
        ]


class GuideListSerializer(serializers.ModelSerializer):
    content_type = serializers.SerializerMethodField()
    summary = serializers.CharField(source="summary_en", read_only=True)

    class Meta:
        model = GuideArticle
        fields = ("id", "content_type", "slug", "title_en", "title_zh", "summary_en", "summary", "published_at")

    def get_content_type(self, obj):
        return "guide"


class GuideDetailSerializer(GuideListSerializer):
    related_guides = serializers.SerializerMethodField()

    class Meta(GuideListSerializer.Meta):
        fields = GuideListSerializer.Meta.fields + ("body_markdown", "related_guides")

    def get_related_guides(self, obj):
        return [
            {"title": g.title_en, "href": f"/guides/{g.slug}/"}
            for g in obj.related_guides.filter(status="published")
        ]


class PresetWordlistSerializer(serializers.ModelSerializer):
    class Meta:
        model = PresetWordlist
        fields = (
            "id", "textbook_name", "volume_name", "unit_name", "code", "scope_label",
            "characters_text", "unique_char_count", "missing_stroke_chars_json",
            "is_available", "unavailable_reason", "sort_order",
        )
