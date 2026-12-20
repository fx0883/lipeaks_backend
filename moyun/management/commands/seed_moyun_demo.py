import os
from datetime import timedelta
from django.core.management.base import BaseCommand
from django.utils import timezone
from moyun.constants import CONTENT_STATUS_DRAFT, CONTENT_STATUS_PUBLISHED
from moyun.models import (
    DailyPoemCard,
    GuideArticle,
    HanziEntry,
    PresetWordlist,
    ReadingWork,
    ZhuyinLexiconEntry,
)
from moyun.services.storage import promote_work_media_to_public, resolve_private_path
from moyun.services.tenant import get_moyun_tenant

# 540 distinct CJK Unified Ideographs (U+4E00..U+501B) for >500-char auto-splitting acceptance
_LARGE_UNIT_CHARS = "".join(chr(0x4E00 + i) for i in range(540))

_SEED_POEMS = [
    ("poetry", "", "shan-xing", "山行", "山行", "Mountain Journey", "杜牧", "杜牧", "Du Mu", "远", "遠", "yuǎn", "ㄩㄢˇ", "rhyme", "Classical rhyme value."),
    ("poetry", "", "jing-ye-si", "静夜思", "靜夜思", "Quiet Night Thought", "李白", "李白", "Li Bai", "床", "床", "chuáng", "ㄔㄨㄤˊ", None, None),
    ("poetry", "", "jiang-xue", "江雪", "江雪", "River Snow", "柳宗元", "柳宗元", "Liu Zongyuan", "千", "千", "qiān", "ㄑㄧㄢ", None, None),
    ("poetry", "", "chun-xiao", "春晓", "春曉", "Spring Dawn", "孟浩然", "孟浩然", "Meng Haoran", "春", "春", "chūn", "ㄔㄨㄣ", None, None),
    ("poetry", "", "deng-guan-que-lou", "登鹳雀楼", "登鸛雀樓", "At Stork Tower", "王之涣", "王之渙", "Wang Zhihuan", "白", "白", "bái", "ㄅㄞˊ", "variant", "Historical reading note."),
    ("mengxue", "san-zi-jing", "ren-zhi-chu", "人之初", "人之初", "At the Beginning of Life", "王应麟", "王應麟", "Wang Yinglin", "人", "人", "rén", "ㄖㄣˊ", None, None),
    ("mengxue", "san-zi-jing", "xi-meng-mu", "昔孟母", "昔孟母", "Mencius's Mother", "王应麟", "王應麟", "Wang Yinglin", "昔", "昔", "xī", "ㄒㄧ", "loan", "Classical phrasing note."),
]

_SEED_HANZI = [
    ("道", "道", "dào", "ㄉㄠˋ", True, ""),
    ("和", "和", "hé", "ㄏㄜˊ", True, ""),
    ("心", "心", "xīn", "ㄒㄧㄣ", True, ""),
    ("月", "月", "yuè", "ㄩㄝˋ", True, ""),
    ("乐", "樂", "lè", "ㄌㄜˋ", False, "Stroke data intentionally omitted for fallback test."),
]


def _ensure_stub_pdfs(work: ReadingWork) -> None:
    for variant in ("hans-letter", "hans-a4", "hant-letter", "hant-a4"):
        rel = f"admin_staging/{work.id}/{variant}.pdf"
        abs_p = resolve_private_path(rel)
        os.makedirs(os.path.dirname(abs_p), exist_ok=True)
        with open(abs_p, "wb") as fh:
            fh.write(f"%PDF-1.4\n% MOYUN seed {work.slug} {variant}\n%%EOF\n".encode("utf-8"))
        setattr(work, f"pdf_{variant.replace('-', '_')}_path", rel)
    work.save()


class Command(BaseCommand):
    help = "Seed curated MOYUN demo dataset covering all FR-ACCEPT test fixtures."

    def handle(self, *args, **options):
        tenant = get_moyun_tenant()
        now = timezone.now()

        for ch, series, slug, t_s, t_t, t_en, a_s, a_t, a_en, c_s, c_t, py, zy, badge, bnote in _SEED_POEMS:
            lines = [{
                "line_index": 0,
                "timing": {"normal": {"start_ms": 0, "end_ms": 1800}, "slow": {"start_ms": 0, "end_ms": 2600}},
                "chars": [{
                    "hans": c_s, "hant": c_t, "pinyin": py, "zhuyin": zy,
                    "badge": badge, "badge_note_en": bnote,
                    "timing": {"normal": {"start_ms": 0, "end_ms": 1800}, "slow": {"start_ms": 0, "end_ms": 2600}},
                }],
            }]
            work, _ = ReadingWork.objects.update_or_create(
                tenant=tenant, channel=ch, slug=slug,
                defaults={
                    "series_slug": series, "title_hans": t_s, "title_hant": t_t, "title_en": t_en,
                    "author_hans": a_s, "author_hant": a_t, "author_en": a_en,
                    "dynasty_hans": "唐", "dynasty_hant": "唐", "dynasty_en": "Tang",
                    "summary_en": f"Curated reading for {t_en}.",
                    "lines_json": lines,
                    "literal_translation_json": [{"zh": c_s, "en": t_en}],
                    "modern_translation_en": f"Modern English translation for {t_en}.",
                    "cultural_story_json": {"en": f"Cultural context for {t_en}."},
                    "cultural_note_json": {"en": "Three-Character Classic cultural note.", "zh": "三字经独立文化说明。"} if ch == "mengxue" else {},
                    "faq_json": [{"q": "Why read this?", "a": "Core heritage text."}],
                    "status": CONTENT_STATUS_PUBLISHED,
                    "published_at": now,
                },
            )
            _ensure_stub_pdfs(work)
            promote_work_media_to_public(work)

        for hans, hant, py, zy, stroke_ok, note in _SEED_HANZI:
            cp = f"{ord(hans):x}"
            HanziEntry.objects.update_or_create(
                tenant=tenant, codepoint_hex=cp,
                defaults={
                    "char_hans": hans, "char_hant": hant,
                    "primary_pinyin": py, "primary_zhuyin": zy,
                    "ancient_modern_meanings_json": {"ancient": f"Classical sense of {hans}.", "modern": f"Modern sense of {hans}."},
                    "components_json": {"parts": [hans], "fallback_note": "Curated entry."},
                    "stroke_available": stroke_ok, "stroke_note": note,
                    "etymology_json": {"verified": True, "note": "Verified baseline."},
                    "summary_en": f"Character study for {hans}.",
                    "status": CONTENT_STATUS_PUBLISHED,
                    "published_at": now,
                },
            )
            ZhuyinLexiconEntry.objects.update_or_create(
                tenant=tenant, char=hans,
                defaults={"primary_zhuyin": zy, "readings_json": [zy], "source_tag": "hanzi_entry", "lexicon_version": "v1-seed", "is_verified": True},
            )

        # Daily Poem Cards: past, today, future published, future draft
        first_work = ReadingWork.objects.filter(tenant=tenant, slug="shan-xing").first()
        today = now.date()
        for offset, title_s, title_t, status in [
            (-3, "江雪", "江雪", CONTENT_STATUS_PUBLISHED),
            (0, "静夜思", "靜夜思", CONTENT_STATUS_PUBLISHED),
            (5, "未来已发布", "未來已發布", CONTENT_STATUS_PUBLISHED),
            (7, "未来草稿", "未來草稿", CONTENT_STATUS_DRAFT),
        ]:
            DailyPoemCard.objects.update_or_create(
                tenant=tenant, display_date=today + timedelta(days=offset),
                defaults={
                    "poem_title_hans": title_s, "poem_title_hant": title_t, "poem_title_en": title_s,
                    "lines_hans": ["千山鸟飞绝"], "lines_hant": ["千山鳥飛絕"],
                    "micro_note_en": "Daily reading note.",
                    "linked_work": first_work if offset == 0 else None,
                    "status": status,
                },
            )

        for slug, title_en in [
            ("reading-guide", "How to Read Classical Verse"),
            ("worksheet-printing", "Printing Worksheets Correctly"),
            ("data-privacy", "Your Data and Privacy Rights"),
        ]:
            GuideArticle.objects.update_or_create(
                tenant=tenant, slug=slug,
                defaults={
                    "title_en": title_en, "title_zh": title_en,
                    "summary_en": f"Guide: {title_en}.",
                    "body_markdown": f"# {title_en}\n\nClear instructions for readers.",
                    "status": CONTENT_STATUS_PUBLISHED, "published_at": now,
                },
            )

        PresetWordlist.objects.update_or_create(
            tenant=tenant, code="unit-basic-1",
            defaults={"textbook_name": "MOYUN Core", "volume_name": "Vol 1", "unit_name": "Unit 1", "scope_label": "5 chars", "characters_text": "道和心月乐", "unique_char_count": 5, "is_available": True, "sort_order": 1},
        )
        PresetWordlist.objects.update_or_create(
            tenant=tenant, code="unit-large-540",
            defaults={"textbook_name": "MOYUN Core", "volume_name": "Vol 2", "unit_name": "Large 540", "scope_label": "540 chars (split test)", "characters_text": _LARGE_UNIT_CHARS, "unique_char_count": 540, "is_available": True, "sort_order": 2},
        )
        PresetWordlist.objects.update_or_create(
            tenant=tenant, code="unit-disabled",
            defaults={"textbook_name": "MOYUN Core", "volume_name": "Vol 3", "unit_name": "Pending Review", "scope_label": "Unavailable", "characters_text": "天地玄黄", "unique_char_count": 4, "is_available": False, "unavailable_reason": "Stroke order review is in progress.", "sort_order": 3},
        )
        self.stdout.write(self.style.SUCCESS("Seeded MOYUN demo dataset."))
