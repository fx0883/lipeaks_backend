CONTENT_STATUS_DRAFT = "draft"
CONTENT_STATUS_PUBLISHED = "published"
CONTENT_STATUS_UNPUBLISHED = "unpublished"
CONTENT_STATUS_CHOICES = (
    (CONTENT_STATUS_DRAFT, "Draft"),
    (CONTENT_STATUS_PUBLISHED, "Published"),
    (CONTENT_STATUS_UNPUBLISHED, "Unpublished"),
)

CHANNEL_POETRY = "poetry"
CHANNEL_MENGXUE = "mengxue"
CHANNEL_CHOICES = (
    (CHANNEL_POETRY, "Poetry"),
    (CHANNEL_MENGXUE, "Mengxue"),
)

TRADITION_TANG_SHI = "tang_shi"
TRADITION_SONG_CI = "song_ci"
TRADITION_MENGXUE = "mengxue"
TRADITION_CHOICES = (
    (TRADITION_TANG_SHI, "Tang Poetry"),
    (TRADITION_SONG_CI, "Song Ci"),
    (TRADITION_MENGXUE, "Mengxue Primer"),
)

LITERARY_FORM_CHOICES = (
    ("jueju_5", "5-Char Quatrain"),
    ("jueju_7", "7-Char Quatrain"),
    ("lushi_5", "5-Char Regulated"),
    ("lushi_7", "7-Char Regulated"),
    ("gushi", "Old-Style Verse"),
    ("ci_xiaoling", "Ci · Xiaoling"),
    ("ci_zhongdiao", "Ci · Zhongdiao"),
    ("ci_changdiao", "Ci · Changdiao"),
    ("primer", "Primer"),
)
TANG_SHI_FORMS = frozenset({"jueju_5", "jueju_7", "lushi_5", "lushi_7", "gushi"})
SONG_CI_FORMS = frozenset({"ci_xiaoling", "ci_zhongdiao", "ci_changdiao"})
ALLOWED_POETRY_THEMES = frozenset({
    "nature", "landscape", "autumn", "spring", "moonlight",
    "homesickness", "solitude", "family", "farewell", "longing",
    "history", "aspiration", "resilience", "time", "journey", "festival", "youth",
})
RESERVED_WORK_SLUGS = frozenset({
    "new", "edit", "admin", "api", "pdf", "tang", "song", "song-ci",
    "collections", "poets", "cipai", "search", "all",
})

SCRIPT_SIMPLIFIED = "simplified"
SCRIPT_TRADITIONAL = "traditional"
SCRIPT_CHOICES = (
    (SCRIPT_SIMPLIFIED, "Simplified"),
    (SCRIPT_TRADITIONAL, "Traditional"),
)

ANNOTATION_PINYIN = "pinyin"
ANNOTATION_ZHUYIN = "zhuyin"
ANNOTATION_HIDDEN = "hidden"
ANNOTATION_CHOICES = (
    (ANNOTATION_PINYIN, "Pinyin"),
    (ANNOTATION_ZHUYIN, "Zhuyin"),
    (ANNOTATION_HIDDEN, "Hidden"),
)

PDF_VARIANTS = ("hans-letter", "hans-a4", "hant-letter", "hant-a4")
ALLOWED_AUDIO_MIMES = frozenset({"audio/mpeg", "audio/mp4", "audio/x-m4a", "audio/aac"})
ALLOWED_BADGES = frozenset({"rhyme", "variant", "loan"})

EXPORT_MODE_NORMAL = "normal"
EXPORT_MODE_BATCH = "batch"
EXPORT_MODE_CHOICES = (
    (EXPORT_MODE_NORMAL, "Normal"),
    (EXPORT_MODE_BATCH, "Batch"),
)

RECORD_STATUS_COMPLETE = "complete"
RECORD_STATUS_CANCELLED = "cancelled"
RECORD_STATUS_CHOICES = (
    (RECORD_STATUS_COMPLETE, "Complete"),
    (RECORD_STATUS_CANCELLED, "Cancelled"),
)

SESSION_STATUS_STAGING = "staging"
SESSION_STATUS_COMMITTED = "committed"
SESSION_STATUS_ABORTED = "aborted"
SESSION_STATUS_CHOICES = (
    (SESSION_STATUS_STAGING, "Staging"),
    (SESSION_STATUS_COMMITTED, "Committed"),
    (SESSION_STATUS_ABORTED, "Aborted"),
)

FILE_TYPE_WORKSHEET = "worksheet"
FILE_TYPE_VOLUME_INDEX = "volume_index"
FILE_TYPE_MATCHING_SHEET = "matching_sheet"
FILE_TYPE_CHOICES = (
    (FILE_TYPE_WORKSHEET, "Worksheet"),
    (FILE_TYPE_VOLUME_INDEX, "Volume Index"),
    (FILE_TYPE_MATCHING_SHEET, "Matching Sheet"),
)

LAYOUT_CHOICES = (
    ("letter", "US Letter"),
    ("a4", "A4"),
    ("ipad_4_3", "iPad 4:3"),
)

SAMPLE_PACK_PENDING = "pending_confirm"
SAMPLE_PACK_CONFIRMED = "confirmed"
SAMPLE_PACK_EXPIRED = "expired"
SAMPLE_PACK_UNAVAILABLE = "unavailable"
SAMPLE_PACK_STATUS_CHOICES = (
    (SAMPLE_PACK_PENDING, "Pending Confirm"),
    (SAMPLE_PACK_CONFIRMED, "Confirmed"),
    (SAMPLE_PACK_EXPIRED, "Expired"),
    (SAMPLE_PACK_UNAVAILABLE, "Unavailable"),
)

EXPORT_PROCESSING = "processing"
EXPORT_READY = "ready"
EXPORT_FAILED = "failed"
EXPORT_EXPIRED = "expired"
EXPORT_INVALIDATED = "invalidated"
EXPORT_STATUS_CHOICES = (
    (EXPORT_PROCESSING, "Processing"),
    (EXPORT_READY, "Ready"),
    (EXPORT_FAILED, "Failed"),
    (EXPORT_EXPIRED, "Expired"),
    (EXPORT_INVALIDATED, "Invalidated"),
)

DELETE_PENDING = "pending_confirm"
DELETE_PROCESSING = "processing"
DELETE_CANCELLED = "cancelled"
DELETE_COMPLETED = "completed"
DELETE_FAILED = "failed"
DELETE_STATUS_CHOICES = (
    (DELETE_PENDING, "Pending Confirm"),
    (DELETE_PROCESSING, "Processing"),
    (DELETE_CANCELLED, "Cancelled"),
    (DELETE_COMPLETED, "Completed"),
    (DELETE_FAILED, "Failed"),
)

# Domain limits
NORMAL_MAX_CHARS = 500
BATCH_MAX_CHARS = 5000
BATCH_MAX_UNITS = 12
MATCHING_PAIR_LIMIT = 60
HANZI_LOOKUP_MAX_CHARS = 100

# Courses & HSK 3.0-Aligned (GF0025-2021)
HSK_SYLLABUS_KIND_CHOICES = (
    ("word", "Word"),
    ("char", "Character"),
    ("grammar", "Grammar"),
)
PINYIN_CATEGORY_CHOICES = (
    ("initial", "Initial"),
    ("final", "Final"),
    ("syllable", "Syllable"),
    ("minimal_pair", "Minimal Pair"),
)
COURSE_RESERVED_SLUGS = frozenset(
    {"pinyin", "levels", "progress", "lessons", "sitemap", "sitemap-entries"}
)
COURSE_MAX_CHARS_PARAM = 100
COURSE_PROGRESS_SYNC_MAX_ITEMS = 200
COURSE_LEVEL_SLUG_MAX_LEN = 32
COURSE_LESSON_SLUG_MAX_LEN = 64

# HTTP -> business code (never 4004!)
HTTP_TO_BUSINESS_CODE = {
    400: 4000,
    401: 4001,
    403: 4003,
    404: 4040,
    409: 4090,
    410: 4100,
    429: 4029,
    500: 5000,
    502: 5004,
}
