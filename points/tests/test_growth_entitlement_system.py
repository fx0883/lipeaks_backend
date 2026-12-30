"""
Comprehensive verification suite for the multi-tenant, application-scoped
Growth, Entitlement, Achievement, Points Rule, Quota, Check-in, VIP Tag,
Dynamic Menu & Security system.

Covers:
- SEC-01~07: Role matrix (Member/Viewer/Editor/Admin/Owner/SuperAdmin),
  soft-deleted UserApplication, upload icon SVG/magic-byte validation, cross-tenant/app IDOR
- VIP-APP-01~03: App-scoped VIP tags, same tag_code across apps, revoke & lazy expiry
- STD-API-01: Standard {success, code, message, data} envelope & error codes (4410/4411)
- MENU-01~03: 14 preset menus, leaf-only UserMenu ancestor resolution, app_admin whitelist
- CON-01~05: Idempotency keys, repeat resource free access, check-in dedup, MySQL thread concurrency
- CAC-01~04: APICacheMiddleware blacklist, no-store bypass, LocMem bypass, version key invalidation
- E2E-01: Full content_learning_v1 journey (Lv1 -> 429 -> repeat free -> checkin/read/FIRST_READ -> Lv2 -> VIP -> revoke)
- SIGNAL-01: Member hard-delete signal cleanup
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import close_old_connections, connection
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from applications.models import Application, UserApplication
from common.exceptions import EntitlementLockedException, QuotaExceededException
from common.middleware.api_cache_middleware import APICacheMiddleware
from menus.models import Menu, UserMenu
from points.models import (
    AppAchievementDefinition,
    AppFeatureDefinition,
    AppGrowthConfig,
    ApplicationUserLevel,
    AppPointsRule,
    AppUserPointsAccount,
    MemberAppAchievement,
    MemberAppEntitlementGrant,
    MemberAppQuotaUsage,
    PointsBehaviorEvent,
    TenantUserPoints,
    TenantUserTypeTag,
    UserTypeTag,
)
from points.services.app_points_ledger import AppPointsLedgerService
from points.services.blueprint_service import BlueprintService
from points.services.checkin_service import CheckinService
from points.services.entitlement_cache import EntitlementCache, is_shared_cache_backend
from points.services.entitlement_resolver import EntitlementResolver
from points.services.growth_clock import AppGrowthClock
from points.services.growth_events import GrowthEventService
from points.services.quota_service import QuotaService
from points.services.vip_service import VipExpirationService
from tenants.models import Tenant
from users.models import Member, User

VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4"
    b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _make_client(user, tenant_id=None, app_id=None):
    c = APIClient()
    if user is not None:
        c.force_authenticate(user=user)
    creds = {"HTTP_HOST": "localhost"}
    if tenant_id is not None:
        creds["HTTP_X_TENANT_ID"] = str(tenant_id)
    if app_id is not None:
        creds["HTTP_X_APPLICATION_ID"] = str(app_id)
    c.credentials(**creds)
    return c


class GrowthEntitlementBaseMixin:
    def _setup_fixtures(self):
        self.tenant_a = Tenant.objects.create(name="Tenant A", code="t_growth_a", status="active")
        self.tenant_b = Tenant.objects.create(name="Tenant B", code="t_growth_b", status="active")
        quota_a = self.tenant_a.ensure_quota()
        quota_a.max_users = 50
        quota_a.max_admins = 20
        quota_a.save(update_fields=["max_users", "max_admins"])

        self.app_a1 = Application.objects.create(
            tenant=self.tenant_a, name="App A1", code="app_a1", status="active"
        )
        self.app_a2 = Application.objects.create(
            tenant=self.tenant_a, name="App A2", code="app_a2", status="active"
        )
        self.app_b1 = Application.objects.create(
            tenant=self.tenant_b, name="App B1", code="app_b1", status="active"
        )

        self.super_admin = User.objects.create_user(
            username="sa_growth",
            email="sa_growth@example.com",
            password="Password123!",
            is_admin=True,
            is_super_admin=True,
            admin_type="tenant_owner",
            tenant=self.tenant_a,
        )
        self.owner_a = User.objects.create_user(
            username="owner_a",
            email="owner_a@example.com",
            password="Password123!",
            is_admin=True,
            admin_type="tenant_owner",
            tenant=self.tenant_a,
        )
        self.app_admin = User.objects.create_user(
            username="app_admin_a1",
            email="app_admin_a1@example.com",
            password="Password123!",
            is_admin=True,
            admin_type="app_admin",
            tenant=self.tenant_a,
        )
        self.editor = User.objects.create_user(
            username="editor_a1",
            email="editor_a1@example.com",
            password="Password123!",
            is_admin=True,
            admin_type="app_admin",
            tenant=self.tenant_a,
        )
        self.viewer = User.objects.create_user(
            username="viewer_a1",
            email="viewer_a1@example.com",
            password="Password123!",
            is_admin=True,
            admin_type="app_admin",
            tenant=self.tenant_a,
        )
        self.revoked_admin = User.objects.create_user(
            username="revoked_a1",
            email="revoked_a1@example.com",
            password="Password123!",
            is_admin=True,
            admin_type="app_admin",
            tenant=self.tenant_a,
        )

        UserApplication.objects.create(tenant=self.tenant_a, user=self.app_admin, application=self.app_a1, role="admin")
        UserApplication.objects.create(tenant=self.tenant_a, user=self.editor, application=self.app_a1, role="editor")
        UserApplication.objects.create(tenant=self.tenant_a, user=self.viewer, application=self.app_a1, role="viewer")
        ua_revoked = UserApplication.objects.create(
            tenant=self.tenant_a, user=self.revoked_admin, application=self.app_a1, role="admin"
        )
        ua_revoked.is_deleted = True
        ua_revoked.save(update_fields=["is_deleted"])

        self.member_a = Member.objects.create_user(
            username="member_a",
            email="member_a@example.com",
            password="Password123!",
            tenant=self.tenant_a,
        )
        self.member_b = Member.objects.create_user(
            username="member_b",
            email="member_b@example.com",
            password="Password123!",
            tenant=self.tenant_b,
        )


class GrowthEntitlementSystemTests(GrowthEntitlementBaseMixin, TestCase):
    def setUp(self):
        cache.clear()
        self._setup_fixtures()
        BlueprintService.apply_blueprint(self.tenant_a, self.app_a1, "content_learning_v1", enable_growth=True)
        BlueprintService.apply_blueprint(self.tenant_a, self.app_a2, "content_learning_v1", enable_growth=True)
        self.owner_client = _make_client(self.owner_a, self.tenant_a.id, self.app_a1.id)
        self.member_client = _make_client(self.member_a, self.tenant_a.id, self.app_a1.id)

    # ---------- SEC-01~07 ----------
    def test_sec_01_member_forbidden_on_admin_endpoints(self):
        _, acct = AppPointsLedgerService.ensure_account(self.tenant_a, self.app_a1, self.member_a)
        ach = AppAchievementDefinition.objects.filter(application=self.app_a1).first()
        tag = UserTypeTag.objects.filter(application=self.app_a1).first()
        usage = MemberAppQuotaUsage.objects.create(
            tenant=self.tenant_a,
            application=self.app_a1,
            member=self.member_a,
            bucket_key="feat:1",
            period_type="daily",
            period_key="2026-12-30",
            used_count=2,
        )

        checks = [
            self.member_client.post(f"/api/v1/points/app-accounts/{acct.id}/adjust/", {"points": 100}),
            self.member_client.post("/api/v1/points/app-levels/", {"application": self.app_a1.id, "level_name": "X", "level_code": "X", "level_order": 9, "min_points": 999}),
            self.member_client.post("/api/v1/points/checkin-configs/", {"application": self.app_a1.id, "name": "hack", "cycle_days": 7}),
            self.member_client.post("/api/v1/points/app-features/", {"application": self.app_a1.id, "feature_code": "hack", "feature_name": "hack"}),
            self.member_client.post("/api/v1/points/app-vip-tags/", {"application": self.app_a1.id, "tag_code": "HACK", "tag_name": "hack"}),
            self.member_client.post("/api/v1/points/app-member-vip-tags/grant/", {"application": self.app_a1.id, "member": self.member_a.id, "tag": tag.id}),
            self.member_client.post("/api/v1/points/app-member-achievements/manual-award/", {"application": self.app_a1.id, "member": self.member_a.id, "achievement": ach.id}),
            self.member_client.post(f"/api/v1/points/app-quota-usages/{usage.id}/reset/"),
        ]
        for res in checks:
            self.assertEqual(res.status_code, 403, f"Expected 403, got {res.status_code}: {res.content}")

    def test_sec_02_member_cannot_mutate_total_points_via_patch(self):
        _, acct = AppPointsLedgerService.ensure_account(self.tenant_a, self.app_a1, self.member_a)
        res = self.member_client.patch(
            f"/api/v1/points/app-accounts/{acct.id}/",
            {"total_points": 999999, "available_points": 999999},
            format="json",
        )
        self.assertEqual(res.status_code, 403)
        acct.refresh_from_db()
        self.assertEqual(acct.total_points, 0)
        self.assertEqual(acct.available_points, 0)

    def test_sec_03_viewer_and_soft_deleted_app_admin_blocked_on_writes(self):
        viewer_client = _make_client(self.viewer, self.tenant_a.id, self.app_a1.id)
        revoked_client = _make_client(self.revoked_admin, self.tenant_a.id, self.app_a1.id)

        payload = {
            "application": self.app_a1.id,
            "feature_code": "viewer_hack",
            "feature_name": "Viewer Hack",
        }
        self.assertEqual(viewer_client.post("/api/v1/points/app-features/", payload, format="json").status_code, 403)
        self.assertEqual(revoked_client.post("/api/v1/points/app-features/", payload, format="json").status_code, 403)
        # Soft-deleted app admin is completely rejected (403)
        list_res = revoked_client.get(f"/api/v1/points/app-features/?application={self.app_a1.id}")
        self.assertEqual(list_res.status_code, 403)

    def test_sec_04_editor_allowed_feature_edit_blocked_on_admin_only_actions(self):
        editor_client = _make_client(self.editor, self.tenant_a.id, self.app_a1.id)
        _, acct = AppPointsLedgerService.ensure_account(self.tenant_a, self.app_a1, self.member_a)
        ach = AppAchievementDefinition.objects.filter(application=self.app_a1).first()
        tag = UserTypeTag.objects.filter(application=self.app_a1).first()
        feat = AppFeatureDefinition.objects.filter(application=self.app_a1).first()
        usage = MemberAppQuotaUsage.objects.create(
            tenant=self.tenant_a,
            application=self.app_a1,
            member=self.member_a,
            bucket_key=f"feat:{feat.id}",
            period_type="daily",
            period_key="2026-12-30",
            used_count=1,
        )

        # Editor CAN create/update feature definitions
        ok_res = editor_client.post(
            "/api/v1/points/app-features/",
            {"application": self.app_a1.id, "feature_code": "editor_feat", "feature_name": "Editor Feat"},
            format="json",
        )
        self.assertIn(ok_res.status_code, (200, 201), ok_res.content)
        created_id = ok_res.data["data"]["id"]

        # Editor CANNOT invoke admin-only actions or DELETE
        blocked = [
            editor_client.delete(f"/api/v1/points/app-features/{created_id}/"),
            editor_client.post(f"/api/v1/points/app-accounts/{acct.id}/adjust/", {"points": 10}, format="json"),
            editor_client.post("/api/v1/points/app-member-vip-tags/grant/", {"application": self.app_a1.id, "member": self.member_a.id, "tag": tag.id}, format="json"),
            editor_client.post("/api/v1/points/app-member-achievements/manual-award/", {"application": self.app_a1.id, "member": self.member_a.id, "achievement": ach.id}, format="json"),
            editor_client.post(f"/api/v1/points/app-quota-usages/{usage.id}/reset/", format="json"),
            editor_client.post("/api/v1/points/growth-configs/apply-blueprint/", {"application": self.app_a1.id, "blueprint_code": "content_learning_v1"}, format="json"),
            editor_client.post("/api/v1/points/growth-configs/clone-from/", {"source_application_id": self.app_a1.id, "target_application_id": self.app_a2.id}, format="json"),
            editor_client.post("/api/v1/points/growth-configs/import-config/", {"application": self.app_a1.id, "config": {}}, format="json"),
        ]
        for res in blocked:
            self.assertEqual(res.status_code, 403, f"Expected 403 for editor, got {res.status_code}: {res.content}")

    def test_sec_05_upload_icon_rejects_svg_and_fake_png_accepts_valid_png(self):
        svg_file = SimpleUploadedFile("evil.svg", b"<svg onload=alert(1)></svg>", content_type="image/svg+xml")
        res_svg = self.owner_client.post("/api/v1/points/app-levels/upload_icon/", {"file": svg_file}, format="multipart")
        self.assertEqual(res_svg.status_code, 400)

        fake_png = SimpleUploadedFile("fake.png", b"NOT_A_REAL_PNG_HEADER", content_type="image/png")
        res_fake = self.owner_client.post("/api/v1/points/app-levels/upload_icon/", {"file": fake_png}, format="multipart")
        self.assertEqual(res_fake.status_code, 400)

        good_png = SimpleUploadedFile("badge.png", VALID_PNG_BYTES, content_type="image/png")
        res_ok = self.owner_client.post("/api/v1/points/app-levels/upload_icon/", {"file": good_png}, format="multipart")
        self.assertEqual(res_ok.status_code, 200, res_ok.content)
        self.assertTrue(res_ok.data["success"])
        self.assertIn("path", res_ok.data["data"])

    def test_sec_06_cross_tenant_and_cross_app_idor_blocked(self):
        # Owner A targeting Tenant B app -> rejected
        res_cross_tenant = self.owner_client.post(
            "/api/v1/points/app-features/",
            {"application": self.app_b1.id, "feature_code": "idor", "feature_name": "IDOR"},
            format="json",
        )
        self.assertIn(res_cross_tenant.status_code, (400, 403, 404))

        # Owner A passing X-Tenant-ID of Tenant B -> rejected
        bad_header_client = _make_client(self.owner_a, self.tenant_b.id, self.app_b1.id)
        res_hdr = bad_header_client.get("/api/v1/points/app-features/")
        self.assertIn(res_hdr.status_code, (400, 403))

        # App A1 admin targeting App A2 -> rejected
        a1_admin_client = _make_client(self.app_admin, self.tenant_a.id, self.app_a2.id)
        res_cross_app = a1_admin_client.post(
            "/api/v1/points/app-features/",
            {"application": self.app_a2.id, "feature_code": "cross_app", "feature_name": "CrossApp"},
            format="json",
        )
        self.assertEqual(res_cross_app.status_code, 403)

    # ---------- VIP-APP-01~03 ----------
    def test_vip_app_isolation_same_tag_code_revoke_and_lazy_expiry(self):
        vip_a1 = UserTypeTag.objects.get(tenant=self.tenant_a, application=self.app_a1, tag_code="VIP")
        vip_a2 = UserTypeTag.objects.get(tenant=self.tenant_a, application=self.app_a2, tag_code="VIP")
        self.assertNotEqual(vip_a1.id, vip_a2.id)
        self.assertNotEqual(vip_a1.scope_key, vip_a2.scope_key)

        # Grant VIP in App A1 only
        assignment = VipExpirationService.grant_app_vip_tag(
            tenant=self.tenant_a,
            application=self.app_a1,
            member=self.member_a,
            tag=vip_a1,
            duration_days=7,
            reason="Test grant A1",
            operator_id=self.owner_a.id,
        )
        acct_a1 = AppUserPointsAccount.objects.get(application=self.app_a1, member=self.member_a)
        ver_after_grant = acct_a1.entitlement_version

        snap_a1 = EntitlementResolver.resolve(self.tenant_a, self.app_a1, self.member_a, force_refresh=True)
        snap_a2 = EntitlementResolver.resolve(self.tenant_a, self.app_a2, self.member_a, force_refresh=True)
        self.assertEqual(snap_a1["features"]["daily_article_read"]["quota_limit"], -1)
        self.assertTrue(snap_a1["features"]["article_commentary"]["is_enabled"])
        # App A2 MUST remain Lv1 (3/day, commentary locked)
        self.assertEqual(snap_a2["features"]["daily_article_read"]["quota_limit"], 3)
        self.assertFalse(snap_a2["features"]["article_commentary"]["is_enabled"])

        # Lazy expiry (without Celery Beat): backdate granted_at & expires_at in DB (satisfies valid_expiry CHECK)
        TenantUserTypeTag.objects.filter(pk=assignment.pk).update(
            granted_at=timezone.now() - timedelta(days=2),
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        snap_expired = EntitlementResolver.resolve(self.tenant_a, self.app_a1, self.member_a, force_refresh=True)
        self.assertEqual(snap_expired["features"]["daily_article_read"]["quota_limit"], 3)
        self.assertFalse(snap_expired["features"]["article_commentary"]["is_enabled"])

        # Re-grant and revoke -> entitlement_version increments and reverts immediately
        assignment2 = VipExpirationService.grant_app_vip_tag(
            tenant=self.tenant_a,
            application=self.app_a1,
            member=self.member_a,
            tag=vip_a1,
            duration_days=30,
        )
        VipExpirationService.revoke_app_vip_tag(assignment2, reason="Refund", operator_id=self.owner_a.id)
        acct_a1.refresh_from_db()
        self.assertGreater(acct_a1.entitlement_version, ver_after_grant)
        snap_revoked = EntitlementResolver.resolve(self.tenant_a, self.app_a1, self.member_a, force_refresh=True)
        self.assertEqual(snap_revoked["features"]["daily_article_read"]["quota_limit"], 3)
        self.assertFalse(snap_revoked["features"]["article_commentary"]["is_enabled"])

    # ---------- STD-API-01 ----------
    def test_std_api_envelope_and_domain_error_codes(self):
        # 2xx admin & member endpoints strictly return {success, code, message, data}
        r_admin = self.owner_client.get(f"/api/v1/points/app-features/?application={self.app_a1.id}")
        self.assertEqual(r_admin.status_code, 200)
        for key in ("success", "code", "message", "data"):
            self.assertIn(key, r_admin.data)
        self.assertTrue(r_admin.data["success"])
        self.assertEqual(r_admin.data["code"], 2000)

        r_member = self.member_client.get("/api/v1/points/my/overview/")
        self.assertEqual(r_member.status_code, 200)
        self.assertEqual(r_member["Cache-Control"], "private, no-store")
        for key in ("success", "code", "message", "data"):
            self.assertIn(key, r_member.data)
        self.assertTrue(r_member.data["success"])
        self.assertEqual(r_member.data["code"], 2000)

        # Locked feature -> 403 / 4410
        r_locked = self.member_client.post(
            "/api/v1/points/my/entitlements/check/",
            {"feature_code": "article_commentary", "consume": False},
            format="json",
        )
        self.assertEqual(r_locked.status_code, 403)
        self.assertFalse(r_locked.data["success"])
        self.assertEqual(r_locked.data["code"], 4410)

        # Exceed quota -> 429 / 4411
        for i in range(3):
            ok = self.member_client.post(
                "/api/v1/points/my/entitlements/check/",
                {"feature_code": "daily_article_read", "resource_type": "article", "resource_id": f"std-{i}", "consume": True},
                format="json",
            )
            self.assertEqual(ok.status_code, 200)
        r_exceed = self.member_client.post(
            "/api/v1/points/my/entitlements/check/",
            {"feature_code": "daily_article_read", "resource_type": "article", "resource_id": "std-over", "consume": True},
            format="json",
        )
        self.assertEqual(r_exceed.status_code, 429)
        self.assertFalse(r_exceed.data["success"])
        self.assertEqual(r_exceed.data["code"], 4411)
        self.assertIn("upgrade_hint", r_exceed.data["data"])

    # ---------- MENU-01~03 ----------
    def test_menu_seed_leaf_ancestor_resolution_and_app_admin_whitelist(self):
        call_command("load_application_menus", "--force", "--sync-super-admin")
        parent = Menu.objects.get(code="application")
        children = Menu.objects.filter(parent=parent, is_active=True)
        self.assertEqual(children.count(), 14)

        leaf_vip = Menu.objects.get(code="application_vip_tags")
        leaf_ach = Menu.objects.get(code="application_achievements")
        app_list = Menu.objects.get(code="application_list")

        # Assign ONLY 2 leaf menus WITHOUT parent to app_admin
        UserMenu.objects.filter(user=self.app_admin).delete()
        UserMenu.objects.create(user=self.app_admin, menu=leaf_vip, is_active=True)
        UserMenu.objects.create(user=self.app_admin, menu=leaf_ach, is_active=True)
        # Even if /application/index is explicitly assigned, app_admin MUST NOT see it!
        UserMenu.objects.create(user=self.app_admin, menu=app_list, is_active=True)

        client = _make_client(self.app_admin, self.tenant_a.id)
        res = client.get("/api/v1/menus/admin/routes/")
        self.assertEqual(res.status_code, 200)
        routes = res.data["data"]
        app_route = next((r for r in routes if r["path"] == "/application"), None)
        self.assertIsNotNone(app_route, f"Expected /application ancestor route in {routes}")
        child_paths = [c["path"] for c in app_route["children"]]
        self.assertIn("/application/vip-tags", child_paths)
        self.assertIn("/application/achievements", child_paths)
        self.assertNotIn("/application/index", child_paths)
        self.assertEqual(len(child_paths), 2)

    # ---------- CON-01~03 ----------
    def test_con_idempotency_repeat_resource_free_and_checkin_dedup(self):
        # Duplicate behavior event with same idempotency_key awards once
        r1 = GrowthEventService.emit(
            tenant=self.tenant_a,
            application=self.app_a1,
            member=self.member_a,
            event_type="article_read_complete",
            target_type="article",
            target_id="art-1",
            idempotency_key="idem-art-1",
        )
        r2 = GrowthEventService.emit(
            tenant=self.tenant_a,
            application=self.app_a1,
            member=self.member_a,
            event_type="article_read_complete",
            target_type="article",
            target_id="art-1",
            idempotency_key="idem-art-1",
        )
        self.assertFalse(r1["duplicate"])
        self.assertTrue(r2["duplicate"])
        self.assertEqual(r1["points_awarded"], 35)  # 15 rule + 20 FIRST_READ achievement
        acct = AppUserPointsAccount.objects.get(application=self.app_a1, member=self.member_a)
        self.assertEqual(acct.total_points, 35)

        # Check-in dedup on same day
        c1 = CheckinService.execute_checkin(self.member_a, self.tenant_a, application=self.app_a1)
        pts_after_c1 = AppUserPointsAccount.objects.get(application=self.app_a1, member=self.member_a).total_points
        self.assertTrue(c1.get("success", True))
        with self.assertRaises(Exception):
            CheckinService.execute_checkin(self.member_a, self.tenant_a, application=self.app_a1)
        pts_after_c2 = AppUserPointsAccount.objects.get(application=self.app_a1, member=self.member_a).total_points
        self.assertEqual(pts_after_c1, pts_after_c2)

    # ---------- CAC-01~04 ----------
    def test_cac_middleware_blacklist_no_store_locmem_and_version_bump(self):
        rf = RequestFactory()
        mw = APICacheMiddleware(get_response=lambda req: HttpResponse("ok"))

        # /api/v1/points/ is blacklisted wholesale
        req_pts = rf.get("/api/v1/points/my/overview/", HTTP_X_TENANT_ID=str(self.tenant_a.id))
        self.assertFalse(mw._should_cache_request(req_pts))

        # Cache-Control: private, no-store bypasses cache write
        req_cms = rf.get("/api/v1/cms/articles/", HTTP_X_TENANT_ID=str(self.tenant_a.id))
        no_store_resp = HttpResponse('{"ok": true}', content_type="application/json")
        no_store_resp["Cache-Control"] = "private, no-store"
        with patch.object(cache, "set") as mock_set:
            mw.process_response(req_cms, no_store_resp)
            mock_set.assert_not_called()

        # LocMemCache bypasses snapshot caching
        with override_settings(
            CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
        ):
            self.assertFalse(is_shared_cache_backend())
            self.assertFalse(
                EntitlementCache.set(self.tenant_a.id, self.app_a1.id, self.member_a.id, 1, 1, {"a": 1})
            )
            self.assertIsNone(EntitlementCache.get(self.tenant_a.id, self.app_a1.id, self.member_a.id))

        # Version bumps produce distinct snapshot cache keys
        k1 = EntitlementCache.build_key(self.tenant_a.id, self.app_a1.id, self.member_a.id, 1, 1)
        new_cv = AppGrowthClock.bump_config_version(self.tenant_a.id, self.app_a1.id)
        _, acct = AppPointsLedgerService.ensure_account(self.tenant_a, self.app_a1, self.member_a)
        new_av = AppGrowthClock.bump_account_entitlement_version(acct)
        k2 = EntitlementCache.build_key(self.tenant_a.id, self.app_a1.id, self.member_a.id, new_cv, new_av)
        self.assertNotEqual(k1, k2)

    # ---------- E2E-01 ----------
    def test_e2e_content_learning_journey(self):
        # Lv1 reads 3 distinct articles -> OK
        for i in range(1, 4):
            res = QuotaService.check_and_consume(
                self.tenant_a,
                self.app_a1,
                self.member_a,
                "daily_article_read",
                resource_type="article",
                resource_id=f"a-{i}",
                consume=True,
            )
            self.assertTrue(res["allowed"])

        # Re-read article #1 -> free pass (0 consumed)
        re_read = QuotaService.check_and_consume(
            self.tenant_a,
            self.app_a1,
            self.member_a,
            "daily_article_read",
            resource_type="article",
            resource_id="a-1",
            consume=True,
        )
        self.assertTrue(re_read["already_unlocked"])
        self.assertEqual(re_read["consumed"], 0)

        # 4th distinct article -> QuotaExceededException with upgrade_hint
        with self.assertRaises(QuotaExceededException) as ctx:
            QuotaService.check_and_consume(
                self.tenant_a,
                self.app_a1,
                self.member_a,
                "daily_article_read",
                resource_type="article",
                resource_id="a-4",
                consume=True,
            )
        self.assertIn("upgrade_hint", ctx.exception.response_data)

        # Lv1 commentary is locked
        with self.assertRaises(EntitlementLockedException):
            QuotaService.check_and_consume(
                self.tenant_a, self.app_a1, self.member_a, "article_commentary", consume=False
            )

        # Earn points via reading 6 distinct articles (6*15 + FIRST_READ 20 = 110 >= 100 -> Lv2!)
        for i in range(1, 7):
            GrowthEventService.emit(
                tenant=self.tenant_a,
                application=self.app_a1,
                member=self.member_a,
                event_type="article_read_complete",
                target_type="article",
                target_id=f"a-{i}",
                idempotency_key=f"e2e-read-{i}",
            )
        acct = AppUserPointsAccount.objects.select_related("current_level").get(
            application=self.app_a1, member=self.member_a
        )
        self.assertGreaterEqual(acct.total_points, 100)
        self.assertEqual(acct.current_level.level_code, "LV2")
        self.assertTrue(
            MemberAppAchievement.objects.filter(
                application=self.app_a1, member=self.member_a, achievement__code="FIRST_READ", status="unlocked"
            ).exists()
        )

        # Lv2 unlocks commentary & raises daily_article_read quota to 15
        c_ok = QuotaService.check_and_consume(
            self.tenant_a, self.app_a1, self.member_a, "article_commentary", consume=False
        )
        self.assertTrue(c_ok["allowed"])
        snap_lv2 = EntitlementResolver.resolve(self.tenant_a, self.app_a1, self.member_a, force_refresh=True)
        self.assertEqual(snap_lv2["features"]["daily_article_read"]["quota_limit"], 15)

        # Grant App VIP tag -> unlimited quota (-1)
        vip = UserTypeTag.objects.get(tenant=self.tenant_a, application=self.app_a1, tag_code="VIP")
        assignment = VipExpirationService.grant_app_vip_tag(
            tenant=self.tenant_a, application=self.app_a1, member=self.member_a, tag=vip, duration_days=30
        )
        snap_vip = EntitlementResolver.resolve(self.tenant_a, self.app_a1, self.member_a, force_refresh=True)
        self.assertEqual(snap_vip["features"]["daily_article_read"]["quota_limit"], -1)

        # Revoke VIP -> back to Lv2 quota (15)
        VipExpirationService.revoke_app_vip_tag(assignment, reason="test revoke")
        snap_after = EntitlementResolver.resolve(self.tenant_a, self.app_a1, self.member_a, force_refresh=True)
        self.assertEqual(snap_after["features"]["daily_article_read"]["quota_limit"], 15)

    # ---------- SIGNAL-01 ----------
    def test_signal_member_hard_delete_purges_growth_records(self):
        GrowthEventService.emit(
            tenant=self.tenant_a,
            application=self.app_a1,
            member=self.member_a,
            event_type="article_read_complete",
            target_type="article",
            target_id="sig-1",
            idempotency_key="sig-idem-1",
        )
        mid = self.member_a.id
        self.member_a.delete()
        self.assertEqual(MemberAppAchievement.objects.filter(member_id=mid).count(), 0)
        self.assertEqual(PointsBehaviorEvent.objects.filter(member_id=mid).count(), 0)
        self.assertEqual(MemberAppQuotaUsage.objects.filter(member_id=mid).count(), 0)

    # ---------- MEDIA & HEADER-01 ----------
    def test_c_side_badge_urls_and_checkin_app_header_fallback(self):
        ach = AppAchievementDefinition.objects.filter(application=self.app_a1).first()
        ach.icon = "application/images/moyun/ach_first_read.png"
        ach.save(update_fields=["icon"])

        lvl = ApplicationUserLevel.objects.filter(application=self.app_a1, is_default=True).first()
        lvl.icon = "application/images/level_bronze.png"
        lvl.save(update_fields=["icon"])

        vip = UserTypeTag.objects.get(tenant=self.tenant_a, application=self.app_a1, tag_code="VIP")
        vip.tag_icon = "application/images/moyun/vip_moyun_scholar.png"
        vip.save(update_fields=["tag_icon"])
        VipExpirationService.grant_app_vip_tag(
            tenant=self.tenant_a, application=self.app_a1, member=self.member_a, tag=vip, duration_days=30
        )

        # my/achievements/ includes icon & icon_url
        r_ach = self.member_client.get("/api/v1/points/my/achievements/")
        self.assertEqual(r_ach.status_code, 200)
        items = r_ach.data["data"]["results"]
        matched = next((x for x in items if x["id"] == ach.id), None)
        self.assertIsNotNone(matched)
        self.assertEqual(matched["icon"], "application/images/moyun/ach_first_read.png")
        self.assertIn("/media/application/images/moyun/ach_first_read.png", matched["icon_url"])

        # my/entitlements/ includes tag_icon/tag_icon_url & level.icon_url
        r_ent = self.member_client.get("/api/v1/points/my/entitlements/")
        self.assertEqual(r_ent.status_code, 200)
        ent_data = r_ent.data["data"]
        self.assertEqual(ent_data["level"]["icon_url"], "/media/application/images/level_bronze.png")
        self.assertEqual(ent_data["active_vip_tags"][0]["tag_icon"], "application/images/moyun/vip_moyun_scholar.png")
        self.assertEqual(ent_data["active_vip_tags"][0]["tag_icon_url"], "/media/application/images/moyun/vip_moyun_scholar.png")

        # checkin/status/ resolves app via X-Application-ID header (no ?application_id= query)
        r_chk = self.member_client.get("/api/v1/points/checkin/status/")
        self.assertEqual(r_chk.status_code, 200)
        self.assertEqual(r_chk["Cache-Control"], "private, no-store")
        self.assertIn("calendar", r_chk.data.get("data", r_chk.data))


class GrowthQuotaConcurrencyMySQLTests(GrowthEntitlementBaseMixin, TransactionTestCase):
    """CON-04/05: Real multi-thread quota deduction test on MySQL 8.4 (row-level SELECT FOR UPDATE)."""

    def test_concurrent_quota_allows_exact_limit_zero_deadlocks(self):
        if connection.vendor != "mysql":
            self.skipTest("Multi-thread SELECT FOR UPDATE quota concurrency test requires MySQL")

        self._setup_fixtures()
        BlueprintService.apply_blueprint(self.tenant_a, self.app_a1, "content_learning_v1", enable_growth=True)
        AppPointsLedgerService.ensure_account(self.tenant_a, self.app_a1, self.member_a)

        def worker(idx):
            close_old_connections()
            try:
                QuotaService.check_and_consume(
                    self.tenant_a,
                    self.app_a1,
                    self.member_a,
                    "daily_article_read",
                    resource_type="article",
                    resource_id=f"conc-{idx}",
                    consume=True,
                )
                return "ok"
            except QuotaExceededException:
                return "quota_exceeded"
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=5) as pool:
            outcomes = list(pool.map(worker, range(5)))

        self.assertEqual(outcomes.count("ok"), 3, f"Expected 3 ok, got {outcomes}")
        self.assertEqual(outcomes.count("quota_exceeded"), 2, f"Expected 2 exceeded, got {outcomes}")
