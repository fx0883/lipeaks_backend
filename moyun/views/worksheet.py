import base64
import uuid
from datetime import date, datetime
from django.db.models import Q
from rest_framework.decorators import action
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from common.authentication.api_auth import APIJWTAuthentication
from common.viewsets import TenantModelViewSet
from moyun.constants import FILE_TYPE_CHOICES
from moyun.exceptions import MoyunBusinessException
from moyun.mixins import MoyunBinaryResponseMixin, MoyunTenantMixin
from moyun.models import WorksheetFile, WorksheetRecord, WorksheetUploadSession
from moyun.permissions import IsMoyunMemberTenant
from moyun.serializers.worksheet import (
    SessionCommitSerializer,
    SessionCreateSerializer,
    WorksheetFileSerializer,
    WorksheetRecordSerializer,
    WorksheetUploadSessionSerializer,
)
from moyun.services.storage import build_private_file_response
from moyun.services.worksheet_service import (
    abort_session,
    commit_session,
    create_or_get_session,
    delete_record,
    save_staged_file,
)


def _encode_cursor(rec: WorksheetRecord) -> str:
    raw = f"{rec.created_at.isoformat()}|{rec.id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID] | None:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        ts_str, uid = raw.split("|", 1)
        return datetime.fromisoformat(ts_str), uuid.UUID(uid)
    except Exception:
        return None


class _MemberWorksheetViewSet(MoyunTenantMixin, TenantModelViewSet):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]


class WorksheetUploadSessionViewSet(_MemberWorksheetViewSet):
    queryset = WorksheetUploadSession.objects.all()
    serializer_class = WorksheetUploadSessionSerializer
    lookup_url_kwarg = "session_id"
    http_method_names = ["get", "post", "delete", "head", "options"]

    def get_queryset(self):
        return WorksheetUploadSession.objects.filter(
            tenant=self.moyun_tenant, member=self.request.user
        )

    def create(self, request, *args, **kwargs):
        ser = SessionCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        sess = create_or_get_session(self.moyun_tenant, request.user, ser.validated_data)
        return Response(WorksheetUploadSessionSerializer(sess).data)

    def retrieve(self, request, session_id=None, *args, **kwargs):
        sess = self.get_queryset().filter(id=session_id).first()
        if not sess:
            raise MoyunBusinessException("SESSION_NOT_FOUND", "Upload session not found.", status_code=404)
        return Response(WorksheetUploadSessionSerializer(sess).data)

    def destroy(self, request, session_id=None, *args, **kwargs):
        abort_session(self.moyun_tenant, request.user, session_id)
        return Response({"aborted": True})

    @action(detail=True, methods=["post"], parser_classes=[MultiPartParser])
    def upload_file(self, request, session_id=None):
        f = request.FILES.get("file")
        if not f:
            raise MoyunBusinessException("FILE_REQUIRED", "Missing PDF file field 'file'.", status_code=400)
        file_type = request.POST.get("file_type", "worksheet")
        valid_types = {c[0] for c in FILE_TYPE_CHOICES}
        if file_type not in valid_types:
            raise MoyunBusinessException("INVALID_FILE_TYPE", "Invalid file_type.", status_code=400)
        raw_vol = request.POST.get("volume_number")
        vol_num = None
        if raw_vol not in (None, ""):
            try:
                vol_num = int(raw_vol)
            except (TypeError, ValueError):
                raise MoyunBusinessException("INVALID_PARAM", "volume_number must be a positive integer.", status_code=400)
            if vol_num <= 0:
                raise MoyunBusinessException("INVALID_PARAM", "volume_number must be a positive integer.", status_code=400)
        raw_sort = request.POST.get("sort_order", "0")
        try:
            sort_order = int(raw_sort) if raw_sort not in (None, "") else 0
        except (TypeError, ValueError):
            raise MoyunBusinessException("INVALID_PARAM", "sort_order must be a non-negative integer.", status_code=400)
        if sort_order < 0:
            raise MoyunBusinessException("INVALID_PARAM", "sort_order must be a non-negative integer.", status_code=400)
        wf = save_staged_file(
            self.moyun_tenant,
            request.user,
            session_id,
            f,
            {
                "file_type": file_type,
                "unit_code": request.POST.get("unit_code", ""),
                "volume_number": vol_num,
                "display_filename": request.POST.get("display_filename") or f.name,
                "sort_order": sort_order,
                "sha256": request.POST.get("sha256", ""),
            },
        )
        return Response(WorksheetFileSerializer(wf).data)

    @action(detail=False, methods=["post"])
    def commit(self, request):
        ser = SessionCommitSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        rec = commit_session(
            self.moyun_tenant,
            request.user,
            ser.validated_data["session_id"],
            idempotency_key=ser.validated_data.get("idempotency_key") or None,
        )
        return Response(WorksheetRecordSerializer(rec).data)


class WorksheetRecordViewSet(MoyunBinaryResponseMixin, _MemberWorksheetViewSet):
    queryset = WorksheetRecord.objects.prefetch_related("files")
    serializer_class = WorksheetRecordSerializer
    lookup_url_kwarg = "record_id"
    pagination_class = None
    http_method_names = ["get", "delete", "head", "options"]

    def get_queryset(self):
        return WorksheetRecord.objects.filter(
            tenant=self.moyun_tenant, member=self.request.user
        ).prefetch_related("files")

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset()
        q = (request.GET.get("q") or "").strip()
        if q:
            qs = qs.filter(title__icontains=q)
        layout = (request.GET.get("layout") or "").strip()
        if layout in ("letter", "a4", "ipad_4_3"):
            qs = qs.filter(layout=layout)
        date_from = request.GET.get("date_from")
        if date_from:
            try:
                parsed_from = date.fromisoformat(date_from)
            except ValueError:
                raise MoyunBusinessException("INVALID_PARAM", "Invalid date_from format (YYYY-MM-DD).", status_code=400)
            qs = qs.filter(created_at__date__gte=parsed_from)
        date_to = request.GET.get("date_to")
        if date_to:
            try:
                parsed_to = date.fromisoformat(date_to)
            except ValueError:
                raise MoyunBusinessException("INVALID_PARAM", "Invalid date_to format (YYYY-MM-DD).", status_code=400)
            qs = qs.filter(created_at__date__lte=parsed_to)
        cursor = request.GET.get("cursor")
        if cursor:
            decoded = _decode_cursor(cursor)
            if not decoded:
                raise MoyunBusinessException("INVALID_PARAM", "Invalid pagination cursor.", status_code=400)
            c_ts, c_id = decoded
            qs = qs.filter(Q(created_at__lt=c_ts) | (Q(created_at=c_ts) & Q(id__lt=c_id)))
        try:
            limit_raw = int(request.GET.get("limit", "20"))
        except (TypeError, ValueError):
            raise MoyunBusinessException("INVALID_PARAM", "limit must be an integer.", status_code=400)
        limit = min(max(limit_raw, 1), 50)
        rows = list(qs.order_by("-created_at", "-id")[: limit + 1])
        has_more = len(rows) > limit
        items = rows[:limit]
        return Response({
            "items": WorksheetRecordSerializer(items, many=True).data,
            "next_cursor": _encode_cursor(items[-1]) if has_more and items else None,
        })

    def retrieve(self, request, record_id=None, *args, **kwargs):
        rec = self.get_queryset().filter(id=record_id).first()
        if not rec:
            raise MoyunBusinessException("RECORD_NOT_FOUND", "Worksheet record not found.", status_code=404)
        return Response(WorksheetRecordSerializer(rec).data)

    def destroy(self, request, record_id=None, *args, **kwargs):
        delete_record(self.moyun_tenant, request.user, record_id)
        return Response({"deleted": True})

    @action(detail=True, methods=["get"])
    def download_file(self, request, record_id=None, file_id=None):
        # WorksheetFile has no direct tenant FK — always scope strictly via parent record.
        wf = WorksheetFile.objects.select_related("record").filter(
            id=file_id,
            record_id=record_id,
            record__tenant=self.moyun_tenant,
            record__member=request.user,
        ).first()
        if not wf:
            raise MoyunBusinessException("FILE_NOT_FOUND", "Worksheet file not found.", status_code=404)
        try:
            return build_private_file_response(wf.storage_path, wf.display_filename, wf.mime_type)
        except FileNotFoundError:
            raise MoyunBusinessException("FILE_NOT_FOUND", "Worksheet file is missing from storage.", status_code=404)
