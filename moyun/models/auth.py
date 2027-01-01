import uuid
from django.db import models
from moyun.constants import (
    ANNOTATION_CHOICES,
    ANNOTATION_PINYIN,
    LOCALE_EN,
    SCRIPT_CHOICES,
    SCRIPT_SIMPLIFIED,
    UI_LOCALE_CHOICES,
)


class MoyunMemberProfile(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_member_profiles")
    member = models.OneToOneField("users.Member", on_delete=models.CASCADE, related_name="moyun_profile")
    active_email = models.CharField(max_length=254, null=True, blank=True)
    default_script = models.CharField(max_length=20, choices=SCRIPT_CHOICES, default=SCRIPT_SIMPLIFIED)
    default_annotation = models.CharField(max_length=20, choices=ANNOTATION_CHOICES, default=ANNOTATION_PINYIN)
    preferred_locale = models.CharField(max_length=16, choices=UI_LOCALE_CHOICES, default=LOCALE_EN)
    study_activity_json = models.JSONField(default=dict, blank=True)
    token_version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_member_profile"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "active_email"], name="uq_moyun_profile_active_email"),
        ]


class MagicLoginToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_magic_tokens")
    email = models.CharField(max_length=254, db_index=True)
    token_hash = models.CharField(max_length=64, unique=True)
    next_path = models.CharField(max_length=200, default="/account/")
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    invalidated_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "moyun_magic_login_token"
        indexes = [
            models.Index(fields=["tenant", "email", "created_at"], name="idx_moyun_magic_email_time"),
        ]
