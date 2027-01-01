from rest_framework import serializers
from moyun.constants import RESERVED_WORK_SLUGS
from moyun.serializers.i18n import TranslationsJsonValidationMixin
from moyun.models import (
    DailyPoemCard,
    GuideArticle,
    HanziEntry,
    PresetWordlist,
    ReadingWork,
    ZhuyinLexiconEntry,
)


class AdminReadingWorkSerializer(TranslationsJsonValidationMixin, serializers.ModelSerializer):
    class Meta:
        model = ReadingWork
        exclude = ("tenant",)
        read_only_fields = (
            "id",
            "status",
            "unpublish_reason",
            "char_count",
            "first_line_hans",
            "first_line_hant",
            "audio_normal_path",
            "audio_slow_path",
            "commentary_audio_map_json",
            "pdf_hans_letter_path",
            "pdf_hans_a4_path",
            "pdf_hant_letter_path",
            "pdf_hant_a4_path",
            "asset_version",
            "published_at",
            "created_at",
            "updated_at",
        )

    def validate_slug(self, value: str) -> str:
        slug = (value or "").strip().lower()
        if slug in RESERVED_WORK_SLUGS:
            raise serializers.ValidationError(f"Slug '{slug}' is reserved.")
        return slug

    def validate_pronunciation_dict_json(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("pronunciation_dict_json must be a list of strings.")
        for item in value:
            if not isinstance(item, str) or "/" not in item or not item.strip():
                raise serializers.ValidationError("Each entry must be a 'phrase/replacement' string.")
        return value

    def validate(self, attrs):
        tenant = self.context.get("tenant")
        if tenant is not None:
            for field in ("related_works", "related_hanzi"):
                rel_items = attrs.get(field)
                if rel_items:
                    for obj in rel_items:
                        if getattr(obj, "tenant_id", None) != tenant.id:
                            raise serializers.ValidationError({field: "Cross-tenant relation is forbidden."})
        return attrs


class AdminHanziEntrySerializer(TranslationsJsonValidationMixin, serializers.ModelSerializer):
    class Meta:
        model = HanziEntry
        exclude = ("tenant",)
        read_only_fields = ("id", "status", "unpublish_reason", "published_at", "created_at", "updated_at")


class AdminZhuyinLexiconSerializer(serializers.ModelSerializer):
    class Meta:
        model = ZhuyinLexiconEntry
        exclude = ("tenant",)
        read_only_fields = ("id", "updated_at")


class AdminDailyPoemSerializer(TranslationsJsonValidationMixin, serializers.ModelSerializer):
    class Meta:
        model = DailyPoemCard
        exclude = ("tenant",)
        read_only_fields = ("id", "status", "unpublish_reason", "created_at", "updated_at")


class AdminGuideArticleSerializer(TranslationsJsonValidationMixin, serializers.ModelSerializer):
    class Meta:
        model = GuideArticle
        exclude = ("tenant",)
        read_only_fields = ("id", "status", "unpublish_reason", "published_at", "created_at", "updated_at")


class AdminPresetWordlistSerializer(serializers.ModelSerializer):
    class Meta:
        model = PresetWordlist
        exclude = ("tenant",)
        read_only_fields = ("id", "created_at", "updated_at")
