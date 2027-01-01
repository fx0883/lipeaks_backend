import uuid
from django.db import models
from django.db.models import Q
from moyun.constants import (
    CHANNEL_CHOICES,
    CHANNEL_MENGXUE,
    CONTENT_STATUS_CHOICES,
    CONTENT_STATUS_DRAFT,
    LITERARY_FORM_CHOICES,
    TRADITION_CHOICES,
    TRADITION_MENGXUE,
    TRADITION_TANG_SHI,
)


class HanziEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_hanzi_entries")
    codepoint_hex = models.CharField(max_length=6)
    char_hans = models.CharField(max_length=4)
    char_hant = models.CharField(max_length=4)
    primary_pinyin = models.CharField(max_length=64, blank=True, default="")
    primary_zhuyin = models.CharField(max_length=64, blank=True, default="")
    readings_json = models.JSONField(default=list, blank=True)
    ancient_modern_meanings_json = models.JSONField(default=dict, blank=True)
    components_json = models.JSONField(default=dict, blank=True)
    stroke_available = models.BooleanField(default=False)
    stroke_note = models.TextField(blank=True, default="")
    etymology_json = models.JSONField(default=dict, blank=True)
    summary_en = models.TextField(blank=True, default="")
    cultural_note_en = models.TextField(blank=True, default="")
    cultural_note_zh = models.TextField(blank=True, default="")
    translations_json = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=CONTENT_STATUS_CHOICES, default=CONTENT_STATUS_DRAFT)
    unpublish_reason = models.TextField(blank=True, default="")
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_hanzi_entry"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "codepoint_hex"], name="uq_moyun_hanzi_tenant_cp"),
            models.CheckConstraint(condition=Q(status__in=["draft", "published", "unpublished"]), name="ck_moyun_hanzi_status"),
        ]
        indexes = [
            models.Index(fields=["tenant", "char_hans"], name="idx_moyun_hanzi_hans"),
            models.Index(fields=["tenant", "char_hant"], name="idx_moyun_hanzi_hant"),
            models.Index(fields=["tenant", "status"], name="idx_moyun_hanzi_status"),
        ]


class ReadingWork(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_reading_works")
    channel = models.CharField(max_length=20, choices=CHANNEL_CHOICES)
    series_slug = models.CharField(max_length=64, blank=True, default="")
    slug = models.SlugField(max_length=128)
    title_hans = models.CharField(max_length=200)
    title_hant = models.CharField(max_length=200, blank=True, default="")
    title_en = models.CharField(max_length=200, blank=True, default="")
    author_hans = models.CharField(max_length=120, blank=True, default="")
    author_hant = models.CharField(max_length=120, blank=True, default="")
    author_en = models.CharField(max_length=120, blank=True, default="")
    dynasty_hans = models.CharField(max_length=64, blank=True, default="")
    dynasty_hant = models.CharField(max_length=64, blank=True, default="")
    dynasty_en = models.CharField(max_length=64, blank=True, default="")
    tradition = models.CharField(max_length=24, choices=TRADITION_CHOICES, default=TRADITION_TANG_SHI)
    literary_form = models.CharField(max_length=32, choices=LITERARY_FORM_CHOICES, default="jueju_5")
    cipai_hans = models.CharField(max_length=64, blank=True, default="")
    cipai_hant = models.CharField(max_length=64, blank=True, default="")
    cipai_en = models.CharField(max_length=120, blank=True, default="")
    subtitle_hans = models.CharField(max_length=120, blank=True, default="")
    subtitle_hant = models.CharField(max_length=120, blank=True, default="")
    subtitle_en = models.CharField(max_length=160, blank=True, default="")
    preface_hans = models.TextField(blank=True, default="")
    preface_hant = models.TextField(blank=True, default="")
    preface_en = models.TextField(blank=True, default="")
    theme_tags_json = models.JSONField(default=list, blank=True)
    difficulty_tier = models.PositiveSmallIntegerField(default=1)
    sort_order = models.IntegerField(default=100)
    char_count = models.PositiveSmallIntegerField(default=0)
    first_line_hans = models.CharField(max_length=120, blank=True, default="")
    first_line_hant = models.CharField(max_length=120, blank=True, default="")
    pronunciation_dict_json = models.JSONField(default=list, blank=True)
    source_edition = models.CharField(max_length=200, blank=True, default="")
    provenance_json = models.JSONField(default=dict, blank=True)
    illustration_url = models.CharField(max_length=500, blank=True, default="")
    illustration_alt_en = models.CharField(max_length=240, blank=True, default="")
    illustration_caption_zh = models.CharField(max_length=160, blank=True, default="")
    illustration_focal_point = models.CharField(max_length=32, blank=True, default="60% 50%")
    commentary_scripts_json = models.JSONField(default=list, blank=True)
    commentary_audio_map_json = models.JSONField(default=dict, blank=True)
    summary_en = models.TextField(blank=True, default="")
    summary_zh = models.TextField(blank=True, default="")
    reading_card_json = models.JSONField(default=dict, blank=True)
    lines_json = models.JSONField(default=list, blank=True)
    literal_translation_json = models.JSONField(default=list, blank=True)
    modern_translation_en = models.TextField(blank=True, default="")
    cultural_story_json = models.JSONField(default=dict, blank=True)
    cultural_note_json = models.JSONField(default=dict, blank=True)
    faq_json = models.JSONField(default=list, blank=True)
    academic_extension_json = models.JSONField(default=dict, blank=True)
    translations_json = models.JSONField(default=dict, blank=True)
    asset_version = models.CharField(max_length=32, blank=True, default="")
    audio_normal_path = models.CharField(max_length=500, blank=True, default="")
    audio_slow_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hans_letter_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hans_a4_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hant_letter_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hant_a4_path = models.CharField(max_length=500, blank=True, default="")
    related_works = models.ManyToManyField("self", blank=True, symmetrical=False, related_name="referenced_by_works")
    related_hanzi = models.ManyToManyField(HanziEntry, blank=True, related_name="related_works")
    status = models.CharField(max_length=20, choices=CONTENT_STATUS_CHOICES, default=CONTENT_STATUS_DRAFT)
    unpublish_reason = models.TextField(blank=True, default="")
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def _compute_derived_metrics(self) -> None:
        if isinstance(self.lines_json, list) and self.lines_json:
            total = 0
            first_hans = ""
            first_hant = ""
            for idx, line in enumerate(self.lines_json):
                if not isinstance(line, dict):
                    continue
                chars = [c for c in (line.get("chars") or []) if isinstance(c, dict)]
                total += len(chars)
                if idx == 0 and chars:
                    first_hans = "".join(
                        f"{(c.get('hans') or '').strip()}{(c.get('punct_after') or '').strip()}" for c in chars
                    )[:120]
                    first_hant = "".join(
                        f"{(c.get('hant') or c.get('hans') or '').strip()}{(c.get('punct_after') or '').strip()}"
                        for c in chars
                    )[:120]
            self.char_count = total
            self.first_line_hans = first_hans
            self.first_line_hant = first_hant
        elif not self.lines_json:
            self.char_count = 0
            self.first_line_hans = ""
            self.first_line_hant = ""

    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        normalized_fields = set(update_fields) if update_fields is not None else None
        if self.channel == CHANNEL_MENGXUE and self.tradition == TRADITION_TANG_SHI:
            self.tradition = TRADITION_MENGXUE
            self.literary_form = "primer"
            if normalized_fields is not None and (
                "channel" in normalized_fields or "tradition" in normalized_fields
            ):
                normalized_fields.update({"tradition", "literary_form"})
        if normalized_fields is None or "lines_json" in normalized_fields:
            self._compute_derived_metrics()
            if normalized_fields is not None and "lines_json" in normalized_fields:
                normalized_fields.update({"char_count", "first_line_hans", "first_line_hant"})
        if normalized_fields is not None:
            kwargs["update_fields"] = list(normalized_fields)
        super().save(*args, **kwargs)

    class Meta:
        db_table = "moyun_reading_work"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "channel", "slug"], name="uq_moyun_work_tenant_ch_slug"),
            models.CheckConstraint(condition=Q(channel__in=["poetry", "mengxue"]), name="ck_moyun_work_channel"),
            models.CheckConstraint(condition=Q(status__in=["draft", "published", "unpublished"]), name="ck_moyun_work_status"),
            models.CheckConstraint(condition=Q(tradition__in=["tang_shi", "song_ci", "mengxue"]), name="ck_moyun_work_tradition"),
            models.CheckConstraint(
                condition=Q(
                    literary_form__in=[
                        "jueju_5", "jueju_7", "lushi_5", "lushi_7", "gushi",
                        "ci_xiaoling", "ci_zhongdiao", "ci_changdiao", "primer",
                    ]
                ),
                name="ck_moyun_work_form",
            ),
            models.CheckConstraint(condition=Q(difficulty_tier__gte=1, difficulty_tier__lte=3), name="ck_moyun_work_tier"),
        ]
        indexes = [
            models.Index(fields=["tenant", "channel", "status", "published_at"], name="idx_moyun_work_list"),
            models.Index(fields=["tenant", "channel", "status", "tradition", "sort_order"], name="idx_moyun_work_catalog"),
        ]


class ZhuyinLexiconEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_zhuyin_entries")
    char = models.CharField(max_length=4)
    script = models.CharField(
        max_length=10,
        choices=(("hans", "Simplified"), ("hant", "Traditional"), ("both", "Both")),
        default="both",
    )
    primary_zhuyin = models.CharField(max_length=32)
    readings_json = models.JSONField(default=list, blank=True)
    source_tag = models.CharField(
        max_length=32,
        choices=(
            ("editorial_work", "Editorial Work"),
            ("hanzi_entry", "Hanzi Entry"),
            ("audited_moe_baseline", "Audited MOE Baseline"),
        ),
        default="editorial_work",
    )
    lexicon_version = models.CharField(max_length=32, default="v1")
    is_verified = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_zhuyin_lexicon"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "char"], name="uq_moyun_zhuyin_tenant_char"),
        ]


class DailyPoemCard(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_daily_poems")
    display_date = models.DateField()
    poem_title_hans = models.CharField(max_length=200)
    poem_title_hant = models.CharField(max_length=200, blank=True, default="")
    poem_title_en = models.CharField(max_length=200, blank=True, default="")
    dynasty_hans = models.CharField(max_length=64, blank=True, default="")
    dynasty_hant = models.CharField(max_length=64, blank=True, default="")
    dynasty_en = models.CharField(max_length=64, blank=True, default="")
    author_hans = models.CharField(max_length=120, blank=True, default="")
    author_hant = models.CharField(max_length=120, blank=True, default="")
    author_en = models.CharField(max_length=120, blank=True, default="")
    lines_hans = models.JSONField(default=list)
    lines_hant = models.JSONField(default=list)
    micro_note_en = models.TextField(blank=True, default="")
    translations_json = models.JSONField(default=dict, blank=True)
    linked_work = models.ForeignKey(ReadingWork, on_delete=models.SET_NULL, null=True, blank=True, related_name="daily_poems")
    status = models.CharField(max_length=20, choices=CONTENT_STATUS_CHOICES, default=CONTENT_STATUS_DRAFT)
    unpublish_reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_daily_poem_card"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "display_date"], name="uq_moyun_daily_poem_date"),
            models.CheckConstraint(condition=Q(status__in=["draft", "published", "unpublished"]), name="ck_moyun_daily_poem_status"),
        ]
        indexes = [
            models.Index(fields=["tenant", "status", "display_date"], name="idx_moyun_daily_poem_lookup"),
        ]


class GuideArticle(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_guides")
    slug = models.SlugField(max_length=128)
    title_en = models.CharField(max_length=200)
    title_zh = models.CharField(max_length=200, blank=True, default="")
    summary_en = models.TextField(blank=True, default="")
    body_markdown = models.TextField(blank=True, default="")
    translations_json = models.JSONField(default=dict, blank=True)
    related_guides = models.ManyToManyField("self", blank=True, symmetrical=False, related_name="referenced_by_guides")
    status = models.CharField(max_length=20, choices=CONTENT_STATUS_CHOICES, default=CONTENT_STATUS_DRAFT)
    unpublish_reason = models.TextField(blank=True, default="")
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_guide_article"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "slug"], name="uq_moyun_guide_tenant_slug"),
            models.CheckConstraint(condition=Q(status__in=["draft", "published", "unpublished"]), name="ck_moyun_guide_status"),
        ]


class PresetWordlist(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_wordlists")
    textbook_name = models.CharField(max_length=120)
    volume_name = models.CharField(max_length=120)
    unit_name = models.CharField(max_length=120)
    code = models.SlugField(max_length=120)
    scope_label = models.CharField(max_length=200, blank=True, default="")
    characters_text = models.TextField()
    unique_char_count = models.PositiveIntegerField(default=0)
    missing_stroke_chars_json = models.JSONField(default=list, blank=True)
    is_available = models.BooleanField(default=True)
    unavailable_reason = models.TextField(blank=True, default="")
    sort_order = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_preset_wordlist"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="uq_moyun_wordlist_tenant_code"),
            models.CheckConstraint(condition=Q(unique_char_count__gte=0), name="ck_moyun_wordlist_count"),
        ]
        indexes = [
            models.Index(fields=["tenant", "is_available", "textbook_name", "sort_order"], name="idx_moyun_wl_browse"),
        ]
