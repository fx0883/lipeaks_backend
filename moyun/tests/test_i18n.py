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


@pytest.mark.django_db
def test_seed_moyun_translations_phase2_idempotent():
    from django.core.management import call_command
    from datetime import date

    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    guide = GuideArticle.objects.create(
        tenant=tenant,
        slug="reading-guide",
        title_en="Reading Guide",
        summary_en="Summary",
        body_markdown="# Guide",
        status="published",
    )
    level = CourseLevel.objects.create(
        tenant=tenant,
        slug="hsk-1",
        hsk_band=1,
        title_en="Level 1",
        status="published",
    )
    daily = DailyPoemCard.objects.create(
        tenant=tenant,
        display_date=date(2026, 1, 1),
        poem_title_hans="静夜思",
        poem_title_hant="靜夜思",
        lines_hans=["床前明月光"],
        lines_hant=["床前明月光"],
        micro_note_en="Li Bai note.",
        status="published",
    )
    hanzi = HanziEntry.objects.create(
        tenant=tenant,
        codepoint_hex="4e00",
        char_hans="一",
        char_hant="一",
        primary_pinyin="yī",
        summary_en="One.",
        status="published",
    )

    # Dry run must not persist
    call_command("seed_moyun_translations", "--model=guides,levels,daily,hanzi", "--dry-run", "--no-revalidate")
    guide.refresh_from_db()
    assert not guide.translations_json

    # First real run seeds all 4 models
    call_command("seed_moyun_translations", "--model=guides,levels,daily,hanzi", "--no-revalidate")
    guide.refresh_from_db()
    level.refresh_from_db()
    daily.refresh_from_db()
    hanzi.refresh_from_db()
    snap_g = dict(guide.translations_json)
    snap_l = dict(level.translations_json)
    snap_d = dict(daily.translations_json)
    snap_h = dict(hanzi.translations_json)

    for loc in ("zh-Hans", "zh-Hant"):
        assert snap_g[loc]["title"] and snap_g[loc]["summary"] and snap_g[loc]["body_markdown"]
        assert snap_l[loc]["title"] and snap_l[loc]["alignment_label"] and snap_l[loc]["syllabus_note"]
        assert snap_d[loc]["title"] and snap_d[loc]["micro_note"]
        assert snap_h[loc]["summary"] and snap_h[loc]["ancient_meaning"] and snap_h[loc]["cultural_note"]

    # Second run must be strictly idempotent
    call_command("seed_moyun_translations", "--model=guides,levels,daily,hanzi", "--no-revalidate")
    guide.refresh_from_db()
    level.refresh_from_db()
    daily.refresh_from_db()
    hanzi.refresh_from_db()
    assert guide.translations_json == snap_g
    assert level.translations_json == snap_l
    assert daily.translations_json == snap_d
    assert hanzi.translations_json == snap_h


@pytest.mark.django_db
def test_seed_moyun_translations_preserves_list_story_and_validates_quiz(tmp_path):
    from unittest.mock import patch
    from django.core.management import call_command
    from django.core.management.base import CommandError
    import moyun.management.commands.seed_moyun_translations as seed_mod

    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    original_story = [{"audience": "Parents", "body": "Read slowly together."}]
    work = ReadingWork.objects.create(
        tenant=tenant,
        channel="mengxue",
        slug="test-list-story",
        title_hans="人之初",
        title_hant="人之初",
        title_en="At Birth",
        cultural_story_json=original_story,
        literal_translation_json=[{"zh": "人之初", "en": "At birth"}],
        status="published",
    )
    (tmp_path / "works.json").write_text(
        json.dumps(
            {
                "mengxue/test-list-story": {
                    "channel": "mengxue",
                    "translations_json": {
                        "zh-Hans": {"title": "人之初", "cultural_story": "中文背景故事"},
                        "zh-Hant": {"title": "人之初", "cultural_story": "繁體背景故事"},
                    },
                    "literal_lines_zh": ["人刚出生的时候"],
                    "literal_lines_hant": ["人剛出生的時候"],
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with patch.object(seed_mod, "TRANSLATIONS_DIR", tmp_path):
        call_command("seed_moyun_translations", "--model=works", "--tenant=moyun", "--no-revalidate")
    work.refresh_from_db()
    assert work.cultural_story_json == original_story
    assert work.translations_json["zh-Hans"]["cultural_story"] == "中文背景故事"
    assert work.literal_translation_json[0]["zh"] == "人之初"
    assert work.literal_translation_json[0]["literal_zh"] == "人刚出生的时候"
    assert work.literal_translation_json[0]["literal_hant"] == "人剛出生的時候"

    # Reject non-list options_zh in _seed_lessons
    level = CourseLevel.objects.create(
        tenant=tenant, slug="hsk-1", hsk_band=1, title_en="HSK 1", status="published"
    )
    CourseLesson.objects.create(
        tenant=tenant,
        level=level,
        slug="l1",
        title_en="L1",
        title_hans="一",
        quiz_json=[{"prompt": "Q?", "options": ["A", "B"], "answer_index": 0}],
        status="published",
    )
    (tmp_path / "lessons_level_hsk-1.json").write_text(
        json.dumps(
            {
                "l1": {
                    "translations_json": {"zh-Hans": {"title": "第一课"}},
                    "quiz_json": [{"options_zh": "AB"}],
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with patch.object(seed_mod, "TRANSLATIONS_DIR", tmp_path):
        with pytest.raises(CommandError, match="options_zh must be a list"):
            call_command("seed_moyun_translations", "--model=lessons", "--tenant=moyun", "--dry-run", "--no-revalidate")


@pytest.mark.django_db
def test_related_works_projection_and_tenant_scoping():
    t1 = Tenant.objects.create(name="MOYUN", code="moyun")
    t2 = Tenant.objects.create(name="OTHER", code="other")
    w1 = ReadingWork.objects.create(
        tenant=t1,
        channel="poetry",
        slug="w1",
        title_hans="静夜思",
        title_hant="靜夜思",
        title_en="Quiet Night",
        translations_json={
            "zh-Hans": {"title": "静夜思", "cultural_story": "should not leak in related_works"},
            "zh-Hant": {"title": "靜夜思", "modern_translation": "should not leak"},
        },
        status="published",
    )
    w_other = ReadingWork.objects.create(
        tenant=t2,
        channel="poetry",
        slug="w-other",
        title_hans="异租户",
        title_en="Other Tenant",
        status="published",
    )
    hz = HanziEntry.objects.create(
        tenant=t1, codepoint_hex="6708", char_hans="月", char_hant="月", primary_pinyin="yuè", status="published"
    )
    hz.related_works.add(w1, w_other)

    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(t1.id))
    resp = client.get("/api/v1/moyun/hanzi/u6708/")
    assert resp.status_code == 200
    rw = resp.json()["data"]["related_works"]
    assert len(rw) == 1
    assert rw[0]["translations_json"] == {
        "zh-Hans": {"title": "静夜思"},
        "zh-Hant": {"title": "靜夜思"},
    }


@pytest.mark.django_db
def test_seed_moyun_translations_lessons_guards_and_serializer(tmp_path):
    from unittest.mock import patch
    from django.core.management import call_command
    from django.core.management.base import CommandError
    import moyun.management.commands.seed_moyun_translations as seed_mod

    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    level = CourseLevel.objects.create(
        tenant=tenant, slug="hsk-1", hsk_band=1, title_en="HSK 1", status="published"
    )
    work = ReadingWork.objects.create(
        tenant=tenant,
        channel="poetry",
        slug="jing-ye-si",
        title_hans="静夜思",
        title_hant="靜夜思",
        title_en="Quiet Night Thought",
        translations_json={
            "zh-Hans": {"title": "静夜思", "summary": "should be projected out"},
            "zh-Hant": {"title": "靜夜思", "summary": "should be projected out"},
        },
        status="published",
    )
    l1 = CourseLesson.objects.create(
        tenant=tenant,
        level=level,
        slug="lesson-1",
        unit_number=1,
        unit_title_en="Unit 1",
        lesson_order=1,
        title_en="Hello",
        title_hans="你好",
        title_hant="你好",
        summary_en="Greetings.",
        objectives_json=["Greet people"],
        vocab_json=[{"hans": "你好", "hant": "你好", "pinyin": "nǐ hǎo", "meaning_en": "hello"}],
        grammar_json=[{"code": "G1", "title_en": "Greeting", "explanation_en": "Say hello."}],
        quiz_json=[
            {
                "id": "q1",
                "tier": 1,
                "kind": "audio_mcq",
                "prompt_en": "Pick meaning",
                "options": ["hello", "bye"],
                "answer_index": 0,
                "explanation_en": "It means hello.",
            },
            {
                "id": "q2",
                "tier": 2,
                "kind": "cloze_fill",
                "prompt_en": "Fill in the blank",
                "prompt_zh": "___好！",
                "options": ["你", "书"],
                "answer_index": 0,
                "explanation_en": "Use 你.",
            },
        ],
        lines_json=[
            {
                "line_index": 0,
                "scene_index": 0,
                "scene_title_en": "Scene 1",
                "speaker": "A",
                "speaker_label_en": "Teacher",
                "chars": [],
            }
        ],
        writing_chars_json=[
            {
                "char": "你",
                "stroke_count": 7,
                "meaning_en": "you",
                "mnemonic_en": "Person + you",
            }
        ],
        status="published",
    )
    l1.culture_bridge_works.add(work)
    CourseLesson.objects.create(
        tenant=tenant,
        level=level,
        slug="lesson-2",
        unit_number=1,
        lesson_order=2,
        title_en="Names",
        title_hans="名字",
        title_hant="名字",
        translations_json={
            "zh-Hans": {"title": "名字", "summary": "projected out"},
            "zh-Hant": {"title": "名字", "summary": "projected out"},
        },
        status="published",
    )

    # 1. Must reject overwriting existing cloze_fill prompt_zh
    bad_file = tmp_path / "lessons_level_hsk-1.json"
    bad_file.write_text(
        json.dumps(
            {
                "lesson-1": {
                    "translations_json": {"zh-Hans": {"title": "你好"}},
                    "quiz_json": [
                        {"instruction_zh": "选词义"},
                        {"prompt_zh": "WRONG OVERWRITE"},
                    ],
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with patch.object(seed_mod, "TRANSLATIONS_DIR", tmp_path):
        with pytest.raises(CommandError, match="must not include prompt_zh"):
            call_command("seed_moyun_translations", "--model=lessons", "--tenant=moyun", "--dry-run", "--no-revalidate")

    # 2. Valid seed + idempotency + prompt_zh & answer_index preserved
    good_payload = {
        "lesson-1": {
            "translations_json": {
                "zh-Hans": {"title": "你好", "summary": "问候语", "unit_title": "第一单元", "objectives": ["打招呼"]},
                "zh-Hant": {"title": "你好", "summary": "問候語", "unit_title": "第一單元", "objectives": ["打招呼"]},
            },
            "vocab_json": [{"meaning_zh": "你好", "meaning_hant": "你好"}],
            "grammar_json": [{"title_zh": "问候", "title_hant": "問候", "explanation_zh": "说你好。", "explanation_hant": "說你好。"}],
            "quiz_json": [
                {
                    "instruction_zh": "选择词义",
                    "instruction_hant": "選擇詞義",
                    "explanation_zh": "意思是你好。",
                    "explanation_hant": "意思是你好。",
                    "options_zh": ["你好", "再见"],
                    "options_hant": ["你好", "再見"],
                },
                {
                    "instruction_zh": "选择填空",
                    "instruction_hant": "選擇填空",
                    "explanation_zh": "填“你”。",
                    "explanation_hant": "填「你」。",
                },
            ],
            "lines_json": [
                {
                    "scene_title_zh": "场景一",
                    "scene_title_hant": "場景一",
                    "speaker_label_zh": "老师",
                    "speaker_label_hant": "老師",
                    "ignored_field": "nope",
                }
            ],
            "writing_chars_json": [
                {
                    "meaning_zh": "你",
                    "meaning_hant": "你",
                    "mnemonic_zh": "单人旁加尔",
                    "mnemonic_hant": "單人旁加爾",
                    "stroke_count": 999,
                }
            ],
        }
    }
    bad_file.write_text(json.dumps(good_payload, ensure_ascii=False), encoding="utf-8")
    with patch.object(seed_mod, "TRANSLATIONS_DIR", tmp_path):
        call_command("seed_moyun_translations", "--model=lessons", "--tenant=moyun", "--no-revalidate")
        l1.refresh_from_db()
        snap = (dict(l1.translations_json), list(l1.quiz_json), list(l1.lines_json), list(l1.writing_chars_json))
        call_command("seed_moyun_translations", "--model=lessons", "--tenant=moyun", "--no-revalidate")
        l1.refresh_from_db()
        assert (l1.translations_json, l1.quiz_json, l1.lines_json, l1.writing_chars_json) == snap

    assert l1.quiz_json[1]["prompt_zh"] == "___好！"
    assert l1.quiz_json[1]["answer_index"] == 0
    assert l1.quiz_json[1]["instruction_zh"] == "选择填空"
    assert l1.quiz_json[0]["options_hant"] == ["你好", "再見"]
    assert "ignored_field" not in l1.lines_json[0]
    assert l1.lines_json[0]["scene_title_hant"] == "場景一"
    assert l1.writing_chars_json[0]["stroke_count"] == 7
    assert l1.writing_chars_json[0]["mnemonic_hant"] == "單人旁加爾"

    # 3. Verify serializer projection for next_lesson & culture_bridge_works
    from moyun.serializers.course import CourseLessonDetailSerializer
    data = CourseLessonDetailSerializer(l1).data
    assert data["next_lesson"]["title_hant"] == "名字"
    assert data["next_lesson"]["translations_json"] == {
        "zh-Hans": {"title": "名字"},
        "zh-Hant": {"title": "名字"},
    }
    assert data["culture_bridge_works"][0]["title_hant"] == "靜夜思"
    assert data["culture_bridge_works"][0]["translations_json"] == {
        "zh-Hans": {"title": "静夜思"},
        "zh-Hant": {"title": "靜夜思"},
    }




