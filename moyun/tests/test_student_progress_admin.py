import json
import zipfile

import pytest
from django.core.management import call_command
from django.test import override_settings
from rest_framework.test import APIClient

from common.models import Config
from menus.models import Menu
from moyun.models import (
    CourseLesson,
    CourseLevel,
    CourseProgress,
    DataExportRequest,
    MoyunMemberProfile,
)
from moyun.services.export_service import build_export_zip
from moyun.services.storage import resolve_private_path
from tenants.models import Tenant
from users.models import Member, User


@pytest.mark.django_db
def test_step_tracking_manual_toggle_and_export_fields(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        DEBUG=True,
    ):
        call_command("init_moyun")
        call_command("seed_courses_phase1")
        lessons = list(
            CourseLesson.objects.select_related("level")
            .filter(status="published", level__status="published")
            .order_by("level__sort_order", "unit_number", "lesson_order")[:2]
        )
        ls1, ls2 = lessons[0], lessons[1]
        m = Member.objects.create(tenant=ls1.tenant, username="step_user", email="step@example.com")
        MoyunMemberProfile.objects.create(tenant=ls1.tenant, member=m)

        client = APIClient()
        client.credentials(HTTP_X_TENANT_ID=str(ls1.tenant_id))
        client.force_authenticate(user=m)
        p_url = f"/api/v1/moyun/courses/lessons/{ls1.id}/progress/"

        # Reject bool/invalid step and completed_steps
        assert client.post(p_url, {"current_step": True}, format="json").status_code == 400
        assert client.post(p_url, {"current_step": 7}, format="json").status_code == 400
        assert client.post(p_url, {"completed_steps": [1, True]}, format="json").status_code == 400
        assert client.post(p_url, {"completed_steps": "1,2"}, format="json").status_code == 400
        assert client.post(p_url, {"completion_source": "hack"}, format="json").status_code == 400

        # Step-only save sets status=in_progress without bumping quiz attempts
        r_step = client.post(p_url, {"current_step": 4, "completed_steps": [1, 2, 2, 3]}, format="json")
        assert r_step.status_code == 200
        d = r_step.json()["data"]
        assert d["current_step"] == 4
        assert d["completed_steps"] == [1, 2, 3]
        assert d["attempts"] == 0
        assert d["status"] == "in_progress"
        assert d["completed_at"] is None

        # Manual complete does NOT bump attempts and sets completion_source="manual"
        r_manual = client.post(p_url, {"completed": True}, format="json")
        assert r_manual.status_code == 200
        dm = r_manual.json()["data"]
        assert dm["completed_at"] is not None
        assert dm["completion_source"] == "manual"
        assert dm["attempts"] == 0
        assert dm["status"] == "completed"

        # Quiz retry below 80% (completed=False + quiz_score=60) MUST NOT wipe completed_at
        r_quiz_low = client.post(
            p_url,
            {"completed": False, "quiz_score": 60, "client_submission_id": "low-1"},
            format="json",
        )
        assert r_quiz_low.status_code == 200
        dl = r_quiz_low.json()["data"]
        assert dl["completed_at"] is not None
        assert dl["best_quiz_score"] == 60
        assert dl["attempts"] == 1

        # Passing quiz upgrades completion_source to "quiz"
        r_quiz_pass = client.post(
            p_url,
            {"completed": True, "quiz_score": 90, "client_submission_id": "pass-1"},
            format="json",
        )
        assert r_quiz_pass.status_code == 200
        dp = r_quiz_pass.json()["data"]
        assert dp["completion_source"] == "quiz"
        assert dp["best_quiz_score"] == 90
        assert dp["attempts"] == 2

        # Explicit manual uncomplete (completed=False without quiz_score) clears completed_at
        r_un = client.post(p_url, {"completed": False}, format="json")
        assert r_un.status_code == 200
        du = r_un.json()["data"]
        assert du["completed_at"] is None
        assert du["completion_source"] == ""
        assert du["status"] == "in_progress"

        # Sync merges step + completed_steps monotonically and keeps existing completion
        r_sync = client.post(
            "/api/v1/moyun/courses/progress/sync/",
            {
                "items": [
                    {
                        "lesson_id": str(ls1.id),
                        "current_step": 2,  # lower than existing 4 -> stays 4
                        "completed_steps": [4],
                    },
                    {
                        "lesson_id": str(ls2.id),
                        "current_step": 3,
                        "completed_steps": [1, 2],
                    },
                    {
                        "lesson_id": str(ls2.id),
                        "current_step": True,  # invalid -> skipped
                    },
                ]
            },
            format="json",
        )
        assert r_sync.status_code == 200
        sd = r_sync.json()["data"]
        assert sd["skipped"] == 1
        by_id = {row["lesson_id"]: row for row in sd["progress"]}
        assert by_id[str(ls1.id)]["current_step"] == 4
        assert by_id[str(ls1.id)]["completed_steps"] == [1, 2, 3, 4]
        assert by_id[str(ls2.id)]["current_step"] == 3
        assert by_id[str(ls2.id)]["completed_steps"] == [1, 2]

        # Export zip keeps strict 6 top-level keys in data.json and includes new fields in course_progress.json
        exp = DataExportRequest.objects.create(tenant=ls1.tenant, member=m, status="processing")
        build_export_zip(exp.id)
        exp.refresh_from_db()
        with zipfile.ZipFile(resolve_private_path(exp.zip_path)) as zf:
            d_json = json.loads(zf.read("data.json").decode("utf-8"))
            assert len(d_json.keys()) == 6
            cp_json = json.loads(zf.read("course_progress.json").decode("utf-8"))
            cp_by_id = {item["lesson_id"]: item for item in cp_json}
            assert cp_by_id[str(ls1.id)]["current_step"] == 4
            assert cp_by_id[str(ls1.id)]["completed_steps"] == [1, 2, 3, 4]


@pytest.mark.django_db
def test_admin_student_progress_list_detail_filters_isolation_and_menu(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        DEBUG=True,
    ):
        Config.objects.create(
            name="Super Admin Menu",
            key="super_admin_menu",
            type="menu",
            is_active=True,
            value=[],
        )
        call_command("init_moyun")
        call_command("init_moyun", grant_existing_app_admins=True)
        call_command("seed_courses_phase1")

        # Dynamic menu registered idempotently
        assert Menu.objects.filter(code="moyun_student_progress").count() == 1
        assert Menu.objects.get(code="moyun_student_progress").path == "/moyun/student-progress"

        level = CourseLevel.objects.filter(status="published").order_by("sort_order").first()
        lessons = list(
            CourseLesson.objects.filter(tenant=level.tenant, status="published", level__status="published").order_by(
                "level__sort_order", "unit_number", "lesson_order"
            )
        )
        assert len(lessons) >= 2
        ls_done = lessons[0]
        ls_prog = lessons[1]

        s_done = Member.objects.create(
            tenant=level.tenant, username="alice", email="alice@example.com", nick_name="Alice Chen"
        )
        s_prog = Member.objects.create(
            tenant=level.tenant, username="bob", email="bob@example.com", nick_name="Bob Lin"
        )
        s_idle = Member.objects.create(
            tenant=level.tenant, username="carol", email="carol@example.com", nick_name="Carol Wu"
        )
        MoyunMemberProfile.objects.create(
            tenant=level.tenant,
            member=s_done,
            study_activity_json={
                "readWorks": {"poetry:shan-xing": {"slug": "shan-xing", "channel": "poetry", "title": "山行"}},
                "completedQuizzes": {},
                "practicedChars": {"道": {"char": "道", "count": 2}},
            },
        )
        CourseProgress.objects.create(
            tenant=level.tenant,
            member=s_done,
            lesson=ls_done,
            completed_at="2026-12-29T08:00:00Z",
            current_step=6,
            completed_steps_json=[1, 2, 3, 4, 5, 6],
            completion_source="quiz",
            best_quiz_score=95,
            attempts=1,
        )
        CourseProgress.objects.create(
            tenant=level.tenant,
            member=s_prog,
            lesson=ls_prog,
            current_step=3,
            completed_steps_json=[1, 2],
            best_quiz_score=0,
            attempts=0,
        )

        # Other tenant member must NEVER appear
        other_tenant = Tenant.objects.create(name="Other", code="other-stu-t")
        other_member = Member.objects.create(
            tenant=other_tenant, username="outsider", email="out@example.com"
        )

        # Unauthenticated -> 401; member -> 403
        anon = APIClient()
        assert anon.get("/api/v1/moyun/admin/student-progress/").status_code == 401
        member_client = APIClient()
        member_client.credentials(HTTP_X_TENANT_ID=str(level.tenant_id))
        member_client.force_authenticate(user=s_done)
        assert member_client.get("/api/v1/moyun/admin/student-progress/").status_code == 403

        # Admin list & filters
        admin = User.objects.create_superuser(
            username="prog_admin", email="prog_admin@example.com", password="pw"
        )
        ac = APIClient()
        ac.force_authenticate(user=admin)

        r_all = ac.get("/api/v1/moyun/admin/student-progress/")
        assert r_all.status_code == 200
        data_all = r_all.json()["data"]
        assert data_all["summary"]["total_students"] == 3
        assert data_all["summary"]["active_students"] == 2
        assert data_all["summary"]["students_with_completions"] == 1
        assert data_all["summary"]["total_published_lessons"] == len(lessons)
        assert data_all["summary"]["total_lesson_completions"] == 1
        ids = {row["member_id"] for row in data_all["results"]}
        assert ids == {s_done.id, s_prog.id, s_idle.id}
        assert other_member.id not in ids

        row_alice = next(r for r in data_all["results"] if r["member_id"] == s_done.id)
        assert row_alice["completed_count"] == 1
        assert row_alice["avg_quiz_score"] == 95
        assert row_alice["read_works_count"] == 1
        assert row_alice["practiced_chars_count"] == 1

        row_bob = next(r for r in data_all["results"] if r["member_id"] == s_prog.id)
        assert row_bob["completed_count"] == 0
        assert row_bob["in_progress_count"] == 1
        assert row_bob["avg_quiz_score"] is None

        # Search + status filters
        r_q = ac.get("/api/v1/moyun/admin/student-progress/?q=alice").json()["data"]
        assert [r["member_id"] for r in r_q["results"]] == [s_done.id]
        r_comp = ac.get("/api/v1/moyun/admin/student-progress/?status=completed_any").json()["data"]
        assert [r["member_id"] for r in r_comp["results"]] == [s_done.id]
        r_idle = ac.get("/api/v1/moyun/admin/student-progress/?status=not_started").json()["data"]
        assert [r["member_id"] for r in r_idle["results"]] == [s_idle.id]

        # Detail includes all published lessons (completed, in_progress, not_started)
        r_det = ac.get(f"/api/v1/moyun/admin/student-progress/{s_done.id}/")
        assert r_det.status_code == 200
        det = r_det.json()["data"]
        assert det["summary"]["completed_count"] == 1
        assert det["summary"]["not_started_count"] == len(lessons) - 1
        assert len(det["lessons"]) == len(lessons)
        by_lid = {ls["lesson_id"]: ls for ls in det["lessons"]}
        assert by_lid[str(ls_done.id)]["status"] == "completed"
        assert by_lid[str(ls_done.id)]["completion_source"] == "quiz"
        assert by_lid[str(ls_prog.id)]["status"] == "not_started"

        # Status filter inside detail
        r_det_comp = ac.get(f"/api/v1/moyun/admin/student-progress/{s_done.id}/?status=completed").json()["data"]
        assert len(r_det_comp["lessons"]) == 1

        # Cross-tenant member detail -> 404
        assert ac.get(f"/api/v1/moyun/admin/student-progress/{other_member.id}/").status_code == 404
