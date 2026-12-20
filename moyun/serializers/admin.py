from rest_framework import serializers
from moyun.models import (
    DailyPoemCard,
    GuideArticle,
    HanziEntry,
    PresetWordlist,
    ReadingWork,
    ZhuyinLexiconEntry,
)


class AdminReadingWorkSerializer(serializers.ModelSerializer):
    class Meta:
        model = ReadingWork
        exclude = ("tenant",)
        read_only_fields = ("id", "asset_version", "published_at", "created_at", "updated_at")


class AdminHanziEntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = HanziEntry
        exclude = ("tenant",)
        read_only_fields = ("id", "published_at", "created_at", "updated_at")


class AdminZhuyinLexiconSerializer(serializers.ModelSerializer):
    class Meta:
        model = ZhuyinLexiconEntry
        exclude = ("tenant",)
        read_only_fields = ("id", "updated_at")


class AdminDailyPoemSerializer(serializers.ModelSerializer):
    class Meta:
        model = DailyPoemCard
        exclude = ("tenant",)
        read_only_fields = ("id", "created_at", "updated_at")


class AdminGuideArticleSerializer(serializers.ModelSerializer):
    class Meta:
        model = GuideArticle
        exclude = ("tenant",)
        read_only_fields = ("id", "published_at", "created_at", "updated_at")


class AdminPresetWordlistSerializer(serializers.ModelSerializer):
    class Meta:
        model = PresetWordlist
        exclude = ("tenant",)
        read_only_fields = ("id", "created_at", "updated_at")
