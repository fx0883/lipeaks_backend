from django.conf import settings
from django.core.cache import cache
from tenants.models import Tenant
from moyun.exceptions import MoyunBusinessException

CACHE_KEY = "moyun:tenant:active"


def get_moyun_tenant() -> Tenant:
    code = getattr(settings, "MOYUN_TENANT_CODE", "moyun")
    cached_id = cache.get(CACHE_KEY)
    if cached_id:
        tenant = Tenant.objects.filter(id=cached_id, code=code, status="active", is_deleted=False).first()
        if tenant:
            return tenant
    tenant = Tenant.objects.filter(code=code, status="active", is_deleted=False).first()
    if not tenant:
        raise MoyunBusinessException(
            error_code="TENANT_NOT_INITIALIZED",
            detail="MOYUN tenant is not initialized. Run manage.py init_moyun.",
            status_code=500,
        )
    cache.set(CACHE_KEY, tenant.id, timeout=300)
    return tenant


def invalidate_moyun_tenant_cache() -> None:
    cache.delete(CACHE_KEY)
