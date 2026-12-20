import uuid
from datetime import timedelta
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from moyun.authentication import MoyunMemberJWTAuthentication, issue_moyun_tokens, verify_moyun_refresh_token
from moyun.constants import DELETE_PROCESSING
from moyun.exceptions import MoyunBusinessException
from moyun.mixins import MoyunTenantMixin
from moyun.models import AccountDeletionRequest, MagicLoginToken, MoyunMemberProfile
from moyun.permissions import IsMoyunMember
from moyun.serializers.auth import MagicLinkRequestSerializer, MagicLinkVerifySerializer, RefreshSerializer
from moyun.services.crypto import generate_opaque_token, hmac_token_hash, validate_safe_next_path
from moyun.services.mailer import send_magic_link_email
from moyun.throttles import (
    MagicLinkEmailCooldownThrottle,
    MagicLinkEmailHourlyThrottle,
    MagicLinkIPThrottle,
    VerifyIPThrottle,
)
from users.models import Member


class MagicLinkRequestView(MoyunTenantMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [MagicLinkEmailCooldownThrottle, MagicLinkEmailHourlyThrottle, MagicLinkIPThrottle]

    def post(self, request):
        ser = MagicLinkRequestSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        email = ser.validated_data["email"].strip().lower()
        next_path = validate_safe_next_path(ser.validated_data.get("next"))
        raw_token = generate_opaque_token()
        now = timezone.now()
        with transaction.atomic():
            MagicLoginToken.objects.filter(
                tenant=self.moyun_tenant, email=email, used_at__isnull=True, invalidated_at__isnull=True
            ).update(invalidated_at=now)
            MagicLoginToken.objects.create(
                tenant=self.moyun_tenant,
                email=email,
                token_hash=hmac_token_hash(raw_token),
                next_path=next_path,
                expires_at=now + timedelta(seconds=settings.MOYUN_MAGIC_LINK_TTL_SECONDS),
                ip_address=(
                    (request.META.get("HTTP_X_FORWARDED_FOR") or "").split(",")[0].strip()
                    or request.META.get("REMOTE_ADDR", "")
                )[:64],
            )
            send_magic_link_email(email, raw_token, next_path)
        return Response({"sent": True, "expires_in": settings.MOYUN_MAGIC_LINK_TTL_SECONDS})


class MagicLinkVerifyView(MoyunTenantMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [VerifyIPThrottle]

    def post(self, request):
        ser = MagicLinkVerifySerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        token_hash = hmac_token_hash(ser.validated_data["token"])
        now = timezone.now()
        with transaction.atomic():
            tok = MagicLoginToken.objects.select_for_update().filter(tenant=self.moyun_tenant, token_hash=token_hash).first()
            if not tok or tok.invalidated_at is not None:
                raise MoyunBusinessException("TOKEN_INVALID", "Sign-in link is invalid.", status_code=400)
            if tok.used_at is not None:
                raise MoyunBusinessException("TOKEN_USED", "Sign-in link has already been used.", status_code=409)
            if now > tok.expires_at:
                raise MoyunBusinessException("TOKEN_EXPIRED", "Sign-in link has expired.", status_code=410)
            tok.used_at = now
            tok.save(update_fields=["used_at"])

            profile = (
                MoyunMemberProfile.objects.select_for_update()
                .select_related("member")
                .filter(tenant=self.moyun_tenant, active_email=tok.email)
                .first()
            )
            if profile:
                member = profile.member
            else:
                try:
                    with transaction.atomic():
                        member = Member(
                            tenant=self.moyun_tenant,
                            username=f"m_{uuid.uuid4().hex}",
                            email=tok.email,
                            is_active=True,
                            is_deleted=False,
                            status="active",
                        )
                        member.set_unusable_password()
                        member.save()
                        profile = MoyunMemberProfile.objects.create(
                            tenant=self.moyun_tenant,
                            member=member,
                            active_email=tok.email,
                        )
                except IntegrityError:
                    profile = (
                        MoyunMemberProfile.objects.select_for_update()
                        .select_related("member")
                        .get(tenant=self.moyun_tenant, active_email=tok.email)
                    )
                    member = profile.member
            tokens = issue_moyun_tokens(member, profile)
        return Response({
            **tokens,
            "user": {"id": member.id, "email": member.email},
            "preferences": {
                "default_script": profile.default_script,
                "default_annotation": profile.default_annotation,
            },
            "next": validate_safe_next_path(tok.next_path),
        })


class MoyunRefreshView(MoyunTenantMixin, APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        ser = RefreshSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        member, profile = verify_moyun_refresh_token(ser.validated_data["refresh_token"])
        tokens = issue_moyun_tokens(member, profile)
        return Response({
            "access_token": tokens["access_token"],
            "expires_in": tokens["expires_in"],
            "user": {"id": member.id, "email": member.email},
            "preferences": {
                "default_script": profile.default_script,
                "default_annotation": profile.default_annotation,
            },
        })


class MoyunSessionView(MoyunTenantMixin, APIView):
    authentication_classes = [MoyunMemberJWTAuthentication]
    permission_classes = [IsMoyunMember]

    def get(self, request):
        profile = MoyunMemberProfile.objects.get(tenant=self.moyun_tenant, member=request.user)
        deleting = AccountDeletionRequest.objects.filter(
            tenant=self.moyun_tenant, member=request.user, status=DELETE_PROCESSING
        ).exists()
        return Response({
            "user": {"id": request.user.id, "email": request.user.email},
            "email": request.user.email,
            "preferences": {
                "default_script": profile.default_script,
                "default_annotation": profile.default_annotation,
            },
            "deletion_active": deleting,
        })


class MoyunLogoutView(MoyunTenantMixin, APIView):
    authentication_classes = [MoyunMemberJWTAuthentication]
    permission_classes = [IsMoyunMember]

    def post(self, request):
        MoyunMemberProfile.objects.filter(tenant=self.moyun_tenant, member=request.user).update(
            token_version=F("token_version") + 1
        )
        return Response({"logged_out": True})
