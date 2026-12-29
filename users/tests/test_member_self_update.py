import io
import os
import tempfile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient
from rest_framework import status

from users.models import Member
from tenants.models import Tenant


def _make_png_bytes(size=(16, 16), color=(200, 62, 27)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color)
    img.save(buf, format="PNG")
    return buf.getvalue()


class MemberSelfUpdateTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        # Create tenant and member
        self.tenant = Tenant.objects.create(name="Tenant X", code="tx", status="active")
        self.moyun_tenant = Tenant.objects.create(name="MOYUN", code="moyun", status="active")
        self.member = Member.objects.create(
            username="self_user",
            email="self@example.com",
            tenant=self.tenant,
            is_active=True,
            is_deleted=False,
            nick_name="Old Nick",
            phone="13800000000",
        )
        self.member.set_password("SelfPass123!")
        self.member.save()
        # Authenticate as this member
        self.client.force_authenticate(user=self.member)
        self.url = "/api/v1/members/me/"

    def test_get_me_exposes_has_password(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data["data"]["has_password"])

        google_member = Member.objects.create(
            username="g_user@example.com",
            email="g_user@example.com",
            tenant=self.tenant,
            is_active=True,
            is_deleted=False,
            avatar="https://lh3.googleusercontent.com/a/photo",
        )
        google_member.set_unusable_password()
        google_member.save()
        self.client.force_authenticate(user=google_member)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertFalse(resp.data["data"]["has_password"])
        self.assertEqual(resp.data["data"]["avatar"], "https://lh3.googleusercontent.com/a/photo")

    def test_update_nick_name_and_phone_success(self):
        payload = {"nick_name": "New\r\nNick", "phone": "13900000000"}
        resp = self.client.put(self.url, payload, format="json")
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertTrue(resp.data.get("success"))
        data = resp.data.get("data", {})
        self.assertEqual(data.get("nick_name"), "New Nick")
        self.assertEqual(data.get("phone"), "13900000000")

        # Empty string clears optional phone
        resp_clear = self.client.put(self.url, {"phone": ""}, format="json")
        self.assertEqual(resp_clear.status_code, status.HTTP_200_OK)
        self.assertEqual(resp_clear.data["data"]["phone"], "")

    def test_update_rejects_invalid_phone_and_long_nickname(self):
        resp_phone = self.client.put(self.url, {"phone": "123456789012"}, format="json")
        self.assertEqual(resp_phone.status_code, status.HTTP_400_BAD_REQUEST)

        resp_nick = self.client.put(self.url, {"nick_name": "A" * 31}, format="json")
        self.assertEqual(resp_nick.status_code, status.HTTP_400_BAD_REQUEST)

    def test_cannot_update_username(self):
        resp = self.client.put(self.url, {"username": "newuser"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        # Detail/Message comes from CurrentMemberView protection through middleware
        msg = resp.data.get("message") or resp.data.get("detail")
        self.assertEqual(msg, "不允许修改 username 字段")

    def test_cannot_update_email(self):
        resp = self.client.put(self.url, {"email": "new@example.com"}, format="json")
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)
        msg = resp.data.get("message") or resp.data.get("detail")
        self.assertEqual(msg, "不允许修改 email 字段")

    def test_blocks_mass_assignment_privileged_fields(self):
        for field, value in [
            ("tenant", self.moyun_tenant.id),
            ("parent", self.member.id),
            ("status", "suspended"),
            ("is_active", False),
            ("is_deleted", True),
            ("avatar", "https://evil.example.com/x.png"),
        ]:
            resp = self.client.put(self.url, {field: value}, format="json")
            self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST, msg=f"field={field}")
            msg = resp.data.get("message") or resp.data.get("detail")
            self.assertEqual(msg, f"不允许修改 {field} 字段")

        self.member.refresh_from_db()
        self.assertEqual(self.member.tenant_id, self.tenant.id)
        self.assertIsNone(self.member.parent_id)
        self.assertEqual(self.member.status, "active")
        self.assertTrue(self.member.is_active)
        self.assertFalse(self.member.is_deleted)

    def test_avatar_upload_validates_image_replaces_and_deletes_old_local_file(self):
        with tempfile.TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media, MEDIA_URL="/media/"):
                upload_url = "/api/v1/members/avatar/upload/"

                first = SimpleUploadedFile(
                    "first.png", _make_png_bytes(), content_type="image/png"
                )
                r1 = self.client.post(upload_url, {"avatar": first}, format="multipart")
                self.assertEqual(r1.status_code, status.HTTP_200_OK)
                self.member.refresh_from_db()
                self.assertTrue(self.member.avatar.startswith("media/avatars/"))
                first_path = os.path.join(
                    tmp_media, self.member.avatar.removeprefix("media/")
                )
                self.assertTrue(os.path.isfile(first_path))

                second = SimpleUploadedFile(
                    "second.png", _make_png_bytes(color=(31, 78, 140)), content_type="image/png"
                )
                r2 = self.client.post(upload_url, {"avatar": second}, format="multipart")
                self.assertEqual(r2.status_code, status.HTTP_200_OK)
                self.member.refresh_from_db()
                second_path = os.path.join(
                    tmp_media, self.member.avatar.removeprefix("media/")
                )
                self.assertTrue(os.path.isfile(second_path))
                self.assertFalse(os.path.isfile(first_path))

                # Reject spoofed non-image file with .png extension
                fake = SimpleUploadedFile(
                    "evil.png", b"<html><script>alert(1)</script></html>", content_type="image/png"
                )
                r_fake = self.client.post(upload_url, {"avatar": fake}, format="multipart")
                self.assertEqual(r_fake.status_code, status.HTTP_400_BAD_REQUEST)

                # External Google avatar can be replaced safely without local deletion error
                self.member.avatar = "https://lh3.googleusercontent.com/a/ext-avatar"
                self.member.save(update_fields=["avatar"])
                third = SimpleUploadedFile(
                    "third.png", _make_png_bytes(color=(24, 84, 67)), content_type="image/png"
                )
                r3 = self.client.post(upload_url, {"avatar": third}, format="multipart")
                self.assertEqual(r3.status_code, status.HTTP_200_OK)
                self.member.refresh_from_db()
                self.assertTrue(self.member.avatar.startswith("media/avatars/"))

    def test_avatar_upload_rejects_sub_account(self):
        sub = Member.objects.create(
            username="sub_avatar_user",
            email="sub_avatar@example.com",
            tenant=self.tenant,
            parent=self.member,
            is_deleted=False,
        )
        self.client.force_authenticate(user=sub)
        f = SimpleUploadedFile("ok.png", _make_png_bytes(), content_type="image/png")
        resp = self.client.post("/api/v1/members/avatar/upload/", {"avatar": f}, format="multipart")
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_google_user_can_set_password_without_old_password_then_login(self):
        g_member = Member.objects.create(
            username="google_setpw@example.com",
            email="google_setpw@example.com",
            tenant=self.tenant,
            is_active=True,
            is_deleted=False,
            status="active",
        )
        g_member.set_unusable_password()
        g_member.save()

        self.client.force_authenticate(user=g_member)
        r_set = self.client.put(
            "/api/v1/auth/me/change-password/",
            {"new_password": "NewStrongPass9!", "new_password_confirm": "NewStrongPass9!"},
            format="json",
        )
        self.assertEqual(r_set.status_code, status.HTTP_200_OK)
        self.assertTrue(r_set.data["data"]["token"])
        self.assertTrue(r_set.data["data"]["has_password"])

        g_member.refresh_from_db()
        self.assertTrue(g_member.has_usable_password())

        # Subsequent password change MUST require current password
        r_missing_old = self.client.put(
            "/api/v1/auth/me/change-password/",
            {"new_password": "AnotherPass99!", "new_password_confirm": "AnotherPass99!"},
            format="json",
        )
        self.assertEqual(r_missing_old.status_code, status.HTTP_400_BAD_REQUEST)

        # Can now sign in using email + password
        self.client.force_authenticate(user=None)
        r_login = self.client.post(
            "/api/v1/auth/login/",
            {"username": "google_setpw@example.com", "password": "NewStrongPass9!"},
            format="json",
            HTTP_X_TENANT_ID=str(self.tenant.id),
        )
        self.assertEqual(r_login.status_code, status.HTTP_200_OK)
        self.assertTrue(r_login.data["data"]["user"]["has_password"])

    def test_member_password_endpoint_supports_google_first_time_set_only(self):
        g_member = Member.objects.create(
            username="google_member_pw@example.com",
            email="google_member_pw@example.com",
            tenant=self.tenant,
            is_active=True,
            is_deleted=False,
            status="active",
        )
        g_member.set_unusable_password()
        g_member.save()

        self.client.force_authenticate(user=g_member)
        r1 = self.client.post(
            "/api/v1/members/me/password/",
            {"new_password": "FirstSetPass1!", "new_password_confirm": "FirstSetPass1!"},
            format="json",
        )
        self.assertEqual(r1.status_code, status.HTTP_200_OK)

        # Now has usable password -> empty/wrong old_password rejected
        r2 = self.client.post(
            "/api/v1/members/me/password/",
            {"old_password": "wrong", "new_password": "SecondPass2!", "new_password_confirm": "SecondPass2!"},
            format="json",
        )
        self.assertEqual(r2.status_code, status.HTTP_400_BAD_REQUEST)

    def test_moyun_session_and_overview_expose_avatar_and_has_password(self):
        m_member = Member.objects.create(
            username="moyun_prof@example.com",
            email="moyun_prof@example.com",
            nick_name="InkReader",
            avatar="https://lh3.googleusercontent.com/a/moyun",
            tenant=self.moyun_tenant,
            is_active=True,
            is_deleted=False,
            status="active",
        )
        m_member.set_unusable_password()
        m_member.save()

        from common.authentication.jwt_auth import generate_jwt_token
        token = generate_jwt_token(m_member)["access_token"]
        anon = APIClient()
        headers = {
            "HTTP_AUTHORIZATION": f"Bearer {token}",
            "HTTP_X_TENANT_ID": str(self.moyun_tenant.id),
        }

        s_resp = anon.get("/api/v1/moyun/auth/session/", **headers)
        self.assertEqual(s_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            s_resp.data["data"]["user"]["avatar"],
            "https://lh3.googleusercontent.com/a/moyun",
        )
        self.assertFalse(s_resp.data["data"]["user"]["has_password"])

        o_resp = anon.get("/api/v1/moyun/account/overview/", **headers)
        self.assertEqual(o_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(
            o_resp.data["data"]["avatar"],
            "https://lh3.googleusercontent.com/a/moyun",
        )
        self.assertFalse(o_resp.data["data"]["has_password"])
