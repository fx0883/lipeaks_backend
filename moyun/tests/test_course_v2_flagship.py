import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import override_settings
from rest_framework.test import APIClient, APITestCase

from moyun.constants import CONTENT_STATUS_DRAFT, CONTENT_STATUS_PUBLISHED, PDF_VARIANTS
from moyun.models import CourseLesson, CourseLevel, HanziEntry, HskSyllabusItem
from moyun.services.course_pdf import render_course_lesson_pdf
from moyun.services.course_validator import (
    _is_valid_course_png_url,
    _split_unexempted_spans,
    find_out_of_level_words,
    validate_course_lesson_for_publish,
)
from moyun.services.storage import (
    demote_lesson_media_to_staging,
    promote_lesson_media_to_public,
    resolve_private_path,
    resolve_public_path,
)
from moyun.services.tenant import get_moyun_tenant
from moyun.services.tts_service import (
    COACH_STEP_KEYS,
    COACH_VOICE_EN,
    COACH_VOICE_ZH,
    DEFAULT_VOCAB_VOICE,
    LessonPublishedLockedError,
    TtsLockConflictError,
    _coach_content_hash,
    _matching_pronunciation_rules,
    _term_override_rhs,
    collect_lesson_vocab_terms,
    generate_lesson_coach_tts,
    generate_lesson_tts,
    generate_lesson_vocab_tts,
    normalize_vocab_term,
    vocab_term_hash,
)
from users.models import User


def _make_char(ch, py="nǐ", punct=""):
    return {
        "hans": ch,
        "hant": ch,
        "pinyin": py,
        "zhuyin": "ㄋㄧˇ",
        "punct_after": punct,
        "timing": {
            "normal": {"start_ms": 0, "end_ms": 500},
            "slow": {"start_ms": 0, "end_ms": 700},
        },
    }


def _make_v2_lines(count=6):
    lines = []
    for i in range(count):
        s_idx = 0 if i < 2 else (1 if i < 4 else 2)
        lines.append({
            "line_index": i,
            "scene_index": s_idx,
            "scene_title_en": f"Scene {s_idx + 1}",
            "speaker": "A" if i % 2 == 0 else "B",
            "spoken_text": "你好。",
            "translation_en": "Hello.",
            "timing": {
                "normal": {"start_ms": i * 1000, "end_ms": i * 1000 + 800},
                "slow": {"start_ms": i * 1400, "end_ms": i * 1400 + 1000},
            },
            "chars": [
                {
                    "hans": "你",
                    "hant": "你",
                    "pinyin": "nǐ",
                    "zhuyin": "ㄋㄧˇ",
                    "punct_after": "",
                    "timing": {
                        "normal": {"start_ms": i * 1000, "end_ms": i * 1000 + 400},
                        "slow": {"start_ms": i * 1400, "end_ms": i * 1400 + 500},
                    },
                },
                {
                    "hans": "好",
                    "hant": "好",
                    "pinyin": "hǎo",
                    "zhuyin": "ㄏㄠˇ",
                    "punct_after": "。",
                    "timing": {
                        "normal": {"start_ms": i * 1000 + 400, "end_ms": i * 1000 + 800},
                        "slow": {"start_ms": i * 1400 + 500, "end_ms": i * 1400 + 1000},
                    },
                },
            ],
        })
    return lines


def _make_v2_coach_scripts():
    return [
        {
            "step_key": sk,
            "step_number": idx + 1,
            "title_en": f"Step {idx + 1}",
            "title_zh": f"第{idx + 1}步",
            "coach_script_en": "Practice 你好.",
            "coach_script_zh": "这一步我们练习变调与轻声：你好。",
            "segments_en": [
                {"lang": "en", "text": "Practice"},
                {"lang": "zh", "text": "你好"},
            ],
        }
        for idx, sk in enumerate(COACH_STEP_KEYS)
    ]


class CourseV2FlagshipTests(APITestCase):
    def setUp(self):
        self.tmp_media = tempfile.TemporaryDirectory()
        self.tmp_priv = tempfile.TemporaryDirectory()
        self.tmp_hw = tempfile.TemporaryDirectory()
        self.settings_ov = override_settings(
            MEDIA_ROOT=self.tmp_media.name,
            MOYUN_PRIVATE_MEDIA_ROOT=self.tmp_priv.name,
            MOYUN_ALLOW_PILLOW_PDF_FALLBACK=True,
            MOYUN_HANZI_WRITER_DATA_DIR=self.tmp_hw.name,
            MINIMAX_API_KEY="test-key-not-real",
            ALLOWED_HOSTS=["testserver", "localhost", "127.0.0.1"],
        )
        self.settings_ov.enable()
        self.addCleanup(self.settings_ov.disable)
        self.addCleanup(self.tmp_media.cleanup)
        self.addCleanup(self.tmp_priv.cleanup)
        self.addCleanup(self.tmp_hw.cleanup)
        cache.clear()
        call_command("init_moyun")
        self.tenant = get_moyun_tenant()
        self.level = CourseLevel.objects.create(
            tenant=self.tenant,
            slug="hsk-1",
            hsk_band=1,
            title_en="Chinese Level 1",
            status=CONTENT_STATUS_PUBLISHED,
            sort_order=1,
        )
        # Seed minimal GF0025-2021 syllabus
        syllabus_rows = [
            ("word", "你好", 1, "w-nh"),
            ("word", "你", 1, "w-ni"),
            ("word", "好", 1, "w-hao"),
            ("word", "叫", 1, "w-jiao"),
            ("word", "什么", 1, "w-sm"),
            ("word", "名字", 1, "w-mz"),
            ("word", "是", 1, "w-shi"),
            ("word", "老师", 1, "w-ls"),
            ("word", "学生", 1, "w-xs"),
            ("word", "欢迎", 2, "w-hy"),
            ("word", "名", 2, "w-ming-b2"),
            ("char", "么", 1, "c-me"),
            ("char", "什", 1, "c-shen"),
            ("char", "叫", 1, "c-jiao"),
            ("char", "名", 1, "c-ming-b1"),
            ("char", "字", 1, "c-zi"),
            ("char", "你", 1, "c-ni"),
            ("char", "好", 1, "c-hao"),
            ("char", "变", 3, "c-bian"),
        ]
        for kind, simp, band, code in syllabus_rows:
            HskSyllabusItem.objects.create(
                tenant=self.tenant,
                item_kind=kind,
                band_label=f"Band {band}",
                hsk_band=band,
                code=code,
                simplified=simp,
            )
        # Write minimal hanzi-writer JSONs
        for ch, n in (("么", 3), ("什", 4), ("叫", 5), ("名", 6), ("字", 6)):
            with open(os.path.join(self.tmp_hw.name, f"{ch}.json"), "w", encoding="utf-8") as fh:
                json.dump({"strokes": ["M0 0"] * n}, fh)

        self.admin = User.objects.create_user(
            username="moyun_v2_admin",
            password="pass-not-used-in-prod",
            email="admin-v2@example.com",
            is_admin=True,
            is_super_admin=True,
            tenant=self.tenant,
        )
        self.admin_client = APIClient()
        self.admin_client.force_authenticate(user=self.admin)
        self.client.credentials(HTTP_X_TENANT_ID=str(self.tenant.id))

    def _create_valid_v2_lesson(self, slug="greetings-and-names"):
        lesson = CourseLesson.objects.create(
            tenant=self.tenant,
            level=self.level,
            slug=slug,
            unit_number=1,
            lesson_order=1,
            pedagogy_version=2,
            default_scaffold="full",
            title_en="Greetings",
            title_hans="问候",
            title_hant="問候",
            summary_en="Summary",
            objectives_json=["Greet politely"],
            review_vocab_json=[{"hans": "你好", "hant": "你好", "pinyin": "nǐ hǎo", "meaning_en": "hello"}],
            vocab_json=[
                {"hans": w, "hant": w, "pinyin": "p", "pos": "N", "meaning_en": w, "illustration_url": None}
                for w in ("叫", "什么", "名字", "是", "老师", "学生")
            ],
            support_vocab_json=[{"hans": "你", "hant": "你", "pinyin": "nǐ", "meaning_en": "you"}],
            proper_nouns_json=[{"term": "小李", "reason": "Character name"}],
            pronunciation_dict_json=["什么/(shen2)(me5)", "名字/(ming2)(zi5)"],
            lines_json=_make_v2_lines(6),
            grammar_json=[
                {
                    "card_kind": "grammar_point",
                    "code": "G1-01",
                    "title_en": "Identity",
                    "pattern": "S + 是 + N",
                    "explanation_en": "Use 是.",
                    "substitution_drill": {
                        "mode": "single",
                        "slots": [
                            {"id": "subject", "label_en": "Subject", "options": [{"hans": "你", "hant": "你", "pinyin": "nǐ", "zhuyin": "ㄋㄧˇ", "en_phrase": "you"}]},
                            {"id": "role", "label_en": "Role", "options": [{"hans": "老师", "hant": "老師", "pinyin": "lǎoshī", "zhuyin": "ㄌㄠˇ ㄕ", "en_phrase": "teacher"}, {"hans": "学生", "hant": "學生", "pinyin": "xuésheng", "zhuyin": "ㄒㄩㄝˊ ㄕㄥ˙", "en_phrase": "student"}]},
                        ],
                        "zh_template": "{subject}是{role}。",
                        "en_overrides": {
                            "subject=0|role=0": "You are a teacher.",
                            "subject=0|role=1": "You are a student.",
                        },
                    },
                },
                {
                    "card_kind": "grammar_point",
                    "code": "G1-02",
                    "title_en": "Names",
                    "pattern": "你叫什么名字？",
                    "explanation_en": "Ask names.",
                },
            ],
            writing_chars_json=[
                {"char": "么", "stroke_count": 3},
                {"char": "什", "stroke_count": 4},
                {"char": "叫", "stroke_count": 5},
                {"char": "名", "stroke_count": 6},
                {"char": "字", "stroke_count": 6},
            ],
            quiz_json=[
                {"id": "q1", "tier": 1, "kind": "audio_mcq", "prompt_en": "Listen", "audio_term": "名字", "options": ["a", "b"], "answer_index": 0, "explanation_en": "x"},
                {"id": "q2", "tier": 1, "kind": "audio_mcq", "prompt_en": "Listen", "audio_line_index": 0, "options": ["a", "b"], "answer_index": 1, "explanation_en": "x"},
                {"id": "q3", "tier": 2, "kind": "cloze_fill", "prompt_en": "Fill", "prompt_zh": "你 ___ 老师。", "options": ["是", "叫"], "answer_index": 0, "explanation_en": "x"},
                {"id": "q4", "tier": 2, "kind": "qa_match", "prompt_en": "Match", "pairs": [{"id": "p1", "prompt_zh": "你好", "response_zh": "好"}, {"id": "p2", "prompt_zh": "你是老师", "response_zh": "是"}], "explanation_en": "x"},
                {"id": "q5", "tier": 3, "kind": "word_order", "prompt_en": "Order", "tiles": ["你", "好", "你"], "accepted_orders": [["你", "好", "你"]], "explanation_en": "x"},
            ],
            scene_media_json=[
                {"scene_index": 0, "backdrop_url": "/images/courses/lessons/hsk-1/greetings-and-names/scenes/scene-0-bg.png"}
            ],
            coach_scripts_json=_make_v2_coach_scripts(),
        )
        # Create fake audio & PDF files in staging
        aud_rel = f"admin_staging/course_lessons/{lesson.id}/audio-normal-test.mp3"
        aud_abs = resolve_private_path(aud_rel)
        os.makedirs(os.path.dirname(aud_abs), exist_ok=True)
        with open(aud_abs, "wb") as fh:
            fh.write(b"ID3fake")
        lesson.audio_normal_path = aud_rel
        lesson.audio_slow_path = aud_rel

        vh = vocab_term_hash("名字", "(ming2)(zi5)", DEFAULT_VOCAB_VOICE)
        vrel = f"admin_staging/course_vocab/{vh}.mp3"
        vabs = resolve_private_path(vrel)
        os.makedirs(os.path.dirname(vabs), exist_ok=True)
        with open(vabs, "wb") as fh:
            fh.write(b"ID3vocab")
        lesson.vocab_audio_map_json = {
            "名字": {"path": vrel, "hash": vh, "duration_ms": 600, "voice_id": DEFAULT_VOCAB_VOICE}
        }

        cmap = {}
        pdict = lesson.pronunciation_dict_json or []
        for entry in lesson.coach_scripts_json:
            sk = entry["step_key"]
            for lang in ("en", "zh"):
                if lang == "en":
                    h12 = _coach_content_hash(
                        sk, "en", json.dumps(entry["segments_en"], ensure_ascii=False, sort_keys=True),
                        [COACH_VOICE_EN, COACH_VOICE_ZH], pronunciation_dict=pdict,
                    )
                    voices = [COACH_VOICE_EN, COACH_VOICE_ZH]
                else:
                    h12 = _coach_content_hash(
                        sk, "zh", entry["coach_script_zh"].strip(),
                        [COACH_VOICE_ZH], pronunciation_dict=pdict,
                    )
                    voices = [COACH_VOICE_ZH]
                crel = f"admin_staging/course_lessons/{lesson.id}/coach-{sk}-{lang}-{h12}.mp3"
                cabs = resolve_private_path(crel)
                os.makedirs(os.path.dirname(cabs), exist_ok=True)
                with open(cabs, "wb") as fh:
                    fh.write(b"ID3coach")
                cmap[f"{sk}:{lang}"] = {
                    "path": crel,
                    "content_hash": h12,
                    "duration_ms": 1200,
                    "voice_ids": voices,
                }
        lesson.coach_audio_map_json = cmap

        for variant in PDF_VARIANTS:
            rel = f"admin_staging/course_lessons/{lesson.id}/{variant}.pdf"
            render_course_lesson_pdf(lesson, resolve_private_path(rel), variant=variant)
            setattr(lesson, f"pdf_{variant.replace('-', '_')}_path", rel)
        lesson.save()
        return lesson

    def test_db_check_constraints_reject_invalid_pedagogy_and_scaffold(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CourseLesson.objects.create(
                    tenant=self.tenant, level=self.level, slug="bad-ver", pedagogy_version=3
                )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                CourseLesson.objects.create(
                    tenant=self.tenant, level=self.level, slug="bad-scaf", default_scaffold="invalid"
                )

    def test_valid_v2_lesson_passes_publish_validation_and_char_band_check(self):
        lesson = self._create_valid_v2_lesson()
        errs, ool = validate_course_lesson_for_publish(lesson)
        self.assertEqual(errs, [])
        self.assertEqual(ool, [])

    def test_png_url_regex_rejects_unsafe_paths(self):
        self.assertTrue(_is_valid_course_png_url("/images/courses/vocab/tea.png"))
        self.assertTrue(_is_valid_course_png_url("/images/courses/lessons/hsk-1/greetings-and-names/scenes/scene-0-bg.png"))
        for bad in (
            "https://evil.com/a.png",
            "/images/courses/../secret.png",
            "/images/courses/a.svg",
            "/images/courses/a.png?v=1",
            "/images/courses/a\\b.png",
            "/images/courses/a.png\n",
        ):
            self.assertFalse(_is_valid_course_png_url(bad), f"Should reject {bad!r}")

    def test_span_aware_exemption_and_segments_en_out_of_band_check(self):
        self.assertEqual(_split_unexempted_spans("你叫小李吗", ["小李"]), ["你叫", "吗"])
        lesson = self._create_valid_v2_lesson()
        # Inject Band-2 word '欢迎' inside segments_en lang=='zh' -> MUST fail
        scripts = list(lesson.coach_scripts_json)
        scripts[0] = dict(scripts[0])
        scripts[0]["segments_en"] = [{"lang": "zh", "text": "欢迎"}]
        # Meta-language '变调' in coach_script_zh MUST NOT fail!
        scripts[0]["coach_script_zh"] = "欢迎留意变调规则。"
        lesson.coach_scripts_json = scripts
        ool = find_out_of_level_words(lesson)
        self.assertTrue(any(item["term"] == "欢迎" and "coach[" in str(item["line_index"]) for item in ool))
        self.assertFalse(any(item["term"] == "变" for item in ool))

    def test_v2_validator_rejects_bool_indices_bad_permutations_and_missing_overrides(self):
        lesson = self._create_valid_v2_lesson()
        q = list(lesson.quiz_json)
        q[0] = dict(q[0], answer_index=True)
        q[4] = dict(q[4], accepted_orders=[["你", "好", "好"]])  # wrong multiset count!
        lesson.quiz_json = q
        g = list(lesson.grammar_json)
        g[0] = dict(g[0])
        g[0]["substitution_drill"] = dict(g[0]["substitution_drill"], en_overrides={"subject=0|role=0": "Only one."})
        lesson.grammar_json = g
        errs, _ = validate_course_lesson_for_publish(lesson)
        self.assertTrue(any("answer_index" in e for e in errs))
        self.assertTrue(any("permutation" in e for e in errs))
        self.assertTrue(any("en_overrides missing" in e for e in errs))

    def test_admin_readonly_and_locked_fields_and_previews(self):
        lesson = self._create_valid_v2_lesson()
        # Promote to published via transaction commit
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                lesson.status = CONTENT_STATUS_PUBLISHED
                lesson.save(update_fields=["status"])
                promote_lesson_media_to_public(lesson)

        # All 7 new locked fields return 409 when published
        for field in (
            "pedagogy_version",
            "default_scaffold",
            "review_vocab_json",
            "support_vocab_json",
            "writing_chars_json",
            "scene_media_json",
            "coach_scripts_json",
        ):
            resp = self.admin_client.patch(
                f"/api/v1/moyun/admin/course-lessons/{lesson.id}/",
                {field: [] if field.endswith("_json") else lesson.default_scaffold if field == "default_scaffold" else 2},
                format="json",
            )
            self.assertEqual(resp.status_code, 409, f"Expected 409 for locked field {field}")

        # Public detail serializer does NOT leak admin_staging
        pub_resp = self.client.get(f"/api/v1/moyun/courses/levels/hsk-1/lessons/{lesson.slug}/")
        self.assertEqual(pub_resp.status_code, 200)
        raw_json = json.dumps(pub_resp.data)
        self.assertNotIn("admin_staging/", raw_json)
        pub_payload = pub_resp.data.get("data", pub_resp.data)
        self.assertIn("coach_duration_ms_en", pub_payload["coach_scripts_json"][0])
        self.assertIsNone(pub_payload["prev_lesson"])

        # Preview routes validate hash / step_key / ownership
        bad_hash = self.admin_client.get(f"/api/v1/moyun/admin/course-lessons/{lesson.id}/vocab-audio-preview/BAD/")
        self.assertEqual(bad_hash.status_code, 400)
        vh = lesson.vocab_audio_map_json["名字"]["hash"]
        ok_vocab = self.admin_client.get(f"/api/v1/moyun/admin/course-lessons/{lesson.id}/vocab-audio-preview/{vh}/")
        self.assertEqual(ok_vocab.status_code, 200)
        self.assertEqual(ok_vocab["Cache-Control"], "private, no-store")
        ok_coach = self.admin_client.get(f"/api/v1/moyun/admin/course-lessons/{lesson.id}/coach-audio-preview/step_1_warmup/en/")
        self.assertEqual(ok_coach.status_code, 200)

        # Demote removes public coach dir but preserves shared public vocab MP3!
        with self.captureOnCommitCallbacks(execute=True):
            with transaction.atomic():
                demote_lesson_media_to_staging(lesson)
        self.assertTrue(os.path.isfile(resolve_public_path(f"courses/vocab/{vh}.mp3")))
        self.assertFalse(os.path.isdir(resolve_public_path(f"courses/coach/{lesson.id}")))
        self.assertTrue(os.path.isfile(resolve_private_path(f"admin_staging/course_vocab/{vh}.mp3")))

    def test_readonly_vocab_and_coach_maps_cannot_be_injected_on_patch(self):
        lesson = self._create_valid_v2_lesson(slug="draft-inject-test")
        resp = self.admin_client.patch(
            f"/api/v1/moyun/admin/course-lessons/{lesson.id}/",
            {
                "vocab_audio_map_json": {"hack": {"path": "/etc/passwd"}},
                "coach_audio_map_json": {"step_1_warmup:en": {"path": "/etc/passwd"}},
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 200)
        lesson.refresh_from_db()
        self.assertNotIn("hack", lesson.vocab_audio_map_json)
        self.assertNotEqual(lesson.coach_audio_map_json["step_1_warmup:en"]["path"], "/etc/passwd")

    def test_tts_lock_conflict_returns_error(self):
        lesson = self._create_valid_v2_lesson(slug="lock-test")
        cache.set(f"moyun:tts-lock:{lesson.id}", "other-owner", timeout=60)
        with self.assertRaises(TtsLockConflictError):
            generate_lesson_vocab_tts(lesson)
        with self.assertRaises(TtsLockConflictError):
            generate_lesson_coach_tts(lesson)
        with self.assertRaises(TtsLockConflictError):
            generate_lesson_tts(lesson)

    def test_p1_regressions_segments_symlink_force_and_within_level_nav(self):
        # P1-03: CJK inside lang=="en" rejected by both validator & coach TTS
        lesson = self._create_valid_v2_lesson(slug="p1-seg-test")
        scripts = list(lesson.coach_scripts_json)
        scripts[0] = dict(scripts[0], segments_en=[{"lang": "en", "text": "Practice 欢迎"}])
        lesson.coach_scripts_json = scripts
        errs, ool = validate_course_lesson_for_publish(lesson)
        self.assertTrue(any("must not contain CJK" in e for e in errs))
        self.assertTrue(any(item["term"] == "欢迎" for item in ool))
        with self.assertRaises(ValueError):
            generate_lesson_coach_tts(lesson, langs=("en",))

        # Invalid seg_lang raises ValueError (no silent English fallback)
        scripts[0] = dict(scripts[0], segments_en=[{"lang": "fr", "text": "Bonjour"}])
        lesson.coach_scripts_json = scripts
        with self.assertRaises(ValueError):
            generate_lesson_coach_tts(lesson, langs=("en",))

        # P1-04: Intermediate directory symlink rejected by resolve_private_path
        sym_target = os.path.join(self.tmp_priv.name, "admin_staging", "course_vocab")
        os.makedirs(sym_target, exist_ok=True)
        sym_dir = os.path.join(self.tmp_priv.name, "admin_staging", "sym_parent")
        os.symlink(sym_target, sym_dir)
        with self.assertRaises(ValueError):
            resolve_private_path("admin_staging/sym_parent/foo.mp3")

        # P2: non-bool force rejected with 400
        bad_force = self.admin_client.post(
            f"/api/v1/moyun/admin/course-lessons/{lesson.id}/generate-vocab-tts/",
            {"force": "false"},
            format="json",
        )
        self.assertEqual(bad_force.status_code, 400)

        # P1-02: prev_lesson / next_lesson strictly within same level
        l0 = CourseLevel.objects.create(
            tenant=self.tenant, slug="l0-foundations", hsk_band=0, title_en="L0", status=CONTENT_STATUS_PUBLISHED, sort_order=0
        )
        CourseLesson.objects.create(
            tenant=self.tenant, level=l0, slug="l0-one", unit_number=1, lesson_order=1, status=CONTENT_STATUS_PUBLISHED
        )
        lesson.status = CONTENT_STATUS_PUBLISHED
        lesson.save(update_fields=["status"])
        pub = self.client.get(f"/api/v1/moyun/courses/levels/hsk-1/lessons/{lesson.slug}/")
        self.assertIsNone(pub.data.get("data", pub.data)["prev_lesson"])

        # P1-01: dialogue TTS refuses write-back if published concurrently
        draft_ls = self._create_valid_v2_lesson(slug="race-test")

        def _fake_synth_publish(text, output_path, **kwargs):
            CourseLesson.objects.filter(id=draft_ls.id).update(status=CONTENT_STATUS_PUBLISHED)
            with open(output_path, "wb") as fh:
                fh.write(b"ID3fake")
            return 500

        with patch("moyun.services.tts_service.synthesize_line_mp3", side_effect=_fake_synth_publish), \
             patch("moyun.services.tts_service.concat_lines_with_pauses", side_effect=lambda mp3s, p, out: open(out, "wb").write(b"ID3m")):
            with self.assertRaises(LessonPublishedLockedError):
                generate_lesson_tts(draft_ls, promote_if_published=False)

    def test_gc_course_vocab_audio_dry_run_and_apply(self):
        lesson = self._create_valid_v2_lesson(slug="gc-test")
        live_hash = lesson.vocab_audio_map_json["名字"]["hash"]
        orphan_hash = "00000000dead"
        orphan_abs = resolve_private_path(f"admin_staging/course_vocab/{orphan_hash}.mp3")
        os.makedirs(os.path.dirname(orphan_abs), exist_ok=True)
        with open(orphan_abs, "wb") as fh:
            fh.write(b"orphan")
        old_time = time.time() - 10 * 86400
        os.utime(orphan_abs, (old_time, old_time))
        live_abs = resolve_private_path(f"admin_staging/course_vocab/{live_hash}.mp3")
        os.utime(live_abs, (old_time, old_time))

        call_command("gc_course_vocab_audio")
        self.assertTrue(os.path.isfile(orphan_abs))
        call_command("gc_course_vocab_audio", "--apply")
        self.assertFalse(os.path.isfile(orphan_abs))
        self.assertTrue(os.path.isfile(live_abs))

    def test_gentle_senior_teacher_voice_and_collocation_audio_injection(self):
        self.assertEqual(DEFAULT_VOCAB_VOICE, "Chinese (Mandarin)_News_Anchor")
        self.assertEqual(COACH_VOICE_ZH, "Chinese (Mandarin)_News_Anchor")

        pdict = ["什么/(shen2)(me5)", "名字/(ming2)(zi5)"]
        matched = _matching_pronunciation_rules("你叫什么名字", pdict)
        self.assertEqual(matched, ["什么/(shen2)(me5)", "名字/(ming2)(zi5)"])

        lesson = self._create_valid_v2_lesson(slug="collocation-tts")
        vocab = list(lesson.vocab_json)
        vocab[0] = dict(vocab[0], collocations=[{"hans": "我的名字", "hant": "我的名字", "pinyin": "wǒ de míngzi", "en": "my name"}])
        lesson.vocab_json = vocab
        chash = vocab_term_hash("我的名字", "名字/(ming2)(zi5)", DEFAULT_VOCAB_VOICE)
        pub_rel = f"moyun/public/courses/vocab/{chash}.mp3"
        vmap = dict(lesson.vocab_audio_map_json)
        vmap["我的名字"] = {"path": pub_rel, "hash": chash, "duration_ms": 950, "voice_id": DEFAULT_VOCAB_VOICE}
        lesson.vocab_audio_map_json = vmap
        lesson.save(update_fields=["vocab_json", "vocab_audio_map_json"])

        self.assertIn("我的名字", collect_lesson_vocab_terms(lesson))

        lesson.status = CONTENT_STATUS_PUBLISHED
        lesson.save(update_fields=["status"])
        pub = self.client.get(f"/api/v1/moyun/courses/levels/hsk-1/lessons/{lesson.slug}/")
        self.assertEqual(pub.status_code, 200)
        data = pub.data.get("data", pub.data)
        cols = data["vocab_json"][0]["collocations"]
        self.assertEqual(len(cols), 1)
        self.assertIn(f"{chash}.mp3", cols[0]["audio_url"] or "")
        self.assertNotIn("admin_staging", cols[0]["audio_url"] or "")
        self.assertEqual(cols[0]["audio_duration_ms"], 950)

    def test_wave2_grammar_examples_and_writing_chars_audio_collection_and_injection(self):
        lesson = self._create_valid_v2_lesson(slug="wave2-audio-injection")
        glist = list(lesson.grammar_json)
        glist[0] = dict(
            glist[0],
            examples=[{"hans": "你叫什么名字？", "hant": "你叫什麼名字？", "pinyin": "Nǐ jiào shénme míngzi?", "en": "What is your name?"}],
        )
        lesson.grammar_json = glist
        vmap = dict(lesson.vocab_audio_map_json)
        for term in ("么", "你叫什么名字？", "她", "你", "老师"):
            h = vocab_term_hash(term, "", DEFAULT_VOCAB_VOICE)
            vmap[term] = {
                "path": f"moyun/public/courses/vocab/{h}.mp3",
                "hash": h,
                "duration_ms": 600,
                "voice_id": DEFAULT_VOCAB_VOICE,
            }
        lesson.vocab_audio_map_json = vmap
        lesson.status = CONTENT_STATUS_PUBLISHED
        lesson.save(update_fields=["grammar_json", "vocab_audio_map_json", "status"])

        collected = collect_lesson_vocab_terms(lesson)
        for wc in lesson.writing_chars_json:
            self.assertIn(wc["char"], collected)
        for g in lesson.grammar_json:
            for ex in g.get("examples") or []:
                self.assertIn(ex["hans"], collected)

        pub = self.client.get(f"/api/v1/moyun/courses/levels/hsk-1/lessons/{lesson.slug}/")
        self.assertEqual(pub.status_code, 200)
        data = pub.data.get("data", pub.data)
        self.assertTrue(
            any(wc.get("char") == "么" and wc.get("audio_url") for wc in data["writing_chars_json"])
        )
        ex_urls = [
            ex.get("audio_url")
            for g in data["grammar_json"]
            for ex in g.get("examples") or []
            if ex.get("hans") == "你叫什么名字？"
        ]
        self.assertTrue(any(bool(u) for u in ex_urls))
        slots = data["grammar_json"][0]["substitution_drill"]["slots"]
        self.assertEqual(len(slots), 2)
        first_opt = slots[0]["options"][0]
        self.assertEqual(first_opt["hans"], "你")
        self.assertIn(".mp3", first_opt.get("audio_url") or "")
        self.assertNotIn("admin_staging", first_opt.get("audio_url") or "")
        self.assertEqual(first_opt.get("audio_duration_ms"), 600)

    def test_serve_media_with_range_supports_200_206_416_and_blocks_traversal(self):
        import tempfile
        from django.http import Http404
        from django.test import RequestFactory
        from core.media_serve import serve_media_with_range

        rf = RequestFactory()
        payload = bytes(range(256)) * 4  # 1024 bytes
        with tempfile.TemporaryDirectory() as tmpdir:
            file_path = os.path.join(tmpdir, "sample.mp3")
            with open(file_path, "wb") as fh:
                fh.write(payload)

            # 200 OK without Range header
            resp_full = serve_media_with_range(rf.get("/media/sample.mp3"), "sample.mp3", document_root=tmpdir)
            self.assertEqual(resp_full.status_code, 200)
            self.assertEqual(resp_full["Accept-Ranges"], "bytes")
            self.assertEqual(resp_full["Content-Length"], str(len(payload)))
            full_bytes = b"".join(resp_full.streaming_content)
            resp_full.close()
            self.assertEqual(full_bytes, payload)

            # 206 Partial Content with Range header
            resp_part = serve_media_with_range(
                rf.get("/media/sample.mp3", HTTP_RANGE="bytes=0-99"),
                "sample.mp3",
                document_root=tmpdir,
            )
            self.assertEqual(resp_part.status_code, 206)
            self.assertEqual(resp_part["Accept-Ranges"], "bytes")
            self.assertEqual(resp_part["Content-Range"], f"bytes 0-99/{len(payload)}")
            self.assertEqual(resp_part["Content-Length"], "100")
            part_bytes = b"".join(resp_part.streaming_content)
            resp_part.close()
            self.assertEqual(part_bytes, payload[:100])

            # 416 Range Not Satisfiable
            resp_416 = serve_media_with_range(
                rf.get("/media/sample.mp3", HTTP_RANGE="bytes=5000-6000"),
                "sample.mp3",
                document_root=tmpdir,
            )
            self.assertEqual(resp_416.status_code, 416)
            self.assertEqual(resp_416["Content-Range"], f"bytes */{len(payload)}")

            # 404 on path traversal and null byte
            with self.assertRaises(Http404):
                serve_media_with_range(rf.get("/media/../secret"), "../secret", document_root=tmpdir)
            with self.assertRaises(Http404):
                serve_media_with_range(rf.get("/media/a"), "sample.mp3\x00.txt", document_root=tmpdir)

    def test_seed_course_v2_lesson_command_respects_unit_order_and_strips_mock_urls(self):
        from django.core.management.base import CommandError

        mock_payload = {
            "level_slug": "hsk-1",
            "slug": "generic-seed-smoke",
            "pedagogy_version": 2,
            "unit_number": 1,
            "lesson_order": 9,
            "unit_title_en": "Unit 1 · First Conversations",
            "review_label_en": "Smoke Review",
            "default_scaffold": "full",
            "title_en": "Generic Seed Smoke",
            "title_hans": "测试课",
            "title_hant": "測試課",
            "summary_en": "Summary for generic seed command test.",
            "estimated_minutes": 10,
            "objectives_json": ["Say hello"],
            "review_vocab_json": [{"hans": "你好", "hant": "你好", "pinyin": "nǐ hǎo", "meaning_en": "hello", "audio_url": "/mock/nh.mp3"}],
            "vocab_json": [{"hans": "老师", "hant": "老師", "pinyin": "lǎoshī", "pos": "N", "meaning_en": "teacher", "audio_url": "/mock/ls.mp3"}],
            "support_vocab_json": [{"hans": "你", "hant": "你", "pinyin": "nǐ", "meaning_en": "you", "audio_url": "/mock/ni.mp3"}],
            "proper_nouns_json": [],
            "pronunciation_dict_json": [],
            "lines_json": _make_v2_lines(6),
            "grammar_json": [],
            "writing_chars_json": [{"char": "你", "stroke_count": 7, "published_codepoint_hex": "4f60", "audio_url": "/mock/ni-wc.mp3", "audio_duration_ms": 555}],
            "quiz_json": [{"id": "q1", "tier": 1, "kind": "audio_mcq", "prompt_en": "Listen", "audio_url": "/mock/q1.mp3", "audio_clip_ms": 999, "options": ["a", "b"], "answer_index": 0, "explanation_en": "x"}],
            "scene_media_json": [],
            "coach_scripts_json": [
                dict(entry, coach_audio_en_url="/mock/en.mp3", coach_audio_zh_url="/mock/zh.mp3", estimated_duration_ms_en=1234, estimated_duration_ms_zh=5678)
                for entry in _make_v2_coach_scripts()
            ],
        }
        with tempfile.NamedTemporaryFile("w", suffix=".mock.json", delete=False, encoding="utf-8") as fh:
            json.dump(mock_payload, fh, ensure_ascii=False)
            tmp_mock_path = fh.name
        try:
            call_command("seed_course_v2_lesson", mock_path=tmp_mock_path, unit=2, order=7)

            # Invalid --unit / --order rejected before DB write
            with self.assertRaises(CommandError):
                call_command("seed_course_v2_lesson", mock_path=tmp_mock_path, unit=0, order=1)
            with self.assertRaises(CommandError):
                call_command("seed_course_v2_lesson", mock_path=tmp_mock_path, unit=1, order=0)

            lesson = CourseLesson.objects.get(tenant=self.tenant, level=self.level, slug="generic-seed-smoke")
            self.assertEqual(lesson.unit_number, 2)
            self.assertEqual(lesson.unit_title_en, "Unit 2")
            self.assertEqual(lesson.lesson_order, 7)
            self.assertEqual(lesson.pedagogy_version, 2)
            self.assertEqual(lesson.status, CONTENT_STATUS_DRAFT)
            self.assertEqual(lesson.review_label_en, "Smoke Review")
            self.assertNotIn("audio_url", lesson.review_vocab_json[0])
            self.assertNotIn("audio_url", lesson.vocab_json[0])
            self.assertNotIn("audio_url", lesson.support_vocab_json[0])
            self.assertNotIn("audio_url", lesson.quiz_json[0])
            self.assertNotIn("audio_clip_ms", lesson.quiz_json[0])
            self.assertNotIn("coach_audio_en_url", lesson.coach_scripts_json[0])
            self.assertNotIn("coach_audio_zh_url", lesson.coach_scripts_json[0])
            self.assertNotIn("estimated_duration_ms_en", lesson.coach_scripts_json[0])
            self.assertNotIn("estimated_duration_ms_zh", lesson.coach_scripts_json[0])
            self.assertNotIn("published_codepoint_hex", lesson.writing_chars_json[0])
            self.assertNotIn("audio_url", lesson.writing_chars_json[0])
            self.assertNotIn("audio_duration_ms", lesson.writing_chars_json[0])
            self.assertIsNotNone(lesson.linked_wordlist)
            self.assertEqual(lesson.linked_wordlist.volume_name, "Unit 2")
            self.assertTrue(lesson.linked_wordlist.unit_name.startswith("L7 · "))
            self.assertFalse(lesson.linked_wordlist.is_available)

            # Published lesson overwrite protection: refused without --publish / --allow-overwrite-published
            lesson.status = CONTENT_STATUS_PUBLISHED
            lesson.title_en = "Original Published Title"
            lesson.save(update_fields=["status", "title_en"])
            lesson.linked_wordlist.is_available = True
            lesson.linked_wordlist.save(update_fields=["is_available"])

            with self.assertRaises(CommandError):
                call_command("seed_course_v2_lesson", mock_path=tmp_mock_path, unit=2, order=7)
            lesson.refresh_from_db()
            self.assertEqual(lesson.status, CONTENT_STATUS_PUBLISHED)
            self.assertEqual(lesson.title_en, "Original Published Title")

            # Explicit --allow-overwrite-published demotes to draft & disables wordlist
            call_command(
                "seed_course_v2_lesson",
                mock_path=tmp_mock_path,
                unit=2,
                order=7,
                allow_overwrite_published=True,
            )
            lesson.refresh_from_db()
            lesson.linked_wordlist.refresh_from_db()
            self.assertEqual(lesson.status, CONTENT_STATUS_DRAFT)
            self.assertEqual(lesson.title_en, "Generic Seed Smoke")
            self.assertFalse(lesson.linked_wordlist.is_available)

            # Thin wrapper seed_course_v2_flagship delegates cleanly to shared helper
            flagship_payload = dict(mock_payload, slug="flagship-wrapper-smoke", title_en="Wrapper Smoke")
            with tempfile.NamedTemporaryFile("w", suffix=".mock.json", delete=False, encoding="utf-8") as fh2:
                json.dump(flagship_payload, fh2, ensure_ascii=False)
                tmp_flagship_path = fh2.name
            try:
                call_command("seed_course_v2_flagship", mock_path=tmp_flagship_path)
            finally:
                os.unlink(tmp_flagship_path)
            wrapped = CourseLesson.objects.get(tenant=self.tenant, level=self.level, slug="flagship-wrapper-smoke")
            self.assertEqual(wrapped.unit_number, 1)
            self.assertEqual(wrapped.lesson_order, 1)
            self.assertEqual(wrapped.title_en, "Wrapper Smoke")
            self.assertEqual(wrapped.status, CONTENT_STATUS_DRAFT)
        finally:
            os.unlink(tmp_mock_path)

    def test_unit2_collocation_quiz_audio_terms_and_idempotent_reseed(self):
        mock_payload = {
            "level_slug": "hsk-1",
            "slug": "u2-idempotent-smoke",
            "pedagogy_version": 2,
            "unit_number": 2,
            "lesson_order": 6,
            "unit_title_en": "Unit 2 · Numbers, Family & Time",
            "review_label_en": "Review",
            "default_scaffold": "full",
            "title_en": "Family Smoke",
            "title_hans": "家人",
            "title_hant": "家人",
            "summary_en": "Idempotent reseed & collocation quiz audio_term test.",
            "estimated_minutes": 10,
            "objectives_json": ["Count family members"],
            "review_vocab_json": [{"hans": "你好", "hant": "你好", "pinyin": "nǐ hǎo", "meaning_en": "hello"}],
            "vocab_json": [{"hans": "哥哥", "hant": "哥哥", "pinyin": "gēge", "pos": "N", "meaning_en": "older brother"}],
            "support_vocab_json": [{"hans": "没有", "hant": "沒有", "pinyin": "méiyǒu", "meaning_en": "not have"}],
            "proper_nouns_json": [],
            "pronunciation_dict_json": [],
            "lines_json": _make_v2_lines(6),
            "grammar_json": [],
            "writing_chars_json": [{"char": "口", "stroke_count": 3}],
            "quiz_json": [
                {"id": "q1", "tier": 1, "kind": "audio_mcq", "prompt_en": "Listen", "audio_term": "没有哥哥", "options": ["a", "b"], "answer_index": 0, "explanation_en": "x"},
                {"id": "q2", "tier": 1, "kind": "audio_mcq", "prompt_en": "Listen", "audio_term": "八点半", "options": ["a", "b"], "answer_index": 1, "explanation_en": "x"},
            ],
            "scene_media_json": [],
            "coach_scripts_json": _make_v2_coach_scripts(),
        }
        with tempfile.NamedTemporaryFile("w", suffix=".mock.json", delete=False, encoding="utf-8") as fh:
            json.dump(mock_payload, fh, ensure_ascii=False)
            tmp_path = fh.name
        try:
            call_command(
                "seed_course_v2_lesson",
                mock_path=tmp_path,
                unit=2,
                order=6,
                unit_title="Unit 2 · Numbers, Family & Time",
            )
            first = CourseLesson.objects.get(tenant=self.tenant, level=self.level, slug="u2-idempotent-smoke")
            collected = collect_lesson_vocab_terms(first)
            self.assertIn("没有哥哥", collected)
            self.assertIn("八点半", collected)

            # Reseed identically stays idempotent on same row id and lesson_order
            call_command(
                "seed_course_v2_lesson",
                mock_path=tmp_path,
                unit=2,
                order=6,
                unit_title="Unit 2 · Numbers, Family & Time",
            )
            second = CourseLesson.objects.get(tenant=self.tenant, level=self.level, slug="u2-idempotent-smoke")
            self.assertEqual(first.id, second.id)
            self.assertEqual(second.unit_number, 2)
            self.assertEqual(second.lesson_order, 6)
            self.assertEqual(second.unit_title_en, "Unit 2 · Numbers, Family & Time")
        finally:
            os.unlink(tmp_path)

    def test_unit3_mocks_zero_ool_audio_terms_and_idempotent_reseed(self):
        curriculum_dir = Path("/Volumes/MOVESPEED/Github/lipeaks_moyun/docs/anti/curriculum")
        if not curriculum_dir.is_dir():
            self.skipTest("Frontend curriculum mocks directory not available")
        expected = [
            ("hsk1-u3-l9-food-and-ordering.mock.json", 9, ["包子", "热茶", "两个包子"]),
            ("hsk1-u3-l10-places-and-going.mock.json", 10, ["书店", "医院", "旁边"]),
            ("hsk1-u3-l11-shopping-and-prices.mock.json", 11, ["多少钱", "水果", "衣服"]),
            ("hsk1-u3-l12-getting-around-and-transport.mock.json", 12, ["火车", "飞机", "车站", "机场"]),
        ]
        for filename, order_no, req_terms in expected:
            mock_path = curriculum_dir / filename
            data = json.loads(mock_path.read_text(encoding="utf-8"))
            slug = data["slug"]
            call_command(
                "seed_course_v2_lesson",
                mock_path=str(mock_path),
                unit=3,
                order=order_no,
                unit_title="Unit 3 · Food, Shopping & Getting Around",
            )
            first = CourseLesson.objects.get(tenant=self.tenant, level=self.level, slug=slug)
            self.assertEqual(find_out_of_level_words(first), [], f"Out-of-level in {filename}")
            collected = collect_lesson_vocab_terms(first)
            for term in req_terms:
                self.assertIn(term, collected, f"Missing term {term!r} in {filename}")

            # Reseed identically stays idempotent on same row id and lesson_order
            call_command(
                "seed_course_v2_lesson",
                mock_path=str(mock_path),
                unit=3,
                order=order_no,
                unit_title="Unit 3 · Food, Shopping & Getting Around",
            )
            second = CourseLesson.objects.get(tenant=self.tenant, level=self.level, slug=slug)
            self.assertEqual(first.id, second.id)
            self.assertEqual(second.unit_number, 3)
            self.assertEqual(second.lesson_order, order_no)
            self.assertEqual(second.unit_title_en, "Unit 3 · Food, Shopping & Getting Around")

    def test_unit4_mocks_zero_ool_audio_terms_and_idempotent_reseed(self):
        curriculum_dir = Path("/Volumes/MOVESPEED/Github/lipeaks_moyun/docs/anti/curriculum")
        if not curriculum_dir.is_dir():
            self.skipTest("Frontend curriculum mocks directory not available")
        expected = [
            ("hsk1-u4-l13-weather-and-plans.mock.json", 13, ["天气", "下雨", "冷", "休息", "准备"]),
            ("hsk1-u4-l14-hobbies-and-activities.mock.json", 14, ["喜欢", "打球", "唱歌", "电影", "正在"]),
            ("hsk1-u4-l15-abilities-and-invitations.mock.json", 15, ["会", "能", "一起", "帮忙", "打电话", "星期天"]),
        ]
        for filename, order_no, req_terms in expected:
            mock_path = curriculum_dir / filename
            data = json.loads(mock_path.read_text(encoding="utf-8"))
            slug = data["slug"]
            call_command(
                "seed_course_v2_lesson",
                mock_path=str(mock_path),
                unit=4,
                order=order_no,
                unit_title="Unit 4 · Weather, Hobbies & Weekend Plans",
            )
            first = CourseLesson.objects.get(tenant=self.tenant, level=self.level, slug=slug)
            self.assertEqual(find_out_of_level_words(first), [], f"Out-of-level in {filename}")
            collected = collect_lesson_vocab_terms(first)
            for term in req_terms:
                self.assertIn(term, collected, f"Missing term {term!r} in {filename}")

            call_command(
                "seed_course_v2_lesson",
                mock_path=str(mock_path),
                unit=4,
                order=order_no,
                unit_title="Unit 4 · Weather, Hobbies & Weekend Plans",
            )
            second = CourseLesson.objects.get(tenant=self.tenant, level=self.level, slug=slug)
            self.assertEqual(first.id, second.id)
            self.assertEqual(second.unit_number, 4)
            self.assertEqual(second.lesson_order, order_no)
            self.assertEqual(second.unit_title_en, "Unit 4 · Weather, Hobbies & Weekend Plans")

    def test_l0_foundations_mocks_zero_ool_audio_terms_and_idempotent_reseed(self):
        curriculum_dir = Path("/Volumes/MOVESPEED/Github/lipeaks_moyun/docs/anti/curriculum")
        if not curriculum_dir.is_dir():
            self.skipTest("Frontend curriculum mocks directory not available")
        l0_level, _ = CourseLevel.objects.get_or_create(
            tenant=self.tenant,
            slug="l0-foundations",
            defaults={
                "hsk_band": 0,
                "title_en": "Level 0 · Foundations & Pinyin",
                "title_zh": "零基础启蒙",
                "status": CONTENT_STATUS_PUBLISHED,
                "sort_order": 0,
            },
        )
        expected = [
            ("l0-u1-l1-four-tones-intro.mock.json", 1, 1, "Unit 1 · Hearing Mandarin Tones", ["马", "白", "白马"]),
            ("l0-u1-l2-simple-finals.mock.json", 1, 2, "Unit 1 · Hearing Mandarin Tones", ["鱼", "鹅", "一条"]),
            ("l0-u1-l3-retroflex-initials.mock.json", 1, 3, "Unit 1 · Hearing Mandarin Tones", ["十", "草", "四个人"]),
            ("l0-u1-l4-tone-sandhi-basics.mock.json", 1, 4, "Unit 1 · Hearing Mandarin Tones", ["不去", "一天", "很好"]),
            ("l0-u2-l5-basic-strokes-part-1.mock.json", 2, 5, "Unit 2 · Strokes & Core Pictographs", ["木", "小", "十天"]),
            ("l0-u2-l6-stroke-order-rules.mock.json", 2, 6, "Unit 2 · Strokes & Core Pictographs", ["月", "门", "日月"]),
            ("l0-u2-l7-nature-pictographs.mock.json", 2, 7, "Unit 2 · Strokes & Core Pictographs", ["雨", "火", "下雨"]),
            ("l0-u2-l8-heart-and-body-chars.mock.json", 2, 8, "Unit 2 · Strokes & Core Pictographs", ["耳", "心", "开心"]),
        ]
        for filename, unit_no, order_no, unit_title, req_terms in expected:
            mock_path = curriculum_dir / filename
            data = json.loads(mock_path.read_text(encoding="utf-8"))
            slug = data["slug"]
            call_command(
                "seed_course_v2_lesson",
                mock_path=str(mock_path),
                unit=unit_no,
                order=order_no,
                unit_title=unit_title,
            )
            first = CourseLesson.objects.get(tenant=self.tenant, level=l0_level, slug=slug)
            self.assertEqual(first.pedagogy_version, 2)
            self.assertEqual(find_out_of_level_words(first), [])
            collected = collect_lesson_vocab_terms(first)
            for term in req_terms:
                self.assertIn(term, collected, f"Missing term {term!r} in {filename}")

            call_command(
                "seed_course_v2_lesson",
                mock_path=str(mock_path),
                unit=unit_no,
                order=order_no,
                unit_title=unit_title,
            )
            second = CourseLesson.objects.get(tenant=self.tenant, level=l0_level, slug=slug)
            self.assertEqual(first.id, second.id)
            self.assertEqual(second.unit_number, unit_no)
            self.assertEqual(second.lesson_order, order_no)
            self.assertEqual(second.unit_title_en, unit_title)

    def test_course_pdf_preserves_unicode_arrows_and_dedupes_grammar_pattern(self):
        from moyun.services.course_pdf import _build_course_html, _sanitize_pillow_text

        self.assertIn("→", _sanitize_pillow_text("A → B"))
        self.assertIn("←", _sanitize_pillow_text("A ← B"))
        self.assertIn("↔", _sanitize_pillow_text("A ↔ B"))
        self.assertNotIn("✓", _sanitize_pillow_text("OK ✓"))

        lesson = self._create_valid_v2_lesson(slug="pdf-p2-dedupe-test")
        lesson.grammar_json = [
            {
                "title_en": "Progressive Layering: 不仅……，并且……",
                "pattern": "不仅……，并且……",
                "explanation_en": "Chain two points: A → B.",
            },
            {
                "title_en": "Since a Turning Point",
                "pattern": "自从 + Past Event + 以来，Clause",
                "explanation_en": "Track growth over time.",
            },
        ]
        html_hant = _build_course_html(lesson, variant="hant-a4")
        # Redundant pattern is suppressed when already inside title (only the 2nd grammar card emits .pat)
        self.assertEqual(html_hant.count("class='pat'"), 1)
        # Distinct pattern still renders
        self.assertIn("<p class='pat'>自從 + Past Event + 以來，Clause</p>", html_hant)
        # Real Unicode arrow preserved
        self.assertIn("A → B.", html_hant)
        self.assertNotIn("A -&gt; B.", html_hant)
