"""
Tenant-scoped Member resolution and auto-registration for Google Sign-In.
Zero database schema migrations required.
"""
import hashlib
import logging
from django.db import IntegrityError, transaction
from django.utils import timezone

from users.models import Member
from users.services.google_auth import GoogleAuthError
from users.utils import resolve_registration_nickname, resolve_registration_username

logger = logging.getLogger(__name__)


def _validate_existing_member(member: Member) -> None:
    if not member.is_active or member.status != "active" or member.is_deleted:
        raise GoogleAuthError(
            "ACCOUNT_DISABLED",
            "Account is disabled or not permitted to sign in.",
            status_code=403,
        )
    if member.parent_id is not None:
        raise GoogleAuthError(
            "ACCOUNT_DISABLED",
            "Sub-accounts are not allowed to sign in.",
            status_code=403,
        )


def _derive_unique_google_username(tenant, sub: str, email: str) -> str:
    candidate, _ = resolve_registration_username(None, email)
    if not Member.objects.filter(
        tenant=tenant, username__iexact=candidate, is_deleted=False
    ).exists():
        return candidate
    digest = hashlib.sha256(f"{sub}:{email}".encode("utf-8")).hexdigest()[:16]
    return f"g_{digest}"


def authenticate_or_create_google_member(
    tenant,
    identity: dict[str, str],
    client_ip: str | None = None,
) -> tuple[Member, bool]:
    """
    Find an existing active Member in `tenant` matching the verified Google email,
    or auto-create one with an unusable password and email-derived username.
    Returns (member, is_new_user).
    """
    email = identity["email"]
    with transaction.atomic():
        qs = Member.objects.select_related("tenant").filter(
            tenant=tenant, email__iexact=email, is_deleted=False
        )
        if qs.count() > 1:
            logger.critical(
                f"Duplicate active Member records for tenant_id={tenant.id} during Google sign-in"
            )
            raise GoogleAuthError(
                "ACCOUNT_CONFLICT",
                "Multiple accounts matched this email.",
                status_code=409,
            )

        member = qs.first()
        if member is not None:
            _validate_existing_member(member)
            # Prevent Pre-Account Takeover against unverified password-registered accounts
            # (zero-migration defense: Google-created members always have unusable password).
            if member.has_usable_password():
                raise GoogleAuthError(
                    "ACCOUNT_LINK_REQUIRED",
                    "An account with this email already exists. Please sign in with your password.",
                    status_code=409,
                )
            created = False
        else:
            username = _derive_unique_google_username(tenant, identity["sub"], email)
            nick_name = resolve_registration_nickname(
                identity.get("name"),
                existing_checker=lambda n: Member.objects.filter(
                    tenant=tenant, nick_name=n, is_deleted=False
                ).exists(),
            )
            try:
                with transaction.atomic():
                    member = Member(
                        username=username,
                        email=email,
                        nick_name=nick_name,
                        avatar=identity.get("picture") or "",
                        tenant=tenant,
                        status="active",
                        is_active=True,
                    )
                    member.set_unusable_password()
                    member.save()
                    created = True
            except IntegrityError:
                member = Member.objects.select_related("tenant").filter(
                    tenant=tenant, email__iexact=email, is_deleted=False
                ).first()
                if member is None:
                    raise GoogleAuthError(
                        "ACCOUNT_CONFLICT",
                        "Account conflict while completing Google sign-in.",
                        status_code=409,
                    )
                _validate_existing_member(member)
                created = False

        member.last_login = timezone.now()
        member.last_login_ip = client_ip
        member.save(update_fields=["last_login", "last_login_ip"])
        return member, created
