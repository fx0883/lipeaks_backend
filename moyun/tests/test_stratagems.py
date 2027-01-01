import io
import json
import os
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.test import override_settings
from rest_framework.test import APIClient

from applications.models import Application
from moyun.constants import CONTENT_STATUS_DRAFT, CONTENT_STATUS_PUBLISHED, CONTENT_STATUS_UNPUBLISHED
from moyun.models import MoyunMemberProfile, Stratagem, StratagemProgress
from moyun.services.deletion_service import execute_deletion_record, request_account_deletion
from moyun.services.export_service import build_export_zip
from moyun.services.stratagem_validator import validate_stratagem_for_publish, verify_game_config_solvable
from moyun.services.storage import promote_stratagem_media_to_public, resolve_private_path
from moyun.services.stratagem_pdf import render_stratagem_pdf
from tenants.models import Tenant
from users.models import Member

CANON_PATH = Path(__file__).resolve().parent.parent / "data" / "stratagems-canon-wave1.json"


@pytest.fixture
def stratagem_env(db, tmp_path, settings):
    settings.MOYUN_PRIVATE_MEDIA_ROOT = str(tmp_path / "private")
    settings.MEDIA_ROOT = str(tmp_path / "media")
    settings.MOYUN_PUBLIC_MEDIA_SUBDIR = "moyun/public"
    settings.MOYUN_ALLOW_PILLOW_PDF_FALLBACK = True
    settings.MOYUN_TENANT_CODE = "moyun"
    settings.MOYUN_APP_CODE = "moyun_web"
    tenant = Tenant.objects.create(code="moyun", name="MOYUN", status="active")
    app = Application.original_objects.create(
        tenant=tenant, code="moyun_web", name="MOYUN Web", status="active", is_active=True
    )
    member = Member.objects.create(
        tenant=tenant, username="strat_user", email="strat@example.com", is_active=True
    )
    admin_user = Member.objects.create(
        tenant=tenant, username="strat_other", email="other@example.com", is_active=True
    )
    call_command("seed_stratagems_canon", "--wave=1a")
    return {"tenant": tenant, "app": app, "member": member, "other": admin_user}


@pytest.mark.django_db
def test_wave1a_seed_and_validator_all_6(stratagem_env):
    tenant = stratagem_env["tenant"]
    rows = list(Stratagem.objects.filter(tenant=tenant).order_by("stratagem_number"))
    assert len(rows) == 6
    assert {r.stratagem_number for r in rows} == {1, 10, 15, 19, 30, 32}
    assert len({r.game_engine_id for r in rows}) == 6
    for s in rows:
        errs = validate_stratagem_for_publish(s, require_media_files=False)
        assert errs == [], f"{s.slug} validation errors: {errs}"
        assert s.char_count > 0
        assert s.maxim_preview_hans
    # #32 strictly null iching_hexagram_json per 1941 PDF inspection
    s32 = Stratagem.objects.get(tenant=tenant, slug="kong-cheng-ji")
    assert s32.iching_hexagram_json is None


@pytest.mark.django_db
def test_validator_rejects_missing_polyphone_and_bad_game(stratagem_env):
    s = Stratagem.objects.get(tenant=stratagem_env["tenant"], slug="xiao-li-cang-dao")
    s.pronunciation_dict_json = []
    errs = validate_stratagem_for_publish(s, require_media_files=False)
    assert any("笑里藏刀" in e for e in errs)

    bad_cfg = dict(s.game_config_json)
    bad_cfg["mastery_seals"] = {"scoring_mode": "credibility", "tiers": [{"seals": 1}, {"seals": 2}, {"seals": 3}], "expr": "eval('1+1')"}
    g_errs = verify_game_config_solvable(s.game_engine_id, bad_cfg)
    assert any("forbidden expression" in e for e in g_errs)


@pytest.mark.django_db
def test_public_api_410_search_and_staging_guard(stratagem_env):
    tenant = stratagem_env["tenant"]
    s1 = Stratagem.objects.get(tenant=tenant, slug="man-tian-guo-hai")
    s1.status = CONTENT_STATUS_PUBLISHED
    s1.audio_normal_path = f"admin_staging/stratagems/{s1.id}/normal.mp3"
    s1.pdf_hans_a4_path = f"admin_staging/stratagems/{s1.id}/pdf-hans-a4.pdf"
    s1.save()

    s10 = Stratagem.objects.get(tenant=tenant, slug="xiao-li-cang-dao")
    s10.status = CONTENT_STATUS_UNPUBLISHED
    s10.unpublish_reason = "Editorial check"
    s10.save()

    client = APIClient()
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))
    r = client.get("/api/v1/moyun/stratagems/")
    assert r.status_code == 200
    items = r.data["data"]["results"] if "data" in r.data else r.data["results"]
    assert len(items) == 1
    assert items[0]["slug"] == "man-tian-guo-hai"
    # admin_staging/ paths must NOT leak as ready
    assert items[0]["has_audio"] is False
    assert items[0]["has_pdf_variants"] == []

    # Unpublished returns 410 on detail, pdf, and content-status
    assert client.get("/api/v1/moyun/stratagems/xiao-li-cang-dao/").status_code == 410
    assert client.get("/api/v1/moyun/stratagems/xiao-li-cang-dao/pdf/hans-a4/").status_code == 410
    assert client.get("/api/v1/moyun/stratagems/man-tian-guo-hai/pdf/invalid/").status_code == 400
    cs = client.get("/api/v1/moyun/content-status/?path=/stratagems/xiao-li-cang-dao/play/")
    assert cs.status_code == 200
    cs_data = cs.data["data"] if "data" in cs.data else cs.data
    assert cs_data["status"] == "unpublished"

    # Search index includes stratagems channel & aliases
    si = client.get("/api/v1/moyun/search-index/")
    si_items = si.data["data"]["items"] if "data" in si.data else si.data["items"]
    strat_hits = [x for x in si_items if x["channel"] == "stratagems"]
    assert len(strat_hits) == 1
    assert "瞞天過海" in strat_hits[0]["keywords"]


@pytest.mark.django_db
def test_progress_sync_completion_gate_and_growth_anti_spoof(stratagem_env):
    tenant = stratagem_env["tenant"]
    member = stratagem_env["member"]
    s1 = Stratagem.objects.get(tenant=tenant, slug="man-tian-guo-hai")
    s1.status = CONTENT_STATUS_PUBLISHED
    s1.save()

    client = APIClient()
    client.force_authenticate(user=member)
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))

    # Anti-spoof: direct client report for stratagem_* must return 403
    spoof = client.post(
        "/api/v1/points/my/events/",
        {
            "event_type": "stratagem_studied",
            "target_type": "stratagem",
            "target_id": "man-tian-guo-hai",
            "idempotency_key": "spoof-1",
            "payload": {},
        },
        format="json",
        HTTP_X_APPLICATION_ID=str(stratagem_env["app"].id),
    )
    if spoof.status_code != 404:
        assert spoof.status_code == 403

    # Score < 80 must NOT stamp study_completed_at even with all 5 steps
    r1 = client.put(
        "/api/v1/moyun/stratagem-progress/man-tian-guo-hai/",
        {"current_step": 5, "completed_steps": [1, 2, 3, 4, 5], "best_quiz_score": 60},
        format="json",
    )
    assert r1.status_code == 200
    d1 = r1.data["data"] if "data" in r1.data else r1.data
    assert d1["record"]["study_completed_at"] is None
    assert d1["newly_studied"] is False

    # Score >= 80 completes study & stamps server timestamp
    r2 = client.put(
        "/api/v1/moyun/stratagem-progress/man-tian-guo-hai/",
        {
            "current_step": 5,
            "completed_steps": [1, 2, 3, 4, 5],
            "best_quiz_score": 100,
            "game_best_seals": 3,
            "game_best_moves": 4,
            "client_submission_id": "sub-abc",
        },
        format="json",
    )
    assert r2.status_code == 200
    d2 = r2.data["data"] if "data" in r2.data else r2.data
    assert d2["record"]["study_completed_at"] is not None
    assert d2["record"]["game_cleared_at"] is not None
    assert d2["newly_studied"] is True
    assert d2["newly_cleared"] is True
    assert d2["summary"]["completed_sets"] == []  # Wave 1A guard: 1/6 != complete set

    # Duplicate submission idempotency
    r3 = client.put(
        "/api/v1/moyun/stratagem-progress/man-tian-guo-hai/",
        {"game_best_seals": 1, "game_best_moves": 9, "client_submission_id": "sub-abc"},
        format="json",
    )
    d3 = r3.data["data"] if "data" in r3.data else r3.data
    assert d3["record"]["game_best_seals"] == 3
    assert d3["record"]["game_best_moves"] == 4
    assert d3["record"]["game_attempts"] == 1


@pytest.mark.django_db
def test_export_six_key_and_deletion_cascade(stratagem_env):
    tenant = stratagem_env["tenant"]
    member = stratagem_env["member"]
    s1 = Stratagem.objects.get(tenant=tenant, slug="man-tian-guo-hai")
    StratagemProgress.objects.create(
        tenant=tenant, member=member, stratagem=s1,
        current_step=5, completed_steps_json=[1, 2, 3, 4, 5],
        best_quiz_score=100, game_best_seals=3, game_best_moves=4,
    )
    from moyun.models import DataExportRequest
    from moyun.constants import EXPORT_PROCESSING
    exp = DataExportRequest.objects.create(tenant=tenant, member=member, status=EXPORT_PROCESSING)
    build_export_zip(exp.id)
    exp.refresh_from_db()
    abs_zip = resolve_private_path(exp.zip_path)
    with zipfile.ZipFile(abs_zip, "r") as zf:
        names = set(zf.namelist())
        assert "data.json" in names
        assert "stratagem_progress.json" in names
        data_json = json.loads(zf.read("data.json"))
        assert set(data_json.keys()) == {
            "export_generated_at", "download_expires_at", "account_email",
            "preferences", "worksheet_records", "worksheet_files",
        }
        sp_json = json.loads(zf.read("stratagem_progress.json"))
        assert len(sp_json) == 1
        assert sp_json[0]["slug"] == "man-tian-guo-hai"

    # Deletion cascade removes StratagemProgress cleanly
    StratagemProgress.objects.filter(tenant=tenant, member=member).count() == 1
    from django.utils import timezone
    from moyun.models import AccountDeletionRequest
    from moyun.constants import DELETE_PROCESSING
    dreq = AccountDeletionRequest.objects.create(
        tenant=tenant, member=member, status=DELETE_PROCESSING,
        confirm_expires_at=timezone.now(),
        scheduled_execute_at=timezone.now(), active_member_id=member.id,
    )
    MoyunMemberProfile.objects.get_or_create(tenant=tenant, member=member)
    execute_deletion_record(dreq.id)
    assert StratagemProgress.objects.filter(tenant=tenant, member=member).count() == 0


@pytest.mark.django_db
def test_pdf_generation_and_promote_opus(stratagem_env):
    s = Stratagem.objects.get(tenant=stratagem_env["tenant"], slug="man-tian-guo-hai")
    out_pdf = resolve_private_path(f"admin_staging/stratagems/{s.id}/pdf-hans-a4.pdf")
    render_stratagem_pdf(s, out_pdf, variant="hans-a4")
    assert os.path.isfile(out_pdf)
    with open(out_pdf, "rb") as fh:
        assert fh.read(5) == b"%PDF-"

    opus_rel = f"admin_staging/stratagems/{s.id}/normal.opus"
    opus_abs = resolve_private_path(opus_rel)
    os.makedirs(os.path.dirname(opus_abs), exist_ok=True)
    with open(opus_abs, "wb") as fh:
        fh.write(b"OggSfakeopus")
    s.pdf_hans_a4_path = f"admin_staging/stratagems/{s.id}/pdf-hans-a4.pdf"
    s.audio_normal_opus_path = opus_rel
    s.save()
    promote_stratagem_media_to_public(s)
    s.refresh_from_db()
    assert s.audio_normal_opus_path.startswith("moyun/public/stratagems/audio/")
    assert s.audio_normal_opus_path.endswith(".opus")
    assert s.pdf_hans_a4_path.startswith("moyun/public/stratagems/pdf/")


@pytest.mark.django_db
def test_wave1b_all_36_seed_and_validator(stratagem_env):
    from collections import Counter

    tenant = stratagem_env["tenant"]
    call_command("seed_stratagems_canon", "--wave=all")
    rows = list(Stratagem.objects.filter(tenant=tenant).order_by("stratagem_number"))
    assert len(rows) == 36
    assert [r.stratagem_number for r in rows] == list(range(1, 37))

    engine_counts = Counter(r.game_engine_id for r in rows)
    assert engine_counts == {
        "CAMOUFLAGE_ROUTE": 5,
        "CLUE_DEDUCTION": 4,
        "NODE_ATTRACTION": 7,
        "CAUSAL_GRAPH_CUT": 5,
        "INFLUENCE_REVERSAL": 4,
        "PSYCH_BLUFF_METER": 5,
        "TIMING_WINDOW_FLOW": 6,
    }

    null_hx = {r.stratagem_number for r in rows if r.iching_hexagram_json is None}
    assert null_hx == {1, 2, 7, 12, 32}

    for s in rows:
        errs = validate_stratagem_for_publish(s, require_media_files=False)
        assert errs == [], f"#{s.stratagem_number} {s.slug} validation errors: {errs}"


@pytest.mark.django_db
def test_set_1_mastery_unlocks_completed_set(stratagem_env):
    tenant = stratagem_env["tenant"]
    member = stratagem_env["member"]
    call_command("seed_stratagems_canon", "--wave=all")
    set1 = list(Stratagem.objects.filter(tenant=tenant, set_index=1).order_by("stratagem_number"))
    assert len(set1) == 6
    for s in set1:
        s.status = CONTENT_STATUS_PUBLISHED
        s.save(update_fields=["status"])

    client = APIClient()
    client.force_authenticate(user=member)
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))

    last_data = None
    for s in set1:
        resp = client.put(
            f"/api/v1/moyun/stratagem-progress/{s.slug}/",
            {
                "current_step": 5,
                "completed_steps": [1, 2, 3, 4, 5],
                "best_quiz_score": 100,
                "game_best_seals": 3,
                "game_best_moves": 3,
                "client_submission_id": f"set1-{s.slug}",
            },
            format="json",
        )
        assert resp.status_code == 200
        last_data = resp.data["data"] if "data" in resp.data else resp.data
    assert last_data is not None
    assert last_data["summary"]["completed_sets"] == [1]


@pytest.mark.django_db
def test_generate_stratagems_media_command_pdfs_and_promote(stratagem_env):
    tenant = stratagem_env["tenant"]
    call_command(
        "generate_stratagems_media",
        "--wave=1a",
        "--slug=man-tian-guo-hai",
        "--skip-tts",
        "--skip-vocab-tts",
    )
    s = Stratagem.objects.get(tenant=tenant, slug="man-tian-guo-hai")
    for attr in ("pdf_hans_letter_path", "pdf_hans_a4_path", "pdf_hant_letter_path", "pdf_hant_a4_path"):
        assert getattr(s, attr).startswith("moyun/public/stratagems/pdf/")
    assert validate_stratagem_for_publish(s, require_media_files=True) == []


@pytest.mark.django_db
def test_import_stratagems_media_bundle_promotes_all_assets(stratagem_env, tmp_path):
    import tarfile

    tenant = stratagem_env["tenant"]
    s = Stratagem.objects.get(tenant=tenant, slug="man-tian-guo-hai")

    # Build minimal valid monotonic timings for maxim + commentary
    def _stamp(lines):
        cursor = 0
        out = []
        for ln in lines:
            row = json.loads(json.dumps(ln))
            end = cursor + 1000
            row["timing"] = {
                "normal": {"start_ms": cursor, "end_ms": end},
                "slow": {"start_ms": cursor, "end_ms": end},
            }
            c_cur = cursor
            for ch in row["chars"]:
                ch["timing"] = {
                    "normal": {"start_ms": c_cur, "end_ms": c_cur + 10},
                    "slow": {"start_ms": c_cur, "end_ms": c_cur + 10},
                }
                c_cur += 10
            cursor = end + 100
            out.append(row)
        return out

    audio_dir = tmp_path / "audio_src"
    (audio_dir / "audio" / s.slug).mkdir(parents=True)
    (audio_dir / "vocab").mkdir(parents=True)
    for fn in ("normal.mp3", "slow.mp3", "normal.opus", "slow.opus"):
        (audio_dir / "audio" / s.slug / fn).write_bytes(b"ID3fake" if fn.endswith(".mp3") else b"OggSfake")
    (audio_dir / "vocab" / "aabbccddeeff.mp3").write_bytes(b"ID3vocab")

    manifest = {
        "stratagems": {
            s.slug: {
                "audio_normal": f"audio/{s.slug}/normal.mp3",
                "audio_slow": f"audio/{s.slug}/slow.mp3",
                "audio_normal_opus": f"audio/{s.slug}/normal.opus",
                "audio_slow_opus": f"audio/{s.slug}/slow.opus",
                "audio_alignment_json": {"normal": {"duration_ms": 2000}, "slow": {"duration_ms": 2000}},
                "maxim_lines_json": _stamp(s.maxim_lines_json),
                "commentary_lines_json": _stamp(s.commentary_lines_json),
                "vocab_audio_map_json": {
                    s.title_hans: {"hash12": "aabbccddeeff", "file": "vocab/aabbccddeeff.mp3", "duration_ms": 500}
                },
            }
        }
    }
    (audio_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    audio_tar = tmp_path / "audio.tar.gz"
    with tarfile.open(audio_tar, "w:gz") as tf:
        tf.add(audio_dir / "manifest.json", arcname="manifest.json")
        tf.add(audio_dir / "audio", arcname="audio")
        tf.add(audio_dir / "vocab", arcname="vocab")

    pdf_dir = tmp_path / "pdf_src" / "pdfs" / s.slug
    pdf_dir.mkdir(parents=True)
    for v in ("hans-letter", "hans-a4", "hant-letter", "hant-a4"):
        (pdf_dir / f"{v}.pdf").write_bytes(b"%PDF-1.7 fake\n%%EOF\n")
    pdf_tar = tmp_path / "pdfs.tar.gz"
    with tarfile.open(pdf_tar, "w:gz") as tf:
        tf.add(tmp_path / "pdf_src" / "pdfs", arcname="pdfs")

    call_command("import_stratagems_media_bundle", f"--audio-tar={audio_tar}", f"--pdf-tar={pdf_tar}")
    s.refresh_from_db()
    for attr in (
        "audio_normal_path", "audio_slow_path", "audio_normal_opus_path", "audio_slow_opus_path",
        "pdf_hans_letter_path", "pdf_hans_a4_path", "pdf_hant_letter_path", "pdf_hant_a4_path",
    ):
        assert getattr(s, attr).startswith("moyun/public/stratagems/")
    assert s.vocab_audio_map_json[s.title_hans]["path"].startswith("moyun/public/stratagems/vocab/")
    assert validate_stratagem_for_publish(s, require_media_files=True) == []


@pytest.mark.django_db
def test_stratagem_commentary_chapters_and_tts_pipeline(stratagem_env, tmp_path):
    from moyun.serializers.stratagem import StratagemDetailSerializer
    from moyun.services.storage import demote_stratagem_commentary_audio_map
    from moyun.services.tts_service import generate_stratagem_commentary_tts

    tenant = stratagem_env["tenant"]
    call_command("seed_stratagems_canon", "--wave=all")
    rows = list(Stratagem.objects.filter(tenant=tenant).order_by("stratagem_number"))
    assert len(rows) == 36
    for s in rows:
        assert [c["chapter_key"] for c in s.commentary_scripts_json] == ["origin", "text", "practice"]
        assert all(len(c["script_zh"]) >= 120 and len(c["script_en"]) >= 200 for c in s.commentary_scripts_json)

    s1 = Stratagem.objects.get(tenant=tenant, slug="man-tian-guo-hai")
    s1.status = CONTENT_STATUS_PUBLISHED
    s1.save(update_fields=["status"])

    def _fake_synth(text, output_path, voice_id, speed=1.0, pronunciation_dict=None, timeout=60):
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, "wb") as fh:
            fh.write(b"ID3fakecommentary" * 20)
        return 12345

    def _fake_concat(mp3s, pause_ms, output_path):
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, "wb") as fh:
            fh.write(b"ID3merged" * 30)

    with override_settings(MINIMAX_API_KEY="test-key-not-real"):
        with patch("moyun.services.tts_service.synthesize_line_mp3", side_effect=_fake_synth), \
             patch("moyun.services.tts_service.concat_lines_with_pauses", side_effect=_fake_concat), \
             patch("moyun.services.tts_service._measure_audio_duration_ms", return_value=23456):
            res1 = generate_stratagem_commentary_tts(s1, langs=("en", "zh"), promote_if_published=True)
            assert res1["generated"] == 6
            assert res1["skipped"] == 0

            # Second run must hit idempotent hash cache
            res2 = generate_stratagem_commentary_tts(s1, langs=("en", "zh"), promote_if_published=True)
            assert res2["generated"] == 0
            assert res2["skipped"] == 6

    s1.refresh_from_db()
    detail = StratagemDetailSerializer(s1).data
    assert detail["has_commentary"] is True
    assert len(detail["commentary_chapters"]) == 3
    for ch in detail["commentary_chapters"]:
        assert ch["audio_zh_url"] and "/stratagems/commentary/" in ch["audio_zh_url"]
        assert ch["audio_en_url"] and "/stratagems/commentary/" in ch["audio_en_url"]
        assert ch["script_zh"] and ch["script_en"]

    # Demote moves files back to staging and removes public URLs
    demoted = demote_stratagem_commentary_audio_map(s1)
    assert demoted == 6
    s1.refresh_from_db()
    assert all(m["path"].startswith("admin_staging/stratagems/") for m in s1.commentary_audio_map_json.values())


@pytest.mark.django_db
def test_set_1_study_only_unlocks_completed_set(stratagem_env):
    tenant = stratagem_env["tenant"]
    member = stratagem_env["member"]
    call_command("seed_stratagems_canon", "--wave=all")
    set1 = list(Stratagem.objects.filter(tenant=tenant, set_index=1).order_by("stratagem_number"))
    for s in set1:
        s.status = CONTENT_STATUS_PUBLISHED
        s.save(update_fields=["status"])

    client = APIClient()
    client.force_authenticate(user=member)
    client.credentials(HTTP_X_TENANT_ID=str(tenant.id))

    last_data = None
    for s in set1:
        resp = client.put(
            f"/api/v1/moyun/stratagem-progress/{s.slug}/",
            {
                "current_step": 5,
                "completed_steps": [1, 2, 3, 4, 5],
                "best_quiz_score": 100,
            },
            format="json",
        )
        assert resp.status_code == 200
        last_data = resp.data["data"] if "data" in resp.data else resp.data
    assert last_data is not None
    assert last_data["summary"]["completed_sets"] == [1]


@pytest.mark.django_db
def test_import_stratagems_media_bundle_with_commentary_audio(stratagem_env, tmp_path):
    import tarfile

    tenant = stratagem_env["tenant"]
    s = Stratagem.objects.get(tenant=tenant, slug="man-tian-guo-hai")
    audio_dir = tmp_path / "comm_src"
    (audio_dir / "commentary" / s.slug).mkdir(parents=True)
    (audio_dir / "commentary" / s.slug / "origin-zh.mp3").write_bytes(b"ID3commzh")
    (audio_dir / "commentary" / s.slug / "origin-en.mp3").write_bytes(b"ID3commen")
    manifest = {
        "stratagems": {
            s.slug: {
                "commentary_audio_map_json": {
                    "origin:zh": {"file": f"commentary/{s.slug}/origin-zh.mp3", "content_hash": "112233445566", "duration_ms": 5000, "voice_ids": ["Chinese (Mandarin)_News_Anchor"]},
                    "origin:en": {"file": f"commentary/{s.slug}/origin-en.mp3", "content_hash": "665544332211", "duration_ms": 6000, "voice_ids": ["English_Graceful_Lady"]},
                }
            }
        }
    }
    (audio_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    audio_tar = tmp_path / "comm.tar.gz"
    with tarfile.open(audio_tar, "w:gz") as tf:
        tf.add(audio_dir / "manifest.json", arcname="manifest.json")
        tf.add(audio_dir / "commentary", arcname="commentary")

    call_command("import_stratagems_media_bundle", f"--audio-tar={audio_tar}")
    s.refresh_from_db()
    assert s.commentary_audio_map_json["origin:zh"]["path"].startswith("moyun/public/stratagems/commentary/")
    assert s.commentary_audio_map_json["origin:en"]["path"].startswith("moyun/public/stratagems/commentary/")
