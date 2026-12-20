import uuid
import pytest
from django.apps import apps
from django.core.checks import run_checks
from django.db import IntegrityError, models, transaction
from django.utils import timezone
from datetime import timedelta
from moyun.models import (
    AccountDeletionRequest,
    DataExportRequest,
    MoyunMemberProfile,
    ReadingWork,
    WorksheetRecord,
)
from tenants.models import Tenant
from users.models import Member


@pytest.mark.django_db
def test_no_moyun_w036_or_conditional_unique_constraints():
    for model in apps.get_app_config("moyun").get_models():
        for c in model._meta.constraints:
            if isinstance(c, models.UniqueConstraint) and getattr(c, "condition", None) is not None:
                raise AssertionError(f"{model.__name__}.{c.name} must not use condition=Q(...)")
    warnings = [w for w in run_checks() if w.id == "models.W036" and "moyun." in str(w.obj)]
    assert warnings == []


@pytest.mark.django_db
def test_nullable_active_email_and_active_member_uniqueness():
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    m1 = Member.objects.create(tenant=tenant, username=f"m_{uuid.uuid4().hex}", email="a@example.com")
    m2 = Member.objects.create(tenant=tenant, username=f"m_{uuid.uuid4().hex}", email="a@example.com")
    p1 = MoyunMemberProfile.objects.create(tenant=tenant, member=m1, active_email="a@example.com")
    with pytest.raises(IntegrityError), transaction.atomic():
        MoyunMemberProfile.objects.create(tenant=tenant, member=m2, active_email="a@example.com")
    p1.active_email = None
    p1.save(update_fields=["active_email"])
    p2 = MoyunMemberProfile.objects.create(tenant=tenant, member=m2, active_email="a@example.com")
    assert p2.active_email == "a@example.com"

    AccountDeletionRequest.objects.create(
        tenant=tenant,
        member=m2,
        email_snapshot_hash="a" * 64,
        confirm_token_hash="b" * 64,
        confirm_expires_at=timezone.now() + timedelta(hours=24),
        active_member_id=m2.id,
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        AccountDeletionRequest.objects.create(
            tenant=tenant,
            member=m2,
            email_snapshot_hash="a" * 64,
            confirm_token_hash="c" * 64,
            confirm_expires_at=timezone.now() + timedelta(hours=24),
            active_member_id=m2.id,
        )


@pytest.mark.django_db
def test_worksheet_record_and_work_check_constraints():
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    m = Member.objects.create(tenant=tenant, username=f"m_{uuid.uuid4().hex}", email="w@example.com")
    with pytest.raises(IntegrityError), transaction.atomic():
        ReadingWork.objects.create(tenant=tenant, channel="poetry", slug="bad", title_hans="x", status="invalid")
    with pytest.raises(IntegrityError), transaction.atomic():
        WorksheetRecord.objects.create(
            tenant=tenant,
            member=m,
            idempotency_key="k1",
            title="t",
            export_mode="batch",
            status="partial_failed",
            layout="a4",
        )
    assert DataExportRequest._meta.db_table == "moyun_data_export_request"
