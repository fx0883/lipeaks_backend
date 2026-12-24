import os
from unittest.mock import MagicMock, patch

import pytest
from django.core.management import call_command
from django.test import override_settings
from rest_framework.test import APIClient

from moyun.models import ReadingWork
from moyun.services.course_pdf import (
    _build_course_html,
    _build_lesson_hans_to_hant_maps,
    _resolve_writing_stroke_count,
    _to_hant_inline,
)
from moyun.services.publish_validator import validate_work_for_publish
from moyun.services.sample_pack_pdf import render_sample_pack_pdf
from moyun.services.tts_service import generate_work_tts
from moyun.services.work_pdf import render_work_pdf
from users.models import Member, User


def _fake_minimax_response():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.raise_for_status.return_value = None
    # Minimal valid bytes stub encoded as hex
    mock_resp.json.return_value = {
        "base_resp": {"status_code": 0, "status_msg": "success"},
        "trace_id": "test-trace-id",
        "data": {"audio": b"ID3fake-mp3-data".hex()},
        "extra_info": {"audio_length": 1500},
    }
    return mock_resp


def _fake_concat(line_mp3s, pause_ms, output_path):
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "wb") as fh:
        fh.write(b"ID3merged-mp3")


@pytest.mark.django_db
def test_generate_work_tts_produces_valid_monotonic_timings(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        MINIMAX_API_KEY="dummy-key-for-unit-test",
        MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True,
    ):
        call_command("init_moyun")
        call_command("seed_moyun_demo")
        work = ReadingWork.objects.get(slug="shan-xing")
        work.status = "draft"
        work.save(update_fields=["status"])

        with (
            patch("moyun.services.tts_service.requests.post", return_value=_fake_minimax_response()),
            patch("moyun.services.tts_service.concat_lines_with_pauses", side_effect=_fake_concat),
            patch("moyun.services.tts_service._measure_audio_duration_ms", side_effect=[1400, 1500, 1600, 1450, 7300, 2100, 2200, 2150, 2250, 10950]),
            patch("moyun.services.tts_service.time.sleep", return_value=None),
        ):
            summary = generate_work_tts(work, voice_id="Chinese (Mandarin)_Lyrical_Voice")

        work.refresh_from_db()
        assert summary["normal_duration_ms"] == 7300
        assert summary["slow_duration_ms"] == 10950
        assert work.audio_normal_path.startswith("admin_staging/")
        assert work.audio_slow_path.startswith("admin_staging/")
        assert validate_work_for_publish(work) == []


@pytest.mark.django_db
def test_admin_generate_tts_and_media_preview_permissions(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        MINIMAX_API_KEY="dummy-key-for-unit-test",
        MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True,
    ):
        call_command("init_moyun")
        call_command("seed_moyun_demo")
        work = ReadingWork.objects.get(slug="jing-ye-si")

        admin_user = User.objects.create_superuser(
            username="moyun_tts_admin", email="tts_admin@example.com", password="pw"
        )
        member = Member.objects.create(tenant=work.tenant, username="plain_m", email="m@example.com")

        client = APIClient()
        url = f"/api/v1/moyun/admin/works/{work.id}/generate-tts/"

        # Unauthenticated / non-admin blocked
        assert client.post(url, format="json").status_code in (401, 403)
        client.force_authenticate(user=member)
        assert client.post(url, format="json").status_code in (401, 403)

        # Published work is locked (409)
        client.force_authenticate(user=admin_user)
        assert client.post(url, format="json").status_code == 409

        # Draft work succeeds
        work.status = "draft"
        work.save(update_fields=["status"])
        with (
            patch("moyun.services.tts_service.requests.post", return_value=_fake_minimax_response()),
            patch("moyun.services.tts_service.concat_lines_with_pauses", side_effect=_fake_concat),
            patch("moyun.services.tts_service._measure_audio_duration_ms", return_value=1600),
            patch("moyun.services.tts_service.time.sleep", return_value=None),
        ):
            res = client.post(url, {"voice_id": "Chinese (Mandarin)_Lyrical_Voice"}, format="json")
        assert res.status_code == 200
        body = res.json()["data"]
        assert body["audio_normal_path"].startswith("admin_staging/")
        assert body["tts_summary"]["voice_id"] == "Chinese (Mandarin)_Lyrical_Voice"

        # Preview endpoint streams MP3 for admin
        prev_res = client.get(f"/api/v1/moyun/admin/works/{work.id}/media-preview/audio-normal/")
        assert prev_res.status_code == 200
        assert prev_res["Content-Type"] == "audio/mpeg"
        assert b"ID3" in b"".join(prev_res.streaming_content)


@pytest.mark.django_db
def test_work_and_sample_pack_pdfs_render_valid_pdf_without_weasyprint(tmp_path):
    with override_settings(
        MEDIA_ROOT=str(tmp_path / "pub"),
        MOYUN_PRIVATE_MEDIA_ROOT=str(tmp_path / "priv"),
        MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True,
    ):
        call_command("init_moyun")
        call_command("seed_moyun_demo")
        work = ReadingWork.objects.get(slug="ren-zhi-chu")

        out_work = tmp_path / "work.pdf"
        out_sample = tmp_path / "sample.pdf"
        render_work_pdf(work, str(out_work), variant="hant-letter")
        render_sample_pack_pdf(work, str(out_sample))

        for path in (out_work, out_sample):
            data = path.read_bytes()
            assert data.startswith(b"%PDF-")
            assert len(data) > 5000


def test_hant_pdf_stroke_counts_and_inline_conversion():
    # P2-1: Traditional stroke counts must match rendered Traditional glyphs
    assert _resolve_writing_stroke_count({"char": "让", "hant": "讓", "stroke_count": 5}, "讓", True) == 24
    assert _resolve_writing_stroke_count({"char": "让", "hant": "讓", "stroke_count": 5}, "让", False) == 5
    assert _resolve_writing_stroke_count({"char": "画", "hant": "畫", "stroke_count": 8}, "畫", True) == 12
    assert _resolve_writing_stroke_count({"char": "画", "hant": "畫", "stroke_count": 8}, "画", False) == 8
    assert _resolve_writing_stroke_count({"char": "关", "hant": "關", "stroke_count": 6}, "關", True) == 19
    assert (
        _resolve_writing_stroke_count(
            {"char": "关", "hant": "關", "stroke_count": 6, "stroke_count_hant": 19}, "關", True
        )
        == 19
    )

    # P2-2: Inline Chinese examples inside English copy convert cleanly without polysemy errors
    class DummyLevel:
        title_en = "Chinese Level 2"

    class DummyLesson:
        pedagogy_version = 2
        unit_number = 4
        lesson_order = 12
        title_hans = "音乐、绘画与发现"
        title_hant = "音樂、繪畫與發現"
        title_en = "Music, Art & Discovery"
        level = DummyLevel()
        summary_en = "Explore 让 / 叫, 只要……，就……, 原来, 干净, 发现, 以后, and 干杯."
        objectives_json = ["Use 让 / 叫 to describe how music makes you feel."]
        review_label_en = "Review: 听音乐 & 发现"
        review_vocab_json = []
        vocab_json = [
            {"hans": "干净", "hant": "乾淨", "pinyin": "gānjìng", "pos": "adj", "meaning_en": "clean (Opposite: 脏)", "collocations": []},
            {"hans": "发现", "hant": "發現", "pinyin": "fāxiàn", "pos": "v", "meaning_en": "to discover (比 看见 deeper)", "collocations": []},
        ]
        lines_json = [
            {
                "scene_index": 0,
                "scene_title_en": "Scene 1: 听音乐",
                "speaker": "A",
                "chars": [{"hans": "让", "hant": "讓", "pinyin": "ràng", "punct_after": ""}],
                "translation_en": "Let us listen.",
            }
        ]
        grammar_json = [
            {
                "title_en": "Causative 让 / 叫",
                "pattern": "A + 让 + B + Adj / 觉得……",
                "explanation_en": "Use 只要 + Condition，就 + Result and 原来 for discovery.",
                "common_mistake_en": "Avoid putting 吗 after 觉得.",
            }
        ]
        writing_chars_json = [
            {"char": "让", "hant": "讓", "pinyin": "ràng", "stroke_count": 5},
            {"char": "画", "hant": "畫", "pinyin": "huà", "stroke_count": 8},
        ]

    dummy = DummyLesson()
    phrase_map, char_map = _build_lesson_hans_to_hant_maps(dummy)
    converted = _to_hant_inline(dummy.summary_en, phrase_map, char_map)
    assert "讓 / 叫" in converted
    assert "原來" in converted
    assert "乾淨" in converted
    assert "發現" in converted
    assert "以後" in converted
    assert "乾杯" in converted
    # Polysemous words that stay identical in Traditional must not be mangled
    assert "只要……，就……" in converted

    html_hant = _build_course_html(dummy, variant="hant-a4")
    assert "讓 · ràng · 24 strokes" in html_hant
    assert "畫 · huà · 12 strokes" in html_hant
    assert "讓 / 叫" in html_hant
    assert "聽音樂" in html_hant
    assert "覺得" in html_hant
    assert "嗎" in html_hant
    assert "髒" in html_hant

    html_hans = _build_course_html(dummy, variant="hans-a4")
    assert "让 · ràng · 5 strokes" in html_hans
    assert "画 · huà · 8 strokes" in html_hans
    assert "让 / 叫" in html_hans
    assert "听音乐" in html_hans

    # P2 cleanup: phrase conversion for L0 L7 + HSK 2 L18 + HSK 3 Traditional stroke counts
    assert _to_hant_inline("Rule: 先中间后两边, 今后注意周围。", phrase_map, char_map) == "Rule: 先中間後兩邊, 今後注意周圍。"
    assert _to_hant_inline("Action: 发送电子邮件, 发展全面。", phrase_map, char_map) == "Action: 發送電子郵件, 發展全面。"
    hsk3_expected = [
        ("决", "決", 6, 7),
        ("证", "證", 7, 19),
        ("约", "約", 6, 9),
        ("环", "環", 8, 17),
        ("丰", "豐", 4, 18),
        ("达", "達", 6, 12),
        ("读", "讀", 10, 22),
        # HSK 3 Batch 2 (L7-L12)
        ("议", "議", 5, 20),
        ("责", "責", 8, 11),
        ("总", "總", 9, 17),
        ("专", "專", 4, 11),
        ("资", "資", 10, 13),
        ("职", "職", 11, 18),
        ("价", "價", 6, 15),
        ("费", "費", 9, 12),
        ("纪", "紀", 6, 9),
        ("线", "線", 8, 15),
        ("铁", "鐵", 10, 21),
        ("伤", "傷", 6, 13),
        ("养", "養", 9, 15),
        ("评", "評", 7, 12),
    ]
    for s_ch, t_ch, s_cnt, t_cnt in hsk3_expected:
        item = {"char": s_ch, "hant": t_ch, "stroke_count": s_cnt}
        assert _resolve_writing_stroke_count(item, t_ch, True) == t_cnt
        assert _resolve_writing_stroke_count(item, s_ch, False) == s_cnt


def test_course_pdf_mapping_dicts_have_no_duplicate_keys():
    import ast
    from pathlib import Path

    import moyun.services.course_pdf as course_pdf_mod

    src = Path(course_pdf_mod.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    targets = {"_HANT_STROKE_COUNTS", "_COMMON_HANS_TO_HANT_PHRASES", "_COMMON_HANS_TO_HANT_CHARS"}
    found = set()
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id in targets:
            found.add(node.target.id)
            keys = [ast.literal_eval(k) for k in node.value.keys]
            dups = len(keys) - len(set(keys))
            assert dups == 0, f"{node.target.id} has {dups} duplicate keys"
    assert found == targets
    assert "py_text[:88]" not in src, "Pillow PDF fallback must wrap dialogue pinyin instead of truncating at 88 chars"
