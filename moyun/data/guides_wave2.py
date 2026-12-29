"""Rich bilingual (English-primary with Chinese terms) Markdown guides for MOYUN Wave 2."""

from __future__ import annotations

GUIDES_WAVE2 = [
    {
        "slug": "reading-guide",
        "title_en": "How to Read Classical Verse",
        "title_zh": "古典诗词与蒙学精读指南",
        "summary_en": "A calm four-step workflow for Tang poetry, Song Ci, and San Zi Jing: listen twice, align annotations, compare translations, and recite from memory.",
        "related_slugs": ["pinyin-and-tones-guide", "mengxue-family-reading-guide", "worksheet-printing"],
        "body_markdown": """# How to Read Classical Verse

Classical Chinese poetry and primers look compact on the page—often twenty to forty characters total—yet every syllable carries rhythm, imagery, and centuries of resonance. MOYUN's reading workspace is designed so beginners and heritage families can move comfortably from listening to understanding without clutter or guesswork.

## The Four-Step Close-Reading Loop

1. **Listen twice before translating.** Press **Play** on Normal speed to hear the natural cadence of the whole piece, then switch to **Slow** speed and follow the highlighted character cursor line by line.
2. **Toggle Script & Annotations intentionally.** Start with `Pinyin` or `Zhuyin` (`注音`) enabled while learning unfamiliar words, and switch between Simplified (`简`) and Traditional (`繁`) depending on your household or classroom script.
3. **Compare Literal and Modern readings.** Open the **Literal** layer to see how classical syntax compresses verbs and drops pronouns; then read the **Modern English** translation (and the plain Chinese paraphrase on *San Zi Jing* pages) to hear the emotional arc as a whole.
4. **Test recall with Recite mode.** Click **Recite** to mask the characters partially or fully, clap or tap the beat gently, and reveal only the characters that pause you.

## Understanding the Three Core Forms

| Form | Typical Structure | Where to Pause (Cadence) | Listening Focus |
| :--- | :--- | :--- | :--- |
| **Tang Quatrain (绝句 / juéjù)** | 4 lines × 5 or 7 chars | `2 / 3` (five-char) or `2 / 2 / 3` (seven-char) | Crisp imagery shift in line 3 (*zhuǎn*, 转) |
| **Song Ci (宋词 / Sòng cí)** | Two stanzas (*shàngquè / xiàquè*) | Irregular musical phrasing set by the *cipai* (词牌) | Emotional turn across the stanza break |
| **San Zi Jing (三字经)** | Paired 3-character beats | `3 · 3` steady pulse | End rhymes and classical helper words (*zhī, nǎi, gǒu*) |

## Reading Classical Helper Words (虚词)

Many learners stumble on single characters whose classical roles differ from everyday Mandarin. Click any highlighted badge directly in the reader to open its side panel:

- **之 (zhī)**: often serves like modern **的** ("of"), as in 人之初 (*at the start of life*).
- **苟 (gǒu)**: in primers like 苟不教, means **"if"** rather than "careless".
- **乃 (nǎi)**: signals consequence — **"then, consequently"**.
- **长 (zhǎng)** and **弟 (tì)**: classical context shifts both pronunciation and meaning; MOYUN's audio pronunciation overrides lock the historical reading so your ear learns it accurately the first time.

## Building a Sustainable Weekly Habit

Rather than skimming ten poems in one sitting, linger with **one work for three to five days**:

- **Day 1:** Listen three times, read the **Cultural Story** or **Companion Guide**, and click 3–5 unfamiliar characters to inspect their radicals and stroke order.
- **Day 2:** Read aloud with **Slow** speed and trace those same characters in the embedded stroke canvas or export them to the [Worksheet Studio](/tools/worksheet-studio/).
- **Day 3:** Switch annotations **Off**, try **Recite** mode once, and listen to the bilingual **Audio Commentary** chapter for historical context.

> Start small and stay unhurried—as *San Zi Jing* reminds us, **教之道，贵以专** (*the art of learning prizes steady, undivided focus*).

Next steps: explore our [Poetry Archive](/poetry/), begin with [San Zi Jing](/mengxue/san-zi-jing/), or review tone foundations in the [Pinyin, Zhuyin & Four Tones Guide](/guides/pinyin-and-tones-guide/).
""",
    },
    {
        "slug": "worksheet-printing",
        "title_en": "Printing Worksheets Correctly",
        "title_zh": "字帖与讲义打印指南",
        "summary_en": "Print crisp vector Hanzi copybooks and companion handouts at true 100% scale on US Letter or A4 paper without clipped margins or fuzzy strokes.",
        "related_slugs": ["reading-guide", "mengxue-family-reading-guide", "data-privacy"],
        "body_markdown": """# Printing Worksheets Correctly

MOYUN builds every copybook and downloadable handout as **true vector PDFs** directly inside your browser (or via our server PDF engine for curated works). A couple of quick printer settings guarantee sharp stroke outlines, square practice grids, and balanced margins every single time.

## Quick Pre-Print Checklist

- **Match the paper size to your printer tray.** Choose **US Letter (8.5 × 11 in)** in North America, or **A4 (210 × 297 mm)** in Europe, Asia, and Australia.
- **Set Scale to `100%` (Actual Size).** Disable *"Fit to Page"* or *"Shrink to Printable Area"*. Scaling shrinks every 14 mm or 16 mm box unpredictably and can warp stroke proportions for young writers.
- **Keep orientation set to Portrait.** All MOYUN grid templates and reading handouts are calibrated for vertical reading lines.
- **Choose Grayscale / Eco-Black for daily drills.** Faint tracing guides print cleanly in standard black-and-white toner without wasting color ink on guide lines.

## Choosing the Right Grid Style

| Grid Type | Visual Guides | Best Stage | Why It Helps |
| :--- | :--- | :--- | :--- |
| **Mi Zi Ge (米字格)** | Outer border + vertical, horizontal & diagonal axes | Ages 5–8 & first-time adult learners | Diagonal lines anchor angled strokes (`丿`, `㇏`) and exact center balance |
| **Tian Zi Ge (田字格)** | Outer border + horizontal & vertical center cross | Daily HSK & elementary practice | Supports clean left-right and top-bottom proportions without visual clutter |
| **Hui Gong Ge (回宫格)** | Outer square + inner centering rectangle | Intermediate structure refinement | Trains writers to keep radicals tucked cleanly inside the core frame |
| **Blank Grid (方格)** | Clean square frame only | Confident review & dictation | Simulates real lined notebooks and exam composition paper |

## Simplified, Traditional, and Multi-Volume Export

Every reading page ships **four ready-to-print variants**: `Simplified · Letter`, `Simplified · A4`, `Traditional · Letter`, and `Traditional · A4`. You do not need an account to download any of them.

Inside the [Worksheet Studio](/tools/worksheet-studio/), you can also paste your own vocabulary list or load a course wordlist:

- **Automatic 500-character safeguard:** Very large lists (over 500 unique characters) split cleanly into numbered volumes so browser memory stays smooth and print stacks stay manageable.
- **Stroke-order fallback notice:** If a rare variant glyph lacks vector stroke-order data, MOYUN flags it before export so you never discover a blank box after printing.
- **Re-edit saved parameters:** Signed-in readers can archive exported records under [Account → Worksheets](/account/worksheets/) and reopen the exact same layout later.

## Troubleshooting Common Print Issues

- **Cropped bottom footer or tight outer edge:** Verify your PDF viewer matches the file size (A4 file on A4 paper, not Letter). In macOS Preview or Chrome Print Dialog, turn off extra browser *"Headers and footers"*.
- **Pale tracing strokes barely visible:** Some draft-mode printer drivers lighten 10–15% gray fills. Switch print quality from *Draft* to *Standard* or bump the studio's guide opacity one step darker.
- **Duplex printing bleed-through:** Standard 70–80 gsm copy paper shows faint ink from heavy fountain pens. Print **single-sided** for brush/marker practice, or use 90–100 gsm paper for double-sided binders.

Ready to test your setup? Open the [Worksheet Studio](/tools/worksheet-studio/) and print a single practice sheet at `100%` scale.
""",
    },
    {
        "slug": "data-privacy",
        "title_en": "Your Data and Privacy Rights",
        "title_zh": "数据隐私与账户权利说明",
        "summary_en": "MOYUN is free, ad-free, and guest-first. Learn what stays only in your browser, what syncs when signed in, how ZIP data export works, and how account deletion protects you.",
        "related_slugs": ["reading-guide", "worksheet-printing"],
        "body_markdown": """# Your Data and Privacy Rights

MOYUN is built on a simple principle: **quiet reading without ads, tracking pixels, or paywalls.** You can browse every poem, *San Zi Jing* primer, character monograph, course lesson, and practice worksheet without registering an account.

## Guest Mode vs. Signed-In Sync

| Feature | Guest (No Account) | Signed-In Member |
| :--- | :--- | :--- |
| Reading poems, primers, guides & courses | Full access | Full access |
| Dual-speed MiniMax audio & commentary | Full access | Full access |
| Vector PDF generation & downloads | Full access | Full access |
| Script & annotation preferences | Stored in local browser only | Synced to your MOYUN profile |
| Course & reading progress / quiz scores | Stored in `localStorage` on this device | Merged & synced across devices |
| Saved worksheet records & PDFs | Download directly (not uploaded) | Optionally archived in private storage |

We do **not** run third-party advertising networks, behavioral analytics scripts, or cross-site tracking cookies.

## What We Store When You Sign In

When you register or sign in, we store only what is required to deliver cross-device continuity:

- **Account identity:** your verified email address and random internal member key (never exposed publicly).
- **Preferences:** default script (`hans` or `hant`) and annotation mode (`pinyin`, `zhuyin`, or `off`).
- **Study progress:** completed course lessons, quiz mastery scores, marked readings, *San Zi Jing* companion quiz records, and practiced character counts.
- **Archived worksheets (optional):** only worksheets you explicitly choose to save/upload after downloading.

## One-Click Portable Data Export (ZIP)

From your [Privacy Request page](/privacy-request/), you can generate a downloadable ZIP archive containing all data tied to your account. Each archive includes:

- **`data.json`** — structured export metadata, account email, display preferences, worksheet record metadata, and manifest paths (strictly scoped to core account fields).
- **`course_progress.json`** — every lesson completion, attempt count, and best quiz score.
- **`study_activity.json`** — your cross-channel reading checkmarks, *San Zi Jing* companion quiz scores, and practiced character logs.
- **`worksheets/`** — every PDF file you explicitly archived in private storage.

Export download links expire automatically after their stated validity window and are protected by authenticated access checks.

## Account Deletion & 24-Hour Grace Period

If you ever decide to close your account, MOYUN uses a deliberate, prefetch-safe confirmation flow:

1. Request deletion from [Privacy Request](/privacy-request/). We email a single-use confirmation link.
2. Opening the email link **never** deletes your account automatically—only clicking the explicit **Confirm Deletion** button (`POST`) activates the grace period.
3. During the **24-hour grace period**, active exports and new uploads pause immediately, and you may **cancel deletion** at any time from your account page.
4. Once the grace window closes, your profile, preferences, progress records, study activity, and private worksheet files are isolated and permanently erased in an atomic cleanup job.

Need assistance? Review [Help](/help/) or contact our support address listed on the [Contact](/contact/) page.
""",
    },
    {
        "slug": "pinyin-and-tones-guide",
        "title_en": "Mastering Pinyin, Zhuyin & Four Tones",
        "title_zh": "拼音、注音与四声入门指南",
        "summary_en": "A practical side-by-side reference for Hanyu Pinyin, Bopomofo (Zhuyin), Mandarin's four tone contours, and the sandhi rules that appear in every poem and primer.",
        "related_slugs": ["reading-guide", "mengxue-family-reading-guide", "worksheet-printing"],
        "body_markdown": """# Mastering Pinyin, Zhuyin & Four Tones

Every Mandarin syllable blends an **initial** (*shēngmǔ*), a **final** (*yùnmǔ*), and a **tone** (*shēngdiào*). MOYUN lets you switch seamlessly between **Hanyu Pinyin** (Latin alphabet) and **Zhuyin Fuhao / Bopomofo** (`注音符号`) across poems, *San Zi Jing*, character files, and courses—so learners can read in whichever system feels most natural.

## The Four Tones + Neutral Tone

| Tone | Mark | Pitch Contour (1 low – 5 high) | Example | Feel / Tip |
| :--- | :---: | :---: | :--- | :--- |
| **1st Tone (阴平)** | `ā` | `55` high & level | **山** (*shān*, mountain) | Hold steady like a clear humming note |
| **2nd Tone (阳平)** | `á` | `35` rising | **学** (*xué*, study) | Smooth upward glide, like asking *"huh?"* |
| **3rd Tone (上声)** | `ǎ` | `214` low dip (often `21` in speech) | **礼** (*lǐ*, courtesy) | Stay low and relaxed before another syllable |
| **4th Tone (去声)** | `à` | `51` sharp fall | **义** (*yì*, righteousness) | Crisp, decisive drop—never shout |
| **Neutral (轻声)** | `a` | Light & short | **的** (*de*) | Unstressed tap echoing the previous tone |

## Comparing Pinyin & Zhuyin (Bopomofo)

Why do many heritage learners try both? **Pinyin** is faster to type and widely used in Mainland curricula and HSK textbooks; **Zhuyin** uses dedicated phonetic symbols (`ㄅㄆㄇㄈ`) that prevent English letter-sound interference—especially for tricky pairs like `j/q/x` (`ㄐ/ㄑ/ㄒ`) and `zh/ch/sh` (`ㄓ/ㄔ/ㄕ`).

| Sound | Pinyin | Zhuyin | Sound Tip |
| :--- | :---: | :---: | :--- |
| Retroflex *zh* | `zhī` (**知**) | `ㄓ` | Curl tongue tip slightly behind upper ridge |
| Palatal *q* | `qì` (**器**) | `ㄑㄧˋ` | Smile wide; keep tongue tip behind lower teeth |
| Rounded *ü* | `yù` (**玉**) | `ㄩˋ` | Say *"ee"* while rounding lips for *"oo"* |
| Diphthong *uo* | `guò` (**过**) | `ㄍㄨㄛˋ` | Quick rounded *u* gliding smoothly into *o* |

## Essential Tone Sandhi Rules (变调)

Spoken Mandarin softens a few tone combinations automatically so lines flow naturally:

- **Third + Third → Second + Third:** When two 3rd-tone syllables meet, the first glides up like a 2nd tone—for example, **你好** (*nǐ hǎo*) sounds like *ní hǎo*.
- **一 (yī):** Pronounced **yì** before a 4th tone (一定), **yí** before a 1st/2nd/3rd tone (一般), and **yī** when counting in sequence (一而十).
- **不 (bù):** Pronounced **bú** before another 4th tone—so **不是** sounds like *bú shì*, while **不知义** stays *bù zhī yì*.

## Practice With Real Audio

Use our interactive [Pinyin & Tone Lab](/courses/pinyin/) to hear every initial, final, and minimal tone pair, then return to [San Zi Jing](/mengxue/san-zi-jing/) or [Poetry](/poetry/) and toggle between **Normal** and **Slow** playback while following the ruby annotations.
""",
    },
    {
        "slug": "mengxue-family-reading-guide",
        "title_en": "Family Co-Reading with San Zi Jing",
        "title_zh": "《三字经》亲子共读与伴学方法",
        "summary_en": "Turn three-character classical lines into a relaxed 10-minute parent-child ritual using beat clapping, allusion stories, quick quizzes, and printable handouts.",
        "related_slugs": ["reading-guide", "pinyin-and-tones-guide", "worksheet-printing"],
        "body_markdown": """# Family Co-Reading with San Zi Jing

Composed during the Southern Song dynasty, ***San Zi Jing* (《三字经》, the Three Character Classic)** was designed specifically for young ears. Every line divides cleanly into **two crisp three-character beats**, turning moral reflection, history, and everyday numbers into a chant children actually enjoy repeating.

## The 10-Minute Evening Ritual

You do not need a formal lesson plan or long sitting. Try this calm three-part rhythm with one passage at a time:

| Step | Time | What to Do Together | MOYUN Tool |
| :--- | :---: | :--- | :--- |
| **1. Clap & Listen** | 2 min | Tap softly on syllables 1–2–3, pause half a beat, tap 4–5–6. Play **Slow** then **Normal** audio. | Dual-Speed Audio Bar |
| **2. Story & Talk** | 5 min | Read the plain Chinese paraphrase and English allusion story together, then pick **one** family prompt to chat about. | Family Companion Guide |
| **3. Check & Trace** | 3 min | Answer the 2–3 quick comprehension checks together and trace 2 favorite characters with a finger or stylus. | Companion Quiz & Stroke Canvas |

## Reading Allusions Without Heavy Lecturing

Traditional primers pack lively human stories behind tiny three-word labels:

- **昔孟母，择邻处** (*Mencius's mother moving house*): talk about which corner of your own home feels calmest for reading or drawing—instead of turning the story into a rule.
- **香九龄，能温席** (*Huang Xiang warming the mat*): celebrate one tiny thoughtful gesture each person did for the family today.
- **融四岁，能让梨** (*Kong Rong sharing the pear*): play it out lightly during snack time so sharing feels warm and voluntary.

## Handling Tricky Classical Readings Together

Two lines in our curated *San Zi Jing* sequence carry classic multi-reading characters (*多音字*):

- In **香九龄** (*Warming the Mat*), **弟于长** is pronounced **`tì yú zhǎng`** (not *dì*), because classical **弟** stands for **悌** (*respect for older siblings*).
- In **玉不琢** (*Jade Left Uncarved*), **方少时** is pronounced **`fāng shào shí`** (4th tone *shào* = "young", not 3rd tone *shǎo* = "few").

Switch on MOYUN's **Audio Commentary** chapter for any passage to hear both Mandarin and English explanations read aloud naturally.

## Printing a Weekly Family Binder

Every *San Zi Jing* passage now includes **four free downloadable PDFs** (Simplified/Traditional × US Letter/A4) in Section `08 · Download & Print`. Slip one sheet per week into a simple folder beside crayons or a soft pencil—over six weeks, your family completes a calm starter anthology of classical character reading, stories, and handwriting practice.

Begin tonight with [At the Beginning of Life (人之初)](/mengxue/san-zi-jing/ren-zhi-chu/) or browse all six passages in the [San Zi Jing Companion Index](/mengxue/san-zi-jing/).
""",
    },
]
