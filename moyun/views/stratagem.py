from __future__ import annotations

import logging
import mimetypes
import os
import re
import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import FileResponse
from django.shortcuts import redirect
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from common.authentication.api_auth import APIJWTAuthentication
from common.viewsets import TenantModelViewSet
from moyun.constants import (
    CONTENT_STATUS_DRAFT,
    CONTENT_STATUS_PUBLISHED,
    CONTENT_STATUS_UNPUBLISHED,
    PDF_VARIANTS,
    STRATAGEM_ALLOWED_AUDIO_MIMES,
    STRATAGEM_PROGRESS_SYNC_MAX_ITEMS,
)
from moyun.exceptions import MoyunBusinessException
from moyun.mixins import MoyunBinaryResponseMixin, MoyunTenantMixin
from moyun.models import Stratagem, StratagemProgress
from moyun.permissions import IsMoyunMemberTenant, MoyunPublicReadPermission
from moyun.serializers.public import _media_url
from moyun.serializers.stratagem import (
    AdminStratagemSerializer,
    StratagemDetailSerializer,
    StratagemListSerializer,
    StratagemProgressSerializer,
)
from moyun.services.worksheet_service import lock_profile_and_assert_not_deleting
from moyun.services.revalidate import schedule_revalidate
from moyun.services.storage import (
    demote_stratagem_media_to_staging,
    promote_stratagem_media_to_public,
    remove_dir_safe,
    resolve_private_path,
    resolve_public_path,
    verify_pdf_magic,
)
from moyun.services.stratagem_pdf import render_stratagem_pdf
from moyun.services.stratagem_validator import validate_stratagem_for_publish
from moyun.services.tts_service import (
    STRATAGEM_COMMENTARY_CHAPTER_KEYS,
    generate_stratagem_commentary_tts,
    generate_stratagem_tts,
    generate_stratagem_vocab_tts,
)
from moyun.views.admin import _AdminView
from moyun.views.admin_base import AdminBaseViewSet

logger = logging.getLogger(__name__)

_LOCKED_PUBLISHED_STRATAGEM_FIELDS = frozenset({
    "slug", "set_index", "stratagem_number",
    "maxim_lines_json", "commentary_lines_json",
    "pronunciation_dict_json", "game_engine_id", "game_config_json",
})
_PDF_VARIANT_ATTR = {
    "hans-letter": "pdf_hans_letter_path",
    "hans-a4": "pdf_hans_a4_path",
    "hant-letter": "pdf_hant_letter_path",
    "hant-a4": "pdf_hant_a4_path",
}
_ADMIN_AUDIO_PREVIEW_ATTR = {
    "audio-normal": "audio_normal_path",
    "audio-slow": "audio_slow_path",
    "audio-normal-opus": "audio_normal_opus_path",
    "audio-slow-opus": "audio_slow_opus_path",
}
_HASH12_RE = re.compile(r"^[0-9a-f]{12}$")


class StratagemProgressThrottle(UserRateThrottle):
    rate = "60/min"


# ---------------------------------------------------------------------------
# Public endpoints
# ---------------------------------------------------------------------------
class StratagemPublicViewSet(MoyunTenantMixin, TenantModelViewSet):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [MoyunPublicReadPermission]
    pagination_class = None
    http_method_names = ["get", "head", "options"]
    queryset = Stratagem.objects.all()

    def get_queryset(self):
        return self.queryset.filter(tenant=self.moyun_tenant)

    def list(self, request, *args, **kwargs):
        qs = (
            self.get_queryset()
            .filter(status=CONTENT_STATUS_PUBLISHED)
            .defer(
                "commentary_lines_json", "commentary_scripts_json", "historical_cases_json",
                "reframing_json", "quiz_json", "game_config_json", "audio_alignment_json",
            )
            .order_by("set_index", "stratagem_number")
        )
        set_param = request.GET.get("set", "").strip()
        if set_param.isdigit():
            qs = qs.filter(set_index=int(set_param))
        tier_param = request.GET.get("tier", "").strip()
        if tier_param.isdigit():
            qs = qs.filter(difficulty_tier=int(tier_param))
        ethics = request.GET.get("ethics_tier", "").strip()
        if ethics:
            qs = qs.filter(ethics_tier=ethics)
        age = request.GET.get("age_grade", "").strip()
        if age:
            qs = qs.filter(age_grade=age)
        engine = request.GET.get("engine", "").strip()
        if engine:
            qs = qs.filter(game_engine_id=engine)
        q = request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(title_hans__icontains=q)
                | Q(title_hant__icontains=q)
                | Q(title_pinyin__icontains=q)
                | Q(literal_en__icontains=q)
                | Q(idiomatic_en__icontains=q)
                | Q(maxim_preview_hans__icontains=q)
                | Q(maxim_preview_hant__icontains=q)
            )
        return Response({"results": StratagemListSerializer(qs, many=True).data})

    def retrieve(self, request, slug=None, *args, **kwargs):
        obj = self.get_queryset().filter(slug=slug).first()
        if not obj or obj.status == CONTENT_STATUS_DRAFT:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
        if obj.status == CONTENT_STATUS_UNPUBLISHED:
            raise MoyunBusinessException(
                "CONTENT_UNPUBLISHED",
                obj.unpublish_reason or "This stratagem is temporarily unavailable.",
                status_code=410,
                extra={
                    "unpublish_reason": obj.unpublish_reason,
                    "alternatives": [{"title": "All Stratagems", "href": "/stratagems/"}],
                },
            )
        return Response(StratagemDetailSerializer(obj).data)

    def pdf(self, request, slug=None, variant=None, *args, **kwargs):
        if variant not in PDF_VARIANTS:
            raise MoyunBusinessException("INVALID_PDF_VARIANT", f"Invalid variant '{variant}'.", status_code=400)
        obj = self.get_queryset().filter(slug=slug).first()
        if not obj or obj.status == CONTENT_STATUS_DRAFT:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
        if obj.status == CONTENT_STATUS_UNPUBLISHED:
            raise MoyunBusinessException("CONTENT_UNPUBLISHED", "This stratagem has been unpublished.", status_code=410)
        rel = getattr(obj, _PDF_VARIANT_ATTR[variant], "") or ""
        if not rel or rel.startswith("admin_staging/"):
            raise MoyunBusinessException("PDF_NOT_READY", "This PDF variant is not yet available.", status_code=404)
        url = _media_url(rel)
        if not url:
            raise MoyunBusinessException("PDF_NOT_READY", "This PDF variant is not yet available.", status_code=404)
        return redirect(url, permanent=False)


class StratagemSitemapEntriesView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [MoyunPublicReadPermission]

    def get(self, request):
        rows = list(
            Stratagem.objects.filter(tenant=self.moyun_tenant, status=CONTENT_STATUS_PUBLISHED)
            .order_by("set_index", "stratagem_number")
            .values("slug", "updated_at", "published_at")
        )
        return Response({"entries": rows})


# ---------------------------------------------------------------------------
# Member progress & server-side Growth event emitter
# ---------------------------------------------------------------------------
def _clean_steps(raw) -> list[int]:
    if not isinstance(raw, list):
        return []
    return sorted({s for s in raw if isinstance(s, int) and not isinstance(s, bool) and 1 <= s <= 5})


def _build_progress_summary(tenant, member) -> dict:
    qs = StratagemProgress.objects.select_related("stratagem").filter(tenant=tenant, member=member)
    studied_count = 0
    cleared_count = 0
    total_seals = 0
    set_done: dict[int, int] = {}
    for sp in qs:
        if sp.study_completed_at:
            studied_count += 1
            set_done[sp.stratagem.set_index] = set_done.get(sp.stratagem.set_index, 0) + 1
        if sp.game_cleared_at:
            cleared_count += 1
        total_seals += int(sp.game_best_seals or 0)
    completed_sets = sorted(idx for idx, cnt in set_done.items() if cnt == 6)
    return {
        "studied_count": studied_count,
        "cleared_count": cleared_count,
        "total_seals": total_seals,
        "completed_sets": completed_sets,
    }


def _emit_stratagem_growth_events(tenant, member, events: list[dict]) -> None:
    if not events:
        return
    try:
        from applications.models import Application
        from points.services.growth_event_service import GrowthEventService

        app = Application.original_objects.filter(
            tenant=tenant, code=settings.MOYUN_APP_CODE, is_deleted=False
        ).first()
        if not app:
            return
        for ev in events:
            GrowthEventService.emit(
                tenant=tenant,
                application=app,
                member=member,
                event_type=ev["event_type"],
                target_type=ev["target_type"],
                target_id=ev["target_id"],
                idempotency_key=ev["idempotency_key"],
                payload=ev["payload"],
            )
    except Exception as exc:
        logger.warning("Server-side stratagem growth emit failed (non-blocking): %s", exc)


def _merge_single_progress(tenant, member, stratagem: Stratagem, data: dict, *, is_sync: bool = False) -> tuple[StratagemProgress, list[dict]]:
    now = timezone.now()
    try:
        sp, _created = StratagemProgress.objects.select_for_update().get_or_create(
            tenant=tenant, member=member, stratagem=stratagem
        )
    except IntegrityError:
        sp = StratagemProgress.objects.select_for_update().get(
            tenant=tenant, member=member, stratagem=stratagem
        )

    incoming_steps = _clean_steps(data.get("completed_steps"))
    merged_steps = sorted(set(_clean_steps(sp.completed_steps_json)) | set(incoming_steps))
    sp.completed_steps_json = merged_steps

    raw_step = data.get("current_step")
    if isinstance(raw_step, int) and not isinstance(raw_step, bool) and 1 <= raw_step <= 5:
        sp.current_step = max(sp.current_step, raw_step) if is_sync else raw_step

    raw_score = data.get("best_quiz_score")
    if isinstance(raw_score, int) and not isinstance(raw_score, bool):
        sp.best_quiz_score = max(sp.best_quiz_score, max(0, min(100, raw_score)))

    raw_seals = data.get("game_best_seals")
    if isinstance(raw_seals, int) and not isinstance(raw_seals, bool):
        sp.game_best_seals = max(sp.game_best_seals, max(0, min(3, raw_seals)))

    raw_moves = data.get("game_best_moves")
    if isinstance(raw_moves, int) and not isinstance(raw_moves, bool) and raw_moves >= 1:
        sp.game_best_moves = raw_moves if sp.game_best_moves is None else min(sp.game_best_moves, raw_moves)

    sub_id = str(data.get("client_submission_id") or "").strip()[:64]
    raw_attempts = data.get("game_attempts")
    is_dup_sub = bool(sub_id and sub_id == sp.last_submission_id)
    if not is_dup_sub:
        if isinstance(raw_attempts, int) and not isinstance(raw_attempts, bool) and raw_attempts >= 0:
            sp.game_attempts = min(10000, max(sp.game_attempts, raw_attempts) if is_sync else sp.game_attempts + (1 if raw_attempts > sp.game_attempts else 0))
        elif raw_seals is not None and not is_sync:
            sp.game_attempts = min(10000, sp.game_attempts + 1)
        if sub_id:
            sp.last_submission_id = sub_id

    growth_events: list[dict] = []
    # Strict completion gate: steps == [1..5] AND best_quiz_score >= 80 (server timestamp only!)
    if not sp.study_completed_at and merged_steps == [1, 2, 3, 4, 5] and sp.best_quiz_score >= 80:
        sp.study_completed_at = now
        growth_events.append({
            "event_type": "stratagem_studied",
            "target_type": "stratagem",
            "target_id": stratagem.slug,
            "idempotency_key": f"stratagem:study:{stratagem.slug}",
            "payload": {
                "set_index": stratagem.set_index,
                "stratagem_number": stratagem.stratagem_number,
                "best_quiz_score": sp.best_quiz_score,
            },
        })

    if not sp.game_cleared_at and sp.game_best_seals >= 1:
        sp.game_cleared_at = now
        growth_events.append({
            "event_type": "stratagem_game_cleared",
            "target_type": "stratagem_game",
            "target_id": stratagem.slug,
            "idempotency_key": f"stratagem:game:{stratagem.slug}",
            "payload": {
                "set_index": stratagem.set_index,
                "stratagem_number": stratagem.stratagem_number,
                "game_engine_id": stratagem.game_engine_id,
                "seals": sp.game_best_seals,
                "moves": sp.game_best_moves,
            },
        })

    sp.save()

    # Wave 1A guard: emit stratagem_set_mastered ONLY when ALL 6 stratagems in set are published & mastered
    if growth_events:
        pub_in_set = Stratagem.objects.filter(
            tenant=tenant, set_index=stratagem.set_index, status=CONTENT_STATUS_PUBLISHED
        ).count()
        if pub_in_set == 6:
            mastered_rows = list(
                StratagemProgress.objects.filter(
                    tenant=tenant,
                    member=member,
                    stratagem__set_index=stratagem.set_index,
                    stratagem__status=CONTENT_STATUS_PUBLISHED,
                    study_completed_at__isnull=False,
                )
            )
            if len(mastered_rows) == 6:
                growth_events.append({
                    "event_type": "stratagem_set_mastered",
                    "target_type": "stratagem_set",
                    "target_id": f"set-{stratagem.set_index}",
                    "idempotency_key": f"stratagem:set:{stratagem.set_index}",
                    "payload": {
                        "set_index": stratagem.set_index,
                        "total_seals": sum(int(r.game_best_seals or 0) for r in mastered_rows),
                    },
                })
    return sp, growth_events


class StratagemProgressListView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]
    throttle_classes = [StratagemProgressThrottle]

    def get(self, request):
        qs = (
            StratagemProgress.objects.select_related("stratagem")
            .filter(tenant=self.moyun_tenant, member=request.user)
            .order_by("stratagem__set_index", "stratagem__stratagem_number")
        )
        return Response({
            "results": StratagemProgressSerializer(qs, many=True).data,
            "summary": _build_progress_summary(self.moyun_tenant, request.user),
        })


class StratagemProgressUpsertView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]
    throttle_classes = [StratagemProgressThrottle]

    def put(self, request, slug: str):
        stratagem = Stratagem.objects.filter(
            tenant=self.moyun_tenant, slug=slug, status=CONTENT_STATUS_PUBLISHED
        ).first()
        if not stratagem:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Published stratagem not found.", status_code=404)
        with transaction.atomic():
            lock_profile_and_assert_not_deleting(self.moyun_tenant, request.user)
            sp, events = _merge_single_progress(self.moyun_tenant, request.user, stratagem, request.data or {}, is_sync=False)
            if events:
                transaction.on_commit(lambda evs=list(events): _emit_stratagem_growth_events(self.moyun_tenant, request.user, evs))
        return Response({
            "record": StratagemProgressSerializer(sp).data,
            "newly_studied": any(e["event_type"] == "stratagem_studied" for e in events),
            "newly_cleared": any(e["event_type"] == "stratagem_game_cleared" for e in events),
            "summary": _build_progress_summary(self.moyun_tenant, request.user),
        })


class StratagemProgressSyncView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [IsMoyunMemberTenant]
    throttle_classes = [StratagemProgressThrottle]

    def post(self, request):
        items = (request.data or {}).get("items")
        if not isinstance(items, list):
            raise MoyunBusinessException("INVALID_PAYLOAD", "items must be a list.", status_code=400)
        if len(items) > STRATAGEM_PROGRESS_SYNC_MAX_ITEMS:
            raise MoyunBusinessException(
                "SYNC_LIMIT_EXCEEDED",
                f"At most {STRATAGEM_PROGRESS_SYNC_MAX_ITEMS} items can be synced at once.",
                status_code=400,
            )
        merged = 0
        skipped = 0
        all_events: list[dict] = []
        with transaction.atomic():
            lock_profile_and_assert_not_deleting(self.moyun_tenant, request.user)
            strat_map = {
                s.slug: s
                for s in Stratagem.objects.filter(
                    tenant=self.moyun_tenant, status=CONTENT_STATUS_PUBLISHED
                )
            }
            for item in items:
                if not isinstance(item, dict):
                    skipped += 1
                    continue
                slug = str(item.get("slug") or "").strip()
                strat = strat_map.get(slug)
                if not strat:
                    skipped += 1
                    continue
                _sp, evs = _merge_single_progress(self.moyun_tenant, request.user, strat, item, is_sync=True)
                all_events.extend(evs)
                merged += 1
            if all_events:
                dedup = list({e["idempotency_key"]: e for e in all_events}.values())
                transaction.on_commit(lambda evs=dedup: _emit_stratagem_growth_events(self.moyun_tenant, request.user, evs))
        qs = (
            StratagemProgress.objects.select_related("stratagem")
            .filter(tenant=self.moyun_tenant, member=request.user)
            .order_by("stratagem__set_index", "stratagem__stratagem_number")
        )
        return Response({
            "merged": merged,
            "skipped": skipped,
            "records": StratagemProgressSerializer(qs, many=True).data,
            "summary": _build_progress_summary(self.moyun_tenant, request.user),
        })


# ---------------------------------------------------------------------------
# Admin endpoints
# ---------------------------------------------------------------------------
class AdminStratagemListCreateView(_AdminView):
    def get(self, request):
        qs = Stratagem.objects.filter(tenant=self.moyun_tenant).order_by("set_index", "stratagem_number")
        set_p = request.GET.get("set", "").strip()
        if set_p.isdigit():
            qs = qs.filter(set_index=int(set_p))
        status_p = request.GET.get("status", "").strip()
        if status_p:
            qs = qs.filter(status=status_p)
        engine_p = request.GET.get("engine", "").strip()
        if engine_p:
            qs = qs.filter(game_engine_id=engine_p)
        q = request.GET.get("q", "").strip()
        if q:
            qs = qs.filter(Q(title_hans__icontains=q) | Q(title_hant__icontains=q) | Q(slug__icontains=q))
        return Response({"results": AdminStratagemSerializer(qs, many=True).data})

    def post(self, request):
        ser = AdminStratagemSerializer(data=request.data, context={"tenant": self.moyun_tenant})
        ser.is_valid(raise_exception=True)
        try:
            obj = ser.save(tenant=self.moyun_tenant)
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "Slug or stratagem number already exists.", status_code=409)
        return Response(AdminStratagemSerializer(obj).data, status=201)


class AdminStratagemDetailView(_AdminView):
    def get(self, request, pk):
        obj = Stratagem.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
        return Response(AdminStratagemSerializer(obj).data)

    def patch(self, request, pk):
        try:
            with transaction.atomic():
                obj = Stratagem.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
                if not obj:
                    raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
                ser = AdminStratagemSerializer(obj, data=request.data, partial=True, context={"tenant": self.moyun_tenant})
                ser.is_valid(raise_exception=True)
                if obj.status == CONTENT_STATUS_PUBLISHED:
                    changed_locked = [
                        f for f in _LOCKED_PUBLISHED_STRATAGEM_FIELDS
                        if f in ser.validated_data and ser.validated_data[f] != getattr(obj, f)
                    ]
                    if changed_locked:
                        raise MoyunBusinessException(
                            "STRATAGEM_PUBLISHED_LOCKED",
                            f"Unpublish before editing locked fields: {', '.join(sorted(changed_locked))}.",
                            status_code=409,
                            extra={"locked_fields": sorted(changed_locked)},
                        )
                obj = ser.save()
                if obj.status == CONTENT_STATUS_PUBLISHED:
                    errors = validate_stratagem_for_publish(obj)
                    if errors:
                        raise MoyunBusinessException("PUBLISH_VALIDATION_FAILED", "; ".join(errors), status_code=400, extra={"errors": errors})
                    schedule_revalidate(["moyun:stratagems", f"moyun:stratagem:{obj.slug}"])
        except IntegrityError:
            raise MoyunBusinessException("CONFLICT", "Slug or stratagem number already exists.", status_code=409)
        return Response(AdminStratagemSerializer(obj).data)

    def delete(self, request, pk):
        obj = Stratagem.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
        if obj.status != CONTENT_STATUS_DRAFT:
            raise MoyunBusinessException("ONLY_DRAFT_DELETABLE", "Unpublish before deleting.", status_code=409)
        staging_dir = resolve_private_path(f"admin_staging/stratagems/{obj.id}")
        with transaction.atomic():
            obj.delete()
            transaction.on_commit(lambda d=staging_dir: remove_dir_safe(d))
        return Response({"deleted": True})


class AdminStratagemViewSet(AdminBaseViewSet):
    queryset = Stratagem.objects.all()
    serializer_class = AdminStratagemSerializer
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def list(self, request, *args, **kwargs):
        return AdminStratagemListCreateView.as_view()(request._request)

    def create(self, request, *args, **kwargs):
        return AdminStratagemListCreateView.as_view()(request._request)

    def retrieve(self, request, pk=None, *args, **kwargs):
        return AdminStratagemDetailView.as_view()(request._request, pk=pk)

    def partial_update(self, request, pk=None, *args, **kwargs):
        # Explicitly delegate to locked patch() view (select_for_update + 409 diff lock)
        return AdminStratagemDetailView.as_view()(request._request, pk=pk)

    def _perform_moyun_destroy(self, request, pk=None, *args, **kwargs):
        return AdminStratagemDetailView.as_view()(request._request, pk=pk)


class AdminStratagemValidateView(_AdminView):
    def post(self, request, pk):
        obj = Stratagem.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
        errors = validate_stratagem_for_publish(obj)
        return Response({"valid": not errors, "errors": errors})


class AdminStratagemPublishView(_AdminView):
    def post(self, request, pk):
        with transaction.atomic():
            obj = Stratagem.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
            if not obj:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
            errors = validate_stratagem_for_publish(obj)
            if errors:
                raise MoyunBusinessException("PUBLISH_VALIDATION_FAILED", "; ".join(errors), status_code=400, extra={"errors": errors})
            obj.status = CONTENT_STATUS_PUBLISHED
            obj.unpublish_reason = ""
            obj.published_at = obj.published_at or timezone.now()
            obj.save(update_fields=["status", "unpublish_reason", "published_at", "updated_at"])
            promote_stratagem_media_to_public(obj)
            schedule_revalidate(["moyun:stratagems", f"moyun:stratagem:{obj.slug}", "moyun:status"])
        return Response(AdminStratagemSerializer(obj).data)


class AdminStratagemUnpublishView(_AdminView):
    def post(self, request, pk):
        reason = (request.data.get("reason") or "").strip()
        if not reason:
            raise MoyunBusinessException("REASON_REQUIRED", "Unpublish reason is required.", status_code=400)
        with transaction.atomic():
            obj = Stratagem.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
            if not obj:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
            obj.status = CONTENT_STATUS_UNPUBLISHED
            obj.unpublish_reason = reason
            obj.save(update_fields=["status", "unpublish_reason", "updated_at"])
            demote_stratagem_media_to_staging(obj)
            schedule_revalidate(["moyun:stratagems", f"moyun:stratagem:{obj.slug}", "moyun:status"])
        return Response(AdminStratagemSerializer(obj).data)


class AdminStratagemUploadMediaView(_AdminView):
    def post(self, request, pk):
        kind = (request.data.get("kind") or "").strip()
        f = request.FILES.get("file")
        if not f:
            raise MoyunBusinessException("FILE_REQUIRED", "File is required.", status_code=400)
        with transaction.atomic():
            obj = Stratagem.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
            if not obj:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
            if kind in _PDF_VARIANT_ATTR:
                if not verify_pdf_magic(f):
                    raise MoyunBusinessException("INVALID_PDF", "Uploaded file failed %PDF- magic check.", status_code=400)
                rel = f"admin_staging/stratagems/{obj.id}/pdf-{kind}.pdf"
                attr = _PDF_VARIANT_ATTR[kind]
            elif kind in _ADMIN_AUDIO_PREVIEW_ATTR:
                ctype = (f.content_type or "").split(";")[0].strip().lower()
                if ctype not in STRATAGEM_ALLOWED_AUDIO_MIMES:
                    raise MoyunBusinessException("INVALID_AUDIO_MIME", f"Unsupported audio MIME '{ctype}'.", status_code=400)
                ext = ".opus" if "opus" in kind else (os.path.splitext(f.name or "")[1].lower() or ".mp3")
                rel = f"admin_staging/stratagems/{obj.id}/{kind}{ext}"
                attr = _ADMIN_AUDIO_PREVIEW_ATTR[kind]
            else:
                raise MoyunBusinessException("INVALID_KIND", f"Unknown media kind '{kind}'.", status_code=400)
            abs_dst = resolve_private_path(rel)
            os.makedirs(os.path.dirname(abs_dst), exist_ok=True)
            with open(abs_dst, "wb") as out:
                for chunk in f.chunks():
                    out.write(chunk)
            setattr(obj, attr, rel)
            obj.save(update_fields=[attr, "updated_at"])
        return Response({"kind": kind, "path": rel})


class AdminStratagemGenerateTtsView(_AdminView):
    def post(self, request, pk):
        obj = Stratagem.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
        res = generate_stratagem_tts(
            obj,
            voice_id=str(request.data.get("voice_id") or "Chinese (Mandarin)_Gentleman"),
        )
        return Response(res)


class AdminStratagemGenerateVocabTtsView(_AdminView):
    def post(self, request, pk):
        obj = Stratagem.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
        return Response(generate_stratagem_vocab_tts(obj))


class AdminStratagemGenerateCommentaryTtsView(_AdminView):
    def post(self, request, pk):
        obj = Stratagem.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
        lang_opt = str(request.data.get("lang") or "both").strip().lower()
        langs = ("en", "zh") if lang_opt == "both" else (lang_opt,)
        ch_opt = request.data.get("chapter_key")
        ch_keys = [str(ch_opt)] if ch_opt in STRATAGEM_COMMENTARY_CHAPTER_KEYS else None
        res = generate_stratagem_commentary_tts(
            obj,
            langs=langs,
            chapter_keys=ch_keys,
            force=bool(request.data.get("force")),
            promote_if_published=True,
        )
        return Response(res)


class AdminStratagemGeneratePdfsView(_AdminView):
    def post(self, request, pk):
        with transaction.atomic():
            obj = Stratagem.objects.select_for_update().filter(tenant=self.moyun_tenant, id=pk).first()
            if not obj:
                raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
            updates = {}
            for variant, attr in _PDF_VARIANT_ATTR.items():
                rel = f"admin_staging/stratagems/{obj.id}/pdf-{variant}.pdf"
                abs_dst = resolve_private_path(rel)
                render_stratagem_pdf(obj, abs_dst, variant=variant)
                updates[attr] = rel
            for attr, val in updates.items():
                setattr(obj, attr, val)
            obj.save(update_fields=[*updates.keys(), "updated_at"])
        return Response({"generated": sorted(updates.keys()), "paths": updates})


class AdminStratagemMediaPreviewView(MoyunBinaryResponseMixin, _AdminView):
    def get(self, request, pk, kind: str):
        attr = _ADMIN_AUDIO_PREVIEW_ATTR.get(kind)
        if not attr:
            raise MoyunBusinessException("INVALID_KIND", "Unknown audio kind.", status_code=400)
        obj = Stratagem.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
        rel = getattr(obj, attr) or ""
        if not rel:
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Media not generated yet.", status_code=404)
        pub_prefix = f"{settings.MOYUN_PUBLIC_MEDIA_SUBDIR}/"
        abs_path = resolve_public_path(rel[len(pub_prefix):]) if rel.startswith(pub_prefix) else resolve_private_path(rel)
        if not os.path.isfile(abs_path):
            raise MoyunBusinessException("MEDIA_NOT_FOUND", "Media file missing.", status_code=404)
        ctype = mimetypes.guess_type(abs_path)[0] or ("audio/ogg" if abs_path.endswith(".opus") else "audio/mpeg")
        return FileResponse(open(abs_path, "rb"), content_type=ctype)


class AdminStratagemVocabAudioPreviewView(MoyunBinaryResponseMixin, _AdminView):
    def get(self, request, pk, audio_hash: str):
        if not _HASH12_RE.match(audio_hash):
            raise MoyunBusinessException("INVALID_HASH", "Invalid audio hash.", status_code=400)
        obj = Stratagem.objects.filter(tenant=self.moyun_tenant, id=pk).first()
        if not obj:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Stratagem not found.", status_code=404)
        for rel, resolver in (
            (f"admin_staging/stratagems_vocab/{audio_hash}.mp3", resolve_private_path),
            (f"stratagems/vocab/{audio_hash}.mp3", resolve_public_path),
        ):
            try:
                ap = resolver(rel)
            except ValueError:
                continue
            if os.path.isfile(ap):
                return FileResponse(open(ap, "rb"), content_type="audio/mpeg")
        raise MoyunBusinessException("MEDIA_NOT_FOUND", "Vocab audio not found.", status_code=404)
