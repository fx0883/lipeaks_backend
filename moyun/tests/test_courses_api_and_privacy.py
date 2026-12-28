import io
import json
import zipfile
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.test import override_settings
from rest_framework.test import APIClient

from moyun.models import (
    AccountDeletionRequest,
    CourseLesson,
    CourseLevel,
    CourseProgress,
    DataExportRequest,
    MoyunMemberProfile,
    PresetWordlist,
)
from moyun.services.course_validator import find_out_of_level_words, validate_course_lesson_for_publish
from moyun.services.deletion_service import execute_deletion_record
from moyun.services.export_service import build_export_zip
from moyun.services.storage import resolve_private_path
from moyun.services.tts_service import _line_spoken_text_for_lesson
from users.models import Member, User


@pytest.mark.django_db
def test_3x3_visibility_matrix_and_public_endpoints(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        DEBUG=True,
    ):
        call_command("init_moyun")
        call_command("import_hsk_syllabus")
        call_command("seed_courses_phase1")
        call_command("generate_course_pdfs", "--slug=greetings-and-names")

        client = APIClient()
        moyun_tenant = CourseLevel.objects.first().tenant
        client.credentials(HTTP_X_TENANT_ID=str(moyun_tenant.id))
        levels_res = client.get("/api/v1/moyun/courses/levels/")
        assert levels_res.status_code == 200
        levels_data = levels_res.json().get("data", levels_res.json())
        for lv_item in levels_data:
            ids = lv_item.get("published_lesson_ids")
            assert isinstance(ids, list)
            assert len(ids) == lv_item["published_lesson_count"]
        hsk1_detail_res = client.get("/api/v1/moyun/courses/levels/hsk-1/")
        assert hsk1_detail_res.status_code == 200
        hsk1_detail = hsk1_detail_res.json().get("data", hsk1_detail_res.json())
        assert hsk1_detail["level"]["published_lesson_ids"] == [ls["id"] for ls in hsk1_detail["lessons"]]
        assert client.get("/api/v1/moyun/courses/sitemap-entries/").status_code == 200

        lv = CourseLevel.objects.get(slug="hsk-1")
        ls = CourseLesson.objects.get(slug="greetings-and-names")
        url = "/api/v1/moyun/courses/levels/hsk-1/lessons/greetings-and-names/"
        st_url = f"/api/v1/moyun/content-status/?path=/courses/hsk-1/greetings-and-names/"

        # Exact 3x3 matrix assertions
        expected = {
            ("draft", "draft"): (404, "not_found"),
            ("draft", "published"): (404, "not_found"),
            ("draft", "unpublished"): (404, "not_found"),
            ("published", "draft"): (404, "not_found"),
            ("published", "published"): (200, "published"),
            ("published", "unpublished"): (410, "unpublished"),
            ("unpublished", "draft"): (404, "not_found"),
            ("unpublished", "published"): (410, "unpublished"),
            ("unpublished", "unpublished"): (410, "unpublished"),
        }
        for (lv_st, ls_st), (http_code, st_label) in expected.items():
            lv.status = lv_st
            lv.unpublish_reason = "Level paused" if lv_st == "unpublished" else ""
            lv.save(update_fields=["status", "unpublish_reason"])
            ls.status = ls_st
            ls.unpublish_reason = "Lesson paused" if ls_st == "unpublished" else ""
            ls.save(update_fields=["status", "unpublish_reason"])

            res = client.get(url)
            assert res.status_code == http_code, f"({lv_st}, {ls_st}) expected {http_code}, got {res.status_code}"
            st_res = client.get(st_url).json()["data"]
            assert st_res["status"] == st_label, f"status probe ({lv_st}, {ls_st}) expected {st_label}, got {st_res}"


@pytest.mark.django_db
def test_lesson_spoken_text_no_3x3_comma_split():
    # 6-char modern dialogue line MUST NOT get split into 3+3 with a comma!
    line = {
        "chars": [
            {"hans": "你"}, {"hans": "叫"}, {"hans": "什"}, {"hans": "么"}, {"hans": "名"}, {"hans": "字"},
        ],
    }
    spoken = _line_spoken_text_for_lesson(line)
    assert "，" not in spoken
    assert spoken == "你叫什么名字。"


@pytest.mark.django_db
def test_out_of_level_validator_and_seed_lessons_pass(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        DEBUG=True,
    ):
        call_command("init_moyun")
        call_command("import_hsk_syllabus")
        call_command("seed_courses_phase1")
        call_command("generate_course_pdfs")

        for lesson in CourseLesson.objects.select_related("level").all():
            errs, ool = validate_course_lesson_for_publish(lesson)
            assert errs == [], f"{lesson.level.slug}/{lesson.slug} failed validation: {errs}"
            assert ool == []

        # Inject a band-3+ word into an HSK-1 lesson -> hard blocked!
        ls = CourseLesson.objects.get(slug="greetings-and-names")
        ls.lines_json = [
            {
                "line_index": 0,
                "spoken_text": "我们讨论哲学问题。",
                "chars": [{"hans": "哲", "hant": "哲", "pinyin": "zhé", "zhuyin": "ㄓㄜˊ"}],
            }
        ]
        ool = find_out_of_level_words(ls)
        assert any(item["band"] > 1 for item in ool)


@pytest.mark.django_db
def test_course_progress_idempotency_bool_rejection_export_and_deletion(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        DEBUG=True,
    ):
        call_command("init_moyun")
        call_command("seed_courses_phase1")
        ls = CourseLesson.objects.get(slug="greetings-and-names")
        m = Member.objects.create(tenant=ls.tenant, username="m_cprog", email="cprog@example.com")
        MoyunMemberProfile.objects.create(tenant=ls.tenant, member=m)

        client = APIClient()
        client.credentials(HTTP_X_TENANT_ID=str(ls.tenant_id))
        client.force_authenticate(user=m)
        p_url = f"/api/v1/moyun/courses/lessons/{ls.id}/progress/"

        # Reject boolean quiz_score (True == 1 trap!)
        assert client.post(p_url, {"quiz_score": True}, format="json").status_code == 400
        assert client.post(p_url, {"quiz_score": 101}, format="json").status_code == 400

        # Idempotent submission_id prevents double-incrementing attempts
        r1 = client.post(p_url, {"completed": True, "quiz_score": 80, "client_submission_id": "sub-1"}, format="json")
        assert r1.status_code == 200
        r2 = client.post(p_url, {"completed": True, "quiz_score": 80, "client_submission_id": "sub-1"}, format="json")
        assert r2.status_code == 200
        assert r2.json()["data"]["attempts"] == 1
        assert r2.json()["data"]["best_quiz_score"] == 80

        # Higher score updates best_quiz_score & increments attempts
        r3 = client.post(p_url, {"quiz_score": 100, "client_submission_id": "sub-2"}, format="json")
        assert r3.json()["data"]["attempts"] == 2
        assert r3.json()["data"]["best_quiz_score"] == 100

        # Batch sync > 200 items rejected
        assert client.post("/api/v1/moyun/courses/progress/sync/", {"items": [{}] * 201}, format="json").status_code == 400

        # Export preserves strict 6-key data.json AND writes sibling course_progress.json
        exp = DataExportRequest.objects.create(tenant=ls.tenant, member=m, status="processing")
        build_export_zip(exp.id)
        exp.refresh_from_db()
        with zipfile.ZipFile(resolve_private_path(exp.zip_path)) as zf:
            d = json.loads(zf.read("data.json").decode("utf-8"))
            assert len(d.keys()) == 6
            cp_data = json.loads(zf.read("course_progress.json").decode("utf-8"))
            assert len(cp_data) == 1
            assert cp_data[0]["best_quiz_score"] == 100

        # Deletion grace window freezes progress writes
        from django.utils import timezone
        del_req = AccountDeletionRequest.objects.create(
            tenant=ls.tenant,
            member=m,
            email_snapshot_hash="a" * 64,
            status="processing",
            confirm_token_hash="b" * 64,
            confirm_expires_at=timezone.now(),
            scheduled_execute_at=timezone.now(),
            active_member_id=m.id,
        )
        assert client.post(p_url, {"quiz_score": 50}, format="json").status_code == 409

        # Atomic deletion explicitly wipes CourseProgress even though Member is anonymized
        assert execute_deletion_record(del_req.id) is True
        assert CourseProgress.objects.filter(member=m).count() == 0


@pytest.mark.django_db
def test_admin_locks_slug_regex_protected_error_and_parent_republish_restore(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        DEBUG=True,
    ):
        call_command("init_moyun")
        call_command("seed_courses_phase1")
        admin = User.objects.create_superuser(username="c_admin", email="c_admin@example.com", password="pw")
        client = APIClient()
        client.force_authenticate(user=admin)

        lv = CourseLevel.objects.get(slug="hsk-1")
        ls = CourseLesson.objects.get(slug="greetings-and-names")
        assert ls.linked_wordlist is not None

        # R2-P2-NEW-03: uppercase & reserved slugs rejected on BOTH level & lesson
        assert client.post(
            "/api/v1/moyun/admin/course-levels/",
            {"slug": "HSK-Bad", "hsk_band": 1, "title_en": "Bad"},
            format="json",
        ).status_code == 400
        assert client.post(
            "/api/v1/moyun/admin/course-levels/",
            {"slug": "sitemap", "hsk_band": 1, "title_en": "Reserved"},
            format="json",
        ).status_code == 400
        assert client.post(
            "/api/v1/moyun/admin/course-lessons/",
            {"level": str(lv.id), "slug": "Bad_Slug", "title_en": "Bad"},
            format="json",
        ).status_code == 400

        # Published lesson locks PATCH of media-coupled fields, TTS, PDF, upload, sync-wordlist
        assert client.patch(f"/api/v1/moyun/admin/course-lessons/{ls.id}/", {"lines_json": []}, format="json").status_code == 409
        assert client.post(f"/api/v1/moyun/admin/course-lessons/{ls.id}/generate-tts/", {}, format="json").status_code == 409
        assert client.post(f"/api/v1/moyun/admin/course-lessons/{ls.id}/generate-pdfs/", {}, format="json").status_code == 409
        assert client.post(f"/api/v1/moyun/admin/course-lessons/{ls.id}/sync-wordlist/", {}, format="json").status_code == 409

        # Parent level unpublish hides child wordlist; re-publish restores it (R2-P2-NEW-02)
        assert client.post(f"/api/v1/moyun/admin/course-levels/{lv.id}/unpublish/", {"reason": "QA"}, format="json").status_code == 200
        ls.linked_wordlist.refresh_from_db()
        assert ls.linked_wordlist.is_available is False

        assert client.post(f"/api/v1/moyun/admin/course-levels/{lv.id}/publish/", {}, format="json").status_code == 200
        ls.linked_wordlist.refresh_from_db()
        assert ls.linked_wordlist.is_available is True
        assert ls.linked_wordlist.unavailable_reason == ""

        # Deleting draft non-empty level returns 409 LEVEL_NOT_EMPTY
        draft_lv = CourseLevel.objects.create(tenant=lv.tenant, slug="temp-lvl", hsk_band=0, title_en="Temp")
        CourseLesson.objects.create(tenant=lv.tenant, level=draft_lv, slug="temp-ls", title_en="Temp Lesson")
        assert client.delete(f"/api/v1/moyun/admin/course-levels/{draft_lv.id}/").status_code == 409

        # Deleting draft lesson removes its exclusive course-* wordlist
        d_ls = CourseLesson.objects.get(slug="temp-ls")
        wl = PresetWordlist.objects.create(
            tenant=lv.tenant, code=f"course-{draft_lv.slug}-{d_ls.slug}",
            textbook_name="T", volume_name="V", unit_name="U", characters_text="道", unique_char_count=1,
        )
        d_ls.linked_wordlist = wl
        d_ls.save(update_fields=["linked_wordlist"])
        assert client.delete(f"/api/v1/moyun/admin/course-lessons/{d_ls.id}/").status_code == 200
        assert not PresetWordlist.objects.filter(id=wl.id).exists()


@pytest.mark.django_db
def test_security_gates_storage_pdf_fallback_cross_tenant_and_edge_cases(tmp_path):
    """Covers Red Team P1-01..04 and P2-01..10 regressions."""
    import os
    from django.core.files.uploadedfile import SimpleUploadedFile
    from moyun.models import PinyinAudioClip
    from moyun.services.course_pdf import render_course_lesson_pdf
    from moyun.services.storage import promote_lesson_media_to_public, resolve_public_path
    from moyun.services.tts_service import synthesize_pinyin_clip
    from moyun.services.work_pdf import render_work_pdf
    from moyun.models import ReadingWork
    from tenants.models import Tenant

    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        DEBUG=False,
        MOYUN_ALLOW_PILLOW_PDF_FALLBACK=False,
    ):
        call_command("init_moyun")
        call_command("import_hsk_syllabus")
        call_command("seed_courses_phase1")
        with override_settings(MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True):
            call_command("seed_moyun_demo")

        ls = CourseLesson.objects.select_related("level").get(slug="greetings-and-names")
        work = ReadingWork.objects.first()

        # P1-01: Both course_pdf and work_pdf MUST fail loudly (no silent Pillow fallback) when DEBUG=False & flag False
        with pytest.raises(Exception):
            render_course_lesson_pdf(ls, str(tmp_path / "blocked_course.pdf"), variant="hans-a4")
        with pytest.raises(Exception):
            render_work_pdf(work, str(tmp_path / "blocked_work.pdf"), variant="hans-a4")

        # P1-02: promote_entity_media_to_public must NOT prune live public dir when updates is empty
        live_file = resolve_public_path(f"courses/pdf/{ls.id}/oldver/hans-a4.pdf")
        os.makedirs(os.path.dirname(live_file), exist_ok=True)
        with open(live_file, "wb") as fh:
            fh.write(b"%PDF-1.4 dummy")
        ls.pdf_hans_a4_path = "admin_staging/course_lessons/does-not-exist/hans-a4.pdf"
        ls.audio_normal_path = ""
        ls.audio_slow_path = ""
        ls.pdf_hans_letter_path = ""
        ls.pdf_hant_letter_path = ""
        ls.pdf_hant_a4_path = ""
        promote_lesson_media_to_public(ls)
        assert os.path.isfile(live_file)

        # P1-03: Cross-tenant FK/M2M linking blocked on POST & PATCH
        other_tenant = Tenant.objects.create(name="OtherTenant", code="other-t")
        other_lv = CourseLevel.objects.create(tenant=other_tenant, slug="other-lv", hsk_band=1, title_en="Other")
        admin = User.objects.create_superuser(username="sec_admin", email="sec_admin@example.com", password="pw")
        ac = APIClient()
        ac.force_authenticate(user=admin)
        assert ac.post(
            "/api/v1/moyun/admin/course-lessons/",
            {"level": str(other_lv.id), "slug": "x-tenant", "title_en": "X"},
            format="json",
        ).status_code == 400
        draft_ls = CourseLesson.objects.create(tenant=ls.tenant, level=ls.level, slug="draft-x", title_en="Draft X")
        assert ac.patch(
            f"/api/v1/moyun/admin/course-lessons/{draft_ls.id}/",
            {"level": str(other_lv.id)},
            format="json",
        ).status_code == 400

        # P1-04: canonical_syllable rejects traversal in serializer AND synthesize_pinyin_clip
        assert ac.post(
            "/api/v1/moyun/admin/pinyin-clips/",
            {"canonical_syllable": "../courses/evil", "tone": 1, "display_pinyin": "x", "carrier_text": "啊"},
            format="json",
        ).status_code == 400
        bad_clip = PinyinAudioClip(tenant=ls.tenant, canonical_syllable="../courses/evil", tone=1, display_pinyin="x", carrier_text="啊")
        with pytest.raises(ValueError):
            synthesize_pinyin_clip(bad_clip, force=True)

        # P2-04: Duplicate Pinyin clip PATCH returns 409 CONFLICT
        c1 = PinyinAudioClip.objects.get(canonical_syllable="ma", tone=1)
        c2 = PinyinAudioClip.objects.get(canonical_syllable="ma", tone=2)
        assert ac.patch(f"/api/v1/moyun/admin/pinyin-clips/{c2.id}/", {"tone": 1}, format="json").status_code == 409

        # P2-05: Published CourseLevel locks slug/hsk_band
        assert ac.patch(f"/api/v1/moyun/admin/course-levels/{ls.level.id}/", {"slug": "hsk-renamed"}, format="json").status_code == 409

        # P2-06: Multi-char entry in chars[] rejected
        draft_ls.objectives_json = ["Obj"]
        draft_ls.vocab_json = [{"hans": "你"}]
        draft_ls.grammar_json = [{"card_kind": "grammar_point", "title_en": "G"}]
        draft_ls.quiz_json = [{"options": ["a", "b"], "answer_index": True}]
        draft_ls.lines_json = [{"line_index": 2, "chars": [{"hans": "你abc", "hant": "你", "pinyin": "nǐ"}]}]
        errs, _ = validate_course_lesson_for_publish(draft_ls)
        assert any("contiguous 0-based" in e for e in errs)
        assert any("single CJK character" in e for e in errs)
        assert any("answer_index" in e for e in errs)

        # P2-07: Public 410 includes alternatives; sync counts dedupe as skipped; empty course_progress.json == []
        draft_ls.status = "unpublished"
        draft_ls.unpublish_reason = "QA hold"
        draft_ls.save(update_fields=["status", "unpublish_reason"])
        pub = APIClient()
        pub.credentials(HTTP_X_TENANT_ID=str(ls.tenant_id))
        r410 = pub.get(f"/api/v1/moyun/courses/levels/{ls.level.slug}/lessons/{draft_ls.slug}/")
        assert r410.status_code == 410
        assert "alternatives" in (r410.json().get("data") or r410.json().get("extra") or r410.json())

        # Empty export includes course_progress.json == []
        m = Member.objects.create(tenant=ls.tenant, username="m_empty", email="empty@example.com")
        MoyunMemberProfile.objects.create(tenant=ls.tenant, member=m)
        exp = DataExportRequest.objects.create(tenant=ls.tenant, member=m, status="processing")
        build_export_zip(exp.id)
        exp.refresh_from_db()
        with zipfile.ZipFile(resolve_private_path(exp.zip_path)) as zf:
            assert json.loads(zf.read("course_progress.json").decode("utf-8")) == []

        # Sync dedupe increments skipped on duplicate client_submission_id
        mc = APIClient()
        mc.credentials(HTTP_X_TENANT_ID=str(ls.tenant_id))
        mc.force_authenticate(user=m)
        s_res = mc.post(
            "/api/v1/moyun/courses/progress/sync/",
            {
                "items": [
                    {"lesson_id": str(ls.id), "completed": True, "quiz_score": 90, "client_submission_id": "dup-1"},
                    {"lesson_id": str(ls.id), "completed": True, "quiz_score": 90, "client_submission_id": "dup-1"},
                ]
            },
            format="json",
        )
        assert s_res.status_code == 200
        assert s_res.json()["data"]["merged"] == 1
        assert s_res.json()["data"]["skipped"] == 1

        # Pinyin public list sets Cache-Control max-age=3600
        c1.audio_path = "moyun/public/pinyin/ma-t1-test.mp3"
        c1.save(update_fields=["audio_path"])
        py_res = pub.get("/api/v1/moyun/courses/pinyin-clips/")
        assert py_res.status_code == 200
        assert "max-age=3600" in py_res.get("Cache-Control", "")

        # Upload invalid PDF magic rejected with 400
        draft_ls.status = "draft"
        draft_ls.save(update_fields=["status"])
        bad_pdf = SimpleUploadedFile("fake.pdf", b"not a pdf", content_type="application/pdf")
        assert ac.post(
            f"/api/v1/moyun/admin/course-lessons/{draft_ls.id}/upload-media/",
            {"kind": "hans-a4", "file": bad_pdf},
            format="multipart",
        ).status_code == 400

        # media-preview returns 401 when unauthenticated
        assert pub.get(f"/api/v1/moyun/admin/course-lessons/{draft_ls.id}/media-preview/audio-normal/").status_code == 401
