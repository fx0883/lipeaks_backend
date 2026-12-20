import uuid
from django.db import models
from django.db.models import Q
from moyun.constants import (
    EXPORT_MODE_CHOICES,
    FILE_TYPE_CHOICES,
    LAYOUT_CHOICES,
    RECORD_STATUS_CHOICES,
    SESSION_STATUS_CHOICES,
    SESSION_STATUS_STAGING,
)


class WorksheetUploadSession(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_upload_sessions")
    member = models.ForeignKey("users.Member", on_delete=models.CASCADE, related_name="moyun_upload_sessions")
    export_mode = models.CharField(max_length=20, choices=EXPORT_MODE_CHOICES)
    expected_record_status = models.CharField(max_length=20, choices=RECORD_STATUS_CHOICES, default="complete")
    name = models.CharField(max_length=200)
    layout = models.CharField(max_length=20, choices=LAYOUT_CHOICES)
    unique_char_count = models.PositiveIntegerField(default=0)
    params_snapshot_json = models.JSONField(default=dict, blank=True)
    idempotency_key = models.CharField(max_length=128)
    status = models.CharField(max_length=20, choices=SESSION_STATUS_CHOICES, default=SESSION_STATUS_STAGING)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_worksheet_upload_session"
        constraints = [
            models.UniqueConstraint(fields=["member", "idempotency_key"], name="uq_moyun_ws_sess_idem"),
            models.CheckConstraint(condition=Q(status__in=["staging", "committed", "aborted"]), name="ck_moyun_ws_sess_status"),
            models.CheckConstraint(condition=Q(expected_record_status__in=["complete", "cancelled"]), name="ck_moyun_ws_sess_exp_status"),
            models.CheckConstraint(condition=Q(unique_char_count__gte=0), name="ck_moyun_ws_sess_chars"),
        ]


class WorksheetRecord(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_worksheet_records")
    member = models.ForeignKey("users.Member", on_delete=models.CASCADE, related_name="moyun_worksheet_records")
    idempotency_key = models.CharField(max_length=128)
    title = models.CharField(max_length=200)
    export_mode = models.CharField(max_length=20, choices=EXPORT_MODE_CHOICES)
    status = models.CharField(max_length=20, choices=RECORD_STATUS_CHOICES)
    layout = models.CharField(max_length=20, choices=LAYOUT_CHOICES)
    unique_char_count = models.PositiveIntegerField(default=0)
    file_count = models.PositiveIntegerField(default=0)
    index_count = models.PositiveIntegerField(default=0)
    result_summary = models.CharField(max_length=255, blank=True, default="")
    params_snapshot_json = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "moyun_worksheet_record"
        constraints = [
            models.UniqueConstraint(fields=["member", "idempotency_key"], name="uq_moyun_ws_rec_idem"),
            models.CheckConstraint(condition=Q(status__in=["complete", "cancelled"]), name="ck_moyun_ws_rec_status"),
            models.CheckConstraint(condition=Q(unique_char_count__gte=0), name="ck_moyun_ws_rec_chars"),
            models.CheckConstraint(condition=Q(file_count__gte=0), name="ck_moyun_ws_rec_n"),
            models.CheckConstraint(condition=Q(index_count__gte=0), name="ck_moyun_ws_rec_m"),
        ]
        indexes = [
            models.Index(fields=["member", "-created_at", "-id"], name="idx_moyun_ws_rec_cursor"),
            models.Index(fields=["member", "layout"], name="idx_moyun_ws_rec_layout"),
        ]


class WorksheetFile(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(WorksheetUploadSession, on_delete=models.SET_NULL, null=True, blank=True, related_name="files")
    record = models.ForeignKey(WorksheetRecord, on_delete=models.CASCADE, null=True, blank=True, related_name="files")
    file_type = models.CharField(max_length=32, choices=FILE_TYPE_CHOICES)
    unit_code = models.CharField(max_length=120, blank=True, default="")
    volume_number = models.PositiveIntegerField(null=True, blank=True)
    display_filename = models.CharField(max_length=255)
    storage_path = models.CharField(max_length=500)
    mime_type = models.CharField(max_length=100, default="application/pdf")
    size_bytes = models.PositiveBigIntegerField(default=0)
    sha256 = models.CharField(max_length=64)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "moyun_worksheet_file"
        constraints = [
            models.CheckConstraint(condition=Q(size_bytes__gte=0), name="ck_moyun_ws_file_size"),
        ]
        indexes = [
            models.Index(fields=["session", "file_type", "unit_code", "volume_number", "sha256"], name="idx_moyun_ws_file_dedup"),
        ]
