import uuid
from django.db import models
from django.db.models import Q
from moyun.constants import DELETE_PENDING, DELETE_STATUS_CHOICES, EXPORT_PROCESSING, EXPORT_STATUS_CHOICES


class DataExportRequest(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_data_exports")
    member = models.ForeignKey("users.Member", on_delete=models.CASCADE, related_name="moyun_data_exports")
    status = models.CharField(max_length=20, choices=EXPORT_STATUS_CHOICES, default=EXPORT_PROCESSING)
    export_generated_at = models.DateTimeField(null=True, blank=True)
    download_expires_at = models.DateTimeField(null=True, blank=True)
    zip_path = models.CharField(max_length=500, blank=True, default="")
    zip_size_bytes = models.PositiveBigIntegerField(default=0)
    error_message = models.TextField(blank=True, default="")
    celery_task_id = models.CharField(max_length=128, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_data_export_request"
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["processing", "ready", "failed", "expired", "invalidated"]),
                name="ck_moyun_exp_status",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "member", "-created_at"], name="idx_moyun_exp_member"),
        ]


class AccountDeletionRequest(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_deletion_requests")
    member = models.ForeignKey("users.Member", on_delete=models.SET_NULL, null=True, blank=True, related_name="moyun_deletion_requests")
    email_snapshot_hash = models.CharField(max_length=64)
    status = models.CharField(max_length=24, choices=DELETE_STATUS_CHOICES, default=DELETE_PENDING)
    confirm_token_hash = models.CharField(max_length=64, unique=True)
    confirm_expires_at = models.DateTimeField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    scheduled_execute_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    failure_reason = models.TextField(blank=True, default="")
    retry_count = models.PositiveIntegerField(default=0)
    active_member_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_account_deletion_request"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "active_member_id"], name="uq_moyun_del_active_member"),
            models.CheckConstraint(
                condition=Q(status__in=["pending_confirm", "processing", "cancelled", "completed", "failed"]),
                name="ck_moyun_del_status",
            ),
        ]
        indexes = [
            models.Index(fields=["tenant", "status", "scheduled_execute_at"], name="idx_moyun_del_due"),
        ]
