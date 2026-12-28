from datetime import date, timedelta
import pytest
from django.utils import timezone
from rest_framework.test import APIClient
from moyun.models import DailyPoemCard, MagicLoginToken, MoyunMemberProfile, ReadingWork, ZhuyinLexiconEntry
from moyun.services.crypto import hmac_token_hash
from tenants.models import Tenant
from users.models import Member


@pytest.mark.django_db
def test_daily_poem_clamps_future_and_unpublished_work_returns_410_without_body():
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    today = timezone.now().date()
    past = DailyPoemCard.objects.create(
        tenant=tenant,
        display_date=today - timedelta(days=2),
        poem_title_hans="春晓",
        poem_title_hant="春曉",
        lines_hans=["春眠不觉晓"],
        lines_hant=["春眠不覺曉"],
        micro_note_en="Spring dawn.",
        status="published",
    )
    DailyPoemCard.objects.create(
        tenant=tenant,
        display_date=today + timedelta(days=10),
        poem_title_hans="未来秘密诗",
        poem_title_hant="未來秘密詩",
        lines_hans=["保密"],
        lines_hant=["保密"],
        micro_note_en="Future secret.",
        status="published",
    )
    DailyPoemCard.objects.create(
        tenant=tenant,
        display_date=today + timedelta(days=1),
        poem_title_hans="明日草稿",
        poem_title_hant="明日草稿",
        lines_hans=["草稿不可见"],
        lines_hant=["草稿不可見"],
        micro_note_en="Draft tomorrow.",
        status="draft",
    )
    unpub = ReadingWork.objects.create(
        tenant=tenant,
        channel="poetry",
        slug="gone-poem",
        title_hans="不应泄露",
        modern_translation_en="SECRET_BODY",
        status="unpublished",
        unpublish_reason="Under editorial review.",
    )
    ZhuyinLexiconEntry.objects.create(tenant=tenant, char="道", primary_zhuyin="ㄉㄠˋ", is_verified=True)

    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))
    # Future date is clamped to UTC today + 1d -> draft tomorrow is ignored, falls back to past card
    r_poem = client.get(f"/api/v1/moyun/daily-poem/?date={(today + timedelta(days=30)).isoformat()}")
    assert r_poem.status_code == 200
    poem_body = r_poem.json()["data"]["poem"]
    assert poem_body["title_hans"] == past.poem_title_hans
    assert poem_body["is_fallback"] is True
    assert "linked_work_path" in poem_body

    # content-status returns unpublished with zero body and alternatives[].title
    r_st = client.get("/api/v1/moyun/content-status/?path=/poetry/gone-poem/")
    assert r_st.status_code == 200
    st_data = r_st.json()["data"]
    assert st_data["status"] == "unpublished"
    assert all("title" in alt and "href" in alt for alt in st_data["alternatives"])
    assert "SECRET_BODY" not in r_st.content.decode("utf-8")

    # Detail returns HTTP 410 code 4100 with zero body and alternatives[].title
    r_410 = client.get(f"/api/v1/moyun/works/poetry/{unpub.slug}/")
    assert r_410.status_code == 410
    j_410 = r_410.json()
    assert j_410["code"] == 4100
    assert all("title" in alt and "href" in alt for alt in j_410["data"]["alternatives"])
    assert "SECRET_BODY" not in r_410.content.decode("utf-8")

    # Zhuyin lookup returns entries array + missing_chars
    r_zy = client.get("/api/v1/moyun/zhuyin-lookup/?chars=道缺")
    assert r_zy.status_code == 200
    zy_data = r_zy.json()["data"]
    assert isinstance(zy_data["entries"], list)
    assert zy_data["entries"] == [{"char": "道", "zhuyin": "ㄉㄠˋ", "is_proofread": True}]
    assert "缺" in zy_data["missing_chars"]

    # Hanzi lookup returns flat array of objects
    r_hl = client.get("/api/v1/moyun/hanzi/lookup/?chars=缺")
    assert r_hl.status_code == 200
    hl_data = r_hl.json()["data"]
    assert isinstance(hl_data, list)
    assert hl_data[0]["char"] == "缺"
    assert "published_codepoint_hex" in hl_data[0]

    # Published PDF redirect bypasses DRF JSON renderer (no 406 on Accept: application/pdf)
    pub_work = ReadingWork.objects.create(
        tenant=tenant, channel="poetry", slug="pdf-ok", title_hans="测试",
        status="published", pdf_hans_a4_path="moyun/public/pdf/x/v1/hans-a4.pdf",
    )
    r_pdf = client.get(f"/api/v1/moyun/works/poetry/{pub_work.slug}/pdf/hans-a4/", HTTP_ACCEPT="application/pdf")
    assert r_pdf.status_code == 302
    assert r_pdf["Location"].startswith("http")

    # POST-only confirm endpoints reject GET with 405; legacy magic-link endpoint is retired (404)
    assert client.get("/api/v1/moyun/auth/magic-link/verify/").status_code == 404
    assert client.get("/api/v1/moyun/sample-packs/confirm/").status_code == 405
    assert client.get("/api/v1/moyun/privacy/delete/confirm/").status_code == 405


@pytest.mark.django_db
def test_standard_auth_register_login_and_session_lifecycle():
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))

    r_reg = client.post(
        "/api/v1/auth/member/register/",
        {
            "username": "newreader",
            "email": "newreader@example.com",
            "nick_name": "New Reader",
            "password": "StrongPassword123",
            "password_confirm": "StrongPassword123",
        },
        format="json",
    )
    assert r_reg.status_code == 201
    d1 = r_reg.json()["data"]
    assert d1["token"] and d1["refresh_token"]
    assert Member.objects.filter(tenant=tenant, email="newreader@example.com").exists()

    # Standard refresh requires X-Tenant-ID for member tokens and returns rotated token + refresh_token
    r_ref = client.post("/api/v1/auth/refresh/", {"refresh_token": d1["refresh_token"]}, format="json")
    assert r_ref.status_code == 200
    assert r_ref.json()["data"]["token"]

    # Check session lazily initializes MoyunMemberProfile
    client.credentials(
        HTTP_X_TENANT_ID=str(tenant.id),
        HTTP_AUTHORIZATION=f"Bearer {d1['token']}",
    )
    r_sess = client.get("/api/v1/moyun/auth/session/")
    assert r_sess.status_code == 200
    sess_data = r_sess.json()["data"]
    assert sess_data["email"] == "newreader@example.com"
    assert sess_data["deletion_active"] is False
    assert MoyunMemberProfile.objects.filter(tenant=tenant, member__email="newreader@example.com").exists()

    # Logout returns logged_out=True, increments profile.token_version, and revokes existing JWTs immediately
    profile_before = MoyunMemberProfile.objects.get(tenant=tenant, member__email="newreader@example.com")
    r_out = client.post("/api/v1/moyun/auth/logout/", format="json")
    assert r_out.status_code == 200 and r_out.json()["data"]["logged_out"] is True
    profile_before.refresh_from_db()
    assert profile_before.token_version >= 2
    access_from_ref = r_ref.json()["data"]["token"]
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id), HTTP_AUTHORIZATION=f"Bearer {access_from_ref}")
    assert client.get("/api/v1/moyun/auth/session/").status_code == 401

    # Re-login (without stale revoked Bearer header) issues a fresh non-revoked session
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))
    r_login = client.post(
        "/api/v1/auth/login/",
        {"username": "newreader@example.com", "password": "StrongPassword123"},
        format="json",
    )
    assert r_login.status_code == 200
    access = r_login.json()["data"]["token"]
    member = Member.objects.get(tenant=tenant, email="newreader@example.com")
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id), HTTP_AUTHORIZATION=f"Bearer {access}")
    r_sess = client.get("/api/v1/moyun/auth/session/")
    assert r_sess.status_code == 200
    assert r_sess.json()["data"]["deletion_active"] is False
    assert r_sess.json()["data"]["email"] == "newreader@example.com"

    r_ov = client.get("/api/v1/moyun/account/overview/")
    assert r_ov.status_code == 200
    assert r_ov.json()["data"]["deletion_active"] is False

    r_priv = client.get("/api/v1/moyun/privacy/status/")
    assert r_priv.status_code == 200
    assert r_priv.json()["data"]["active_deletion"] is None
    assert r_priv.json()["data"]["latest_deletion"] is None

    # Cursor pagination across worksheet records preserves { items, next_cursor }
    from moyun.models import WorksheetRecord
    for i in range(3):
        WorksheetRecord.objects.create(
            tenant=tenant, member=member, idempotency_key=f"c-{i}",
            title=f"WS {i}", export_mode="normal", status="complete", layout="a4",
        )
    p1 = client.get("/api/v1/moyun/worksheets/?limit=2").json()["data"]
    assert len(p1["items"]) == 2 and p1["next_cursor"]
    p2 = client.get(f"/api/v1/moyun/worksheets/?limit=2&cursor={p1['next_cursor']}").json()["data"]
    assert len(p2["items"]) == 1 and p2["next_cursor"] is None

    assert client.post("/api/v1/moyun/auth/logout/").status_code == 200
