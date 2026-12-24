import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction

from common.middleware.enhanced_api_logging_middleware import _is_moyun_body_skipped
from moyun.constants import HTTP_TO_BUSINESS_CODE
from moyun.models import (
    CourseLesson,
    CourseLevel,
    CourseProgress,
    HskSyllabusItem,
    PinyinAudioClip,
)
from moyun.services.tenant import get_moyun_tenant
from users.models import Member


@pytest.mark.django_db
def test_course_models_constraints_and_defaults():
    call_command("init_moyun")
    tenant = get_moyun_tenant()

    assert HTTP_TO_BUSINESS_CODE[502] == 5004

    lvl = CourseLevel.objects.create(
        tenant=tenant, slug="hsk-1", hsk_band=1, title_en="Chinese Level 1 (HSK 3.0-Aligned)"
    )
    lesson = CourseLesson.objects.create(
        tenant=tenant, level=lvl, unit_number=1, lesson_order=1, slug="greetings", title_en="Greetings"
    )
    assert len(f"course-{lvl.slug}-{lesson.slug}") <= 120

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CourseLevel.objects.create(tenant=tenant, slug="hsk-1", hsk_band=1, title_en="Dup")

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CourseLevel.objects.create(tenant=tenant, slug="pinyin", hsk_band=0, title_en="Bad")

    m = Member.objects.create(tenant=tenant, username="m_cp1", email="cp1@example.com")
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            CourseProgress.objects.create(tenant=tenant, member=m, lesson=lesson, best_quiz_score=105)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            PinyinAudioClip.objects.create(
                tenant=tenant, canonical_syllable="ma", tone=6, display_pinyin="ma", carrier_text="妈", category="syllable"
            )


@pytest.mark.django_db
def test_enhanced_logging_skips_course_binary_paths():
    assert _is_moyun_body_skipped("/api/v1/moyun/courses/levels/hsk-1/lessons/greetings/pdf/hans-a4/") is True
    assert _is_moyun_body_skipped("/api/v1/moyun/admin/course-lessons/abc-123/media-preview/audio-normal/") is True
    assert _is_moyun_body_skipped("/api/v1/moyun/admin/course-lessons/abc-123/upload-media/") is True
    assert _is_moyun_body_skipped("/api/v1/moyun/courses/levels/") is False


@pytest.mark.django_db
def test_import_hsk_syllabus_clean_and_poisoned_rejection(tmp_path):
    call_command("init_moyun")

    # Clean stripped import (real repo fixture)
    call_command("import_hsk_syllabus")
    words = HskSyllabusItem.objects.filter(item_kind="word")
    chars = HskSyllabusItem.objects.filter(item_kind="char")
    grammar = HskSyllabusItem.objects.filter(item_kind="grammar")
    assert words.count() >= 10000
    assert chars.count() >= 2500
    assert grammar.count() >= 500
    assert words.filter(band_label="7-9", hsk_band=7).exists()
    assert chars.filter(simplified="爱", traditional="愛").exists()
    # Grammar rows with empty Content fall back cleanly to Details
    assert grammar.exclude(simplified="").count() == grammar.count()

    # Single-file re-import must NOT wipe other item_kinds
    only_grammar = tmp_path / "only_g"
    only_grammar.mkdir()
    (only_grammar / "hsk30-grammar.csv").write_text(
        "No,Level,Group,Category,Details,Content\n1,1,词类,名词,方位,上、下\n",
        encoding="utf-8",
    )
    word_count_before = words.count()
    char_count_before = chars.count()
    call_command("import_hsk_syllabus", f"--source-dir={only_grammar}")
    assert HskSyllabusItem.objects.filter(item_kind="word").count() == word_count_before
    assert HskSyllabusItem.objects.filter(item_kind="char").count() == char_count_before

    # Restore full grammar
    call_command("import_hsk_syllabus")
    before = HskSyllabusItem.objects.count()

    # Poisoned CSV with Variants/CEDICT must fail
    bad_dir = tmp_path / "bad_csv"
    bad_dir.mkdir()
    (bad_dir / "hsk30.csv").write_text(
        "ID,Simplified,Traditional,Pinyin,POS,Level,WebNo,WebPinyin,OCR,Variants\n"
        'L1-0001,爸爸,爸爸,bàba,N,1,1,bàba,爸爸,"[{""CEDICT"":""x""}]"\n',
        encoding="utf-8",
    )
    with pytest.raises(CommandError):
        call_command("import_hsk_syllabus", f"--source-dir={bad_dir}")
    assert HskSyllabusItem.objects.count() == before

    # Poisoned complete.json: empty array must abort without deleting
    empty_json = tmp_path / "empty.json"
    empty_json.write_text("[]", encoding="utf-8")
    with pytest.raises(CommandError):
        call_command("import_hsk_syllabus", f"--complete-json={empty_json}")

    # Poisoned complete.json: bad nested transcriptions key
    bad_trans = tmp_path / "bad_trans.json"
    bad_trans.write_text(
        json.dumps([{
            "simplified": "爱",
            "level": ["new-1"],
            "pos": ["v"],
            "forms": [{"traditional": "愛", "transcriptions": {"pinyin": "ài", "cedict": "bad"}}],
        }]),
        encoding="utf-8",
    )
    with pytest.raises(CommandError):
        call_command("import_hsk_syllabus", f"--complete-json={bad_trans}")

    # Poisoned complete.min.json
    bad_min = tmp_path / "complete.min.json"
    bad_min.write_text("[]", encoding="utf-8")
    with pytest.raises(CommandError):
        call_command("import_hsk_syllabus", f"--complete-json={bad_min}")


def test_verify_course_provenance_script_catches_embedded_csv_and_secrets(tmp_path):
    default_script = Path(__file__).resolve().parents[3] / "lipeaks_moyun" / "scripts" / "verify-course-provenance.py"
    script = Path(os.getenv("MOYUN_PROVENANCE_SCRIPT", str(default_script)))
    if not script.is_file():
        pytest.skip("Sibling lipeaks_moyun provenance script not present")

    ok = subprocess.run([sys.executable, str(script)], capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr

    # Embedded CEDICT JSON inside a CSV cell with clean headers must be caught
    bad_csv_dir = tmp_path / "bad_csv"
    bad_csv_dir.mkdir()
    (bad_csv_dir / "leak.csv").write_text(
        'ID,Notes\n1,"[{""CEDICT"":""a|b[c1]""}]"\n',
        encoding="utf-8",
    )
    fail_csv = subprocess.run(
        [sys.executable, str(script), "--backend-dir", str(bad_csv_dir), "--skip-hash-check"],
        capture_output=True,
        text=True,
    )
    assert fail_csv.returncode != 0

    # Secret bypass attempt inside JSON containing 'excluded' must be caught
    bad_prov_dir = tmp_path / "bad_prov"
    bad_prov_dir.mkdir()
    (bad_prov_dir / "hsk-syllabus-provenance.json").write_text('{"note":"hsk-1 clean","files":[]}', encoding="utf-8")
    (bad_prov_dir / "minimax-tts-provenance.json").write_text(
        '{"note":"keys excluded","api_key":"dummy-secret-value-12345"}', encoding="utf-8"
    )
    fail_sec = subprocess.run(
        [sys.executable, str(script), "--provenance-dir", str(bad_prov_dir), "--skip-hash-check"],
        capture_output=True,
        text=True,
    )
    assert fail_sec.returncode != 0
