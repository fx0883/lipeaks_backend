import json
import uuid
import zipfile
from datetime import timedelta

import pytest
from django.conf import settings
from django.test import override_settings
from django.utils import timezone
from rest_framework import serializers
from rest_framework.test import APIClient

from moyun.models import (
    CourseLesson,
    CourseLevel,
    DailyPoemCard,
    GuideArticle,
    HanziEntry,
    MoyunMemberProfile,
    ReadingWork,
    Stratagem,
)
from moyun.serializers.i18n import MAX_TRANSLATIONS_JSON_BYTES, validate_translations_json
from moyun.services.export_service import build_export_zip, request_data_export
from tenants.models import Tenant
from users.models import Member, User


def _make_admin_client(tenant: Tenant) -> APIClient:
    admin = User.objects.create_user(
        username=f"adm_{uuid.uuid4().hex[:8]}",
        email=f"adm_{uuid.uuid4().hex[:8]}@example.com",
        password="AdminPassword123!",
        tenant=tenant,
        is_super_admin=True,
        is_staff=True,
        is_active=True,
    )
    client = APIClient()
    client.force_authenticate(user=admin)
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))
    return client


def _make_member_client(tenant: Tenant):
    member = Member.objects.create(
        tenant=tenant,
        username=f"m_{uuid.uuid4().hex[:8]}",
        email=f"m_{uuid.uuid4().hex[:8]}@example.com",
        nick_name="Learner",
    )
    member.set_password("MemberPassword123!")
    member.save(update_fields=["password"])
    profile = MoyunMemberProfile.objects.create(
        tenant=tenant,
        member=member,
        active_email=member.email,
    )
    client = APIClient()
    client.force_authenticate(user=member)
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))
    return client, member, profile


def test_cors_allows_accept_language():
    assert "accept-language" in [h.lower() for h in settings.CORS_ALLOW_HEADERS]


def test_validate_translations_json_rules():
    assert validate_translations_json(None) == {}
    assert validate_translations_json({}) == {}
    assert validate_translations_json(
        {
            "zh-Hans": {"title": "静夜思", "empty": "   ", "drop_me": None},
            "zh-Hant": {},
            "ja": {"title": "静夜思"},
            "es": {"title": "Pensamiento en noche tranquila"},
        }
    ) == {
        "zh-Hans": {"title": "静夜思"},
        "ja": {"title": "静夜思"},
        "es": {"title": "Pensamiento en noche tranquila"},
    }

    with pytest.raises(serializers.ValidationError):
        validate_translations_json(["not", "a", "dict"])

    with pytest.raises(serializers.ValidationError):
        validate_translations_json({"fr": {"title": "Bonjour"}})

    with pytest.raises(serializers.ValidationError):
        validate_translations_json({"zh-Hans": "not-a-dict"})

    with pytest.raises(serializers.ValidationError):
        validate_translations_json({"zh-Hans": {"Bad Key!": "x"}})

    with pytest.raises(serializers.ValidationError):
        validate_translations_json(
            {"zh-Hans": {"summary": "字" * (MAX_TRANSLATIONS_JSON_BYTES // 2)}}
        )


@pytest.mark.django_db
def test_public_endpoints_expose_translations_consistently_regardless_of_accept_language():
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    work = ReadingWork.objects.create(
        tenant=tenant,
        channel="poetry",
        slug="quiet-night-i18n",
        title_hans="静夜思",
        title_hant="靜夜思",
        title_en="Quiet Night Thought",
        status="published",
        translations_json={
            "zh-Hans": {"title": "静夜思（简体导读）", "summary": "思乡之作"},
            "zh-Hant": {"title": "靜夜思（繁體導讀）", "summary": "思鄉之作"},
        },
    )
    HanziEntry.objects.create(
        tenant=tenant,
        codepoint_hex="6708",
        char_hans="月",
        char_hant="月",
        primary_pinyin="yuè",
        status="published",
        translations_json={"zh-Hans": {"summary": "月亮与月光意象"}},
    )
    GuideArticle.objects.create(
        tenant=tenant,
        slug="brush-hold-i18n",
        title_en="How to hold a brush",
        status="published",
        translations_json={"zh-Hans": {"title": "执笔方法指南"}},
    )
    DailyPoemCard.objects.create(
        tenant=tenant,
        display_date=timezone.now().date(),
        poem_title_hans="春晓",
        poem_title_hant="春曉",
        lines_hans=["春眠不觉晓"],
        lines_hant=["春眠不覺曉"],
        micro_note_en="Spring dawn.",
        status="published",
        translations_json={"zh-Hant": {"micro_note": "春日曉夢"}},
    )
    level = CourseLevel.objects.create(
        tenant=tenant,
        slug="hsk-1",
        hsk_band=1,
        title_en="HSK 1",
        status="published",
        translations_json={"zh-Hans": {"title": "HSK 一级入门"}},
    )
    lesson = CourseLesson.objects.create(
        tenant=tenant,
        level=level,
        slug="hello-world",
        title_en="Greetings",
        title_hans="你好",
        status="published",
        translations_json={"zh-Hant": {"title": "打招呼"}},
    )
    strat = Stratagem.objects.create(
        tenant=tenant,
        set_index=1,
        stratagem_number=1,
        slug="cross-the-sea-i18n",
        title_hans="瞒天过海",
        title_hant="瞞天過海",
        title_pinyin="mán tiān guò hǎi",
        title_zhuyin="ㄇㄢˊ ㄊㄧㄢ ㄍㄨㄛˋ ㄏㄞˇ",
        literal_en="Deceive the sky to cross the sea",
        idiomatic_en="Hide in plain sight",
        game_engine_id="CAMOUFLAGE_ROUTE",
        status="published",
        translations_json={"zh-Hans": {"idiomatic": "化明为暗"}},
    )

    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))

    endpoints = [
        f"/api/v1/moyun/works/poetry/{work.slug}/",
        "/api/v1/moyun/hanzi/u6708/",
        "/api/v1/moyun/guides/brush-hold-i18n/",
        "/api/v1/moyun/daily-poem/",
        f"/api/v1/moyun/courses/levels/{level.slug}/",
        f"/api/v1/moyun/courses/levels/{level.slug}/lessons/{lesson.slug}/",
        f"/api/v1/moyun/stratagems/{strat.slug}/",
    ]
    for url in endpoints:
        r_en = client.get(url, HTTP_ACCEPT_LANGUAGE="en")
        r_zh = client.get(url, HTTP_ACCEPT_LANGUAGE="zh-Hans")
        r_tw = client.get(url, HTTP_ACCEPT_LANGUAGE="zh-Hant")
        assert r_en.status_code == 200, url
        assert r_en.json() == r_zh.json() == r_tw.json(), f"Cache-unsafe response on {url}"

    # Verify search index recalls translated strings
    r_search = client.get("/api/v1/moyun/search-index/")
    assert r_search.status_code == 200
    items = r_search.json()["data"]["items"]
    joined = " | ".join(it.get("keywords", "") for it in items)
    assert "思乡之作" in joined
    assert "执笔方法指南" in joined
    assert "HSK 一级入门" in joined
    assert "打招呼" in joined
    assert "化明为暗" in joined


@pytest.mark.django_db
def test_admin_can_patch_translations_json_on_published_content_without_unlocking():
    from unittest.mock import patch

    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    adm = _make_admin_client(tenant)

    work = ReadingWork.objects.create(
        tenant=tenant, channel="poetry", slug="pub-work-i18n", title_hans="咏鹅", status="published"
    )
    level = CourseLevel.objects.create(
        tenant=tenant, slug="hsk-2", hsk_band=2, title_en="HSK 2", status="published"
    )
    lesson = CourseLesson.objects.create(
        tenant=tenant, level=level, slug="pub-lsn-i18n", title_en="Published", status="published"
    )
    strat = Stratagem.objects.create(
        tenant=tenant,
        set_index=1,
        stratagem_number=2,
        slug="besiege-wei-i18n",
        title_hans="围魏救赵",
        title_hant="圍魏救趙",
        title_pinyin="wéi wèi jiù zhào",
        title_zhuyin="ㄨㄟˊ ㄨㄟˋ ㄐㄧㄡˋ ㄓㄠˋ",
        literal_en="Besiege Wei to rescue Zhao",
        idiomatic_en="Relieve pressure by striking the flank",
        game_engine_id="CAUSAL_GRAPH_CUT",
        status="published",
    )

    with (
        patch("moyun.views.admin.validate_work_for_publish", return_value=[]),
        patch("moyun.views.course_admin.validate_course_lesson_for_publish", return_value=([], [])),
        patch("moyun.views.stratagem.validate_stratagem_for_publish", return_value=[]),
    ):
        for url in (
            f"/api/v1/moyun/admin/works/{work.id}/",
            f"/api/v1/moyun/admin/course-levels/{level.id}/",
            f"/api/v1/moyun/admin/course-lessons/{lesson.id}/",
            f"/api/v1/moyun/admin/stratagems/{strat.id}/",
        ):
            bad = adm.patch(url, {"translations_json": {"xx": {"title": "bad"}}}, format="json")
            assert bad.status_code == 400, f"Expected 400 on {url}, got {bad.status_code}"

            ok = adm.patch(
                url,
                {"translations_json": {"zh-Hans": {"summary": "已发布后补充的中文导读"}}},
                format="json",
            )
            assert ok.status_code == 200, f"Expected 200 on {url}, got {ok.status_code}: {ok.content}"
            assert ok.json()["data"]["translations_json"]["zh-Hans"]["summary"] == "已发布后补充的中文导读"


@pytest.mark.django_db
def test_member_preferred_locale_endpoints_and_export_6_keys(tmp_path):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    client, member, profile = _make_member_client(tenant)

    assert profile.preferred_locale == "en"

    r_get = client.get("/api/v1/moyun/account/preferences/")
    assert r_get.status_code == 200
    assert r_get.json()["data"]["preferred_locale"] == "en"

    r_bad = client.patch("/api/v1/moyun/account/preferences/", {"preferred_locale": "fr"}, format="json")
    assert r_bad.status_code == 400

    r_patch = client.patch(
        "/api/v1/moyun/account/preferences/",
        {"preferred_locale": "zh-Hant", "default_script": "traditional"},
        format="json",
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["data"] == {
        "default_script": "traditional",
        "default_annotation": "pinyin",
        "preferred_locale": "zh-Hant",
    }

    r_sess = client.get("/api/v1/moyun/auth/session/")
    assert r_sess.status_code == 200
    assert r_sess.json()["data"]["preferences"]["preferred_locale"] == "zh-Hant"

    r_ov = client.get("/api/v1/moyun/account/overview/")
    assert r_ov.status_code == 200
    assert r_ov.json()["data"]["preferences"]["preferred_locale"] == "zh-Hant"

    # FR-ACCT-08: strict 6 top-level keys with preferred_locale nested inside preferences
    with override_settings(MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path)):
        exp = request_data_export(tenant, member)
        build_export_zip(exp.id)
        exp.refresh_from_db()
        assert exp.status == "ready"
        with zipfile.ZipFile(tmp_path / exp.zip_path, "r") as zf:
            data = json.loads(zf.read("data.json").decode("utf-8"))
            assert set(data.keys()) == {
                "export_generated_at",
                "download_expires_at",
                "account_email",
                "preferences",
                "worksheet_records",
                "worksheet_files",
            }
            assert data["preferences"]["preferred_locale"] == "zh-Hant"

    r_reset = client.post("/api/v1/moyun/account/preferences/reset/", format="json")
    assert r_reset.status_code == 200
    assert r_reset.json()["data"] == {
        "default_script": "simplified",
        "default_annotation": "pinyin",
        "preferred_locale": "en",
    }
