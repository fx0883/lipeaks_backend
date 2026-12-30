"""
Application header & context resolution utilities (X-Application-ID).

Rules:
- Extracts application_id from X-Application-ID header (and optionally query/body).
- Strictly verifies the Application belongs to the resolved tenant and is not soft-deleted.
- Never leaks whether an application_id exists under a different tenant.
"""
from __future__ import annotations

import logging
from typing import Optional

from django.http import HttpRequest
from rest_framework.exceptions import ValidationError

from common.exceptions import ErrorCodes, PointsException

logger = logging.getLogger(__name__)

APPLICATION_HEADER = "X-Application-ID"


class AppContextRequiredException(PointsException):
    status_code = 400
    business_code = ErrorCodes.APP_CONTEXT_REQUIRED
    error_code = "APP_CONTEXT_REQUIRED"
    default_detail = "缺少或非法的 X-Application-ID / application_id"


def _get_raw_app_header(request: HttpRequest) -> Optional[str]:
    if hasattr(request, "headers"):
        val = request.headers.get(APPLICATION_HEADER)
        if val is not None:
            return val
    return request.META.get("HTTP_" + APPLICATION_HEADER.replace("-", "_"))


def get_header_application_id(request: HttpRequest) -> Optional[int]:
    """Read and parse X-Application-ID header as positive int, or None if absent/invalid."""
    raw = _get_raw_app_header(request)
    if raw is None or str(raw).strip() == "":
        return None
    try:
        val = int(str(raw).strip())
        return val if val > 0 else None
    except (TypeError, ValueError):
        logger.warning("Invalid X-Application-ID header value: %r", raw)
        return None


def resolve_application(
    request: HttpRequest,
    tenant,
    required: bool = True,
    allow_body: bool = False,
    allow_query: bool = True,
):
    """
    Resolve an Application scoped strictly to `tenant`.

    Priority: X-Application-ID header > query params (application_id / application) > body (optional).
    """
    from applications.models import Application

    raw_id = get_header_application_id(request)

    if raw_id is None and _get_raw_app_header(request) not in (None, ""):
        raise AppContextRequiredException(detail="X-Application-ID 请求头格式非法")

    if raw_id is None and allow_query and hasattr(request, "query_params"):
        q_val = request.query_params.get("application_id") or request.query_params.get("application")
        if q_val not in (None, ""):
            try:
                raw_id = int(str(q_val).strip())
            except (TypeError, ValueError):
                raise AppContextRequiredException(detail="application_id 查询参数格式非法")

    if raw_id is None and allow_query and hasattr(request, "GET") and not hasattr(request, "query_params"):
        q_val = request.GET.get("application_id") or request.GET.get("application")
        if q_val not in (None, ""):
            try:
                raw_id = int(str(q_val).strip())
            except (TypeError, ValueError):
                raise AppContextRequiredException(detail="application_id 查询参数格式非法")

    if raw_id is None and allow_body and hasattr(request, "data"):
        try:
            if isinstance(request.data, dict):
                b_val = request.data.get("application_id")
                if b_val is None:
                    b_val = request.data.get("application")
                if b_val not in (None, ""):
                    raw_id = int(str(b_val).strip())
        except (TypeError, ValueError):
            raise AppContextRequiredException(detail="application_id 参数格式非法")

    if raw_id is None:
        if required:
            raise AppContextRequiredException(detail="请提供有效的应用标识 (X-Application-ID 或 application_id)")
        return None

    if raw_id <= 0:
        raise AppContextRequiredException(detail="application_id 必须为正整数")

    qs = Application.objects.filter(id=raw_id, is_deleted=False)
    if tenant is not None:
        qs = qs.filter(tenant=tenant)

    app = qs.select_related("tenant").first()
    if app is None:
        # Uniform error message — do not leak whether ID exists in another tenant.
        raise ValidationError({"application_id": "应用不存在或无权访问"})

    return app
