import uuid
from django.db import models
from django.db.models import Q
from moyun.constants import SAMPLE_PACK_PENDING, SAMPLE_PACK_STATUS_CHOICES


class SamplePackRequest(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="moyun_sample_packs")
    work = models.ForeignKey("moyun.ReadingWork", on_delete=models.CASCADE, related_name="sample_pack_requests")
    email = models.CharField(max_length=254, db_index=True)
    pack_name = models.CharField(max_length=200)
    pack_scope_en = models.TextField(blank=True, default="")
    status = models.CharField(max_length=32, choices=SAMPLE_PACK_STATUS_CHOICES, default=SAMPLE_PACK_PENDING)
    confirm_token_hash = models.CharField(max_length=64, unique=True)
    confirm_expires_at = models.DateTimeField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    download_token_hash = models.CharField(max_length=64, null=True, blank=True, unique=True)
    download_token_encrypted = models.TextField(blank=True, default="")
    download_expires_at = models.DateTimeField(null=True, blank=True)
    pdf_path = models.CharField(max_length=500, blank=True, default="")
    download_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "moyun_sample_pack_request"
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["pending_confirm", "confirmed", "expired", "unavailable"]),
                name="ck_moyun_sp_status",
            ),
            models.CheckConstraint(condition=Q(download_count__gte=0), name="ck_moyun_sp_dl_count"),
        ]
