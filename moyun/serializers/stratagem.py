from __future__ import annotations

import os
from rest_framework import serializers
from moyun.constants import (
    PDF_VARIANTS,
    RESERVED_STRATAGEM_SLUGS,
    STRATAGEM_SET_NAMES,
)
from moyun.models import HanziEntry, ReadingWork, Stratagem, StratagemProgress
from moyun.serializers.i18n import TranslationsJsonValidationMixin
from moyun.serializers.public import _media_url


def _derive_thumb(url: str) -> str:
    if not url:
        return ""
    if url.endswith(".webp") and not url.endswith("-thumb.webp"):
        return f"{url[:-5]}-thumb.webp"
    return url


def _set_meta(set_index: int) -> dict:
    hans, hant, en, slug = STRATAGEM_SET_NAMES.get(set_index, ("", "", "", ""))
    return {"set_index": set_index, "set_slug": slug, "set_name_hans": hans, "set_name_hant": hant, "set_name_en": en}


class StratagemListSerializer(serializers.ModelSerializer):
    has_audio = serializers.SerializerMethodField()
    has_commentary = serializers.SerializerMethodField()
    has_pdf_variants = serializers.SerializerMethodField()
    illustration_thumb_url = serializers.SerializerMethodField()
    set_slug = serializers.SerializerMethodField()
    set_name_hans = serializers.SerializerMethodField()
    set_name_hant = serializers.SerializerMethodField()
    set_name_en = serializers.SerializerMethodField()

    class Meta:
        model = Stratagem
        fields = (
            "id", "set_index", "set_slug", "set_name_hans", "set_name_hant", "set_name_en",
            "stratagem_number", "slug", "difficulty_tier", "sort_order",
            "title_hans", "title_hant", "title_pinyin", "title_zhuyin",
            "literal_en", "idiomatic_en", "idiom_aliases_json",
            "source_reliability", "ethics_tier", "age_grade",
            "summary_en", "summary_zh",
            "maxim_preview_hans", "maxim_preview_hant", "char_count",
            "game_engine_id",
            "illustration_url", "illustration_thumb_url", "illustration_alt_en", "illustration_caption_zh",
            "has_audio", "has_commentary", "has_pdf_variants",
            "translations_json",
            "published_at", "updated_at",
        )

    def get_set_slug(self, obj):
        return _set_meta(obj.set_index)["set_slug"]

    def get_set_name_hans(self, obj):
        return _set_meta(obj.set_index)["set_name_hans"]

    def get_set_name_hant(self, obj):
        return _set_meta(obj.set_index)["set_name_hant"]

    def get_set_name_en(self, obj):
        return _set_meta(obj.set_index)["set_name_en"]

    def get_illustration_thumb_url(self, obj):
        return _derive_thumb(obj.illustration_url or "")

    def get_has_audio(self, obj):
        return bool(
            _media_url(obj.audio_normal_path)
            or _media_url(obj.audio_slow_path)
            or _media_url(obj.audio_normal_opus_path)
            or _media_url(obj.audio_slow_opus_path)
        )

    def get_has_commentary(self, obj):
        cmap = obj.commentary_audio_map_json or {}
        if not isinstance(cmap, dict):
            return False
        return any(
            isinstance(meta, dict) and bool(_media_url(str(meta.get("path") or "")))
            for meta in cmap.values()
        )

    def get_has_pdf_variants(self, obj):
        return [
            v for v, attr in (
                ("hans-letter", "pdf_hans_letter_path"),
                ("hans-a4", "pdf_hans_a4_path"),
                ("hant-letter", "pdf_hant_letter_path"),
                ("hant-a4", "pdf_hant_a4_path"),
            )
            if _media_url(getattr(obj, attr) or "")
        ]


class StratagemDetailSerializer(StratagemListSerializer):
    audio_urls = serializers.SerializerMethodField()
    commentary_chapters = serializers.SerializerMethodField()
    pdf_urls = serializers.SerializerMethodField()
    vocab_audio_urls = serializers.SerializerMethodField()

    class Meta(StratagemListSerializer.Meta):
        fields = StratagemListSerializer.Meta.fields + (
            "maxim_lines_json", "commentary_lines_json", "variant_notes_json",
            "iching_hexagram_json", "historical_cases_json", "reframing_json",
            "hook_dilemma_json", "classical_lexicon_json", "counterplay_json",
            "writing_chars_json", "quiz_json", "game_config_json",
            "nlc_1941_pages_json", "source_edition", "provenance_json",
            "illustration_focal_point", "audio_alignment_json",
            "audio_urls", "commentary_chapters", "pdf_urls", "vocab_audio_urls",
        )

    def get_commentary_chapters(self, obj):
        scripts = obj.commentary_scripts_json or []
        cmap = obj.commentary_audio_map_json or {}
        if not isinstance(scripts, list):
            return []
        if not isinstance(cmap, dict):
            cmap = {}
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
                "line_indices": [
                    i for i in (entry.get("line_indices") or []) if isinstance(i, int) and not isinstance(i, bool)
                ],
                "script_zh": str(entry.get("script_zh") or "").strip(),
                "script_en": script_en,
                "audio_zh_url": audio_zh_url,
                "audio_en_url": audio_en_url,
                "duration_zh_ms": zh_meta.get("duration_ms") if audio_zh_url else None,
                "duration_en_ms": en_meta.get("duration_ms") if audio_en_url else None,
            })
        return result

    def get_audio_urls(self, obj):
        return {
            "normal_mp3": _media_url(obj.audio_normal_path),
            "slow_mp3": _media_url(obj.audio_slow_path),
            "normal_opus": _media_url(obj.audio_normal_opus_path),
            "slow_opus": _media_url(obj.audio_slow_opus_path),
        }

    def get_pdf_urls(self, obj):
        mapping = {
            "hans-letter": obj.pdf_hans_letter_path,
            "hans-a4": obj.pdf_hans_a4_path,
            "hant-letter": obj.pdf_hant_letter_path,
            "hant-a4": obj.pdf_hant_a4_path,
        }
        return {v: _media_url(mapping[v]) for v in PDF_VARIANTS}

    def get_vocab_audio_urls(self, obj):
        out = {}
        for term, meta in (obj.vocab_audio_map_json or {}).items():
            if isinstance(meta, dict):
                u = _media_url(str(meta.get("path") or ""))
                if u:
                    out[term] = {"url": u, "duration_ms": meta.get("duration_ms", 0)}
        return out


class StratagemProgressSerializer(serializers.ModelSerializer):
    slug = serializers.CharField(source="stratagem.slug", read_only=True)
    set_index = serializers.IntegerField(source="stratagem.set_index", read_only=True)
    stratagem_number = serializers.IntegerField(source="stratagem.stratagem_number", read_only=True)
    completed_steps = serializers.SerializerMethodField()

    class Meta:
        model = StratagemProgress
        fields = (
            "slug", "set_index", "stratagem_number",
            "current_step", "completed_steps", "study_completed_at",
            "best_quiz_score", "game_best_seals", "game_best_moves",
            "game_attempts", "game_cleared_at", "last_interacted_at",
        )

    def get_completed_steps(self, obj):
        raw = obj.completed_steps_json if isinstance(obj.completed_steps_json, list) else []
        return sorted({s for s in raw if isinstance(s, int) and not isinstance(s, bool) and 1 <= s <= 5})


class AdminStratagemSerializer(TranslationsJsonValidationMixin, serializers.ModelSerializer):
    related_hanzi = serializers.PrimaryKeyRelatedField(
        many=True, queryset=HanziEntry.objects.all(), required=False
    )
    related_works = serializers.PrimaryKeyRelatedField(
        many=True, queryset=ReadingWork.objects.all(), required=False
    )

    class Meta:
        model = Stratagem
        fields = "__all__"
        read_only_fields = (
            "id", "tenant", "char_count", "maxim_preview_hans", "maxim_preview_hant",
            "published_at", "created_at", "updated_at",
        )

    def validate_slug(self, value: str) -> str:
        val = (value or "").strip().lower()
        if val in RESERVED_STRATAGEM_SLUGS:
            raise serializers.ValidationError(f"Slug '{val}' is reserved.")
        return val

    def validate(self, attrs):
        tenant = self.context.get("tenant")
        if tenant is not None:
            for h in attrs.get("related_hanzi") or []:
                if h.tenant_id != tenant.id:
                    raise serializers.ValidationError({"related_hanzi": "Cross-tenant reference forbidden."})
            for w in attrs.get("related_works") or []:
                if w.tenant_id != tenant.id:
                    raise serializers.ValidationError({"related_works": "Cross-tenant reference forbidden."})
        return attrs
