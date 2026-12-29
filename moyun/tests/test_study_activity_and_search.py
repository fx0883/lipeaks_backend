import json
import os
import tempfile
import zipfile
from unittest.mock import patch

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from moyun.constants import CONTENT_STATUS_PUBLISHED, DELETE_PROCESSING
from moyun.models import (
    AccountDeletionRequest,
    DataExportRequest,
    GuideArticle,
    HanziEntry,
    MoyunMemberProfile,
    ReadingWork,
)
from moyun.services.export_service import build_export_zip
from moyun.services.profile import get_or_create_moyun_profile
from moyun.services.tenant import get_moyun_tenant
from tenants.models import Tenant, TenantQuota
from users.models import Member


@override_settings(
    MOYUN_PRIVATE_MEDIA_ROOT=tempfile.mkdtemp(prefix="moyun_test_priv_"),
)
class StudyActivityAndSearchTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.filter(code="moyun").first()
        if not self.tenant:
            self.tenant = Tenant.objects.create(
                name="MOYUN",
                code="moyun",
                status="active",
            )
            TenantQuota.objects.get_or_create(tenant=self.tenant, defaults={"max_users": 10000})
        self.member = Member.objects.create_user(
            username="m_test_activity_user",
            email="activity@example.com",
            password="StrongPassword123!",
            tenant=self.tenant,
        )
        self.profile = get_or_create_moyun_profile(self.tenant, self.member)
        self.client = APIClient()
        self.client.defaults["HTTP_X_TENANT_ID"] = str(self.tenant.id)
        self.client.force_authenticate(user=self.member)

    def test_study_activity_merge_and_removal(self):
        # Initial sync pushes readWork + quiz + practicedChar
        resp = self.client.post(
            "/api/v1/moyun/account/study-activity/sync/",
            {
                "readWorks": {
                    "mengxue:ren-zhi-chu": {
                        "slug": "ren-zhi-chu",
                        "channel": "mengxue",
                        "title": "人之初",
                        "href": "/mengxue/san-zi-jing/ren-zhi-chu/",
                        "readAt": "2026-12-29T08:00:00Z",
                    }
                },
                "completedQuizzes": {
                    "ren-zhi-chu": {
                        "slug": "ren-zhi-chu",
                        "title": "人之初",
                        "score": 2,
                        "total": 3,
                        "completedAt": "2026-12-29T08:01:00Z",
                    }
                },
                "practicedChars": {
                    "道": {"char": "道", "codepointHex": "9053", "count": 2, "lastAt": "2026-12-29T08:02:00Z"}
                },
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json().get("data", resp.json())
        self.assertIn("mengxue:ren-zhi-chu", data["readWorks"])
        self.assertEqual(data["completedQuizzes"]["ren-zhi-chu"]["score"], 2)
        self.assertEqual(data["practicedChars"]["道"]["count"], 2)

        # Second device merges higher quiz score, higher practice count, and removes readWork
        resp2 = self.client.post(
            "/api/v1/moyun/account/study-activity/sync/",
            {
                "readWorks": {},
                "removedReadKeys": ["mengxue:ren-zhi-chu"],
                "completedQuizzes": {
                    "ren-zhi-chu": {
                        "slug": "ren-zhi-chu",
                        "title": "人之初",
                        "score": 3,
                        "total": 3,
                        "completedAt": "2026-12-29T09:00:00Z",
                    }
                },
                "practicedChars": {
                    "道": {"char": "道", "codepointHex": "9053", "count": 1, "lastAt": "2026-12-29T08:00:00Z"}
                },
            },
            format="json",
        )
        self.assertEqual(resp2.status_code, 200)
        merged = resp2.json().get("data", resp2.json())
        self.assertNotIn("mengxue:ren-zhi-chu", merged["readWorks"])
        self.assertEqual(merged["completedQuizzes"]["ren-zhi-chu"]["score"], 3)
        self.assertEqual(merged["practicedChars"]["道"]["count"], 2)

        # GET returns merged copy
        get_resp = self.client.get("/api/v1/moyun/account/study-activity/")
        self.assertEqual(get_resp.status_code, 200)
        fetched = get_resp.json().get("data", get_resp.json())
        self.assertEqual(fetched["completedQuizzes"]["ren-zhi-chu"]["score"], 3)

    def test_study_activity_sync_blocked_during_deletion(self):
        AccountDeletionRequest.objects.create(
            tenant=self.tenant,
            member=self.member,
            email_snapshot_hash="a" * 64,
            status=DELETE_PROCESSING,
            confirm_token_hash="b" * 64,
            confirm_expires_at="2099-01-01T00:00:00Z",
            active_member_id=self.member.id,
        )
        resp = self.client.post(
            "/api/v1/moyun/account/study-activity/sync/",
            {"readWorks": {}, "completedQuizzes": {}, "practicedChars": {}},
            format="json",
        )
        self.assertEqual(resp.status_code, 409)

    def test_export_zip_keeps_6_keys_and_emits_study_activity_json(self):
        self.profile.study_activity_json = {
            "readWorks": {
                "poetry:jing-ye-si": {
                    "slug": "jing-ye-si",
                    "channel": "poetry",
                    "title": "静夜思",
                    "href": "/poetry/jing-ye-si/",
                    "readAt": "2026-12-29T08:00:00Z",
                }
            },
            "completedQuizzes": {},
            "practicedChars": {"月": {"char": "月", "codepointHex": "6708", "count": 3, "lastAt": "2026-12-29T08:00:00Z"}},
        }
        self.profile.save(update_fields=["study_activity_json"])
        exp = DataExportRequest.objects.create(
            tenant=self.tenant,
            member=self.member,
            status="processing",
        )
        build_export_zip(exp.id)
        exp.refresh_from_db()
        self.assertEqual(exp.status, "ready")
        from moyun.services.storage import resolve_private_path

        abs_zip = resolve_private_path(exp.zip_path)
        self.assertTrue(os.path.isfile(abs_zip))
        with zipfile.ZipFile(abs_zip, "r") as zf:
            names = set(zf.namelist())
            self.assertIn("data.json", names)
            self.assertIn("course_progress.json", names)
            self.assertIn("study_activity.json", names)
            data_json = json.loads(zf.read("data.json").decode("utf-8"))
            self.assertEqual(
                set(data_json.keys()),
                {
                    "export_generated_at",
                    "download_expires_at",
                    "account_email",
                    "preferences",
                    "worksheet_records",
                    "worksheet_files",
                },
            )
            study_json = json.loads(zf.read("study_activity.json").decode("utf-8"))
            self.assertIn("poetry:jing-ye-si", study_json["readWorks"])
            self.assertEqual(study_json["practicedChars"]["月"]["count"], 3)

    def test_search_index_endpoint_indexes_deep_content(self):
        ReadingWork.objects.create(
            tenant=self.tenant,
            channel="poetry",
            slug="test-moon-poem",
            tradition="tang_shi",
            literary_form="jueju_5",
            title_hans="静夜思",
            title_en="Quiet Night",
            author_hans="李白",
            author_en="Li Bai",
            lines_json=[
                {"line_index": 0, "chars": [{"hans": "床", "hant": "床"}, {"hans": "前", "hant": "前"}, {"hans": "明", "hant": "明"}, {"hans": "月", "hant": "月"}, {"hans": "光", "hant": "光"}]}
            ],
            status=CONTENT_STATUS_PUBLISHED,
        )
        HanziEntry.objects.create(
            tenant=self.tenant,
            codepoint_hex="6708",
            char_hans="月",
            char_hant="月",
            primary_pinyin="yuè",
            primary_zhuyin="ㄩㄝˋ",
            summary_en="Moon and month.",
            ancient_modern_meanings_json={"ancient": "crescent moon", "modern": "calendar month"},
            components_json={"radical": "月", "parts": ["月"]},
            status=CONTENT_STATUS_PUBLISHED,
        )
        GuideArticle.objects.create(
            tenant=self.tenant,
            slug="test-reading-guide",
            title_en="Reading Guide",
            title_zh="精读指南",
            summary_en="Steps for reading.",
            body_markdown="# Reading Guide\n\n## Four-Step Loop\n\nListen twice.",
            status=CONTENT_STATUS_PUBLISHED,
        )
        pub = APIClient()
        pub.defaults["HTTP_X_TENANT_ID"] = str(self.tenant.id)
        resp = pub.get("/api/v1/moyun/search-index/")
        self.assertEqual(resp.status_code, 200)
        items = (resp.json().get("data", resp.json())).get("items", [])
        poem = next((i for i in items if i["id"] == "poetry-test-moon-poem"), None)
        self.assertIsNotNone(poem)
        self.assertIn("床前明月光", poem["keywords"])
        hanzi = next((i for i in items if i["id"] == "hanzi-6708"), None)
        self.assertIsNotNone(hanzi)
        self.assertIn("crescent moon", hanzi["keywords"])
        guide = next((i for i in items if i["id"] == "guide-test-reading-guide"), None)
        self.assertIsNotNone(guide)
        self.assertIn("Four-Step Loop", guide["keywords"])
