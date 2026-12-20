import os
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from moyun.constants import (
    SAMPLE_PACK_CONFIRMED,
    SAMPLE_PACK_EXPIRED,
    SAMPLE_PACK_PENDING,
    SAMPLE_PACK_UNAVAILABLE,
)
from moyun.exceptions import MoyunBusinessException
from moyun.models import SamplePackRequest
from .crypto import decrypt_token, encrypt_token, generate_opaque_token, hmac_token_hash
from .mailer import send_sample_pack_confirm_email
from .sample_pack_pdf import render_sample_pack_pdf
from .storage import resolve_private_path


def request_sample_pack(tenant, work, email: str) -> tuple[SamplePackRequest, str]:
    email_norm = email.strip().lower()
    raw_token = generate_opaque_token()
    now = timezone.now()
    with transaction.atomic():
        sp = SamplePackRequest.objects.create(
            tenant=tenant,
            work=work,
            email=email_norm,
            pack_name=f"{work.title_hans} · {work.title_en}".strip(" ·"),
            pack_scope_en=work.summary_en or "Selected verses with pinyin and modern English note.",
            status=SAMPLE_PACK_PENDING,
            confirm_token_hash=hmac_token_hash(raw_token),
            confirm_expires_at=now + timedelta(seconds=settings.MOYUN_SAMPLE_PACK_CONFIRM_TTL_SECONDS),
        )
        send_sample_pack_confirm_email(email_norm, raw_token, sp.pack_name)
    return sp, raw_token


def confirm_sample_pack(tenant, raw_token: str) -> dict:
    if not raw_token:
        raise MoyunBusinessException("CONFIRM_INVALID", "Invalid confirmation token.", status_code=400)
    token_hash = hmac_token_hash(raw_token)
    now = timezone.now()

    pending_exc = None
    result = None
    with transaction.atomic():
        sp = SamplePackRequest.objects.select_for_update().select_related("work").filter(
            tenant=tenant, confirm_token_hash=token_hash
        ).first()
        if not sp:
            raise MoyunBusinessException("CONFIRM_INVALID", "Confirmation link is invalid.", status_code=404)

        if sp.status == SAMPLE_PACK_PENDING:
            if now > sp.confirm_expires_at:
                sp.status = SAMPLE_PACK_EXPIRED
                sp.save(update_fields=["status", "updated_at"])
                pending_exc = MoyunBusinessException(
                    "CONFIRM_EXPIRED",
                    "Confirmation link has expired. Please request a new sample pack.",
                    status_code=410,
                )
            else:
                rel_path = f"sample_packs/{sp.id}/sample-pack.pdf"
                abs_path = resolve_private_path(rel_path)
                try:
                    render_sample_pack_pdf(sp.work, abs_path)
                except Exception:
                    sp.status = SAMPLE_PACK_UNAVAILABLE
                    sp.save(update_fields=["status", "updated_at"])
                    pending_exc = MoyunBusinessException(
                        "SAMPLE_PACK_UNAVAILABLE",
                        "Sample pack PDF could not be generated. Please request again.",
                        status_code=500,
                    )
                else:
                    dl_token = generate_opaque_token()
                    sp.status = SAMPLE_PACK_CONFIRMED
                    sp.confirmed_at = now
                    sp.download_token_hash = hmac_token_hash(dl_token)
                    sp.download_token_encrypted = encrypt_token(dl_token)
                    sp.download_expires_at = now + timedelta(days=settings.MOYUN_SAMPLE_PACK_TTL_DAYS)
                    sp.pdf_path = rel_path
                    sp.save(
                        update_fields=[
                            "status", "confirmed_at", "download_token_hash", "download_token_encrypted",
                            "download_expires_at", "pdf_path", "updated_at",
                        ]
                    )
                    result = {
                        "outcome": "confirmed",
                        "pack_name": sp.pack_name,
                        "scope": sp.pack_scope_en,
                        "download_url": f"{settings.MOYUN_WEB_URL}/sample-packs/download/{dl_token}/",
                        "download_expires_at": sp.download_expires_at.isoformat().replace("+00:00", "Z"),
                    }
        elif sp.status == SAMPLE_PACK_UNAVAILABLE:
            pending_exc = MoyunBusinessException(
                "SAMPLE_PACK_UNAVAILABLE",
                "Sample pack PDF could not be generated. Please request again.",
                status_code=410,
            )
        elif sp.confirmed_at is None:
            pending_exc = MoyunBusinessException(
                "CONFIRM_EXPIRED",
                "Confirmation link has expired. Please request a new sample pack.",
                status_code=410,
            )
        elif sp.download_expires_at and now > sp.download_expires_at:
            # Already confirmed path — never regenerate PDF or extend TTL (PRD FR-STATE-05)
            if sp.status != SAMPLE_PACK_EXPIRED:
                sp.status = SAMPLE_PACK_EXPIRED
                sp.save(update_fields=["status", "updated_at"])
            result = {
                "outcome": "ALREADY_CONFIRMED_EXPIRED",
                "pack_name": sp.pack_name,
                "scope": sp.pack_scope_en,
                "download_url": None,
                "download_expires_at": sp.download_expires_at.isoformat().replace("+00:00", "Z"),
            }
        elif sp.status == SAMPLE_PACK_CONFIRMED:
            if sp.pdf_path and sp.download_token_encrypted:
                abs_path = resolve_private_path(sp.pdf_path)
                if os.path.isfile(abs_path):
                    orig_dl_token = decrypt_token(sp.download_token_encrypted)
                    result = {
                        "outcome": "ALREADY_CONFIRMED_VALID",
                        "pack_name": sp.pack_name,
                        "scope": sp.pack_scope_en,
                        "download_url": f"{settings.MOYUN_WEB_URL}/sample-packs/download/{orig_dl_token}/",
                        "download_expires_at": sp.download_expires_at.isoformat().replace("+00:00", "Z") if sp.download_expires_at else None,
                    }
            if result is None:
                pending_exc = MoyunBusinessException(
                    "SAMPLE_PACK_UNAVAILABLE",
                    "Sample pack file is unavailable.",
                    status_code=410,
                )
        else:
            result = {
                "outcome": "ALREADY_CONFIRMED_EXPIRED",
                "pack_name": sp.pack_name,
                "scope": sp.pack_scope_en,
                "download_url": None,
                "download_expires_at": sp.download_expires_at.isoformat().replace("+00:00", "Z") if sp.download_expires_at else None,
            }

    if pending_exc is not None:
        raise pending_exc
    return result


def resolve_sample_pack_download(tenant, raw_download_token: str) -> tuple[str, str]:
    token_hash = hmac_token_hash(raw_download_token)
    sp = SamplePackRequest.objects.filter(tenant=tenant, download_token_hash=token_hash).first()
    if not sp:
        raise MoyunBusinessException("SAMPLE_PACK_UNAVAILABLE", "Sample pack link is invalid.", status_code=404)
    if sp.status != SAMPLE_PACK_CONFIRMED or not sp.download_expires_at or timezone.now() > sp.download_expires_at:
        raise MoyunBusinessException("SAMPLE_PACK_EXPIRED", "Sample pack download link has expired.", status_code=410)
    if not sp.pdf_path:
        raise MoyunBusinessException("SAMPLE_PACK_UNAVAILABLE", "Sample pack file is unavailable.", status_code=410)
    abs_path = resolve_private_path(sp.pdf_path)
    if not os.path.isfile(abs_path):
        raise MoyunBusinessException("SAMPLE_PACK_UNAVAILABLE", "Sample pack file is unavailable.", status_code=410)
    SamplePackRequest.objects.filter(id=sp.id).update(download_count=F("download_count") + 1)
    return sp.pdf_path, f"{sp.pack_name}.pdf"
