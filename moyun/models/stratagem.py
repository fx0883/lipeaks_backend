import uuid
from django.db import models
from django.db.models import Q
from moyun.constants import (
    AGE_GRADE_CHOICES,
    CONTENT_STATUS_CHOICES,
    CONTENT_STATUS_DRAFT,
    ETHICS_TIER_CHOICES,
    SOURCE_RELIABILITY_CHOICES,
    STRATAGEM_GAME_ENGINE_CHOICES,
)
from .content import HanziEntry, ReadingWork


def _count_cjk_lines(lines: list | None) -> int:
    if not isinstance(lines, list):
        return 0
    total = 0
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        for ch in ln.get("chars") or []:
            if isinstance(ch, dict) and str(ch.get("hans") or "").strip():
                total += 1
    return total


def _preview_first_line(lines: list | None, key: str) -> str:
    if not isinstance(lines, list) or not lines:
        return ""
    first = lines[0]
    if not isinstance(first, dict):
        return ""
    parts: list[str] = []
    for ch in first.get("chars") or []:
        if not isinstance(ch, dict):
            continue
        glyph = str(ch.get(key) or ch.get("hans") or "")
        punct = str(ch.get("punct_after") or "")
        parts.append(glyph + punct)
    return "".join(parts)[:160]


class Stratagem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_stratagems"
    )
    set_index = models.PositiveSmallIntegerField()
    stratagem_number = models.PositiveSmallIntegerField()
    slug = models.SlugField(max_length=96)
    difficulty_tier = models.PositiveSmallIntegerField(default=1)
    sort_order = models.IntegerField(default=100)

    # Titles & metadata
    title_hans = models.CharField(max_length=64)
    title_hant = models.CharField(max_length=64)
    title_pinyin = models.CharField(max_length=128)
    title_zhuyin = models.CharField(max_length=128)
    literal_en = models.CharField(max_length=240)
    idiomatic_en = models.CharField(max_length=240)
    idiom_aliases_json = models.JSONField(default=list, blank=True)
    source_reliability = models.CharField(
        max_length=24, choices=SOURCE_RELIABILITY_CHOICES, default="primary_chronicle"
    )
    ethics_tier = models.CharField(
        max_length=24, choices=ETHICS_TIER_CHOICES, default="standard"
    )
    age_grade = models.CharField(
        max_length=24, choices=AGE_GRADE_CHOICES, default="ages_9_14"
    )
    summary_en = models.TextField(blank=True, default="")
    summary_zh = models.TextField(blank=True, default="")
    translations_json = models.JSONField(default=dict, blank=True)

    # Canonical text & variants
    maxim_lines_json = models.JSONField(default=list, blank=True)
    commentary_lines_json = models.JSONField(default=list, blank=True)
    variant_notes_json = models.JSONField(default=list, blank=True)
    iching_hexagram_json = models.JSONField(null=True, blank=True, default=None)

    # Chronicles, reframing & study scaffolding
    historical_cases_json = models.JSONField(default=list, blank=True)
    reframing_json = models.JSONField(default=dict, blank=True)
    hook_dilemma_json = models.JSONField(default=dict, blank=True)
    classical_lexicon_json = models.JSONField(default=list, blank=True)
    vocab_audio_map_json = models.JSONField(default=dict, blank=True)
    commentary_scripts_json = models.JSONField(default=list, blank=True)
    commentary_audio_map_json = models.JSONField(default=dict, blank=True)
    counterplay_json = models.JSONField(default=dict, blank=True)

    # Writing, quiz & tactical micro-game
    writing_chars_json = models.JSONField(default=list, blank=True)
    quiz_json = models.JSONField(default=list, blank=True)
    game_engine_id = models.CharField(max_length=48, choices=STRATAGEM_GAME_ENGINE_CHOICES)
    game_config_json = models.JSONField(default=dict, blank=True)

    # Provenance & media
    nlc_1941_pages_json = models.JSONField(default=list, blank=True)
    source_edition = models.CharField(
        max_length=200,
        blank=True,
        default="1941 Chengdu Ruiqinlou Edition (Public Domain)",
    )
    provenance_json = models.JSONField(default=dict, blank=True)
    illustration_url = models.CharField(max_length=500, blank=True, default="")
    illustration_alt_en = models.CharField(max_length=240, blank=True, default="")
    illustration_caption_zh = models.CharField(max_length=160, blank=True, default="")
    illustration_focal_point = models.CharField(max_length=32, blank=True, default="50% 45%")
    pronunciation_dict_json = models.JSONField(default=list, blank=True)
    asset_version = models.CharField(max_length=32, blank=True, default="")
    audio_normal_path = models.CharField(max_length=500, blank=True, default="")
    audio_slow_path = models.CharField(max_length=500, blank=True, default="")
    audio_normal_opus_path = models.CharField(max_length=500, blank=True, default="")
    audio_slow_opus_path = models.CharField(max_length=500, blank=True, default="")
    audio_alignment_json = models.JSONField(default=dict, blank=True)
    pdf_hans_letter_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hans_a4_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hant_letter_path = models.CharField(max_length=500, blank=True, default="")
    pdf_hant_a4_path = models.CharField(max_length=500, blank=True, default="")

    # Derived fields & cross-channel bridges
    char_count = models.PositiveSmallIntegerField(default=0)
    maxim_preview_hans = models.CharField(max_length=160, blank=True, default="")
    maxim_preview_hant = models.CharField(max_length=160, blank=True, default="")
    related_hanzi = models.ManyToManyField(
        HanziEntry, blank=True, related_name="related_stratagems"
    )
    related_works = models.ManyToManyField(
        ReadingWork, blank=True, related_name="related_stratagems"
    )

    # Lifecycle
    status = models.CharField(
        max_length=20, choices=CONTENT_STATUS_CHOICES, default=CONTENT_STATUS_DRAFT
    )
    unpublish_reason = models.TextField(blank=True, default="")
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_stratagem"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "slug"], name="uq_moyun_strat_tenant_slug"),
            models.UniqueConstraint(fields=["tenant", "stratagem_number"], name="uq_moyun_strat_tenant_num"),
            models.CheckConstraint(condition=Q(set_index__gte=1, set_index__lte=6), name="ck_moyun_strat_set"),
            models.CheckConstraint(condition=Q(stratagem_number__gte=1, stratagem_number__lte=36), name="ck_moyun_strat_num"),
            models.CheckConstraint(condition=Q(difficulty_tier__gte=1, difficulty_tier__lte=3), name="ck_moyun_strat_tier"),
            models.CheckConstraint(
                condition=Q(source_reliability__in=["primary_chronicle", "romance_noted", "disputed_noted"]),
                name="ck_moyun_strat_src_rel",
            ),
            models.CheckConstraint(
                condition=Q(ethics_tier__in=["standard", "defensive_focus", "high_reframing"]),
                name="ck_moyun_strat_ethics",
            ),
            models.CheckConstraint(
                condition=Q(age_grade__in=["ages_9_14", "adult_classical"]),
                name="ck_moyun_strat_age",
            ),
            models.CheckConstraint(
                condition=Q(game_engine_id__in=[
                    "CAMOUFLAGE_ROUTE", "CLUE_DEDUCTION", "NODE_ATTRACTION",
                    "CAUSAL_GRAPH_CUT", "INFLUENCE_REVERSAL", "PSYCH_BLUFF_METER",
                    "TIMING_WINDOW_FLOW",
                ]),
                name="ck_moyun_strat_engine",
            ),
            models.CheckConstraint(
                condition=Q(status__in=["draft", "published", "unpublished"]),
                name="ck_moyun_strat_status",
            ),
        ]
        indexes = [
            models.Index(
                fields=["tenant", "status", "set_index", "stratagem_number"],
                name="idx_moyun_strat_catalog",
            ),
            models.Index(
                fields=["tenant", "status", "game_engine_id"],
                name="idx_moyun_strat_engine",
            ),
        ]

    def save(self, *args, **kwargs):
        self.char_count = _count_cjk_lines(self.maxim_lines_json) + _count_cjk_lines(self.commentary_lines_json)
        self.maxim_preview_hans = _preview_first_line(self.maxim_lines_json, "hans")
        self.maxim_preview_hant = _preview_first_line(self.maxim_lines_json, "hant")
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            uf = set(update_fields)
            if uf & {"maxim_lines_json", "commentary_lines_json"}:
                uf.update({"char_count", "maxim_preview_hans", "maxim_preview_hant"})
                kwargs["update_fields"] = list(uf)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"#{self.stratagem_number:02d} {self.title_hans} ({self.slug})"


class StratagemProgress(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        "tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_stratagem_progress"
    )
    member = models.ForeignKey(
        "users.Member", on_delete=models.CASCADE, related_name="moyun_stratagem_progress"
    )
    stratagem = models.ForeignKey(
        Stratagem, on_delete=models.CASCADE, related_name="member_progress"
    )
    current_step = models.PositiveSmallIntegerField(default=1)
    completed_steps_json = models.JSONField(default=list, blank=True)
    study_completed_at = models.DateTimeField(null=True, blank=True)
    best_quiz_score = models.PositiveSmallIntegerField(default=0)
    game_best_seals = models.PositiveSmallIntegerField(default=0)
    game_best_moves = models.PositiveIntegerField(null=True, blank=True)
    game_attempts = models.PositiveIntegerField(default=0)
    game_cleared_at = models.DateTimeField(null=True, blank=True)
    last_submission_id = models.CharField(max_length=64, blank=True, default="")
    last_interacted_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_stratagem_progress"
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "member", "stratagem"],
                name="uq_moyun_sp_member_stratagem",
            ),
            models.CheckConstraint(condition=Q(current_step__gte=1, current_step__lte=5), name="ck_moyun_sp_step"),
            models.CheckConstraint(condition=Q(best_quiz_score__lte=100), name="ck_moyun_sp_score"),
            models.CheckConstraint(condition=Q(game_best_seals__lte=3), name="ck_moyun_sp_seals"),
        ]
        indexes = [
            models.Index(fields=["tenant", "member", "-last_interacted_at"], name="idx_moyun_sp_member_recent"),
            models.Index(fields=["tenant", "stratagem", "game_cleared_at"], name="idx_moyun_sp_strat_cleared"),
        ]

    def __str__(self) -> str:
        return f"member={self.member_id} stratagem={self.stratagem_id} step={self.current_step}"
