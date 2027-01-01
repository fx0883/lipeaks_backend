import uuid
from django.db import models
from django.db.models import Q
from moyun.constants import (
    CONTENT_STATUS_CHOICES,
    CONTENT_STATUS_DRAFT,
    HSK_SYLLABUS_KIND_CHOICES,
    PINYIN_CATEGORY_CHOICES,
)


class CourseLevel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_course_levels")
    slug = models.SlugField(max_length=32)
    hsk_band = models.PositiveSmallIntegerField(default=0)
    title_en = models.CharField(max_length=200)
    title_zh = models.CharField(max_length=120, blank=True, default="")
    subtitle_en = models.CharField(max_length=240, blank=True, default="")
    summary_en = models.TextField(blank=True, default="")
    alignment_label = models.CharField(max_length=64, default="HSK 3.0-Aligned (GF0025-2021)")
    syllabus_note_en = models.TextField(blank=True, default="")
    translations_json = models.JSONField(default=dict, blank=True)
    target_vocab_count = models.PositiveIntegerField(default=0)
    estimated_minutes = models.PositiveIntegerField(default=10)
    sort_order = models.IntegerField(default=0)
    status = models.CharField(max_length=20, choices=CONTENT_STATUS_CHOICES, default=CONTENT_STATUS_DRAFT)
    unpublish_reason = models.TextField(blank=True, default="")
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_course_level"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "slug"], name="uq_moyun_cl_tenant_slug"),
            models.CheckConstraint(condition=Q(hsk_band__gte=0, hsk_band__lte=4), name="ck_moyun_cl_band"),
            models.CheckConstraint(condition=Q(status__in=["draft", "published", "unpublished"]), name="ck_moyun_cl_status"),
            models.CheckConstraint(condition=~Q(slug="pinyin"), name="ck_moyun_cl_not_pinyin"),
        ]
        indexes = [
            models.Index(fields=["tenant", "status", "sort_order"], name="idx_moyun_cl_list"),
        ]


class CourseLesson(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_course_lessons")
    level = models.ForeignKey(CourseLevel, on_delete=models.PROTECT, related_name="lessons")
    unit_number = models.PositiveSmallIntegerField(default=1)
    unit_title_en = models.CharField(max_length=120, blank=True, default="")
    lesson_order = models.PositiveSmallIntegerField(default=1)
    slug = models.SlugField(max_length=64)
    title_en = models.CharField(max_length=200)
    title_hans = models.CharField(max_length=200, blank=True, default="")
    title_hant = models.CharField(max_length=200, blank=True, default="")
    summary_en = models.TextField(blank=True, default="")
    estimated_minutes = models.PositiveIntegerField(default=10)
    pedagogy_version = models.PositiveSmallIntegerField(default=1)
    default_scaffold = models.CharField(max_length=16, default="full")
    review_label_en = models.CharField(max_length=80, blank=True, default="")
    objectives_json = models.JSONField(default=list, blank=True)
    review_vocab_json = models.JSONField(default=list, blank=True)
    vocab_json = models.JSONField(default=list, blank=True)
    support_vocab_json = models.JSONField(default=list, blank=True)
    proper_nouns_json = models.JSONField(default=list, blank=True)
    pronunciation_dict_json = models.JSONField(default=list, blank=True)
    lines_json = models.JSONField(default=list, blank=True)
    grammar_json = models.JSONField(default=list, blank=True)
    writing_chars_json = models.JSONField(default=list, blank=True)
    quiz_json = models.JSONField(default=list, blank=True)
    scene_media_json = models.JSONField(default=list, blank=True)
    coach_scripts_json = models.JSONField(default=list, blank=True)
    vocab_audio_map_json = models.JSONField(default=dict, blank=True)
    coach_audio_map_json = models.JSONField(default=dict, blank=True)
    translations_json = models.JSONField(default=dict, blank=True)
    asset_version = models.CharField(max_length=32, blank=True, default="")
    audio_normal_path = models.CharField(max_length=500, blank=True, default="")
    audio_slow_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hans_letter_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hans_a4_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hant_letter_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hant_a4_path = models.CharField(max_length=500, blank=True, default="")
    linked_wordlist = models.ForeignKey(
        "moyun.PresetWordlist",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="course_lessons",
    )
    culture_bridge_works = models.ManyToManyField(
        "moyun.ReadingWork",
        blank=True,
        related_name="linked_course_lessons",
    )
    culture_bridge_hanzi = models.ManyToManyField(
        "moyun.HanziEntry",
        blank=True,
        related_name="linked_course_lessons",
    )
    status = models.CharField(max_length=20, choices=CONTENT_STATUS_CHOICES, default=CONTENT_STATUS_DRAFT)
    unpublish_reason = models.TextField(blank=True, default="")
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_course_lesson"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "level", "slug"], name="uq_moyun_clsn_tenant_lvl_slug"),
            models.CheckConstraint(condition=Q(unit_number__gte=1), name="ck_moyun_clsn_unit"),
            models.CheckConstraint(condition=Q(lesson_order__gte=1), name="ck_moyun_clsn_order"),
            models.CheckConstraint(condition=Q(status__in=["draft", "published", "unpublished"]), name="ck_moyun_clsn_status"),
            models.CheckConstraint(condition=Q(pedagogy_version__in=[1, 2]), name="ck_moyun_clsn_pedagogy_ver"),
            models.CheckConstraint(condition=Q(default_scaffold__in=["full", "reading", "challenge"]), name="ck_moyun_clsn_scaffold"),
        ]
        indexes = [
            models.Index(fields=["tenant", "level", "unit_number", "lesson_order"], name="idx_moyun_clsn_order"),
            models.Index(fields=["tenant", "status"], name="idx_moyun_clsn_status"),
        ]


class HskSyllabusItem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_hsk_syllabus")
    syllabus_version = models.CharField(max_length=32, default="gf0025-2021")
    item_kind = models.CharField(max_length=16, choices=HSK_SYLLABUS_KIND_CHOICES)
    band_label = models.CharField(max_length=16)
    hsk_band = models.PositiveSmallIntegerField()
    code = models.CharField(max_length=64)
    simplified = models.CharField(max_length=128)
    traditional = models.CharField(max_length=128, blank=True, default="")
    pinyin = models.CharField(max_length=128, blank=True, default="")
    pos = models.CharField(max_length=64, blank=True, default="")
    grammar_group = models.CharField(max_length=120, blank=True, default="")
    grammar_category = models.CharField(max_length=120, blank=True, default="")
    source_repo = models.CharField(max_length=128, default="ivankra/hsk30")
    source_license = models.CharField(max_length=32, default="MIT")

    class Meta:
        db_table = "moyun_hsk_syllabus_item"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "syllabus_version", "item_kind", "code"],
                name="uq_moyun_hsk_code",
            ),
            models.CheckConstraint(condition=Q(hsk_band__gte=1, hsk_band__lte=7), name="ck_moyun_hsk_band"),
            models.CheckConstraint(condition=Q(item_kind__in=["word", "char", "grammar"]), name="ck_moyun_hsk_kind"),
        ]
        indexes = [
            models.Index(fields=["tenant", "item_kind", "hsk_band", "simplified"], name="idx_moyun_hsk_lookup"),
        ]


class CourseProgress(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_course_progress")
    member = models.ForeignKey("users.Member", on_delete=models.CASCADE, related_name="moyun_course_progress")
    lesson = models.ForeignKey(CourseLesson, on_delete=models.CASCADE, related_name="member_progress")
    completed_at = models.DateTimeField(null=True, blank=True)
    current_step = models.PositiveSmallIntegerField(default=1)
    completed_steps_json = models.JSONField(default=list, blank=True)
    completion_source = models.CharField(max_length=16, blank=True, default="")
    best_quiz_score = models.PositiveSmallIntegerField(default=0)
    attempts = models.PositiveIntegerField(default=0)
    last_submission_id = models.CharField(max_length=64, blank=True, default="")
    last_studied_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_course_progress"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "member", "lesson"], name="uq_moyun_cp_member_lesson"),
            models.CheckConstraint(condition=Q(best_quiz_score__lte=100), name="ck_moyun_cp_score"),
            models.CheckConstraint(condition=Q(current_step__gte=1, current_step__lte=6), name="ck_moyun_cp_step"),
            models.CheckConstraint(condition=Q(completion_source__in=["", "quiz", "manual"]), name="ck_moyun_cp_source"),
        ]
        indexes = [
            models.Index(fields=["tenant", "member", "-last_studied_at"], name="idx_moyun_cp_member_recent"),
            models.Index(fields=["tenant", "lesson", "completed_at"], name="idx_moyun_cp_lesson_done"),
        ]


class PinyinAudioClip(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_pinyin_clips")
    canonical_syllable = models.CharField(max_length=24)
    tone = models.PositiveSmallIntegerField()
    display_pinyin = models.CharField(max_length=24)
    carrier_text = models.CharField(max_length=32)
    pronunciation_override = models.CharField(max_length=64, blank=True, default="")
    category = models.CharField(max_length=24, choices=PINYIN_CATEGORY_CHOICES)
    pair_group = models.CharField(max_length=64, blank=True, default="")
    audio_path = models.CharField(max_length=500, blank=True, default="")
    source_text_hash = models.CharField(max_length=64, blank=True, default="")
    voice_id = models.CharField(max_length=128, blank=True, default="")
    duration_ms = models.PositiveIntegerField(default=0)
    is_published = models.BooleanField(default=True)

    class Meta:
        db_table = "moyun_pinyin_audio_clip"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "canonical_syllable", "tone"],
                name="uq_moyun_pinyin_canon_tone",
            ),
            models.CheckConstraint(condition=Q(tone__gte=1, tone__lte=5), name="ck_moyun_pinyin_tone"),
            models.CheckConstraint(
                condition=Q(category__in=["initial", "final", "syllable", "minimal_pair"]),
                name="ck_moyun_pinyin_cat",
            ),
        ]
