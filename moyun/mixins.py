from common.utils.tenant_context import set_current_tenant
from .services.tenant import get_moyun_tenant


class MoyunTenantMixin:
    def initial(self, request, *args, **kwargs):
        self.moyun_tenant = get_moyun_tenant()
        request.tenant = self.moyun_tenant
        set_current_tenant(self.moyun_tenant)
        super().initial(request, *args, **kwargs)


class MoyunBinaryResponseMixin:
    def perform_content_negotiation(self, request, force=False):
        renderer = self.renderer_classes[0]()
        return (renderer, renderer.media_type)
