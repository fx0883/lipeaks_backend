import json
import os
from unittest.mock import MagicMock, patch

import pytest
from django.core.management import call_command
from django.test import override_settings
from rest_framework.test import APIClient

from moyun.models import CourseLesson, CourseLevel, ReadingWork
from moyun.services.publish_validator import validate_work_for_publish
from moyun.services.tts_service import (
    _line_spoken_text_for_work,
    compute_gap_pauses_ms,
    concat_lines_with_pauses,
    generate_work_commentary_tts,
    generate_work_tts,
)
from moyun.services.work_pdf import render_work_pdf
from tenants.models import Tenant
from users.models import User


def _fake_minimax_resp():
    resp = MagicMock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "base_resp": {"status_code": 0, "status_msg": "success"},
        "trace_id": "t-ci-1",
        "data": {"audio": b"ID3fake".hex()},
        "extra_info": {"audio_length": 1000},
    }
    return resp


@pytest.mark.django_db
def test_poetry_ci_seed_backfill_and_mengxue_coexistence(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True,
    ):
        call_command("init_moyun")
        call_command("seed_moyun_demo")
        call_command("seed_poetry_canon", "--wave", "1a")
        # Idempotency check
        call_command("seed_poetry_canon", "--wave", "1a")

        tang_count = ReadingWork.objects.filter(channel="poetry", tradition="tang_shi", status="published").count()
        ci_count = ReadingWork.objects.filter(channel="poetry", tradition="song_ci", status="published").count()
        mengxue_qs = ReadingWork.objects.filter(channel="mengxue", status="published")
        assert tang_count == 5
        assert ci_count == 6
        assert mengxue_qs.count() >= 2
        for mx in mengxue_qs:
            assert mx.tradition == "mengxue"
            assert mx.literary_form == "primer"
            assert validate_work_for_publish(mx) == []

        nnj = ReadingWork.objects.get(slug="nian-nu-jiao-chi-bi-huai-gu")
        assert nnj.char_count == 100
        assert nnj.cipai_hans == "念奴娇"
        assert "大江东去" in nnj.first_line_hans


@pytest.mark.django_db
def test_validator_rejects_bad_song_ci_and_inline_punct(tmp_path):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    bad = ReadingWork.objects.create(
        tenant=tenant,
        channel="poetry",
        slug="bad-ci",
        tradition="song_ci",
        literary_form="ci_xiaoling",
        title_hans="错词",
        lines_json=[
            {"line_index": 0, "stanza_index": 2, "chars": [{"hans": "明，", "hant": "明，", "pinyin": "míng", "zhuyin": "ㄇㄧㄥˊ"}]},
            {"line_index": 1, "stanza_index": 1, "chars": [{"hans": "月", "hant": "月", "pinyin": "yuè", "zhuyin": "ㄩㄝˋ"}]},
        ],
        literal_translation_json=[{"zh": "明", "en": "bright"}],
        modern_translation_en="Bright moon.",
        cultural_story_json={"en": "Story."},
        faq_json=[{"q": "Q", "a": "A"}],
    )
    errs = validate_work_for_publish(bad)
    assert any("cipai_" in e for e in errs)
    assert any("punctuation" in e for e in errs)
    assert any("monotonically" in e for e in errs)


def test_tts_stanza_pauses_anullsrc_and_spoken_text():
    lines = [
        {"stanza_index": 1, "chars": [{"hans": "明"}, {"hans": "月", "punct_after": "？"}]},
        {"stanza_index": 1, "chars": [{"hans": "青"}, {"hans": "天", "punct_after": "。"}]},
        {"stanza_index": 2, "chars": [{"hans": "转"}, {"hans": "朱"}, {"hans": "阁", "punct_after": "！"}]},
    ]
    gaps = compute_gap_pauses_ms(lines, 450, 1150)
    assert gaps == [450, 1150]

    dummy_work = type("W", (), {"channel": "poetry"})()
    assert _line_spoken_text_for_work(dummy_work, lines[0]) == "明月？"
    assert _line_spoken_text_for_work(dummy_work, lines[2]) == "转朱阁！"

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return None

    with (
        patch("moyun.services.tts_service.shutil.which", return_value="/usr/bin/ffmpeg"),
        patch("moyun.services.tts_service.subprocess.run", side_effect=fake_run),
    ):
        concat_lines_with_pauses(["a.mp3", "b.mp3", "c.mp3"], [450, 1150], "/tmp/out_ci_test.mp3")
    cmd_str = " ".join(captured["cmd"])
    assert "-t 1.150" in cmd_str
    assert "atrim=0:0.450" in cmd_str
    assert "atrim=0:1.150" in cmd_str


@pytest.mark.django_db
def test_generate_work_tts_stanza_cursor_progression_and_dict_fallback(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        MINIMAX_API_KEY="dummy-key",
        MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True,
    ):
        call_command("init_moyun")
        call_command("seed_poetry_canon", "--wave", "1a", "--skip-pdfs")
        work = ReadingWork.objects.get(slug="huan-xi-sha-yi-qu-xin-ci")
        work.status = "draft"
        work.save(update_fields=["status"])

        seen_dicts = []

        def fake_post(url, headers=None, json=None, timeout=60):
            seen_dicts.append((json or {}).get("pronunciation_dict"))
            return _fake_minimax_resp()

        with (
            patch("moyun.services.tts_service.requests.post", side_effect=fake_post),
            patch("moyun.services.tts_service.concat_lines_with_pauses", side_effect=lambda mp3s, p, out: open(out, "wb").write(b"ID3ok")),
            patch("moyun.services.tts_service._measure_audio_duration_ms", return_value=1000),
            patch("moyun.services.tts_service.time.sleep", return_value=None),
        ):
            generate_work_tts(work, speeds=("normal",))

        work.refresh_from_db()
        assert any(d and "tone" in d and "一曲新词/一(qu3)新词" in d["tone"] for d in seen_dicts)
        # Line 2 (end of stanza 1) -> Line 3 (start of stanza 2) must have 1150ms gap!
        l2_end = work.lines_json[2]["timing"]["normal"]["end_ms"]
        l3_start = work.lines_json[3]["timing"]["normal"]["start_ms"]
        l0_end = work.lines_json[0]["timing"]["normal"]["end_ms"]
        l1_start = work.lines_json[1]["timing"]["normal"]["start_ms"]
        assert l1_start - l0_end == 450
        assert l3_start - l2_end == 1150


@pytest.mark.django_db
def test_work_pdf_multipage_hant_and_public_filters(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True,
    ):
        call_command("init_moyun")
        call_command("seed_poetry_canon", "--wave", "1a")
        nnj = ReadingWork.objects.get(slug="nian-nu-jiao-chi-bi-huai-gu")
        out_pdf = str(tmp_path / "nnj-hant-a4.pdf")
        render_work_pdf(nnj, out_pdf, variant="hant-a4")
        assert os.path.isfile(out_pdf)
        with open(out_pdf, "rb") as fh:
            assert fh.read(5) == b"%PDF-"

        client = APIClient()
        tenant = Tenant.objects.get(code="moyun")
        client.credentials(HTTP_X_TENANT_ID=str(tenant.id))
        # Filter Song Ci + theme + tier + q on SQLite
        r = client.get("/api/v1/moyun/works/?channel=poetry&tradition=song_ci&theme=moonlight&tier=2")
        assert r.status_code == 200
        slugs = [x["slug"] for x in r.json()["data"]]
        assert slugs == ["shui-diao-ge-tou-ming-yue-ji-shi-you"]

        # Unset audio -> has_audio is False
        assert r.json()["data"][0]["has_audio"] is False
        assert r.json()["data"][0]["illustration_url"] == "/images/poetry/shui-diao-ge-tou-ming-yue-ji-shi-you.webp"
        assert r.json()["data"][0]["illustration_thumb_url"] == "/images/poetry/shui-diao-ge-tou-ming-yue-ji-shi-you-thumb.webp"
        assert r.json()["data"][0]["illustration_alt_en"]
        assert r.json()["data"][0]["illustration_caption_zh"]
        assert r.json()["data"][0]["illustration_focal_point"]

        r_daily = client.get("/api/v1/moyun/daily-poem/")
        assert r_daily.status_code == 200
        assert r_daily.json()["data"]["poem"]["illustration_url"]
        assert r_daily.json()["data"]["poem"]["illustration_thumb_url"]

        # related_courses filters out unpublished levels
        draft_lv = CourseLevel.objects.create(
            tenant=nnj.tenant, slug="draft-lv", title_en="Draft", hsk_band=4, status="draft"
        )
        ls = CourseLesson.objects.create(
            tenant=nnj.tenant, level=draft_lv, slug="ls-1", title_en="Hidden", status="published"
        )
        ls.culture_bridge_works.add(nnj)
        r_det = client.get(f"/api/v1/moyun/works/poetry/{nnj.slug}/")
        assert r_det.status_code == 200
        assert r_det.json()["data"]["related_courses"] == []


@pytest.mark.django_db
def test_admin_diff_lock_reserved_slug_and_cross_tenant_idor(tmp_path):
    tenant = Tenant.objects.create(name="MOYUN", code="moyun")
    tenant.quota.max_admins = 5
    tenant.quota.save()
    other_tenant = Tenant.objects.create(name="OTHER", code="other")
    other_work = ReadingWork.objects.create(tenant=other_tenant, channel="poetry", slug="other-1", title_hans="他")
    owner = User.objects.create(
        tenant=tenant, username="owner_ci", email="owner_ci@example.com", is_admin=True, admin_type="tenant_owner"
    )
    client = APIClient()
    client.force_authenticate(user=owner)

    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True,
    ):
        # Reserved slug blocked
        r_res = client.post("/api/v1/moyun/admin/works/", {"channel": "poetry", "slug": "song-ci", "title_hans": "宋词"}, format="json")
        assert r_res.status_code == 400

        # Cross-tenant M2M blocked
        r_idor = client.post(
            "/api/v1/moyun/admin/works/",
            {"channel": "poetry", "slug": "idor-test", "title_hans": "测", "related_works": [str(other_work.id)]},
            format="json",
        )
        assert r_idor.status_code == 400

        # Create draft, generate 4 PDFs via new endpoint, publish, test diff-lock
        call_command("seed_poetry_canon", "--wave", "1a")
        w = ReadingWork.objects.get(slug="ru-meng-ling-chang-ji-xi-ting")
        # Metadata edit without changing locked fields -> 200
        r_ok = client.patch(
            f"/api/v1/moyun/admin/works/{w.id}/",
            {"slug": w.slug, "summary_en": "Updated summary."},
            format="json",
        )
        assert r_ok.status_code == 200
        # Changing locked field while published -> 409
        r_lock = client.patch(
            f"/api/v1/moyun/admin/works/{w.id}/",
            {"slug": "renamed-slug"},
            format="json",
        )
        assert r_lock.status_code == 409
        assert r_lock.json()["error_code"] == "WORK_PUBLISHED_LOCKED"
        # generate-pdfs on published -> 409
        assert client.post(f"/api/v1/moyun/admin/works/{w.id}/generate-pdfs/").status_code == 409
        # Unpublish then generate-pdfs -> 200
        assert client.post(f"/api/v1/moyun/admin/works/{w.id}/unpublish/", {"reason": "test"}, format="json").status_code == 200
        r_pdf = client.post(f"/api/v1/moyun/admin/works/{w.id}/generate-pdfs/")
        assert r_pdf.status_code == 200
        assert r_pdf.json()["data"]["pdf_hant_a4_path"].startswith("admin_staging/")


@pytest.mark.django_db
def test_wave1_all_24_canon_locks_and_counts():
    call_command("init_moyun")
    call_command("seed_poetry_canon", "--wave", "all", "--skip-pdfs")
    qs = ReadingWork.objects.filter(channel="poetry", status="published")
    assert qs.count() == 24
    assert qs.filter(tradition="tang_shi").count() == 12
    assert qs.filter(tradition="song_ci").count() == 12
    assert qs.get(slug="yu-lin-ling-han-chan-qi-qie").char_count == 102
    assert qs.get(slug="sheng-sheng-man-xun-xun-mi-mi").char_count == 97
    assert qs.get(slug="yong-yu-le-jing-kou-bei-gu-ting").char_count == 104
    dlh = qs.get(slug="die-lian-hua-ting-yuan-shen-shen")
    assert dlh.author_hans == "欧阳修"
    assert dlh.char_count == 60
    assert "Yangchun Ji" in (dlh.academic_extension_json or {}).get("variants", "")


@pytest.mark.django_db
def test_generate_work_commentary_tts_incremental_and_public_api(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        MINIMAX_API_KEY="dummy-key",
        MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True,
    ):
        call_command("init_moyun")
        call_command("seed_poetry_canon", "--wave", "1a", "--skip-pdfs")
        work = ReadingWork.objects.get(slug="shan-xing")
        assert work.commentary_scripts_json

        with (
            patch("moyun.services.tts_service.requests.post", side_effect=lambda *a, **kw: _fake_minimax_resp()),
            patch(
                "moyun.services.tts_service.concat_lines_with_pauses",
                side_effect=lambda mp3s, p, out: open(out, "wb").write(b"ID3ok"),
            ),
            patch("moyun.services.tts_service._measure_audio_duration_ms", return_value=15000),
            patch("moyun.services.tts_service.time.sleep", return_value=None),
        ):
            s1 = generate_work_commentary_tts(work, promote_if_published=True)
            assert s1["generated"] == 6
            assert s1["skipped"] == 0
            # Re-run should skip all 6 cached MP3s
            work.refresh_from_db()
            s2 = generate_work_commentary_tts(work, promote_if_published=True)
            assert s2["generated"] == 0
            assert s2["skipped"] == 6

        client = APIClient()
        tenant = Tenant.objects.get(code="moyun")
        client.credentials(HTTP_X_TENANT_ID=str(tenant.id))
        r_list = client.get("/api/v1/moyun/works/?channel=poetry")
        sx_list = next(x for x in r_list.json()["data"] if x["slug"] == "shan-xing")
        assert sx_list["has_commentary"] is True

        r_det = client.get("/api/v1/moyun/works/poetry/shan-xing/")
        chapters = r_det.json()["data"]["commentary_chapters"]
        assert len(chapters) == 3
        assert chapters[0]["chapter_key"] == "background"
        assert chapters[0]["audio_zh_url"].endswith(".mp3")
        assert chapters[0]["audio_en_url"].endswith(".mp3")
        assert "admin_staging" not in chapters[0]["audio_zh_url"]
