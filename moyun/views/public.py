import re
from datetime import date, timedelta
from django.conf import settings
from django.db.models import Q
from django.shortcuts import redirect
from django.utils import timezone
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from common.authentication.api_auth import APIJWTAuthentication
from common.viewsets import TenantModelViewSet
from moyun.constants import HANZI_LOOKUP_MAX_CHARS, PDF_VARIANTS
from moyun.exceptions import MoyunBusinessException
from moyun.mixins import MoyunBinaryResponseMixin, MoyunTenantMixin
from moyun.models import (
    CourseLesson,
    CourseLevel,
    DailyPoemCard,
    GuideArticle,
    HanziEntry,
    PresetWordlist,
    ReadingWork,
    Stratagem,
    ZhuyinLexiconEntry,
)
from moyun.permissions import MoyunPublicReadPermission
from moyun.serializers.public import (
    GuideDetailSerializer,
    GuideListSerializer,
    HanziDetailSerializer,
    HanziListSerializer,
    PresetWordlistSerializer,
    ReadingWorkDetailSerializer,
    ReadingWorkListSerializer,
)
from moyun.throttles import LookupIPThrottle

_HEX_CP_RE = re.compile(r"^[0-9a-f]{4,6}$")


def _extract_translation_keywords(translations_json) -> str:
    if not isinstance(translations_json, dict):
        return ""
    parts: list[str] = []

    def _walk(val):
        if len(parts) >= 80:
            return
        if isinstance(val, str):
            s = val.strip()
            if s:
                parts.append(s[:400])
        elif isinstance(val, list):
            for item in val[:30]:
                _walk(item)
        elif isinstance(val, dict):
            for v in val.values():
                _walk(v)

    for bucket in translations_json.values():
        if isinstance(bucket, dict):
            _walk(bucket)
    return " ".join(parts)


class _PublicMoyunViewSet(MoyunTenantMixin, TenantModelViewSet):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [MoyunPublicReadPermission]
    pagination_class = None
    http_method_names = ["get", "head", "options"]

    def get_queryset(self):
        return self.queryset.filter(tenant=self.moyun_tenant)


class _PublicMoyunAPIView(MoyunTenantMixin, APIView):
    authentication_classes = [APIJWTAuthentication]
    permission_classes = [MoyunPublicReadPermission]


def _alternatives(tenant) -> list[dict]:
    return [
        {"title": "Courses", "href": "/courses/"},
        {"title": "Poems", "href": "/poetry/"},
        {"title": "Primers", "href": "/mengxue/"},
        {"title": "Stratagems", "href": "/stratagems/"},
        {"title": "Characters", "href": "/hanzi/"},
        {"title": "Guides", "href": "/guides/"},
    ]


def _resolve_status_for_path(tenant, path: str) -> dict:
    norm = "/" + path.strip("/") + "/" if path.strip("/") else "/"
    parts = [p for p in norm.split("/") if p]
    if len(parts) == 2 and parts[0] == "courses" and parts[1] != "pinyin":
        lv = CourseLevel.objects.filter(tenant=tenant, slug=parts[1]).only("status", "unpublish_reason").first()
        if not lv:
            return {"status": "not_found"}
        if lv.status == "unpublished":
            return {"status": "unpublished", "unpublish_reason": lv.unpublish_reason, "alternatives": _alternatives(tenant)}
        return {"status": lv.status}
    if len(parts) == 3 and parts[0] == "courses" and parts[1] != "pinyin":
        from moyun.views.course import resolve_course_lesson_visibility
        _lesson, vis, reason = resolve_course_lesson_visibility(tenant, parts[1], parts[2])
        if vis == "unpublished":
            return {"status": "unpublished", "unpublish_reason": reason, "alternatives": _alternatives(tenant)}
        return {"status": "published" if vis == "published" else "not_found"}
    obj = None
    if len(parts) == 2 and parts[0] == "poetry":
        obj = ReadingWork.objects.filter(tenant=tenant, channel="poetry", slug=parts[1]).only("status", "unpublish_reason").first()
    elif len(parts) == 3 and parts[0] == "mengxue":
        obj = ReadingWork.objects.filter(
            tenant=tenant, channel="mengxue", series_slug=parts[1], slug=parts[2]
        ).only("status", "unpublish_reason").first()
    elif len(parts) == 2 and parts[0] == "hanzi" and parts[1].startswith("u"):
        obj = HanziEntry.objects.filter(tenant=tenant, codepoint_hex=parts[1][1:]).only("status", "unpublish_reason").first()
    elif len(parts) == 2 and parts[0] == "guides":
        obj = GuideArticle.objects.filter(tenant=tenant, slug=parts[1]).only("status", "unpublish_reason").first()
    elif (
        (len(parts) == 2 and parts[0] == "stratagems")
        or (len(parts) == 3 and parts[0] == "stratagems" and parts[2] in ("learn", "play"))
    ):
        obj = Stratagem.objects.filter(tenant=tenant, slug=parts[1]).only("status", "unpublish_reason").first()
    if not obj:
        return {"status": "not_found"}
    if obj.status == "unpublished":
        return {"status": "unpublished", "unpublish_reason": obj.unpublish_reason, "alternatives": _alternatives(tenant)}
    return {"status": obj.status}


class ContentStatusView(_PublicMoyunAPIView):
    def get(self, request):
        path = request.GET.get("path", "")
        return Response(_resolve_status_for_path(self.moyun_tenant, path))


class DailyPoemPublicViewSet(_PublicMoyunViewSet):
    queryset = DailyPoemCard.objects.select_related("linked_work")

    def list(self, request, *args, **kwargs):
        raw_date = request.GET.get("date", "")
        max_date = timezone.now().date() + timedelta(days=1)
        try:
            req_date = date.fromisoformat(raw_date) if raw_date else timezone.now().date()
        except ValueError:
            req_date = timezone.now().date()
        clamped = min(req_date, max_date)

        card = (
            self.get_queryset()
            .filter(status="published", display_date__lte=clamped)
            .order_by("-display_date")
            .first()
        )
        if not card:
            resp = Response({"poem": None})
            resp["Cache-Control"] = "no-store"
            return resp
        linked_path = None
        ill_url = ""
        ill_thumb_url = None
        ill_alt_en = ""
        ill_focal = "60% 50%"
        if card.linked_work and card.linked_work.status == "published":
            w = card.linked_work
            linked_path = f"/poetry/{w.slug}/" if w.channel == "poetry" else f"/mengxue/{w.series_slug or 'san-zi-jing'}/{w.slug}/"
            ill_url = (w.illustration_url or "").strip()
            if ill_url.startswith(("/images/poetry/", "/images/mengxue/")) and ill_url.endswith(".webp") and not ill_url.endswith("-thumb.webp"):
                ill_thumb_url = f"{ill_url[:-5]}-thumb.webp"
            else:
                ill_thumb_url = ill_url or None
            ill_alt_en = w.illustration_alt_en or ""
            ill_focal = w.illustration_focal_point or "60% 50%"
        resp = Response({
            "poem": {
                "title_hans": card.poem_title_hans,
                "title_hant": card.poem_title_hant,
                "title_en": card.poem_title_en,
                "dynasty_hans": card.dynasty_hans,
                "dynasty_hant": card.dynasty_hant,
                "dynasty_en": card.dynasty_en,
                "author_hans": card.author_hans,
                "author_hant": card.author_hant,
                "author_en": card.author_en,
                "lines_hans": card.lines_hans,
                "lines_hant": card.lines_hant,
                "micro_note_en": card.micro_note_en,
                "translations_json": card.translations_json or {},
                "original_date": card.display_date.isoformat(),
                "is_fallback": card.display_date < clamped,
                "linked_work_path": linked_path,
                "illustration_url": ill_url or None,
                "illustration_thumb_url": ill_thumb_url,
                "illustration_alt_en": ill_alt_en,
                "illustration_focal_point": ill_focal,
            },
        })
        resp["Cache-Control"] = "no-store"
        return resp


class ReadingWorkPublicViewSet(MoyunBinaryResponseMixin, _PublicMoyunViewSet):
    queryset = ReadingWork.objects.all()
    serializer_class = ReadingWorkListSerializer

    def list(self, request, *args, **kwargs):
        channel = (request.GET.get("channel") or "").strip()
        tradition = (request.GET.get("tradition") or "").strip()
        form = (request.GET.get("form") or "").strip()
        theme = (request.GET.get("theme") or "").strip().lower()
        tier_raw = (request.GET.get("tier") or "").strip()
        q = (request.GET.get("q") or "").strip()

        qs = (
            self.get_queryset()
            .filter(status="published")
            .defer("lines_json")
            .order_by("sort_order", "-published_at", "slug")
        )
        if channel in ("poetry", "mengxue"):
            qs = qs.filter(channel=channel)
        if tradition in ("tang_shi", "song_ci", "mengxue"):
            qs = qs.filter(tradition=tradition)
        if form:
            qs = qs.filter(literary_form=form)
        if tier_raw in ("1", "2", "3"):
            qs = qs.filter(difficulty_tier=int(tier_raw))
        if q:
            qs = qs.filter(
                Q(title_hans__icontains=q)
                | Q(title_hant__icontains=q)
                | Q(title_en__icontains=q)
                | Q(author_hans__icontains=q)
                | Q(author_hant__icontains=q)
                | Q(author_en__icontains=q)
                | Q(cipai_hans__icontains=q)
                | Q(cipai_hant__icontains=q)
                | Q(cipai_en__icontains=q)
                | Q(first_line_hans__icontains=q)
                | Q(first_line_hant__icontains=q)
            )
        items = list(qs)
        if theme:
            items = [
                w
                for w in items
                if isinstance(w.theme_tags_json, list) and theme in [str(t).lower() for t in w.theme_tags_json]
            ]
        return Response(ReadingWorkListSerializer(items, many=True).data)

    def retrieve(self, request, channel: str = "", slug: str = "", *args, **kwargs):
        work = self.get_queryset().filter(channel=channel, slug=slug).first()
        if not work or work.status == "draft":
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Work not found.", status_code=404)
        if work.status == "unpublished":
            raise MoyunBusinessException(
                "CONTENT_UNPUBLISHED",
                work.unpublish_reason or "This work has been unpublished.",
                status_code=410,
                extra={"alternatives": _alternatives(self.moyun_tenant)},
            )
        return Response(ReadingWorkDetailSerializer(work).data)

    @action(detail=False, methods=["get"])
    def pdf(self, request, channel: str = "", slug: str = "", variant: str = ""):
        if variant not in PDF_VARIANTS:
            raise MoyunBusinessException("INVALID_PDF_VARIANT", "Unsupported PDF variant.", status_code=400)
        work = self.get_queryset().filter(channel=channel, slug=slug, status="published").first()
        if not work:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Published PDF not found.", status_code=404)
        attr = f"pdf_{variant.replace('-', '_')}_path"
        rel = getattr(work, attr) or ""
        if not rel or rel.startswith("admin_staging/"):
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "PDF file is not published.", status_code=404)
        media_base = settings.MEDIA_URL.rstrip("/")
        if not media_base.startswith(("http://", "https://")):
            origin = getattr(settings, "MOYUN_PUBLIC_MEDIA_ORIGIN", "").rstrip("/")
            media_base = (
                f"{origin}/{media_base.lstrip('/')}"
                if origin
                else request.build_absolute_uri(f"/{media_base.lstrip('/')}").rstrip("/")
            )
        return redirect(f"{media_base}/{rel.lstrip('/')}")


class HanziPublicViewSet(_PublicMoyunViewSet):
    queryset = HanziEntry.objects.all()
    serializer_class = HanziListSerializer
    lookup_field = "codepoint_hex"
    lookup_url_kwarg = "hex_code"

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset().filter(status="published").order_by("codepoint_hex")
        return Response(HanziListSerializer(qs, many=True).data)

    def retrieve(self, request, hex_code: str = "", *args, **kwargs):
        if not _HEX_CP_RE.match(hex_code):
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Invalid Unicode codepoint.", status_code=404)
        cp = int(hex_code, 16)
        if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Invalid Unicode scalar.", status_code=404)
        entry = self.get_queryset().filter(codepoint_hex=hex_code).first()
        if not entry or entry.status == "draft":
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Character entry not found.", status_code=404)
        if entry.status == "unpublished":
            raise MoyunBusinessException(
                "CONTENT_UNPUBLISHED",
                entry.unpublish_reason or "This entry is unpublished.",
                status_code=410,
                extra={"alternatives": _alternatives(self.moyun_tenant)},
            )
        return Response(HanziDetailSerializer(entry).data)

    @action(detail=False, methods=["get"], throttle_classes=[LookupIPThrottle])
    def lookup(self, request):
        raw = (request.GET.get("chars") or "").strip()
        chars = list(dict.fromkeys(c for c in raw if not c.isspace()))
        if len(chars) > HANZI_LOOKUP_MAX_CHARS:
            raise MoyunBusinessException(
                "TOO_MANY_CHARS", f"Maximum {HANZI_LOOKUP_MAX_CHARS} characters per request.", status_code=400
            )
        entries = list(self.get_queryset().filter(status="published", char_hans__in=chars)) + list(
            self.get_queryset().filter(status="published", char_hant__in=chars)
        )
        by_char = {}
        for e in entries:
            by_char.setdefault(e.char_hans, e)
            by_char.setdefault(e.char_hant, e)
        items = []
        for ch in chars:
            e = by_char.get(ch)
            if e:
                meanings = e.ancient_modern_meanings_json or {}
                comps = e.components_json or {}
                items.append({
                    "char": ch,
                    "codepoint_hex": e.codepoint_hex,
                    "primary_pinyin": e.primary_pinyin,
                    "primary_zhuyin": e.primary_zhuyin,
                    "ancient_meaning": meanings.get("ancient", ""),
                    "modern_meaning": meanings.get("modern", ""),
                    "components_summary": comps.get("summary") or ", ".join(comps.get("parts") or []),
                    "components_tree": comps.get("tree") or comps.get("parts") or [],
                    "stroke_available": e.stroke_available,
                    "published_codepoint_hex": e.codepoint_hex,
                    "entry_path": f"/hanzi/u{e.codepoint_hex}/",
                })
            else:
                items.append({
                    "char": ch,
                    "codepoint_hex": f"{ord(ch):x}",
                    "primary_pinyin": "",
                    "primary_zhuyin": "",
                    "ancient_meaning": "",
                    "modern_meaning": "",
                    "components_summary": "",
                    "components_tree": [],
                    "stroke_available": False,
                    "published_codepoint_hex": None,
                    "entry_path": None,
                })
        return Response(items)


class ZhuyinLookupView(_PublicMoyunAPIView):
    throttle_classes = [LookupIPThrottle]

    def get(self, request):
        raw = (request.GET.get("chars") or "").strip()
        chars = list(dict.fromkeys(c for c in raw if not c.isspace()))
        if len(chars) > HANZI_LOOKUP_MAX_CHARS:
            raise MoyunBusinessException(
                "TOO_MANY_CHARS", f"Maximum {HANZI_LOOKUP_MAX_CHARS} characters per request.", status_code=400
            )
        rows = {
            r.char: r
            for r in ZhuyinLexiconEntry.objects.filter(tenant=self.moyun_tenant, is_verified=True, char__in=chars)
        }
        lexicon_version = next(iter(rows.values())).lexicon_version if rows else "v1"
        entries = []
        missing = []
        for ch in chars:
            if ch in rows:
                entries.append({
                    "char": ch,
                    "zhuyin": rows[ch].primary_zhuyin,
                    "is_proofread": bool(rows[ch].is_verified),
                })
            else:
                missing.append(ch)
        return Response({"lexicon_version": lexicon_version, "entries": entries, "missing_chars": missing})


class GuidePublicViewSet(_PublicMoyunViewSet):
    queryset = GuideArticle.objects.all()
    serializer_class = GuideListSerializer
    lookup_field = "slug"

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset().filter(status="published").order_by("-published_at", "slug")
        return Response(GuideListSerializer(qs, many=True).data)

    def retrieve(self, request, slug: str = "", *args, **kwargs):
        guide = self.get_queryset().filter(slug=slug).first()
        if not guide or guide.status == "draft":
            raise MoyunBusinessException("CONTENT_NOT_FOUND", "Guide not found.", status_code=404)
        if guide.status == "unpublished":
            raise MoyunBusinessException(
                "CONTENT_UNPUBLISHED",
                guide.unpublish_reason or "This guide is unpublished.",
                status_code=410,
                extra={"alternatives": _alternatives(self.moyun_tenant)},
            )
        return Response(GuideDetailSerializer(guide).data)


class PresetWordlistPublicViewSet(_PublicMoyunViewSet):
    queryset = PresetWordlist.objects.all()
    serializer_class = PresetWordlistSerializer

    def list(self, request, *args, **kwargs):
        qs = self.get_queryset().order_by("textbook_name", "sort_order", "code")
        return Response(PresetWordlistSerializer(qs, many=True).data)


class SearchIndexView(_PublicMoyunAPIView):
    """Deep cross-channel public search index covering courses, poetry, mengxue, hanzi, and guides."""

    def get(self, request):
        tenant = self.moyun_tenant
        items: list[dict] = []

        # 1. Course levels + lessons (including Chinese titles, units, and top vocab terms)
        levels = list(
            CourseLevel.objects.filter(tenant=tenant, status="published").order_by("sort_order", "slug")
        )
        for lv in levels:
            items.append({
                "id": f"course-lv-{lv.slug}",
                "channel": "courses",
                "title": f"{lv.title_en} · {lv.title_zh or ''}".strip(" ·"),
                "subtitle": lv.subtitle_en or lv.slug.upper(),
                "meta": "Course Level",
                "href": f"/courses/{lv.slug}/",
                "keywords": f"{lv.slug} {lv.title_en} {lv.title_zh or ''} {lv.subtitle_en or ''} {_extract_translation_keywords(lv.translations_json)}".strip(),
            })
        lessons = (
            CourseLesson.objects.filter(tenant=tenant, status="published", level__status="published")
            .select_related("level")
            .order_by("level__sort_order", "unit_number", "lesson_order")
        )
        for ls in lessons:
            vocab_tokens: list[str] = []
            for v in (ls.vocab_json or [])[:15]:
                if not isinstance(v, dict):
                    continue
                for fk in ("hans", "hant", "word", "pinyin", "english", "meaning_en"):
                    val = str(v.get(fk) or "").strip()
                    if val:
                        vocab_tokens.append(val)
            items.append({
                "id": f"course-ls-{ls.level.slug}-{ls.slug}",
                "channel": "courses",
                "title": f"{ls.title_hans} · {ls.title_en}" if ls.title_hans else ls.title_en,
                "subtitle": f"{ls.level.title_en} · {ls.unit_title_en or f'Unit {ls.unit_number}'} — {ls.summary_en or ''}".strip(" —"),
                "meta": "Course Lesson",
                "href": f"/courses/{ls.level.slug}/{ls.slug}/",
                "keywords": " ".join([
                    ls.level.slug,
                    ls.slug,
                    ls.title_en or "",
                    ls.title_hans or "",
                    ls.title_hant or "",
                    ls.unit_title_en or "",
                    ls.summary_en or "",
                    " ".join(vocab_tokens),
                    _extract_translation_keywords(ls.translations_json),
                ]),
            })

        # 2. Reading works (Poetry & Mengxue with full lines_json text)
        works = list(
            ReadingWork.objects.filter(tenant=tenant, status="published").order_by("channel", "sort_order", "slug")
        )
        for w in works:
            line_hans_parts: list[str] = []
            line_hant_parts: list[str] = []
            for ln in w.lines_json or []:
                if not isinstance(ln, dict):
                    continue
                chars = ln.get("chars") or []
                line_hans_parts.append("".join(str(c.get("hans") or "") for c in chars if isinstance(c, dict)))
                line_hant_parts.append("".join(str(c.get("hant") or c.get("hans") or "") for c in chars if isinstance(c, dict)))
            full_hans = " ".join(p for p in line_hans_parts if p)
            full_hant = " ".join(p for p in line_hant_parts if p)
            themes = " ".join(str(t) for t in (w.theme_tags_json or []) if isinstance(t, str))
            href = f"/poetry/{w.slug}/" if w.channel == "poetry" else f"/mengxue/{w.series_slug or 'san-zi-jing'}/{w.slug}/"
            meta = "San Zi Jing" if w.channel == "mengxue" else ("Song Ci" if w.tradition == "song_ci" else "Tang Poetry")
            items.append({
                "id": f"{w.channel}-{w.slug}",
                "channel": w.channel,
                "title": f"{w.title_hans} · {w.title_en}",
                "subtitle": f"{w.author_hans or w.author_en} · {w.first_line_hans or w.summary_en}".strip(" ·"),
                "meta": meta,
                "href": href,
                "keywords": " ".join([
                    w.title_hans or "",
                    w.title_hant or "",
                    w.title_en or "",
                    w.author_hans or "",
                    w.author_hant or "",
                    w.author_en or "",
                    w.cipai_hans or "",
                    w.cipai_en or "",
                    w.summary_en or "",
                    w.summary_zh or "",
                    themes,
                    full_hans,
                    full_hant,
                    _extract_translation_keywords(w.translations_json),
                ]),
            })

        # 3. Hanzi monographs (radical, ancient/modern meanings, cultural notes)
        hanzi_rows = list(HanziEntry.objects.filter(tenant=tenant, status="published").order_by("codepoint_hex"))
        for h in hanzi_rows:
            meanings = h.ancient_modern_meanings_json if isinstance(h.ancient_modern_meanings_json, dict) else {}
            comps = h.components_json if isinstance(h.components_json, dict) else {}
            radical = str(comps.get("radical") or "")
            items.append({
                "id": f"hanzi-{h.codepoint_hex}",
                "channel": "hanzi",
                "title": f"{h.char_hans} ({h.primary_pinyin})",
                "subtitle": h.summary_en or "",
                "meta": f"U+{h.codepoint_hex.upper()}" + (f" · Radical {radical}" if radical else ""),
                "href": f"/hanzi/u{h.codepoint_hex}/",
                "keywords": " ".join([
                    h.char_hans,
                    h.char_hant,
                    h.primary_pinyin,
                    h.primary_zhuyin,
                    f"u{h.codepoint_hex}",
                    radical,
                    h.summary_en or "",
                    str(meanings.get("ancient") or ""),
                    str(meanings.get("modern") or ""),
                    " ".join(str(ex) for ex in (meanings.get("examples") or [])),
                    h.cultural_note_en or "",
                    h.cultural_note_zh or "",
                    _extract_translation_keywords(h.translations_json),
                ]),
            })

        # 4. Practice guides (including extracted Markdown headings)
        guides = list(GuideArticle.objects.filter(tenant=tenant, status="published").order_by("-published_at", "slug"))
        for g in guides:
            headings = re.findall(r"^#{1,3}\s+(.+)$", g.body_markdown or "", flags=re.MULTILINE)
            items.append({
                "id": f"guide-{g.slug}",
                "channel": "guides",
                "title": f"{g.title_en}" + (f" · {g.title_zh}" if g.title_zh and g.title_zh != g.title_en else ""),
                "subtitle": g.summary_en or "",
                "meta": "Practice Guide",
                "href": f"/guides/{g.slug}/",
                "keywords": " ".join([
                    g.slug,
                    g.title_en or "",
                    g.title_zh or "",
                    g.summary_en or "",
                    " ".join(headings),
                    _extract_translation_keywords(g.translations_json),
                ]),
            })

        # 5. Thirty-Six Stratagems (incl. variant aliases for search recall)
        from moyun.constants import STRATAGEM_SET_NAMES
        stratagems = list(
            Stratagem.objects.filter(tenant=tenant, status="published").order_by("set_index", "stratagem_number")
        )
        for st in stratagems:
            set_meta = STRATAGEM_SET_NAMES.get(st.set_index, ("", "", "", ""))
            aliases = " ".join(str(a) for a in (st.idiom_aliases_json or []) if isinstance(a, str))
            variant_tokens = " ".join(
                str(v.get("variant_text") or "")
                for v in (st.variant_notes_json or [])
                if isinstance(v, dict)
            )
            case_tokens = " ".join(
                f"{c.get('title_zh', '')} {c.get('title_en', '')} {c.get('era_zh', '')} {c.get('figures', '')}"
                for c in (st.historical_cases_json or [])
                if isinstance(c, dict)
            )
            maxim_full_hans = "".join(
                str(ch.get("hans") or "")
                for ln in (st.maxim_lines_json or [])
                if isinstance(ln, dict)
                for ch in (ln.get("chars") or [])
                if isinstance(ch, dict)
            )
            maxim_full_hant = "".join(
                str(ch.get("hant") or "")
                for ln in (st.maxim_lines_json or [])
                if isinstance(ln, dict)
                for ch in (ln.get("chars") or [])
                if isinstance(ch, dict)
            )
            items.append({
                "id": f"stratagem-{st.slug}",
                "channel": "stratagems",
                "title": f"#{st.stratagem_number:02d} {st.title_hans} · {st.literal_en}",
                "subtitle": f"Set {st.set_index} {set_meta[2]} — {st.idiomatic_en}",
                "meta": f"Stratagem #{st.stratagem_number:02d}",
                "href": f"/stratagems/{st.slug}/",
                "keywords": " ".join([
                    f"{st.stratagem_number:02d}",
                    f"#{st.stratagem_number:02d}",
                    f"第{st.stratagem_number}计",
                    set_meta[0], set_meta[1], set_meta[2],
                    st.slug,
                    st.title_hans, st.title_hant, st.title_pinyin, st.title_zhuyin,
                    st.literal_en, st.idiomatic_en,
                    aliases, variant_tokens, case_tokens,
                    maxim_full_hans, maxim_full_hant,
                    st.summary_en or "",
                    _extract_translation_keywords(st.translations_json),
                ]),
            })

        return Response({"items": items})
