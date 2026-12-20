from urllib.parse import urlencode
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction


def _send_now(subject: str, body: str, recipient: str) -> None:
    send_mail(
        subject=subject,
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[recipient],
        fail_silently=False,
    )


def send_magic_link_email(email: str, raw_token: str, next_path: str = "/account/") -> None:
    query = urlencode({"token": raw_token, "next": next_path})
    url = f"{settings.MOYUN_WEB_URL}/auth/verify/?{query}"
    body = (
        f"Click the link below to open the confirmation page and sign in to MOYUN:\n\n{url}\n\n"
        f"This link expires in {settings.MOYUN_MAGIC_LINK_TTL_SECONDS // 60} minutes.\n"
        f"Need help? Reply to {settings.MOYUN_SUPPORT_EMAIL}."
    )
    transaction.on_commit(lambda: _send_now("Sign in to MOYUN", body, email))


def send_sample_pack_confirm_email(email: str, raw_token: str, pack_name: str) -> None:
    query = urlencode({"token": raw_token})
    url = f"{settings.MOYUN_WEB_URL}/sample-packs/confirm/?{query}"
    body = (
        f"Open the page below to confirm your sample pack request for \"{pack_name}\":\n\n{url}\n\n"
        f"The download link will be valid for {settings.MOYUN_SAMPLE_PACK_TTL_DAYS} days after confirmation."
    )
    transaction.on_commit(lambda: _send_now(f"Confirm your MOYUN sample pack: {pack_name}", body, email))


def send_deletion_confirm_email(email: str, raw_token: str) -> None:
    query = urlencode({"token": raw_token})
    url = f"{settings.MOYUN_WEB_URL}/privacy-request/confirm/?{query}"
    hours = max(1, settings.MOYUN_DELETE_GRACE_SECONDS // 3600)
    body = (
        f"Open the page below to confirm deletion of your MOYUN account data:\n\n{url}\n\n"
        f"No data is changed until you confirm on that page. After confirming, you can cancel during the grace window ({hours}h or configured period)."
    )
    transaction.on_commit(lambda: _send_now("Confirm MOYUN account data deletion", body, email))
