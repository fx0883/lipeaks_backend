from django.conf import settings
from rest_framework.exceptions import PermissionDenied
from common.utils.tenant_context import set_current_tenant
from common.utils.tenant_header import get_header_tenant_id
from tenants.models import Tenant
from .exceptions import MoyunBusinessException
from .services.tenant import get_moyun_tenant


def _resolve_active_tenant_by_id(tenant_id) -> Tenant | None:
    try:
        tid = int(tenant_id)
    except (TypeError, ValueError):
        return None
    return Tenant.objects.filter(id=tid, status="active", is_deleted=False).first()


class MoyunTenantMixin:
    """Binds MOYUN tenant context according to endpoint trust mode.

    - ``bind_fixed_moyun_tenant = True``: For TENANT_PUBLIC_API_PATHS token
      callbacks (sample-pack confirm/download, deletion confirm). Ignores any
      external X-Tenant-ID or ?tenant_id= and always binds the active MOYUN tenant.
    - ``is_moyun_admin_view = True``: For ``lipeaks_admin`` compatibility. Allows
      SuperAdmin requests with no X-Tenant-ID (locks to MOYUN tenant instead of
      middleware fallback first_tenant / tenant 1) and rejects mismatched explicit
      X-Tenant-ID headers.
    - Default (public & member views): Enforces X-Tenant-ID header (no
      query-param-only bypass) and verifies the tenant is active and has
      ``code == settings.MOYUN_TENANT_CODE``.
    """

    bind_fixed_moyun_tenant: bool = False
    is_moyun_admin_view: bool = False

    def _bind_tenant(self, request, tenant: Tenant) -> None:
        self.moyun_tenant = tenant
        request.tenant = tenant
        request.tenant_id = str(tenant.id)
        set_current_tenant(tenant)

    def _enforce_tenant(self, request) -> None:
        if self.bind_fixed_moyun_tenant:
            self._bind_tenant(request, get_moyun_tenant())
            return

        header_tid = get_header_tenant_id(request)
        if self.is_moyun_admin_view:
            moyun_tenant = get_moyun_tenant()
            if header_tid is not None and int(header_tid) != int(moyun_tenant.id):
                raise PermissionDenied("X-Tenant-ID does not match the MOYUN tenant.")
            self._bind_tenant(request, moyun_tenant)
            return

        # Standard public / member endpoints: require X-Tenant-ID header
        # (never allow ?tenant_id= query param bypass).
        if header_tid is None:
            raise MoyunBusinessException(
                error_code="TENANT_ID_REQUIRED",
                detail="Missing X-Tenant-ID header for MOYUN API.",
                status_code=400,
                business_code=4001,
            )
        tenant = _resolve_active_tenant_by_id(header_tid)
        if not tenant or tenant.code != settings.MOYUN_TENANT_CODE:
            raise MoyunBusinessException(
                error_code="TENANT_ACCESS_DENIED",
                detail="Invalid or inactive MOYUN tenant.",
                status_code=403,
                business_code=4003,
            )
        self._bind_tenant(request, tenant)

    def initial(self, request, *args, **kwargs):
        self._enforce_tenant(request)
        super().initial(request, *args, **kwargs)


class MoyunBinaryResponseMixin:
    def perform_content_negotiation(self, request, force=False):
        renderer = self.renderer_classes[0]()
        return (renderer, renderer.media_type)
