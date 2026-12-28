from django.db.models import ProtectedError
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from common.authentication.api_auth import APIJWTAuthentication
from common.pagination import StandardResultsSetPagination
from common.viewsets import TenantModelViewSet
from moyun.exceptions import MoyunBusinessException
from moyun.mixins import MoyunTenantMixin
from moyun.permissions import IsMoyunAdmin


class AdminBaseViewSet(MoyunTenantMixin, TenantModelViewSet):
    """Standard TenantModelViewSet base for all MOYUN admin CRUD endpoints.

    Fixes SuperAdmin/TenantAdmin incompatibilities discovered in red-team review:
    - Locks tenant context strictly to the active MOYUN tenant (never falls back
      to Tenant.objects.first() or DEFAULT_TENANT_ID=1 on headerless SuperAdmin calls).
    - Never invokes TenantModelViewSet._effective_tenant_id_for_read().
    - Injects ``context["tenant"] = self.moyun_tenant`` for admin serializers.
    - Returns HTTP 200 ``{"deleted": True}`` on DELETE to preserve lipeaks_admin contract.
    - Converts Django ProtectedError into HTTP 409 CONFLICT.
    """

    is_moyun_admin_view = True
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunAdmin]
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        qs = super(TenantModelViewSet, self).get_queryset()
        return qs.filter(tenant=self.moyun_tenant)

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        ctx["tenant"] = self.moyun_tenant
        return ctx

    def _effective_tenant_id_for_write(self):
        return int(self.moyun_tenant.id)

    def _verify_tenant_ownership(self, obj):
        if hasattr(obj, "tenant") and obj.tenant_id != self.moyun_tenant.id:
            raise PermissionDenied("Cannot operate on objects outside the MOYUN tenant.")

    def destroy(self, request, *args, **kwargs):
        try:
            return self._perform_moyun_destroy(request, *args, **kwargs)
        except ProtectedError:
            raise MoyunBusinessException(
                "CONFLICT",
                "Cannot delete this item while dependent records exist.",
                status_code=409,
            )

    def _perform_moyun_destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        self.perform_destroy(instance)
        return Response({"deleted": True}, status=200)
