import uuid
from django.db import models
from django.db.models import Q
from moyun.constants import CHANNEL_CHOICES, CONTENT_STATUS_CHOICES, CONTENT_STATUS_DRAFT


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

    class Meta:
        db_table = "moyun_reading_work"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "channel", "slug"], name="uq_moyun_work_tenant_ch_slug"),
            models.CheckConstraint(condition=Q(channel__in=["poetry", "mengxue"]), name="ck_moyun_work_channel"),
            models.CheckConstraint(condition=Q(status__in=["draft", "published", "unpublished"]), name="ck_moyun_work_status"),
        ]
        indexes = [
            models.Index(fields=["tenant", "channel", "status", "published_at"], name="idx_moyun_work_list"),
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
