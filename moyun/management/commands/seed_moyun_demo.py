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
from moyun.services.work_pdf import render_work_pdf

# 540 distinct CJK Unified Ideographs (U+4E00..U+501B) for >500-char auto-splitting acceptance
_LARGE_UNIT_CHARS = "".join(chr(0x4E00 + i) for i in range(540))


def _c(hans, hant, pinyin, zhuyin, badge=None, badge_note_en=None):
    item = {
        "hans": hans,
        "hant": hant,
        "pinyin": pinyin,
        "zhuyin": zhuyin,
    }
    if badge:
        item["badge"] = badge
        item["badge_note_en"] = badge_note_en or ""
    return item


def _build_lines_with_default_timing(raw_lines):
    lines = []
    normal_cursor = 0
    slow_cursor = 0
    for lidx, chars in enumerate(raw_lines):
        n_dur = len(chars) * 420
        s_dur = len(chars) * 620
        built_chars = []
        for cidx, ch in enumerate(chars):
            c_copy = dict(ch)
            c_copy["timing"] = {
                "normal": {
                    "start_ms": normal_cursor + (n_dur * cidx) // len(chars),
                    "end_ms": normal_cursor + (n_dur * (cidx + 1)) // len(chars),
                },
                "slow": {
                    "start_ms": slow_cursor + (s_dur * cidx) // len(chars),
                    "end_ms": slow_cursor + (s_dur * (cidx + 1)) // len(chars),
                },
            }
            built_chars.append(c_copy)
        lines.append({
            "line_index": lidx,
            "timing": {
                "normal": {"start_ms": normal_cursor, "end_ms": normal_cursor + n_dur},
                "slow": {"start_ms": slow_cursor, "end_ms": slow_cursor + s_dur},
            },
            "chars": built_chars,
        })
        normal_cursor += n_dur + 450
        slow_cursor += s_dur + 750
    return lines


_SEED_WORKS = [
    {
        "channel": "poetry",
        "series_slug": "",
        "slug": "shan-xing",
        "title_hans": "山行",
        "title_hant": "山行",
        "title_en": "Mountain Journey",
        "author_hans": "杜牧",
        "author_hant": "杜牧",
        "author_en": "Du Mu",
        "dynasty_hans": "唐",
        "dynasty_hant": "唐",
        "dynasty_en": "Tang",
        "summary_en": "Du Mu pauses his carriage on a winding autumn mountain road, captivated by frost-red maple leaves brighter than spring blossoms.",
        "summary_zh": "杜牧秋日山行，停驻欣赏霜叶红于二月花。",
        "reading_card_json": [
            {"heading": "Poetic Form", "body": "Seven-character quatrain (Qiyan Jueju) — crisp four-line autumn landscape."},
            {"heading": "Core Theme", "body": "Vitality in autumn: frost turns maple leaves brighter than spring blossoms."},
        ],
        "lines": [
            [
                _c("远", "遠", "yuǎn", "ㄩㄢˇ"),
                _c("上", "上", "shàng", "ㄕㄤˋ"),
                _c("寒", "寒", "hán", "ㄏㄢˊ"),
                _c("山", "山", "shān", "ㄕㄢ"),
                _c("石", "石", "shí", "ㄕˊ"),
                _c("径", "徑", "jìng", "ㄐㄧㄥˋ"),
                _c("斜", "斜", "xié", "ㄒㄧㄝˊ", "rhyme", "Historically read xiá in Tang rhyme (gē/má group) to rhyme with 家 (jiā) and 花 (huā); modern standard reading is xié."),
            ],
            [
                _c("白", "白", "bái", "ㄅㄞˊ"),
                _c("云", "雲", "yún", "ㄩㄣˊ"),
                _c("生", "生", "shēng", "ㄕㄥ"),
                _c("处", "處", "chù", "ㄔㄨˋ"),
                _c("有", "有", "yǒu", "ㄧㄡˇ"),
                _c("人", "人", "rén", "ㄖㄣˊ"),
                _c("家", "家", "jiā", "ㄐㄧㄚ"),
            ],
            [
                _c("停", "停", "tíng", "ㄊㄧㄥˊ"),
                _c("车", "車", "chē", "ㄔㄜ"),
                _c("坐", "坐", "zuò", "ㄗㄨㄛˋ"),
                _c("爱", "愛", "ài", "ㄞˋ"),
                _c("枫", "楓", "fēng", "ㄈㄥ"),
                _c("林", "林", "lín", "ㄌㄧㄣˊ"),
                _c("晚", "晚", "wǎn", "ㄨㄢˇ"),
            ],
            [
                _c("霜", "霜", "shuāng", "ㄕㄨㄤ"),
                _c("叶", "葉", "yè", "ㄧㄝˋ"),
                _c("红", "紅", "hóng", "ㄏㄨㄥˊ"),
                _c("于", "於", "yú", "ㄩˊ"),
                _c("二", "二", "èr", "ㄦˋ"),
                _c("月", "月", "yuè", "ㄩㄝˋ"),
                _c("花", "花", "huā", "ㄏㄨㄚ"),
            ],
        ],
        "literal_translation_json": [
            {"zh": "远上寒山石径斜", "en": "Far up the cold mountain, the stone path winds slantingly."},
            {"zh": "白云生处有人家", "en": "Where white clouds arise, there are human dwellings."},
            {"zh": "停车坐爱枫林晚", "en": "I halt my carriage because I love the maple grove at dusk."},
            {"zh": "霜叶红于二月花", "en": "Leaves bitten by frost are redder than the flowers of the second month."},
        ],
        "modern_translation_en": (
            "Far up the chilly mountain winds a slanting path of stone.\n"
            "High where white clouds rise, a few dwellings appear.\n"
            "I stop my carriage because I love the maple woods at dusk—\n"
            "these frosted leaves burn redder than blossoms of spring."
        ),
        "cultural_story_json": {
            "en": "Rather than lamenting autumn's decline, Late Tang poet Du Mu celebrates its crisp radiance. The closing comparison turns frost—ordinarily a symbol of fading life—into the very brush that paints leaves brighter than spring."
        },
        "faq_json": [
            {"q": "Why does 坐 mean 'because' here?", "a": "In Classical Chinese, 坐 (zuò) commonly functions as a causal preposition meaning 'because of' or 'owing to', not 'to sit'."},
            {"q": "Should 斜 be read xié or xiá?", "a": "Modern dictionaries standardize 斜 as xié, though traditional recitation preserves xiá to echo the Tang rhyme with 家 and 花."},
        ],
        "academic_extension_json": {"phonology": "Ping Shui Rhyme · 六麻 (liù má); 斜 was traditionally recited xiá.", "references": ["Quan Tangshi (Complete Tang Poems), fasc. 524."]},
    },
    {
        "channel": "poetry",
        "series_slug": "",
        "slug": "jing-ye-si",
        "title_hans": "静夜思",
        "title_hant": "靜夜思",
        "title_en": "Quiet Night Thought",
        "author_hans": "李白",
        "author_hant": "李白",
        "author_en": "Li Bai",
        "dynasty_hans": "唐",
        "dynasty_hant": "唐",
        "dynasty_en": "Tang",
        "summary_en": "Li Bai's timeless twenty-character meditation on moonlight, frost, and sudden homesickness.",
        "summary_zh": "李白以明月清霜抒写千古游子思乡之情。",
        "reading_card_json": [
            {"heading": "Poetic Form", "body": "Five-character quatrain (Wuyan Jueju) in plain everyday diction."},
            {"heading": "Core Theme", "body": "Moonlight mistaken for frost sparking quiet homesickness."},
        ],
        "lines": [
            [_c("床", "床", "chuáng", "ㄔㄨㄤˊ"), _c("前", "前", "qián", "ㄑㄧㄢˊ"), _c("明", "明", "míng", "ㄇㄧㄥˊ"), _c("月", "月", "yuè", "ㄩㄝˋ"), _c("光", "光", "guāng", "ㄍㄨㄤ")],
            [_c("疑", "疑", "yí", "ㄧˊ"), _c("是", "是", "shì", "ㄕˋ"), _c("地", "地", "dì", "ㄉㄧˋ"), _c("上", "上", "shàng", "ㄕㄤˋ"), _c("霜", "霜", "shuāng", "ㄕㄨㄤ")],
            [_c("举", "舉", "jǔ", "ㄐㄩˇ"), _c("头", "頭", "tóu", "ㄊㄡˊ"), _c("望", "望", "wàng", "ㄨㄤˋ"), _c("明", "明", "míng", "ㄇㄧㄥˊ"), _c("月", "月", "yuè", "ㄩㄝˋ")],
            [_c("低", "低", "dī", "ㄉㄧ"), _c("头", "頭", "tóu", "ㄊㄡˊ"), _c("思", "思", "sī", "ㄙ"), _c("故", "故", "gù", "ㄍㄨˋ"), _c("乡", "鄉", "xiāng", "ㄒㄧㄤ")],
        ],
        "literal_translation_json": [
            {"zh": "床前明月光", "en": "Before my bed, bright moonlight shines."},
            {"zh": "疑是地上霜", "en": "I wonder if it is frost upon the ground."},
            {"zh": "举头望明月", "en": "Raising my head, I gaze at the bright moon."},
            {"zh": "低头思故乡", "en": "Lowering my head, I think of home."},
        ],
        "modern_translation_en": (
            "Before my bed a pool of moonlight glows;\n"
            "for a moment I mistake it for autumn frost on the floor.\n"
            "I lift my eyes to watch the bright moon,\n"
            "then bow my head and long for home."
        ),
        "cultural_story_json": {
            "en": "Composed in simple everyday diction, Quiet Night Thought has been memorized by generations of Chinese readers as their very first poem. Its emotional turn hinges on a quiet physical motion: lifting the gaze, then letting it fall."
        },
        "faq_json": [
            {"q": "Does 床 always mean a sleeping bed?", "a": "Scholars note 床 in Tang times could also refer to a well-curb rail or low bench, though the bedside reading remains the most beloved."},
        ],
        "academic_extension_json": {"phonology": "Ping Shui Rhyme · 七阳 (qī yáng).", "references": ["Quan Tangshi, fasc. 165."]},
    },
    {
        "channel": "poetry",
        "series_slug": "",
        "slug": "jiang-xue",
        "title_hans": "江雪",
        "title_hant": "江雪",
        "title_en": "River Snow",
        "author_hans": "柳宗元",
        "author_hant": "柳宗元",
        "author_en": "Liu Zongyuan",
        "dynasty_hans": "唐",
        "dynasty_hant": "唐",
        "dynasty_en": "Tang",
        "summary_en": "A stark winter landscape distilled to silence, solitude, and a single unyielding angler.",
        "summary_zh": "柳宗元以极简笔墨勾勒孤舟独钓的清绝意境。",
        "reading_card_json": [
            {"heading": "Poetic Form", "body": "Five-character quatrain (Wuyan Jueju) with entering-tone rhyme."},
            {"heading": "Core Theme", "body": "Stillness, solitude, and quiet resolve in exile."},
        ],
        "lines": [
            [_c("千", "千", "qiān", "ㄑㄧㄢ"), _c("山", "山", "shān", "ㄕㄢ"), _c("鸟", "鳥", "niǎo", "ㄋㄧㄠˇ"), _c("飞", "飛", "fēi", "ㄈㄟ"), _c("绝", "絕", "jué", "ㄐㄩㄝˊ")],
            [_c("万", "萬", "wàn", "ㄨㄢˋ"), _c("径", "徑", "jìng", "ㄐㄧㄥˋ"), _c("人", "人", "rén", "ㄖㄣˊ"), _c("踪", "蹤", "zōng", "ㄗㄨㄥ"), _c("灭", "滅", "miè", "ㄇㄧㄝˋ")],
            [_c("孤", "孤", "gū", "ㄍㄨ"), _c("舟", "舟", "zhōu", "ㄓㄡ"), _c("蓑", "蓑", "suō", "ㄙㄨㄛ"), _c("笠", "笠", "lì", "ㄌㄧˋ"), _c("翁", "翁", "wēng", "ㄨㄥ")],
            [_c("独", "獨", "dú", "ㄉㄨˊ"), _c("钓", "釣", "diào", "ㄉㄧㄠˋ"), _c("寒", "寒", "hán", "ㄏㄢˊ"), _c("江", "江", "jiāng", "ㄐㄧㄤ"), _c("雪", "雪", "xuě", "ㄒㄩㄝˇ")],
        ],
        "literal_translation_json": [
            {"zh": "千山鸟飞绝", "en": "Over a thousand mountains, all birds cease to fly."},
            {"zh": "万径人踪灭", "en": "Along ten thousand paths, every human footprint vanishes."},
            {"zh": "孤舟蓑笠翁", "en": "In a lone boat, an old man in straw cloak and bamboo hat."},
            {"zh": "独钓寒江雪", "en": "Alone he fishes the cold river snow."},
        ],
        "modern_translation_en": (
            "From a thousand hills the birds have vanished from the sky;\n"
            "on ten thousand paths all human tracks are gone.\n"
            "In a lone boat an old man wears his straw coat and hat,\n"
            "fishing alone amid the cold river snow."
        ),
        "cultural_story_json": {
            "en": "Written during Liu Zongyuan's exile in Yongzhou, River Snow reads like a monochrome ink wash painting. Notice the hidden acrostic of the first characters: 千 万 孤 独 (thousands, tens of thousands, alone, solitary)."
        },
        "faq_json": [
            {"q": "What is a 蓑笠?", "a": "蓑 (suō) is a woven rain-cape of straw or palm fiber, and 笠 (lì) is a wide conical bamboo hat worn by fishermen and farmers."},
        ],
        "academic_extension_json": {"phonology": "Entering-tone rhyme · 九屑 (jiǔ xiè).", "references": ["Quan Tangshi, fasc. 352."]},
    },
    {
        "channel": "poetry",
        "series_slug": "",
        "slug": "chun-xiao",
        "title_hans": "春晓",
        "title_hant": "春曉",
        "title_en": "Spring Dawn",
        "author_hans": "孟浩然",
        "author_hant": "孟浩然",
        "author_en": "Meng Haoran",
        "dynasty_hans": "唐",
        "dynasty_hant": "唐",
        "dynasty_en": "Tang",
        "summary_en": "Awakening to birdsong after spring rain, Meng Haoran wonders how many blossoms fell in the night.",
        "summary_zh": "孟浩然写春晨醒来听鸟思花，轻灵淡远。",
        "reading_card_json": [
            {"heading": "Poetic Form", "body": "Five-character quatrain (Wuyan Jueju) built entirely from sound imagery."},
            {"heading": "Core Theme", "body": "Spring morning awakening and gentle wonder at fallen petals."},
        ],
        "lines": [
            [_c("春", "春", "chūn", "ㄔㄨㄣ"), _c("眠", "眠", "mián", "ㄇㄧㄢˊ"), _c("不", "不", "bù", "ㄅㄨˋ"), _c("觉", "覺", "jué", "ㄐㄩㄝˊ"), _c("晓", "曉", "xiǎo", "ㄒㄧㄠˇ")],
            [_c("处", "處", "chù", "ㄔㄨˋ"), _c("处", "處", "chù", "ㄔㄨˋ"), _c("闻", "聞", "wén", "ㄨㄣˊ"), _c("啼", "啼", "tí", "ㄊㄧˊ"), _c("鸟", "鳥", "niǎo", "ㄋㄧㄠˇ")],
            [_c("夜", "夜", "yè", "ㄧㄝˋ"), _c("来", "來", "lái", "ㄌㄞˊ"), _c("风", "風", "fēng", "ㄈㄥ"), _c("雨", "雨", "yǔ", "ㄩˇ"), _c("声", "聲", "shēng", "ㄕㄥ")],
            [_c("花", "花", "huā", "ㄏㄨㄚ"), _c("落", "落", "luò", "ㄌㄨㄛˋ"), _c("知", "知", "zhī", "ㄓ"), _c("多", "多", "duō", "ㄉㄨㄛ"), _c("少", "少", "shǎo", "ㄕㄠˇ")],
        ],
        "literal_translation_json": [
            {"zh": "春眠不觉晓", "en": "In spring slumber I do not notice dawn arriving."},
            {"zh": "处处闻啼鸟", "en": "Everywhere I hear birds singing."},
            {"zh": "夜来风雨声", "en": "Through the night came sounds of wind and rain."},
            {"zh": "花落知多少", "en": "How many blossoms, I wonder, have fallen?"},
        ],
        "modern_translation_en": (
            "Lost in spring sleep, I missed the break of dawn;\n"
            "now birds are calling from every side.\n"
            "Last night I heard the rush of wind and rain—\n"
            "who knows how many petals fell?"
        ),
        "cultural_story_json": {
            "en": "Every detail in Spring Dawn arrives through hearing rather than sight: birdsong, wind, rain. The poet never even opens his window, yet the whole spring courtyard breathes vividly inside the verse."
        },
        "faq_json": [
            {"q": "What does 闻 mean in Classical Chinese?", "a": "Here 闻 (wén) means 'to hear', not the modern sense 'to smell'."},
        ],
        "academic_extension_json": {"phonology": "Ping Shui Rhyme · 十七筱 (shí qī xiǎo).", "references": ["Quan Tangshi, fasc. 160."]},
    },
    {
        "channel": "poetry",
        "series_slug": "",
        "slug": "deng-guan-que-lou",
        "title_hans": "登鹳雀楼",
        "title_hant": "登鸛雀樓",
        "title_en": "At Stork Tower",
        "author_hans": "王之涣",
        "author_hant": "王之渙",
        "author_en": "Wang Zhihuan",
        "dynasty_hans": "唐",
        "dynasty_hant": "唐",
        "dynasty_en": "Tang",
        "summary_en": "A sweeping vista of the setting sun and Yellow River paired with an enduring proverb on climbing higher.",
        "summary_zh": "王之涣登高望远，以壮阔山水寄寓进取胸襟。",
        "reading_card_json": [
            {"heading": "Poetic Form", "body": "Five-character quatrain (Wuyan Jueju) structured as two parallel couplets."},
            {"heading": "Core Theme", "body": "Perspective and perseverance: climb one story higher to see farther."},
        ],
        "lines": [
            [_c("白", "白", "bái", "ㄅㄞˊ"), _c("日", "日", "rì", "ㄖˋ"), _c("依", "依", "yī", "ㄧ"), _c("山", "山", "shān", "ㄕㄢ"), _c("尽", "盡", "jìn", "ㄐㄧㄣˋ")],
            [_c("黄", "黃", "huáng", "ㄏㄨㄤˊ"), _c("河", "河", "hé", "ㄏㄜˊ"), _c("入", "入", "rù", "ㄖㄨˋ"), _c("海", "海", "hǎi", "ㄏㄞˇ"), _c("流", "流", "liú", "ㄌㄧㄡˊ")],
            [_c("欲", "欲", "yù", "ㄩˋ"), _c("穷", "窮", "qióng", "ㄑㄩㄥˊ"), _c("千", "千", "qiān", "ㄑㄧㄢ"), _c("里", "里", "lǐ", "ㄌㄧˇ"), _c("目", "目", "mù", "ㄇㄨˋ")],
            [_c("更", "更", "gèng", "ㄍㄥˋ", "variant", "Read gèng ('even further / higher') here, not gēng ('to change')."), _c("上", "上", "shàng", "ㄕㄤˋ"), _c("一", "一", "yī", "ㄧ"), _c("层", "層", "céng", "ㄘㄥˊ"), _c("楼", "樓", "lóu", "ㄌㄡˊ")],
        ],
        "literal_translation_json": [
            {"zh": "白日依山尽", "en": "The bright sun sinks behind the mountains."},
            {"zh": "黄河入海流", "en": "The Yellow River flows onward to the sea."},
            {"zh": "欲穷千里目", "en": "If you wish to exhaust a thousand-mile view,"},
            {"zh": "更上一层楼", "en": "climb yet one story higher."},
        ],
        "modern_translation_en": (
            "The bright sun sinks along the mountain ridge,\n"
            "the Yellow River sweeps into the sea.\n"
            "To take in a horizon of a thousand miles,\n"
            "climb up one story more."
        ),
        "cultural_story_json": {
            "en": "Structurally, all four lines form crisp parallel couplets. The final line—'climb one story higher'—entered everyday Chinese as an idiom for continuous self-improvement and broader vision."
        },
        "faq_json": [
            {"q": "What does 穷 mean in 欲穷千里目?", "a": "In Classical Chinese, 穷 (qióng) here means 'to reach the utmost limit' or 'to take in completely', rather than 'poor'."},
        ],
        "academic_extension_json": {"phonology": "Ping Shui Rhyme · 十一尤 (shí yī yóu).", "references": ["Quan Tangshi, fasc. 253."]},
    },
    {
        "channel": "mengxue",
        "series_slug": "san-zi-jing",
        "slug": "ren-zhi-chu",
        "title_hans": "人之初",
        "title_hant": "人之初",
        "title_en": "At the Beginning of Life",
        "author_hans": "王应麟",
        "author_hant": "王應麟",
        "author_en": "Wang Yinglin",
        "dynasty_hans": "宋",
        "dynasty_hant": "宋",
        "dynasty_en": "Song",
        "summary_en": "The opening lines of the Three-Character Classic introducing innate goodness, habit, and dedicated learning.",
        "summary_zh": "《三字经》开篇四句，阐述性善、习染与专心向学之道。",
        "reading_card_json": [
            {"heading": "Primer Format", "body": "Trimeter rhyme (San Zi Jing), chanted in crisp three-character beats."},
            {"heading": "Core Theme", "body": "Innate goodness, shaping through habit, and steady focus."},
        ],
        "lines": [
            [_c("人", "人", "rén", "ㄖㄣˊ"), _c("之", "之", "zhī", "ㄓ"), _c("初", "初", "chū", "ㄔㄨ"), _c("性", "性", "xìng", "ㄒㄧㄥˋ"), _c("本", "本", "běn", "ㄅㄣˇ"), _c("善", "善", "shàn", "ㄕㄢˋ")],
            [_c("性", "性", "xìng", "ㄒㄧㄥˋ"), _c("相", "相", "xiāng", "ㄒㄧㄤ"), _c("近", "近", "jìn", "ㄐㄧㄣˋ"), _c("习", "習", "xí", "ㄒㄧˊ"), _c("相", "相", "xiāng", "ㄒㄧㄤ"), _c("远", "遠", "yuǎn", "ㄩㄢˇ")],
            [_c("苟", "苟", "gǒu", "ㄍㄡˇ"), _c("不", "不", "bù", "ㄅㄨˋ"), _c("教", "教", "jiào", "ㄐㄧㄠˋ"), _c("性", "性", "xìng", "ㄒㄧㄥˋ"), _c("乃", "乃", "nǎi", "ㄋㄞˇ"), _c("迁", "遷", "qiān", "ㄑㄧㄢ")],
            [_c("教", "教", "jiào", "ㄐㄧㄠˋ"), _c("之", "之", "zhī", "ㄓ"), _c("道", "道", "dào", "ㄉㄠˋ"), _c("贵", "貴", "guì", "ㄍㄨㄟˋ"), _c("以", "以", "yǐ", "ㄧˇ"), _c("专", "專", "zhuān", "ㄓㄨㄢ")],
        ],
        "literal_translation_json": [
            {"zh": "人之初，性本善", "en": "At life's beginning, human nature is fundamentally good."},
            {"zh": "性相近，习相远", "en": "By nature people are alike; by habit they grow far apart."},
            {"zh": "苟不教，性乃迁", "en": "If left untaught, that nature drifts away."},
            {"zh": "教之道，贵以专", "en": "The way of teaching prizes steady focus."},
        ],
        "modern_translation_en": (
            "People at birth are naturally good;\n"
            "their natures start close, yet habits pull them far apart.\n"
            "If they are not guided, good nature shifts;\n"
            "what matters most in learning is quiet, single-minded focus."
        ),
        "cultural_story_json": {
            "en": "Compiled in the thirteenth century for young learners, the San Zi Jing pairs three-character rhythms with foundational Confucian ethics. These opening couplets draw directly on Mencius and the Analects."
        },
        "cultural_note_json": {
            "en": "Historically used in Song–Qing clan schools as a memorization primer; presented here as cultural heritage alongside modern historical context.",
            "zh": "《三字经》为宋代流传至今的传统蒙学读物，此处作为文化与语言遗产提供双语注释与现代导读。",
        },
        "faq_json": [
            {"q": "Why three characters per phrase?", "a": "Short three-character beats make chanting easy for beginners and create memorable rhythmic pauses between paired ideas."},
        ],
        "academic_extension_json": {"phonology": "Trimeter couplet rhyme.", "references": ["San Zi Jing (attr. Wang Yinglin, Song dynasty)."]},
    },
    {
        "channel": "mengxue",
        "series_slug": "san-zi-jing",
        "slug": "xi-meng-mu",
        "title_hans": "昔孟母",
        "title_hant": "昔孟母",
        "title_en": "Mencius's Mother",
        "author_hans": "王应麟",
        "author_hant": "王應麟",
        "author_en": "Wang Yinglin",
        "dynasty_hans": "宋",
        "dynasty_hant": "宋",
        "dynasty_en": "Song",
        "summary_en": "Two classic stories of family mentorship: Mencius's mother moving near a school, and Dou Yanshan educating his five sons.",
        "summary_zh": "以孟母三迁与窦燕山教子的典故说明环境与家教的重要性。",
        "reading_card_json": [
            {"heading": "Primer Format", "body": "Trimeter rhyme (San Zi Jing) pairing two historical anecdotes."},
            {"heading": "Core Theme", "body": "Learning environment and sustained household mentorship."},
        ],
        "lines": [
            [_c("昔", "昔", "xī", "ㄒㄧ"), _c("孟", "孟", "mèng", "ㄇㄥˋ"), _c("母", "母", "mǔ", "ㄇㄨˇ"), _c("择", "擇", "zé", "ㄗㄜˊ"), _c("邻", "鄰", "lín", "ㄌㄧㄣˊ"), _c("处", "處", "chù", "ㄔㄨˋ")],
            [_c("子", "子", "zǐ", "ㄗˇ"), _c("不", "不", "bù", "ㄅㄨˋ"), _c("学", "學", "xué", "ㄒㄩㄝˊ"), _c("断", "斷", "duàn", "ㄉㄨㄢˋ"), _c("机", "機", "jī", "ㄐㄧ"), _c("杼", "杼", "zhù", "ㄓㄨˋ", "loan", "zhù refers to the shuttle of a weaving loom; severing the threads dramatized the cost of quitting halfway.")],
            [_c("窦", "竇", "dòu", "ㄉㄡˋ"), _c("燕", "燕", "yān", "ㄧㄢ"), _c("山", "山", "shān", "ㄕㄢ"), _c("有", "有", "yǒu", "ㄧㄡˇ"), _c("义", "義", "yì", "ㄧˋ"), _c("方", "方", "fāng", "ㄈㄤ")],
            [_c("教", "教", "jiào", "ㄐㄧㄠˋ"), _c("五", "五", "wǔ", "ㄨˇ"), _c("子", "子", "zǐ", "ㄗˇ"), _c("名", "名", "míng", "ㄇㄧㄥˊ"), _c("俱", "俱", "jù", "ㄐㄩˋ"), _c("扬", "揚", "yáng", "ㄧㄤˊ")],
        ],
        "literal_translation_json": [
            {"zh": "昔孟母，择邻处", "en": "Long ago, Mencius's mother chose her neighborhood with care."},
            {"zh": "子不学，断机杼", "en": "When her son neglected study, she cut the loom's shuttle threads."},
            {"zh": "窦燕山，有义方", "en": "Dou Yanshan upheld righteous methods of guidance."},
            {"zh": "教五子，名俱扬", "en": "Teaching his five sons, all five gained renown."},
        ],
        "modern_translation_en": (
            "Long ago the mother of Mencius moved three times to find good neighbors.\n"
            "When her son neglected his studies, she cut the threads on her loom.\n"
            "And Dou Yanshan guided his household with steady principle,\n"
            "raising five sons whose names were all honored."
        ),
        "cultural_story_json": {
            "en": "Together these four lines condense two famous anecdotes into twelve brisk syllables each. Cutting the woven cloth showed young Mencius that unfinished learning—like a severed web—cannot be patched later."
        },
        "cultural_note_json": {
            "en": "These anecdotes reflect traditional East Asian emphasis on learning environments and steady household encouragement.",
            "zh": "孟母三迁与断机教子典故载于《列女传》，强调学习环境与持之以恒的治学态度。",
        },
        "faq_json": [
            {"q": "How is 燕 pronounced in 窦燕山?", "a": "In the place name Yanshan (燕山), 燕 is read yān (first tone), not yàn."},
        ],
        "academic_extension_json": {"phonology": "Note 燕 read yān (first tone) in 窦燕山.", "references": ["Biographies of Exemplary Women (Lienü Zhuan); San Zi Jing."]},
    },
]

_SEED_HANZI = [
    ("道", "道", "dào", "ㄉㄠˋ", True, ""),
    ("和", "和", "hé", "ㄏㄜˊ", True, ""),
    ("心", "心", "xīn", "ㄒㄧㄣ", True, ""),
    ("月", "月", "yuè", "ㄩㄝˋ", True, ""),
    ("乐", "樂", "lè", "ㄌㄜˋ", False, "Stroke data intentionally omitted for fallback test."),
]


def _ensure_work_pdfs(work: ReadingWork) -> None:
    for variant in ("hans-letter", "hans-a4", "hant-letter", "hant-a4"):
        rel = f"admin_staging/{work.id}/{variant}.pdf"
        abs_p = resolve_private_path(rel)
        render_work_pdf(work, abs_p, variant=variant, sample_pack_footer=False)
        setattr(work, f"pdf_{variant.replace('-', '_')}_path", rel)
    work.save()


def _has_real_audio(work: ReadingWork) -> bool:
    return bool(work.audio_normal_path and work.audio_slow_path)


class Command(BaseCommand):
    help = "Seed curated MOYUN dataset with full classical texts, real readable PDFs, and FR-ACCEPT fixtures."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset-audio",
            action="store_true",
            help="Overwrite existing audio paths and timing metadata.",
        )

    def handle(self, *args, **options):
        reset_audio = options.get("reset_audio", False)
        tenant = get_moyun_tenant()
        now = timezone.now()

        seeded_works = {}
        for spec in _SEED_WORKS:
            existing = ReadingWork.objects.filter(
                tenant=tenant, channel=spec["channel"], slug=spec["slug"]
            ).first()
            keep_audio = existing is not None and _has_real_audio(existing) and not reset_audio
            lines_payload = (
                existing.lines_json
                if keep_audio and existing.lines_json
                else _build_lines_with_default_timing(spec["lines"])
            )
            defaults = {
                "series_slug": spec["series_slug"],
                "tradition": spec.get("tradition", "mengxue" if spec["channel"] == "mengxue" else "tang_shi"),
                "literary_form": spec.get("literary_form", "primer" if spec["channel"] == "mengxue" else ("jueju_7" if spec["slug"] == "shan-xing" else "jueju_5")),
                "theme_tags_json": spec.get("theme_tags_json", []),
                "difficulty_tier": spec.get("difficulty_tier", 1),
                "sort_order": spec.get("sort_order", 100),
                "source_edition": spec.get("source_edition", "San Zi Jing (Song Dynasty standard primer)" if spec["channel"] == "mengxue" else "Quan Tangshi (Zhonghua Book Company)"),
                "provenance_json": spec.get("provenance_json", {"source": "public_domain", "verified": True}),
                "title_hans": spec["title_hans"],
                "title_hant": spec["title_hant"],
                "title_en": spec["title_en"],
                "author_hans": spec["author_hans"],
                "author_hant": spec["author_hant"],
                "author_en": spec["author_en"],
                "dynasty_hans": spec["dynasty_hans"],
                "dynasty_hant": spec["dynasty_hant"],
                "dynasty_en": spec["dynasty_en"],
                "summary_en": spec["summary_en"],
                "summary_zh": spec["summary_zh"],
                "reading_card_json": spec["reading_card_json"],
                "lines_json": lines_payload,
                "literal_translation_json": spec["literal_translation_json"],
                "modern_translation_en": spec["modern_translation_en"],
                "cultural_story_json": spec["cultural_story_json"],
                "cultural_note_json": spec.get("cultural_note_json", {}),
                "faq_json": spec["faq_json"],
                "academic_extension_json": spec["academic_extension_json"],
                "status": CONTENT_STATUS_PUBLISHED,
                "published_at": now,
            }
            if reset_audio:
                defaults["audio_normal_path"] = ""
                defaults["audio_slow_path"] = ""
            work, _ = ReadingWork.objects.update_or_create(
                tenant=tenant,
                channel=spec["channel"],
                slug=spec["slug"],
                defaults=defaults,
            )
            _ensure_work_pdfs(work)
            promote_work_media_to_public(work)
            seeded_works[spec["slug"]] = work

        hanzi_objs = {}
        for hans, hant, py, zy, stroke_ok, note in _SEED_HANZI:
            cp = f"{ord(hans):x}"
            h, _ = HanziEntry.objects.update_or_create(
                tenant=tenant,
                codepoint_hex=cp,
                defaults={
                    "char_hans": hans,
                    "char_hant": hant,
                    "primary_pinyin": py,
                    "primary_zhuyin": zy,
                    "ancient_modern_meanings_json": {
                        "ancient": f"Classical sense of {hans}.",
                        "modern": f"Modern sense of {hans}.",
                    },
                    "components_json": {"parts": [hans], "fallback_note": "Curated entry."},
                    "stroke_available": stroke_ok,
                    "stroke_note": note,
                    "etymology_json": {"verified": True, "note": "Verified baseline."},
                    "summary_en": f"Character study for {hans}.",
                    "status": CONTENT_STATUS_PUBLISHED,
                    "published_at": now,
                },
            )
            hanzi_objs[hans] = h
            ZhuyinLexiconEntry.objects.update_or_create(
                tenant=tenant,
                char=hans,
                defaults={
                    "primary_zhuyin": zy,
                    "readings_json": [zy],
                    "source_tag": "hanzi_entry",
                    "lexicon_version": "v1-seed",
                    "is_verified": True,
                },
            )

        # Link related works / hanzi
        shan_xing = seeded_works["shan-xing"]
        jing_ye_si = seeded_works["jing-ye-si"]
        jiang_xue = seeded_works["jiang-xue"]
        ren_zhi_chu = seeded_works["ren-zhi-chu"]
        shan_xing.related_works.set([jing_ye_si, jiang_xue])
        jing_ye_si.related_works.set([shan_xing, jiang_xue])
        jing_ye_si.related_hanzi.set([hanzi_objs["月"], hanzi_objs["心"]])
        ren_zhi_chu.related_hanzi.set([hanzi_objs["道"], hanzi_objs["和"]])

        # Daily Poem Cards: past, today (matches linked_work shan-xing), future published, future draft
        today = now.date()
        cards = [
            (
                -3,
                "江雪",
                "江雪",
                "River Snow",
                "唐",
                "唐",
                "Tang",
                "柳宗元",
                "柳宗元",
                "Liu Zongyuan",
                ["千山鸟飞绝", "万径人踪灭", "孤舟蓑笠翁", "独钓寒江雪"],
                ["千山鳥飛絕", "萬徑人蹤滅", "孤舟蓑笠翁", "獨釣寒江雪"],
                "Four crisp lines distilled to winter silence and solitude.",
                jiang_xue,
                CONTENT_STATUS_PUBLISHED,
            ),
            (
                0,
                "山行",
                "山行",
                "Mountain Journey",
                "唐",
                "唐",
                "Tang",
                "杜牧",
                "杜牧",
                "Du Mu",
                ["远上寒山石径斜", "白云生处有人家", "停车坐爱枫林晚", "霜叶红于二月花"],
                ["遠上寒山石徑斜", "白雲生處有人家", "停車坐愛楓林晚", "霜葉紅於二月花"],
                "Du Mu stops his carriage at dusk to admire frosted maple leaves brighter than spring blossoms.",
                shan_xing,
                CONTENT_STATUS_PUBLISHED,
            ),
            (
                5,
                "春晓",
                "春曉",
                "Spring Dawn",
                "唐",
                "唐",
                "Tang",
                "孟浩然",
                "孟浩然",
                "Meng Haoran",
                ["春眠不觉晓", "处处闻啼鸟", "夜来风雨声", "花落知多少"],
                ["春眠不覺曉", "處處聞啼鳥", "夜來風雨聲", "花落知多少"],
                "Spring arrives through birdsong and last night's rain.",
                seeded_works["chun-xiao"],
                CONTENT_STATUS_PUBLISHED,
            ),
            (
                7,
                "未来草稿",
                "未來草稿",
                "Future Draft",
                "唐",
                "唐",
                "Tang",
                "杜牧",
                "杜牧",
                "Du Mu",
                ["千山鸟飞绝"],
                ["千山鳥飛絕"],
                "Draft fixture intentionally held off the homepage.",
                None,
                CONTENT_STATUS_DRAFT,
            ),
        ]
        for (
            offset, t_s, t_t, t_en, d_s, d_t, d_en, a_s, a_t, a_en, l_s, l_t, note_en, linked, status
        ) in cards:
            DailyPoemCard.objects.update_or_create(
                tenant=tenant,
                display_date=today + timedelta(days=offset),
                defaults={
                    "poem_title_hans": t_s,
                    "poem_title_hant": t_t,
                    "poem_title_en": t_en,
                    "dynasty_hans": d_s,
                    "dynasty_hant": d_t,
                    "dynasty_en": d_en,
                    "author_hans": a_s,
                    "author_hant": a_t,
                    "author_en": a_en,
                    "lines_hans": l_s,
                    "lines_hant": l_t,
                    "micro_note_en": note_en,
                    "linked_work": linked,
                    "status": status,
                },
            )

        for slug, title_en in [
            ("reading-guide", "How to Read Classical Verse"),
            ("worksheet-printing", "Printing Worksheets Correctly"),
            ("data-privacy", "Your Data and Privacy Rights"),
        ]:
            GuideArticle.objects.update_or_create(
                tenant=tenant,
                slug=slug,
                defaults={
                    "title_en": title_en,
                    "title_zh": title_en,
                    "summary_en": f"Guide: {title_en}.",
                    "body_markdown": f"# {title_en}\n\nClear instructions for readers.",
                    "status": CONTENT_STATUS_PUBLISHED,
                    "published_at": now,
                },
            )

        PresetWordlist.objects.update_or_create(
            tenant=tenant,
            code="unit-basic-1",
            defaults={
                "textbook_name": "MOYUN Core",
                "volume_name": "Vol 1",
                "unit_name": "Unit 1",
                "scope_label": "5 chars",
                "characters_text": "道和心月乐",
                "unique_char_count": 5,
                "is_available": True,
                "sort_order": 1,
            },
        )
        PresetWordlist.objects.update_or_create(
            tenant=tenant,
            code="unit-large-540",
            defaults={
                "textbook_name": "MOYUN Core",
                "volume_name": "Vol 2",
                "unit_name": "Large 540",
                "scope_label": "540 chars (split test)",
                "characters_text": _LARGE_UNIT_CHARS,
                "unique_char_count": 540,
                "is_available": True,
                "sort_order": 2,
            },
        )
        PresetWordlist.objects.update_or_create(
            tenant=tenant,
            code="unit-disabled",
            defaults={
                "textbook_name": "MOYUN Core",
                "volume_name": "Vol 3",
                "unit_name": "Pending Review",
                "scope_label": "Unavailable",
                "characters_text": "天地玄黄",
                "unique_char_count": 4,
                "is_available": False,
                "unavailable_reason": "Stroke order review is in progress.",
                "sort_order": 3,
            },
        )
        self.stdout.write(self.style.SUCCESS("Seeded MOYUN full classical dataset with real readable PDFs."))
