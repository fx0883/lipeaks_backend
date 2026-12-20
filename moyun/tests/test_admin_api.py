import os
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APIClient
from moyun.models import ReadingWork, SamplePackRequest
from tenants.models import Tenant
from users.models import User


@pytest.mark.django_db
def test_admin_upload_stays_staged_and_ops_masks_email(tmp_path, django_capture_on_commit_callbacks):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    tenant.quota.max_admins = 5
    tenant.quota.save()
    owner = User.objects.create(tenant=tenant, username="owner", email="owner@example.com", is_admin=True, admin_type="tenant_owner")
    app_admin = User.objects.create(tenant=tenant, username="appadm", email="aa@example.com", is_admin=True, admin_type="app_admin")

    client = APIClient()
    client.force_authenticate(user=owner)

    with override_settings(MEDIA_ROOT=str(tmp_path / "pub"), MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv")):
        # ResponseStandardizationMiddleware wraps response.data into {"success", "code", "message", "data"}.
        r_create = client.post(
            "/api/v1/moyun/admin/works/",
            {
                "channel": "poetry",
                "slug": "shan-xing",
                "title_hans": "山行",
                "title_hant": "山行",
                "title_en": "Mountain Journey",
                "lines_json": [{"line_index": 0, "chars": [{"hans": "远", "hant": "遠", "pinyin": "yuǎn", "zhuyin": "ㄩㄢˇ"}]}],
                "literal_translation_json": [{"zh": "远", "en": "far"}],
                "modern_translation_en": "Far up the cold mountain...",
                "cultural_story_json": {"en": "Autumn colors."},
                "faq_json": [{"q": "When?", "a": "Late Tang."}],
            },
            format="json",
        )
        assert r_create.status_code == 201
        wid = r_create.json()["data"]["id"]

        for variant in ("hans-letter", "hans-a4", "hant-letter", "hant-a4"):
            pdf = SimpleUploadedFile(f"{variant}.pdf", b"%PDF-1.7 valid", content_type="application/pdf")
            ru = client.post(f"/api/v1/moyun/admin/works/{wid}/upload-media/", {"kind": variant, "file": pdf}, format="multipart")
            assert ru.status_code == 200
            assert ru.json()["data"]["storage_path"].startswith("admin_staging/")

        # Publish promotes to public/<cat>/<wid>/<version>/
        rp = client.post(f"/api/v1/moyun/admin/works/{wid}/publish/")
        assert rp.status_code == 200
        rp_data = rp.json()["data"]
        assert rp_data["asset_version"]
        assert os.path.isdir(tmp_path / "pub" / "moyun" / "public" / "pdf" / wid / rp_data["asset_version"])

        # Cannot delete published work directly
        assert client.delete(f"/api/v1/moyun/admin/works/{wid}/").status_code == 409

        # Unpublish requires reason and demotes public files on commit
        assert client.post(f"/api/v1/moyun/admin/works/{wid}/unpublish/", {"reason": ""}, format="json").status_code == 400
        with django_capture_on_commit_callbacks(execute=True):
            ru2 = client.post(f"/api/v1/moyun/admin/works/{wid}/unpublish/", {"reason": "Updating audio"}, format="json")
        assert ru2.status_code == 200
        assert not os.path.exists(tmp_path / "pub" / "moyun" / "public" / "pdf" / wid)

        # Ops monitor masks emails and blocks app_admin
        work = ReadingWork.objects.get(id=wid)
        SamplePackRequest.objects.create(
            tenant=tenant, work=work, email="reader@example.com", pack_name="Test",
            confirm_token_hash="1" * 64, confirm_expires_at="2099-01-01T00:00:00Z",
        )
        r_ops = client.get("/api/v1/moyun/admin/ops/sample-packs/")
        assert r_ops.status_code == 200
        ops_data = r_ops.json()["data"]
        assert ops_data["results"][0]["masked_email"] == "r***@example.com"
        assert "reader@example.com" not in r_ops.content.decode("utf-8")

        client.force_authenticate(user=app_admin)
        assert client.get("/api/v1/moyun/admin/ops/sample-packs/").status_code == 403
