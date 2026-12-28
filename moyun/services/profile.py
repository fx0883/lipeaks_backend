from django.db import IntegrityError, transaction
from moyun.exceptions import MoyunBusinessException
from moyun.models import MoyunMemberProfile


def get_or_create_moyun_profile(
    tenant,
    member,
    *,
    for_update: bool = False,
) -> MoyunMemberProfile:
    """Safely fetch or lazily initialize a MOYUN member profile.

    Handles concurrent first-access races and turns cross-member active_email
    unique-constraint collisions into an explicit 409 business error instead of
    a 500 DoesNotExist crash.
    """
    qs = MoyunMemberProfile.objects.select_for_update() if for_update else MoyunMemberProfile.objects
    profile = qs.filter(tenant=tenant, member=member).first()
    if profile is not None:
        return profile

    normalized_email = (getattr(member, "email", "") or "").strip().lower() or None
    try:
        with transaction.atomic():
            profile = MoyunMemberProfile.objects.create(
                tenant=tenant,
                member=member,
                active_email=normalized_email,
            )
    except IntegrityError:
        profile = qs.filter(tenant=tenant, member=member).first()
        if profile is None:
            raise MoyunBusinessException(
                error_code="EMAIL_CONFLICT",
                detail="An account profile with this email already exists in this tenant.",
                status_code=409,
            )
        return profile

    if for_update:
        return qs.get(pk=profile.pk)
    return profile
