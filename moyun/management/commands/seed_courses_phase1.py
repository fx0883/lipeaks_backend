import os
import re

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from moyun.constants import CONTENT_STATUS_PUBLISHED
from moyun.models import (
    CourseLesson,
    CourseLevel,
    HanziEntry,
    PinyinAudioClip,
    PresetWordlist,
    ReadingWork,
)
from moyun.services.storage import promote_lesson_media_to_public
from moyun.services.tenant import get_moyun_tenant

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _line(idx, speaker, label_en, spoken_text, translation_en, chars):
    n_dur = max(1, len(chars)) * 420
    s_dur = max(1, len(chars)) * 620
    start_n = idx * 3600
    start_s = idx * 5200
    built_chars = []
    for cidx, (hans, hant, py, zy, punct) in enumerate(chars):
        built_chars.append({
            "hans": hans,
            "hant": hant,
            "pinyin": py,
            "zhuyin": zy,
            "punct_after": punct,
            "timing": {
                "normal": {
                    "start_ms": start_n + (n_dur * cidx) // len(chars),
                    "end_ms": start_n + (n_dur * (cidx + 1)) // len(chars),
                },
                "slow": {
                    "start_ms": start_s + (s_dur * cidx) // len(chars),
                    "end_ms": start_s + (s_dur * (cidx + 1)) // len(chars),
                },
            },
        })
    return {
        "line_index": idx,
        "speaker": speaker,
        "speaker_label_en": label_en,
        "spoken_text": spoken_text,
        "translation_en": translation_en,
        "timing": {
            "normal": {"start_ms": start_n, "end_ms": start_n + n_dur},
            "slow": {"start_ms": start_s, "end_ms": start_s + s_dur},
        },
        "chars": built_chars,
    }


def _v(hans, hant, py, zy, pos, meaning_en, hsk_level=1, is_proper=False, override=""):
    item = {
        "hans": hans,
        "hant": hant,
        "pinyin": py,
        "zhuyin": zy,
        "pos": pos,
        "meaning_en": meaning_en,
        "hsk_level": hsk_level,
    }
    if is_proper:
        item["is_proper_noun"] = True
        item["override_reason"] = override
    return item


_LEVELS = [
    {
        "slug": "l0-foundations",
        "hsk_band": 0,
        "title_en": "Level 0 · Foundations & Pinyin",
        "title_zh": "零基础启蒙",
        "subtitle_en": "Tones, initials, finals, core strokes & 30 pictographs",
        "summary_en": "Build a reliable Mandarin ear and hand before your first sentence: four tones, tone sandhi, basic stroke order, and high-frequency pictographic characters.",
        "alignment_label": "Foundations (Pre-HSK 3.0)",
        "syllabus_note_en": "Designed as a gentle zero-experience ramp prior to GF0025-2021 Level 1.",
        "target_vocab_count": 30,
        "estimated_minutes": 80,
        "sort_order": 0,
    },
    {
        "slug": "hsk-1",
        "hsk_band": 1,
        "title_en": "Chinese Level 1 (HSK 3.0-Aligned)",
        "title_zh": "一级基础",
        "subtitle_en": "Everyday greetings, numbers, family, food & daily routes",
        "summary_en": "Practical beginner Mandarin aligned with China's public GF0025-2021 Band 1 framework, pairing zero-out-of-level dialogues with dual-speed MiniMax audio and free printable worksheets.",
        "alignment_label": "HSK 3.0-Aligned (GF0025-2021)",
        "syllabus_note_en": "Aligned with GF0025-2021 (500 words). Note: CTI's 2025 HSK 3.0 exam syllabus lists 300 words for Level 1.",
        "target_vocab_count": 500,
        "estimated_minutes": 250,
        "sort_order": 1,
    },
    {
        "slug": "hsk-2",
        "hsk_band": 2,
        "title_en": "Chinese Level 2 (HSK 3.0-Aligned)",
        "title_zh": "二级进阶",
        "subtitle_en": "Hobbies, travel, weather, health & comparisons",
        "summary_en": "Expand into comfortable everyday conversations with past experience markers, simple comparisons, and cultural bridges to Tang quatrains.",
        "alignment_label": "HSK 3.0-Aligned (GF0025-2021)",
        "syllabus_note_en": "Aligned with GF0025-2021 (+772 new words; 1,272 cumulative). CTI 2025 exam syllabus lists 500 cumulative words at Level 2.",
        "target_vocab_count": 772,
        "estimated_minutes": 300,
        "sort_order": 2,
    },
    {
        "slug": "hsk-3",
        "hsk_band": 3,
        "title_en": "Chinese Level 3 (HSK 3.0-Aligned)",
        "title_zh": "三级衔接",
        "subtitle_en": "Storytelling, work, study & everyday idioms",
        "summary_en": "Bridge from short sentences to connected paragraphs, expressing plans, reasons, and classic heritage idioms with confidence.",
        "alignment_label": "HSK 3.0-Aligned (GF0025-2021)",
        "syllabus_note_en": "Aligned with GF0025-2021 (+973 new words; 2,245 cumulative). CTI 2025 exam syllabus lists 1,000 cumulative words at Level 3.",
        "target_vocab_count": 973,
        "estimated_minutes": 350,
        "sort_order": 3,
    },
    {
        "slug": "hsk-4",
        "hsk_band": 4,
        "title_en": "Chinese Level 4 (HSK 3.0-Aligned)",
        "title_zh": "四级精读",
        "subtitle_en": "Short essays, cultural nuance & complex clauses",
        "summary_en": "Read nuanced modern essays and connect seamlessly to MOYUN's bilingual classical poetry and heritage texts.",
        "alignment_label": "HSK 3.0-Aligned (GF0025-2021)",
        "syllabus_note_en": "Aligned with GF0025-2021 (+1,000 new words; 3,245 cumulative). CTI 2025 exam syllabus lists 2,000 cumulative words at Level 4.",
        "target_vocab_count": 1000,
        "estimated_minutes": 350,
        "sort_order": 4,
    },
]

_L0_LESSONS = [
    {
        "unit_number": 1, "unit_title_en": "Unit 1 · Hearing Mandarin Tones", "lesson_order": 1,
        "slug": "four-tones-intro", "title_en": "The Four Tones & Pitch Contours", "title_hans": "四声入门", "title_hant": "四聲入門",
        "summary_en": "Hear and imitate Mandarin's four pitch contours using high-frequency minimal pairs.",
        "objectives_json": ["Distinguish level, rising, dipping, and falling tones.", "Pronounce mā, má, mǎ, mà clearly."],
        "vocab_json": [
            _v("妈", "媽", "mā", "ㄇㄚ", "N", "mother", 0),
            _v("麻", "麻", "má", "ㄇㄚˊ", "N", "hemp", 0),
            _v("马", "馬", "mǎ", "ㄇㄚˇ", "N", "horse", 0),
            _v("骂", "罵", "mà", "ㄇㄚˋ", "V", "to scold", 0),
        ],
        "lines_json": [
            _line(0, "narrator", "Guide", "妈。麻。马。骂。", "Tone 1 (high level), Tone 2 (rising), Tone 3 (low dipping), Tone 4 (falling).", [
                ("妈", "媽", "mā", "ㄇㄚ", "。"), ("麻", "麻", "má", "ㄇㄚˊ", "。"), ("马", "馬", "mǎ", "ㄇㄚˇ", "。"), ("骂", "罵", "mà", "ㄇㄚˋ", "。"),
            ]),
            _line(1, "A", "Speaker A", "妈妈骑马。", "Mom rides a horse.", [
                ("妈", "媽", "mā", "ㄇㄚ", ""), ("妈", "媽", "mā", "ㄇㄚ", ""), ("骑", "騎", "qí", "ㄑㄧˊ", ""), ("马", "馬", "mǎ", "ㄇㄚˇ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "phonology_rule", "code": "L0-P1", "title_en": "Pitch Contour Rule", "pattern": "55 (ā) · 35 (á) · 214 (ǎ) · 51 (à)", "explanation_en": "Tone changes meaning in Mandarin just as consonants change meaning in English. Keep Tone 1 flat and high; let Tone 3 stay low before another syllable.", "examples": [{"hans": "妈 / 马", "hant": "媽 / 馬", "pinyin": "mā / mǎ", "en": "mother / horse"}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "tone", "prompt_en": "Which syllable means 'horse'?", "options": ["mā", "má", "mǎ", "mà"], "answer_index": 2, "explanation_en": "mǎ (Tone 3, dipping) means horse."},
            {"id": "q2", "kind": "meaning", "prompt_en": "Which tone stays high and flat?", "options": ["First tone (ā)", "Second tone (á)", "Third tone (ǎ)", "Fourth tone (à)"], "answer_index": 0, "explanation_en": "First tone holds a steady high pitch (55)."},
        ],
        "bridge_hanzi": [],
    },
    {
        "unit_number": 1, "unit_title_en": "Unit 1 · Hearing Mandarin Tones", "lesson_order": 2,
        "slug": "simple-finals", "title_en": "Six Simple Finals (a o e i u ü)", "title_hans": "六个单韵母", "title_hant": "六個單韻母",
        "summary_en": "Shape the six core vowel finals of Mandarin, including the rounded front vowel ü.",
        "objectives_json": ["Shape mouth rounding accurately for o, u, and ü.", "Separate i and ü in front of n and l."],
        "vocab_json": [
            _v("八", "八", "bā", "ㄅㄚ", "Num", "eight", 0),
            _v("我", "我", "wǒ", "ㄨㄛˇ", "Pron", "I / me", 0),
            _v("一", "一", "yī", "ㄧ", "Num", "one", 0),
            _v("鱼", "魚", "yú", "ㄩˊ", "N", "fish", 0),
        ],
        "lines_json": [
            _line(0, "narrator", "Guide", "八。我。一。鱼。", "Core vowels a, o, i, and ü anchored to real words.", [
                ("八", "八", "bā", "ㄅㄚ", "。"), ("我", "我", "wǒ", "ㄨㄛˇ", "。"), ("一", "一", "yī", "ㄧ", "。"), ("鱼", "魚", "yú", "ㄩˊ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "phonology_rule", "code": "L0-P2", "title_en": "Making the ü Sound", "pattern": "Say 'ee' + round lips", "explanation_en": "To pronounce ü, say English 'ee' (as in 'see') and round your lips tightly without moving your tongue.", "examples": [{"hans": "鱼 / 女", "hant": "魚 / 女", "pinyin": "yú / nǚ", "en": "fish / female"}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "Which word contains the rounded ü vowel?", "options": ["bā", "yī", "yú", "wǒ"], "answer_index": 2, "explanation_en": "After y/j/q/x, the dots on ü are dropped in spelling: yú is pronounced with ü."},
        ],
        "bridge_hanzi": [],
    },
    {
        "unit_number": 1, "unit_title_en": "Unit 1 · Hearing Mandarin Tones", "lesson_order": 3,
        "slug": "retroflex-initials", "title_en": "Flat vs. Retroflex Initials (z/c/s vs. zh/ch/sh/r)", "title_hans": "平舌音与翘舌音", "title_hant": "平舌音與翹舌音",
        "summary_en": "Master the crisp tongue-tip contrast between z/c/s and curled zh/ch/sh/r.",
        "objectives_json": ["Distinguish flat tongue z/c/s from curled zh/ch/sh.", "Pronounce ten (shí) vs. four (sì) accurately."],
        "vocab_json": [
            _v("四", "四", "sì", "ㄙˋ", "Num", "four", 0),
            _v("十", "十", "shí", "ㄕˊ", "Num", "ten", 0),
            _v("茶", "茶", "chá", "ㄔㄚˊ", "N", "tea", 0),
            _v("人", "人", "rén", "ㄖㄣˊ", "N", "person", 0),
        ],
        "lines_json": [
            _line(0, "narrator", "Guide", "四。十。茶。人。", "Contrast flat s in sì with curled sh in shí.", [
                ("四", "四", "sì", "ㄙˋ", "。"), ("十", "十", "shí", "ㄕˊ", "。"), ("茶", "茶", "chá", "ㄔㄚˊ", "。"), ("人", "人", "rén", "ㄖㄣˊ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "phonology_rule", "code": "L0-P3", "title_en": "Tongue Tip Position", "pattern": "s (behind teeth) vs sh (curled back)", "explanation_en": "Keep the tongue flat near upper teeth for z/c/s; curl it gently back toward the hard palate for zh/ch/sh/r.", "examples": [{"hans": "四 / 十", "hant": "四 / 十", "pinyin": "sì / shí", "en": "four / ten"}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "tone", "prompt_en": "Which number uses the curled retroflex sh- initial?", "options": ["sì (4)", "shí (10)", "sān (3)", "yī (1)"], "answer_index": 1, "explanation_en": "shí (ten) begins with retroflex sh-."},
        ],
        "bridge_hanzi": [],
    },
    {
        "unit_number": 1, "unit_title_en": "Unit 1 · Hearing Mandarin Tones", "lesson_order": 4,
        "slug": "tone-sandhi-basics", "title_en": "Tone Sandhi: 三声变调, 一 & 不", "title_hans": "变调与轻声", "title_hant": "變調與輕聲",
        "summary_en": "Understand why nǐ hǎo sounds like ní hǎo and how yī and bù shift tones in speech.",
        "objectives_json": ["Apply third-tone sandhi naturally (3+3 → 2+3).", "Predict tone shifts on 一 (yī) and 不 (bù)."],
        "vocab_json": [
            _v("你", "你", "nǐ", "ㄋㄧˇ", "Pron", "you", 0),
            _v("好", "好", "hǎo", "ㄏㄠˇ", "Adj", "good", 0),
            _v("不", "不", "bù", "ㄅㄨˋ", "Adv", "not", 0),
            _v("去", "去", "qù", "ㄑㄩˋ", "V", "to go", 0),
        ],
        "lines_json": [
            _line(0, "A", "Speaker A", "你好。", "Spoken as ní hǎo (Tone 2 + Tone 3).", [
                ("你", "你", "nǐ", "ㄋㄧˇ", ""), ("好", "好", "hǎo", "ㄏㄠˇ", "。"),
            ]),
            _line(1, "B", "Speaker B", "不去。", "bù shifts to rising bú before a fourth tone: bú qù.", [
                ("不", "不", "bù", "ㄅㄨˋ", ""), ("去", "去", "qù", "ㄑㄩˋ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "phonology_rule", "code": "L0-P4", "title_en": "Everyday Sandhi Rules", "pattern": "3+3 → 2+3 · 不+4 → bú+4", "explanation_en": "Pinyin is always written with dictionary tones (nǐ hǎo, bù qù), while spoken Mandarin smoothly raises the first tone.", "examples": [{"hans": "你好", "hant": "你好", "pinyin": "nǐ hǎo → ní hǎo", "en": "hello"}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "tone", "prompt_en": "How is 不去 actually pronounced aloud?", "options": ["bù qù", "bú qù", "bū qù", "bǔ qù"], "answer_index": 1, "explanation_en": "Before a fourth tone (qù), 不 rises to second tone (bú)."},
        ],
        "bridge_hanzi": [],
    },
    {
        "unit_number": 2, "unit_title_en": "Unit 2 · Strokes & Core Pictographs", "lesson_order": 5,
        "slug": "basic-strokes-part-1", "title_en": "Basic Strokes: 横 竖 撇 捺", "title_hans": "基本笔画：横竖撇捺", "title_hant": "基本筆畫：橫豎撇捺",
        "summary_en": "Learn the four foundational calligraphy strokes that build nearly every Hanzi.",
        "objectives_json": ["Write horizontal, vertical, left-falling, and right-falling strokes cleanly.", "Trace simple characters with balanced weight."],
        "vocab_json": [
            _v("大", "大", "dà", "ㄉㄚˋ", "Adj", "big", 0),
            _v("木", "木", "mù", "ㄇㄨˋ", "N", "tree / wood", 0),
            _v("人", "人", "rén", "ㄖㄣˊ", "N", "person", 0),
            _v("十", "十", "shí", "ㄕˊ", "Num", "ten", 0),
        ],
        "lines_json": [
            _line(0, "narrator", "Guide", "大。木。人。十。", "Practice horizontal first, then vertical and sweeping diagonals.", [
                ("大", "大", "dà", "ㄉㄚˋ", "。"), ("木", "木", "mù", "ㄇㄨˋ", "。"), ("人", "人", "rén", "ㄖㄣˊ", "。"), ("十", "十", "shí", "ㄕˊ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "stroke_rule", "code": "L0-S1", "title_en": "Horizontal Before Vertical", "pattern": "先横后竖 (xiān héng hòu shù)", "explanation_en": "When a horizontal stroke crosses a vertical stroke as in 十 and 木, draw the horizontal line from left to right first.", "examples": [{"hans": "十", "hant": "十", "pinyin": "shí", "en": "horizontal, then vertical"}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "In 十, which stroke comes first?", "options": ["Vertical (竖)", "Horizontal (横)", "Dot (点)", "Hook (钩)"], "answer_index": 1, "explanation_en": "Always write the horizontal stroke left-to-right before the vertical stroke."},
        ],
        "bridge_hanzi": [],
    },
    {
        "unit_number": 2, "unit_title_en": "Unit 2 · Strokes & Core Pictographs", "lesson_order": 6,
        "slug": "stroke-order-rules", "title_en": "Core Stroke Order Rules", "title_hans": "笔顺规则入门", "title_hant": "筆順規則入門",
        "summary_en": "Follow top-to-bottom, left-to-right, and outside-before-inside order for legible writing.",
        "objectives_json": ["Close enclosed boxes with the bottom horizontal stroke last.", "Write characters top-to-bottom and left-to-right."],
        "vocab_json": [
            _v("口", "口", "kǒu", "ㄎㄡˇ", "N", "mouth", 0),
            _v("日", "日", "rì", "ㄖˋ", "N", "sun / day", 0),
            _v("月", "月", "yuè", "ㄩㄝˋ", "N", "moon / month", 0),
            _v("三", "三", "sān", "ㄙㄢ", "Num", "three", 0),
        ],
        "lines_json": [
            _line(0, "narrator", "Guide", "口。日。月。三。", "Inside strokes go in before closing the bottom gate.", [
                ("口", "口", "kǒu", "ㄎㄡˇ", "。"), ("日", "日", "rì", "ㄖˋ", "。"), ("月", "月", "yuè", "ㄩㄝˋ", "。"), ("三", "三", "sān", "ㄙㄢ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "stroke_rule", "code": "L0-S2", "title_en": "Enter Before Closing", "pattern": "先里头后封口", "explanation_en": "For boxed characters like 日, write the left wall, top-right corner, inner bar, and seal the bottom stroke last.", "examples": [{"hans": "日", "hant": "日", "pinyin": "rì", "en": "seal the bottom last"}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "When writing 日, which stroke is drawn last?", "options": ["Left vertical", "Middle bar", "Bottom closing bar", "Top-right turn"], "answer_index": 2, "explanation_en": "Always close the frame at the bottom last."},
        ],
        "bridge_hanzi": ["月"],
    },
    {
        "unit_number": 2, "unit_title_en": "Unit 2 · Strokes & Core Pictographs", "lesson_order": 7,
        "slug": "nature-pictographs", "title_en": "Nature Pictographs: 山 水 火 木 土", "title_hans": "自然象形字", "title_hant": "自然象形字",
        "summary_en": "Connect ancient visual drawings of mountains, water, fire, wood, and earth to modern characters.",
        "objectives_json": ["Recognize five core nature radicals on sight.", "Read their pinyin and tones effortlessly."],
        "vocab_json": [
            _v("山", "山", "shān", "ㄕㄢ", "N", "mountain", 0),
            _v("水", "水", "shuǐ", "ㄕㄨㄟˇ", "N", "water", 0),
            _v("火", "火", "huǒ", "ㄏㄨㄛˇ", "N", "fire", 0),
            _v("土", "土", "tǔ", "ㄊㄨˇ", "N", "earth / soil", 0),
        ],
        "lines_json": [
            _line(0, "narrator", "Guide", "山。水。火。土。", "Four timeless elements drawn straight from nature.", [
                ("山", "山", "shān", "ㄕㄢ", "。"), ("水", "水", "shuǐ", "ㄕㄨㄟˇ", "。"), ("火", "火", "huǒ", "ㄏㄨㄛˇ", "。"), ("土", "土", "tǔ", "ㄊㄨˇ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "stroke_rule", "code": "L0-S3", "title_en": "Center First When Symmetric", "pattern": "先中间后两边", "explanation_en": "In symmetrical characters like 水 and 山, draw the vertical backbone first, then balance the left and right sides.", "examples": [{"hans": "水", "hant": "水", "pinyin": "shuǐ", "en": "center hook first"}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "Which character means 'mountain'?", "options": ["水", "山", "火", "土"], "answer_index": 1, "explanation_en": "山 (shān) depicts three mountain peaks."},
        ],
        "bridge_hanzi": [],
    },
    {
        "unit_number": 2, "unit_title_en": "Unit 2 · Strokes & Core Pictographs", "lesson_order": 8,
        "slug": "heart-and-body-chars", "title_en": "Mind, Body & Sight: 心 目 手 耳", "title_hans": "心身核心字", "title_hant": "心身核心字",
        "summary_en": "Finish Foundations by mastering four expressive human radicals that power hundreds of HSK 1 words.",
        "objectives_json": ["Recognize 心, 目, 手, 耳 inside compound characters.", "Connect 心 to MOYUN's Hanzi Monograph."],
        "vocab_json": [
            _v("心", "心", "xīn", "ㄒㄧㄣ", "N", "heart / mind", 0),
            _v("目", "目", "mù", "ㄇㄨˋ", "N", "eye", 0),
            _v("手", "手", "shǒu", "ㄕㄡˇ", "N", "hand", 0),
            _v("耳", "耳", "ěr", "ㄦˇ", "N", "ear", 0),
        ],
        "lines_json": [
            _line(0, "narrator", "Guide", "心。目。手。耳。", "Heart, eye, hand, and ear — four building blocks of Chinese meaning.", [
                ("心", "心", "xīn", "ㄒㄧㄣ", "。"), ("目", "目", "mù", "ㄇㄨˋ", "。"), ("手", "手", "shǒu", "ㄕㄡˇ", "。"), ("耳", "耳", "ěr", "ㄦˇ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "stroke_rule", "code": "L0-S4", "title_en": "Curved Heart Hook", "pattern": "卧钩 (wò gōu)", "explanation_en": "The reclining curved hook of 心 cradles the middle dot like a resting bowl.", "examples": [{"hans": "心", "hant": "心", "pinyin": "xīn", "en": "heart / mind"}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "Which character means 'heart / mind'?", "options": ["手", "目", "心", "耳"], "answer_index": 2, "explanation_en": "心 (xīn) means heart or mind and forms emotional verbs like 想 and 爱."},
        ],
        "bridge_hanzi": ["心"],
    },
]

_HSK1_LESSONS = [
    {
        "unit_number": 1, "unit_title_en": "Unit 1 · First Conversations", "lesson_order": 1,
        "slug": "greetings-and-names", "title_en": "Greetings & Asking Names", "title_hans": "问候与姓名", "title_hant": "問候與姓名",
        "summary_en": "Say hello politely, introduce your name, and ask someone else's name using pure Level 1 vocabulary.",
        "objectives_json": ["Greet someone naturally with 你好.", "Ask and answer 你叫什么名字？"],
        "vocab_json": [
            _v("你好", "你好", "nǐ hǎo", "ㄋㄧˇ ㄏㄠˇ", "Phr", "hello", 1),
            _v("叫", "叫", "jiào", "ㄐㄧㄠˋ", "V", "to be called", 1),
            _v("什么", "什麼", "shénme", "ㄕㄣˊ ㄇㄜ˙", "Pron", "what", 1),
            _v("名字", "名字", "míngzi", "ㄇㄧㄥˊ ㄗ˙", "N", "name", 1),
            _v("认识", "認識", "rènshi", "ㄖㄣˋ ㄕ˙", "V", "to meet / know", 1),
            _v("高兴", "高興", "gāoxìng", "ㄍㄠ ㄒㄧㄥˋ", "Adj", "happy / glad", 1),
        ],
        "proper_nouns_json": [{"term": "小王", "reason": "Given name in dialogue"}, {"term": "小李", "reason": "Given name in dialogue"}],
        "lines_json": [
            _line(0, "A", "Xiao Wang", "你好！你叫什么名字？", "Hello! What is your name?", [
                ("你", "你", "nǐ", "ㄋㄧˇ", ""), ("好", "好", "hǎo", "ㄏㄠˇ", "！"),
                ("你", "你", "nǐ", "ㄋㄧˇ", ""), ("叫", "叫", "jiào", "ㄐㄧㄠˋ", ""),
                ("什", "什", "shén", "ㄕㄣˊ", ""), ("么", "麼", "me", "ㄇㄜ˙", ""),
                ("名", "名", "míng", "ㄇㄧㄥˊ", ""), ("字", "字", "zi", "ㄗ˙", "？"),
            ]),
            _line(1, "B", "Xiao Li", "我叫小李。你呢？", "My name is Xiao Li. And you?", [
                ("我", "我", "wǒ", "ㄨㄛˇ", ""), ("叫", "叫", "jiào", "ㄐㄧㄠˋ", ""),
                ("小", "小", "xiǎo", "ㄒㄧㄠˇ", ""), ("李", "李", "lǐ", "ㄌㄧˇ", "。"),
                ("你", "你", "nǐ", "ㄋㄧˇ", ""), ("呢", "呢", "ne", "ㄋㄜ˙", "？"),
            ]),
            _line(2, "A", "Xiao Wang", "我叫小王。认识你很高兴！", "I'm Xiao Wang. Nice to meet you!", [
                ("我", "我", "wǒ", "ㄨㄛˇ", ""), ("叫", "叫", "jiào", "ㄐㄧㄠˋ", ""),
                ("小", "小", "xiǎo", "ㄒㄧㄠˇ", ""), ("王", "王", "wáng", "ㄨㄤˊ", "。"),
                ("认", "認", "rèn", "ㄖㄣˋ", ""), ("识", "識", "shi", "ㄕ˙", ""),
                ("你", "你", "nǐ", "ㄋㄧˇ", ""), ("很", "很", "hěn", "ㄏㄣˇ", ""),
                ("高", "高", "gāo", "ㄍㄠ", ""), ("兴", "興", "xìng", "ㄒㄧㄥˋ", "！"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "grammar_point", "code": "G1-01", "title_en": "Asking Names with 叫什么", "pattern": "Subject + 叫 + 什么 + 名字？", "explanation_en": "Question words in Mandarin stay in the exact position where the answer goes—no word-order inversion needed.", "examples": [{"hans": "你叫什么名字？", "hant": "你叫什麼名字？", "pinyin": "Nǐ jiào shénme míngzi?", "en": "What is your name?"}]},
            {"card_kind": "grammar_point", "code": "G1-02", "title_en": "Soft Follow-up with 呢", "pattern": "Pronoun + 呢？", "explanation_en": "Attach 呢 to a noun or pronoun to bounce the same question back politely.", "examples": [{"hans": "你呢？", "hant": "你呢？", "pinyin": "Nǐ ne?", "en": "And you?"}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "How do you ask 'And you?' politely?", "options": ["你叫？", "你呢？", "你好？", "什么呢？"], "answer_index": 1, "explanation_en": "你呢？ turns the previous question back to the listener."},
            {"id": "q2", "kind": "order", "prompt_en": "What does 认识你很高兴 mean?", "options": ["See you tomorrow", "Nice to meet you", "Where do you live", "Thank you very much"], "answer_index": 1, "explanation_en": "Literally: knowing you (makes me) very happy."},
        ],
        "bridge_works": ["jing-ye-si"],
    },
    {
        "unit_number": 1, "unit_title_en": "Unit 1 · First Conversations", "lesson_order": 2,
        "slug": "numbers-and-age", "title_en": "Numbers & Talking About Age", "title_hans": "数字与年龄", "title_hant": "數字與年齡",
        "summary_en": "Count cleanly from 1 to 10 and ask ages with 几岁 and 多大.",
        "objectives_json": ["Count 1–10 and read phone numbers digit by digit.", "Ask age appropriately using 几岁 or 多大."],
        "vocab_json": [
            _v("几", "幾", "jǐ", "ㄐㄧˇ", "Pron", "how many (small)", 1),
            _v("岁", "歲", "suì", "ㄙㄨㄟˋ", "M", "years old", 1),
            _v("多大", "多大", "duō dà", "ㄉㄨㄛ ㄉㄚˋ", "Phr", "how old", 1),
            _v("今年", "今年", "jīnnián", "ㄐㄧㄣ ㄋㄧㄢˊ", "N", "this year", 1),
        ],
        "lines_json": [
            _line(0, "A", "Teacher", "你今年多大？", "How old are you this year?", [
                ("你", "你", "nǐ", "ㄋㄧˇ", ""), ("今", "今", "jīn", "ㄐㄧㄣ", ""),
                ("年", "年", "nián", "ㄋㄧㄢˊ", ""), ("多", "多", "duō", "ㄉㄨㄛ", ""), ("大", "大", "dà", "ㄉㄚˋ", "？"),
            ]),
            _line(1, "B", "Student", "我今年二十岁。", "I am twenty years old this year.", [
                ("我", "我", "wǒ", "ㄨㄛˇ", ""), ("今", "今", "jīn", "ㄐㄧㄣ", ""),
                ("年", "年", "nián", "ㄋㄧㄢˊ", ""), ("二", "二", "èr", "ㄦˋ", ""),
                ("十", "十", "shí", "ㄕˊ", ""), ("岁", "歲", "suì", "ㄙㄨㄟˋ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "grammar_point", "code": "G1-03", "title_en": "Age Without 是", "pattern": "Subject + Number + 岁", "explanation_en": "Do not insert 是 when stating age directly after the subject.", "examples": [{"hans": "我八岁。", "hant": "我八歲。", "pinyin": "Wǒ bā suì.", "en": "I am eight years old."}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "Which question asks an adult's age?", "options": ["你几岁？", "你多大？", "你叫什么？", "你呢？"], "answer_index": 1, "explanation_en": "多大 works politely for teens and adults; 几岁 is normally for young children."},
        ],
        "bridge_works": ["chun-xiao"],
    },
    {
        "unit_number": 1, "unit_title_en": "Unit 1 · First Conversations", "lesson_order": 3,
        "slug": "dates-and-time", "title_en": "Dates, Days & Telling Time", "title_hans": "日期与时间", "title_hant": "日期與時間",
        "summary_en": "Say today's date in Mandarin big-to-small order and check the time with 几点.",
        "objectives_json": ["State year, month, and day in Mandarin order.", "Ask and answer 几点了？"],
        "vocab_json": [
            _v("今天", "今天", "jīntiān", "ㄐㄧㄣ ㄊㄧㄢ", "N", "today", 1),
            _v("月", "月", "yuè", "ㄩㄝˋ", "N", "month / moon", 1),
            _v("号", "號", "hào", "ㄏㄠˋ", "N", "day of month", 1),
            _v("点", "點", "diǎn", "ㄉㄧㄢˇ", "M", "o'clock", 1),
            _v("现在", "現在", "xiànzài", "ㄒㄧㄢˋ ㄗㄞˋ", "N", "now", 1),
        ],
        "lines_json": [
            _line(0, "A", "Speaker A", "今天几月几号？", "What is the date today?", [
                ("今", "今", "jīn", "ㄐㄧㄣ", ""), ("天", "天", "tiān", "ㄊㄧㄢ", ""),
                ("几", "幾", "jǐ", "ㄐㄧˇ", ""), ("月", "月", "yuè", "ㄩㄝˋ", ""),
                ("几", "幾", "jǐ", "ㄐㄧˇ", ""), ("号", "號", "hào", "ㄏㄠˋ", "？"),
            ]),
            _line(1, "B", "Speaker B", "今天十月八号。现在九点。", "Today is October 8. It's nine o'clock now.", [
                ("今", "今", "jīn", "ㄐㄧㄣ", ""), ("天", "天", "tiān", "ㄊㄧㄢ", ""),
                ("十", "十", "shí", "ㄕˊ", ""), ("月", "月", "yuè", "ㄩㄝˋ", ""),
                ("八", "八", "bā", "ㄅㄚ", ""), ("号", "號", "hào", "ㄏㄠˋ", "。"),
                ("现", "現", "xiàn", "ㄒㄧㄢˋ", ""), ("在", "在", "zài", "ㄗㄞˋ", ""),
                ("九", "九", "jiǔ", "ㄐㄧㄡˇ", ""), ("点", "點", "diǎn", "ㄉㄧㄢˇ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "grammar_point", "code": "G1-04", "title_en": "Big-to-Small Time Order", "pattern": "年 → 月 → 号 → 点", "explanation_en": "Mandarin always moves from the largest time unit to the smallest.", "examples": [{"hans": "十月八号", "hant": "十月八號", "pinyin": "shí yuè bā hào", "en": "October 8"}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "How do you say 'October 8'?", "options": ["八月十号", "十月八号", "十号八月", "八点十月"], "answer_index": 1, "explanation_en": "Month always comes before day: 十月八号."},
        ],
        "bridge_hanzi": ["月"],
    },
    {
        "unit_number": 2, "unit_title_en": "Unit 2 · Daily Life", "lesson_order": 4,
        "slug": "family-members", "title_en": "Talking About Family", "title_hans": "我的家人", "title_hant": "我的家人",
        "summary_en": "Introduce family members and use the measure word 口 accurately.",
        "objectives_json": ["Name parents and siblings naturally.", "Use 有 and 口 to talk about family size."],
        "vocab_json": [
            _v("家", "家", "jiā", "ㄐㄧㄚ", "N", "home / family", 1),
            _v("有", "有", "yǒu", "ㄧㄡˇ", "V", "to have", 1),
            _v("口", "口", "kǒu", "ㄎㄡˇ", "M", "measure word for family members", 1),
            _v("爸爸", "爸爸", "bàba", "ㄅㄚˋ ㄅㄚ˙", "N", "dad", 1),
            _v("妈妈", "媽媽", "māma", "ㄇㄚ ㄇㄚ˙", "N", "mom", 1),
            _v("哥哥", "哥哥", "gēge", "ㄍㄜ ㄍㄜ˙", "N", "older brother", 1),
        ],
        "lines_json": [
            _line(0, "A", "Speaker A", "你家有几口人？", "How many people are in your family?", [
                ("你", "你", "nǐ", "ㄋㄧˇ", ""), ("家", "家", "jiā", "ㄐㄧㄚ", ""),
                ("有", "有", "yǒu", "ㄧㄡˇ", ""), ("几", "幾", "jǐ", "ㄐㄧˇ", ""),
                ("口", "口", "kǒu", "ㄎㄡˇ", ""), ("人", "人", "rén", "ㄖㄣˊ", "？"),
            ]),
            _line(1, "B", "Speaker B", "我家有四口人：爸爸，妈妈，哥哥和我。", "My family has four people: dad, mom, older brother, and me.", [
                ("我", "我", "wǒ", "ㄨㄛˇ", ""), ("家", "家", "jiā", "ㄐㄧㄚ", ""),
                ("有", "有", "yǒu", "ㄧㄡˇ", ""), ("四", "四", "sì", "ㄙˋ", ""),
                ("口", "口", "kǒu", "ㄎㄡˇ", ""), ("人", "人", "rén", "ㄖㄣˊ", "："),
                ("爸", "爸", "bà", "ㄅㄚˋ", ""), ("爸", "爸", "ba", "ㄅㄚ˙", "，"),
                ("妈", "媽", "mā", "ㄇㄚ", ""), ("妈", "媽", "ma", "ㄇㄚ˙", "，"),
                ("哥", "哥", "gē", "ㄍㄜ", ""), ("哥", "哥", "ge", "ㄍㄜ˙", ""),
                ("和", "和", "hé", "ㄏㄜˊ", ""), ("我", "我", "wǒ", "ㄨㄛˇ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "grammar_point", "code": "G1-05", "title_en": "Possession & Family Size with 有", "pattern": "Subject + 有 + Number + 口 + 人", "explanation_en": "Use 口 as the traditional measure word for counting family members, and negate 有 only with 没 (没有), never with 不.", "examples": [{"hans": "我家有四口人。", "hant": "我家有四口人。", "pinyin": "Wǒ jiā yǒu sì kǒu rén.", "en": "There are four people in my family."}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "Which word negates 有?", "options": ["不", "没", "别", "呢"], "answer_index": 1, "explanation_en": "Always pair 有 with 没: 没有."},
        ],
        "bridge_works": ["jing-ye-si"],
    },
    {
        "unit_number": 2, "unit_title_en": "Unit 2 · Daily Life", "lesson_order": 5,
        "slug": "food-and-ordering", "title_en": "Food, Drinks & Ordering", "title_hans": "饮食与点餐", "title_hant": "飲食與點餐",
        "summary_en": "Express what you want to eat and drink politely using 想 and 要.",
        "objectives_json": ["Order tea, water, and simple dishes.", "Use 想 vs. 要 for polite requests."],
        "vocab_json": [
            _v("想", "想", "xiǎng", "ㄒㄧㄤˇ", "V", "would like to", 1),
            _v("喝", "喝", "hē", "ㄏㄜ", "V", "to drink", 1),
            _v("茶", "茶", "chá", "ㄔㄚˊ", "N", "tea", 1),
            _v("吃", "吃", "chī", "ㄔ", "V", "to eat", 1),
            _v("米饭", "米飯", "mǐfàn", "ㄇㄧˇ ㄈㄢˋ", "N", "cooked rice", 1),
        ],
        "lines_json": [
            _line(0, "A", "Server", "你想喝什么？", "What would you like to drink?", [
                ("你", "你", "nǐ", "ㄋㄧˇ", ""), ("想", "想", "xiǎng", "ㄒㄧㄤˇ", ""),
                ("喝", "喝", "hē", "ㄏㄜ", ""), ("什", "什", "shén", "ㄕㄣˊ", ""), ("么", "麼", "me", "ㄇㄜ˙", "？"),
            ]),
            _line(1, "B", "Guest", "我想喝茶。我还想吃米饭。", "I'd like to drink tea. I'd also like rice.", [
                ("我", "我", "wǒ", "ㄨㄛˇ", ""), ("想", "想", "xiǎng", "ㄒㄧㄤˇ", ""),
                ("喝", "喝", "hē", "ㄏㄜ", ""), ("茶", "茶", "chá", "ㄔㄚˊ", "。"),
                ("我", "我", "wǒ", "ㄨㄛˇ", ""), ("还", "還", "hái", "ㄏㄞˊ", ""),
                ("想", "想", "xiǎng", "ㄒㄧㄤˇ", ""), ("吃", "吃", "chī", "ㄔ", ""),
                ("米", "米", "mǐ", "ㄇㄧˇ", ""), ("饭", "飯", "fàn", "ㄈㄢˋ", "。"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "grammar_point", "code": "G1-06", "title_en": "Polite Requests with 想", "pattern": "我想 + Verb + Object", "explanation_en": "想 softens a request ('would like to'), sounding gentler than direct 要.", "examples": [{"hans": "我想喝茶。", "hant": "我想喝茶。", "pinyin": "Wǒ xiǎng hē chá.", "en": "I would like to drink tea."}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "What does 我想喝茶 mean?", "options": ["I want to eat rice", "I would like to drink tea", "I don't drink water", "Where is the tea"], "answer_index": 1, "explanation_en": "喝茶 means 'drink tea'."},
        ],
        "bridge_works": ["shan-xing"],
    },
    {
        "unit_number": 2, "unit_title_en": "Unit 2 · Daily Life", "lesson_order": 6,
        "slug": "places-and-going", "title_en": "Going Places & Simple Directions", "title_hans": "去哪儿与出行", "title_hant": "去哪兒與出行",
        "summary_en": "Ask where someone is going and answer clearly with 在 and 去.",
        "objectives_json": ["Ask 你去哪儿？ / 你去哪里？", "Distinguish 在 (be at) from 去 (go to)."],
        "vocab_json": [
            _v("去", "去", "qù", "ㄑㄩˋ", "V", "to go", 1),
            _v("哪儿", "哪兒", "nǎr", "ㄋㄚˇㄦ", "Pron", "where", 1),
            _v("学校", "學校", "xuéxiào", "ㄒㄩㄝˊ ㄒㄧㄠˋ", "N", "school", 1),
            _v("书店", "書店", "shūdiàn", "ㄕㄨ ㄉㄧㄢˋ", "N", "bookstore", 1),
            _v("在", "在", "zài", "ㄗㄞˋ", "V", "to be at / in", 1),
        ],
        "lines_json": [
            _line(0, "A", "Friend A", "你去哪儿？", "Where are you going?", [
                ("你", "你", "nǐ", "ㄋㄧˇ", ""), ("去", "去", "qù", "ㄑㄩˋ", ""),
                ("哪", "哪", "nǎ", "ㄋㄚˇ", ""), ("儿", "兒", "r", "ㄦ", "？"),
            ]),
            _line(1, "B", "Friend B", "我去书店。你在学校吗？", "I'm going to the bookstore. Are you at school?", [
                ("我", "我", "wǒ", "ㄨㄛˇ", ""), ("去", "去", "qù", "ㄑㄩˋ", ""),
                ("书", "書", "shū", "ㄕㄨ", ""), ("店", "店", "diàn", "ㄉㄧㄢˋ", "。"),
                ("你", "你", "nǐ", "ㄋㄧˇ", ""), ("在", "在", "zài", "ㄗㄞˋ", ""),
                ("学", "學", "xué", "ㄒㄩㄝˊ", ""), ("校", "校", "xiào", "ㄒㄧㄠˋ", ""),
                ("吗", "嗎", "ma", "ㄇㄚ˙", "？"),
            ]),
        ],
        "grammar_json": [
            {"card_kind": "grammar_point", "code": "G1-07", "title_en": "Location with 在 vs. Destination with 去", "pattern": "在 + Place · 去 + Place", "explanation_en": "在 marks where someone currently is; 去 marks movement toward a destination.", "examples": [{"hans": "我在学校。", "hant": "我在學校。", "pinyin": "Wǒ zài xuéxiào.", "en": "I am at school."}]},
        ],
        "quiz_json": [
            {"id": "q1", "kind": "meaning", "prompt_en": "Which sentence means 'I am going to the bookstore'?", "options": ["我在书店。", "我去书店。", "我有书店。", "你是书店。"], "answer_index": 1, "explanation_en": "去 marks movement toward a destination (书店)."},
        ],
        "bridge_works": ["deng-guan-que-lou"],
    },
]

# Core Pinyin & 4-tone minimal-pair catalog (strictly normalized canonical_syllable: ü -> v)
_PINYIN_CATALOG = [
    # Minimal pairs (ma, ba, pa, ta, li, lv, shi, si, chu, cu, zhu, zu, mai, na, wen, guo)
    *[("ma", t, dp, ct, ov, "minimal_pair", "pair-ma") for t, dp, ct, ov in [
        (1, "mā", "妈", ""), (2, "má", "麻", ""), (3, "mǎ", "马", ""), (4, "mà", "骂", ""), (5, "ma", "妈妈", "妈妈/妈(ma5)"),
    ]],
    *[("ba", t, dp, ct, "", "minimal_pair", "pair-ba") for t, dp, ct in [
        (1, "bā", "八"), (2, "bá", "拔"), (3, "bǎ", "把"), (4, "bà", "爸"),
    ]],
    *[("pa", t, dp, ct, "", "minimal_pair", "pair-pa") for t, dp, ct in [
        (1, "pā", "趴"), (2, "pá", "爬"), (4, "pà", "怕"),
    ]],
    *[("si", t, dp, ct, "", "minimal_pair", "pair-si-shi") for t, dp, ct in [
        (1, "sī", "丝"), (3, "sǐ", "死"), (4, "sì", "四"),
    ]],
    *[("shi", t, dp, ct, "", "minimal_pair", "pair-si-shi") for t, dp, ct in [
        (1, "shī", "师"), (2, "shí", "十"), (3, "shǐ", "史"), (4, "shì", "是"),
    ]],
    *[("li", t, dp, ct, "", "minimal_pair", "pair-li-lv") for t, dp, ct in [
        (1, "lī", "哩"), (2, "lí", "梨"), (3, "lǐ", "李"), (4, "lì", "力"),
    ]],
    *[("lv", t, dp, ct, "", "minimal_pair", "pair-li-lv") for t, dp, ct in [
        (2, "lǘ", "驴"), (3, "lǚ", "旅"), (4, "lǜ", "绿"),
    ]],
    *[("nv", t, dp, ct, "", "minimal_pair", "pair-ni-nv") for t, dp, ct in [
        (3, "nǚ", "女"),
    ]],
    *[("ni", t, dp, ct, "", "minimal_pair", "pair-ni-nv") for t, dp, ct in [
        (2, "ní", "泥"), (3, "nǐ", "你"), (4, "nì", "逆"),
    ]],
    # Core initials (voiced carrier syllables; tone/display_pinyin strictly match carrier pronunciation)
    ("bo", 1, "bō", "波", "", "initial", ""), ("po", 1, "pō", "坡", "", "initial", ""),
    ("mo", 1, "mō", "摸", "", "initial", ""), ("fo", 2, "fó", "佛", "佛/(fo2)", "initial", ""),
    ("de", 2, "dé", "德", "德/(de2)", "initial", ""), ("te", 4, "tè", "特", "", "initial", ""),
    ("ne", 5, "ne", "呢", "呢/(ne5)", "initial", ""), ("le", 4, "lè", "乐", "乐/(le4)", "initial", ""),
    ("ge", 1, "gē", "歌", "", "initial", ""), ("ke", 1, "kē", "科", "", "initial", ""),
    ("he", 1, "hē", "喝", "", "initial", ""), ("ji", 1, "jī", "机", "", "initial", ""),
    ("qi", 1, "qī", "七", "", "initial", ""), ("xi", 1, "xī", "西", "", "initial", ""),
    ("zhi", 1, "zhī", "知", "", "initial", ""), ("chi", 1, "chī", "吃", "", "initial", ""),
    ("ri", 4, "rì", "日", "", "initial", ""), ("zi", 1, "zī", "资", "", "initial", ""),
    ("ci", 2, "cí", "词", "词/(ci2)", "initial", ""),
    # Core finals
    ("a", 1, "ā", "啊", "", "final", ""), ("o", 1, "ō", "喔", "", "final", ""),
    ("e", 2, "é", "鹅", "鹅/(e2)", "final", ""), ("yi", 1, "yī", "一", "", "final", ""),
    ("wu", 1, "wū", "屋", "", "final", ""), ("yu", 2, "yú", "鱼", "", "final", ""),
    ("ai", 1, "āi", "哀", "", "final", ""), ("ei", 1, "ēi", "诶", "诶/(ei1)", "final", ""),
    ("ao", 1, "āo", "凹", "", "final", ""), ("ou", 1, "ōu", "欧", "", "final", ""),
    ("an", 1, "ān", "安", "", "final", ""), ("en", 1, "ēn", "恩", "", "final", ""),
    ("ang", 2, "áng", "昂", "昂/(ang2)", "final", ""), ("eng", 1, "ēng", "鞥", "鞥/(eng1)", "final", ""),
    ("er", 4, "èr", "二", "", "final", ""),
]


def _extract_cjk(lesson: CourseLesson) -> str:
    seen, out = set(), []
    for v in lesson.vocab_json or []:
        for ch in str(v.get("hans") or ""):
            if _CJK_RE.match(ch) and ch not in seen:
                seen.add(ch)
                out.append(ch)
    for line in lesson.lines_json or []:
        for c in line.get("chars") or []:
            ch = str(c.get("hans") or "").strip()
            if len(ch) == 1 and _CJK_RE.match(ch) and ch not in seen:
                seen.add(ch)
                out.append(ch)
    return "".join(out)


class Command(BaseCommand):
    help = "Seed original Phase-1 MOYUN graded Chinese courses (5 levels, 8 L0 + 6 HSK-1 lessons, Pinyin clip catalog)."

    def handle(self, *args, **options):
        tenant = get_moyun_tenant()
        now = timezone.now()

        levels_map = {}
        with transaction.atomic():
            for spec in _LEVELS:
                lv, _ = CourseLevel.objects.update_or_create(
                    tenant=tenant,
                    slug=spec["slug"],
                    defaults={
                        "hsk_band": spec["hsk_band"],
                        "title_en": spec["title_en"],
                        "title_zh": spec["title_zh"],
                        "subtitle_en": spec["subtitle_en"],
                        "summary_en": spec["summary_en"],
                        "alignment_label": spec["alignment_label"],
                        "syllabus_note_en": spec["syllabus_note_en"],
                        "target_vocab_count": spec["target_vocab_count"],
                        "estimated_minutes": spec["estimated_minutes"],
                        "sort_order": spec["sort_order"],
                        "status": CONTENT_STATUS_PUBLISHED,
                        "published_at": now,
                    },
                )
                levels_map[spec["slug"]] = lv

            all_lesson_specs = [("l0-foundations", s) for s in _L0_LESSONS] + [("hsk-1", s) for s in _HSK1_LESSONS]
            for lv_slug, spec in all_lesson_specs:
                lv = levels_map[lv_slug]
                existing = CourseLesson.objects.filter(tenant=tenant, level=lv, slug=spec["slug"]).first()
                keep_audio = bool(existing and existing.audio_normal_path and existing.audio_slow_path)
                lines_payload = existing.lines_json if keep_audio else spec["lines_json"]
                defaults = {
                    "unit_number": spec["unit_number"],
                    "unit_title_en": spec["unit_title_en"],
                    "lesson_order": spec["lesson_order"],
                    "title_en": spec["title_en"],
                    "title_hans": spec["title_hans"],
                    "title_hant": spec["title_hant"],
                    "summary_en": spec["summary_en"],
                    "estimated_minutes": 10,
                    "objectives_json": spec["objectives_json"],
                    "vocab_json": spec["vocab_json"],
                    "proper_nouns_json": spec.get("proper_nouns_json", []),
                    "pronunciation_dict_json": spec.get("pronunciation_dict_json", []),
                    "lines_json": lines_payload,
                    "grammar_json": spec["grammar_json"],
                    "quiz_json": spec["quiz_json"],
                    "status": CONTENT_STATUS_PUBLISHED,
                    "published_at": now,
                }
                lesson, _ = CourseLesson.objects.update_or_create(
                    tenant=tenant, level=lv, slug=spec["slug"], defaults=defaults
                )
                # Link culture bridges
                if spec.get("bridge_works"):
                    works = ReadingWork.objects.filter(tenant=tenant, slug__in=spec["bridge_works"], status="published")
                    lesson.culture_bridge_works.set(works)
                if spec.get("bridge_hanzi"):
                    hz = HanziEntry.objects.filter(tenant=tenant, char_hans__in=spec["bridge_hanzi"], status="published")
                    lesson.culture_bridge_hanzi.set(hz)
                # Sync linked PresetWordlist (guaranteed <= 104 chars)
                chars_text = _extract_cjk(lesson)
                if chars_text:
                    code = f"course-{lv.slug}-{lesson.slug}"
                    assert len(code) <= 120
                    wl, _ = PresetWordlist.objects.update_or_create(
                        tenant=tenant,
                        code=code,
                        defaults={
                            "textbook_name": lv.title_en[:120],
                            "volume_name": f"Unit {lesson.unit_number}",
                            "unit_name": f"L{lesson.lesson_order} · {lesson.title_en}"[:120],
                            "scope_label": f"{len(chars_text)} chars",
                            "characters_text": chars_text,
                            "unique_char_count": len(chars_text),
                            "is_available": True,
                            "unavailable_reason": "",
                            "sort_order": 100 + lv.hsk_band * 100 + lesson.lesson_order,
                        },
                    )
                    lesson.linked_wordlist = wl
                    lesson.save(update_fields=["linked_wordlist", "updated_at"])

            for canon, tone, dp, carrier, ov, cat, pair_group in _PINYIN_CATALOG:
                PinyinAudioClip.objects.update_or_create(
                    tenant=tenant,
                    canonical_syllable=canon,
                    tone=tone,
                    defaults={
                        "display_pinyin": dp,
                        "carrier_text": carrier,
                        "pronunciation_override": ov,
                        "category": cat,
                        "pair_group": pair_group,
                        "is_published": True,
                    },
                )

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded 5 course levels, {len(_L0_LESSONS)} L0 + {len(_HSK1_LESSONS)} HSK-1 lessons, and {len(_PINYIN_CATALOG)} Pinyin clips."
            )
        )
