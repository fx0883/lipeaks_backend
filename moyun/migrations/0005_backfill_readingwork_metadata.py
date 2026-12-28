from django.db import migrations


_TANG_BACKFILL = {
    "shan-xing": {
        "literary_form": "jueju_7",
        "difficulty_tier": 1,
        "theme_tags_json": ["nature", "autumn"],
        "sort_order": 10,
        "pronunciation_dict_json": [],
    },
    "jing-ye-si": {
        "literary_form": "jueju_5",
        "difficulty_tier": 1,
        "theme_tags_json": ["homesickness", "moonlight"],
        "sort_order": 20,
        "pronunciation_dict_json": [],
    },
    "jiang-xue": {
        "literary_form": "jueju_5",
        "difficulty_tier": 1,
        "theme_tags_json": ["nature", "solitude"],
        "sort_order": 30,
        "pronunciation_dict_json": [],
    },
    "chun-xiao": {
        "literary_form": "jueju_5",
        "difficulty_tier": 1,
        "theme_tags_json": ["nature", "spring"],
        "sort_order": 40,
        "pronunciation_dict_json": [],
    },
    "deng-guan-que-lou": {
        "literary_form": "jueju_5",
        "difficulty_tier": 1,
        "theme_tags_json": ["landscape", "aspiration"],
        "sort_order": 50,
        "pronunciation_dict_json": ["更上一层楼/(geng4)上一层楼"],
    },
}


def _compute_metrics(lines_json):
    total = 0
    first_hans = ""
    first_hant = ""
    if isinstance(lines_json, list):
        for idx, line in enumerate(lines_json):
            if not isinstance(line, dict):
                continue
            chars = [c for c in (line.get("chars") or []) if isinstance(c, dict)]
            total += len(chars)
            if idx == 0 and chars:
                first_hans = "".join(
                    f"{(c.get('hans') or '').strip()}{(c.get('punct_after') or '').strip()}" for c in chars
                )[:120]
                first_hant = "".join(
                    f"{(c.get('hant') or c.get('hans') or '').strip()}{(c.get('punct_after') or '').strip()}"
                    for c in chars
                )[:120]
    return total, first_hans, first_hant


def backfill_works(apps, schema_editor):
    ReadingWork = apps.get_model("moyun", "ReadingWork")
    for work in ReadingWork.objects.all():
        char_count, first_hans, first_hant = _compute_metrics(work.lines_json)
        if work.channel == "mengxue":
            work.tradition = "mengxue"
            work.literary_form = "primer"
            if not work.source_edition:
                work.source_edition = "San Zi Jing (Song Dynasty standard primer)"
            if not work.provenance_json:
                work.provenance_json = {"source": "public_domain", "verified": True}
            work.char_count = char_count
            work.first_line_hans = first_hans
            work.first_line_hant = first_hant
            work.save(
                update_fields=[
                    "tradition",
                    "literary_form",
                    "source_edition",
                    "provenance_json",
                    "char_count",
                    "first_line_hans",
                    "first_line_hant",
                ]
            )
        elif work.channel == "poetry":
            meta = _TANG_BACKFILL.get(work.slug)
            if meta:
                work.tradition = "tang_shi"
                work.literary_form = meta["literary_form"]
                work.difficulty_tier = meta["difficulty_tier"]
                work.theme_tags_json = meta["theme_tags_json"]
                work.sort_order = meta["sort_order"]
                if not work.pronunciation_dict_json and meta["pronunciation_dict_json"]:
                    work.pronunciation_dict_json = meta["pronunciation_dict_json"]
                if not work.source_edition:
                    work.source_edition = "Quan Tangshi (Zhonghua Book Company)"
                if not work.provenance_json:
                    work.provenance_json = {"source": "public_domain", "verified": True}
            work.char_count = char_count
            work.first_line_hans = first_hans
            work.first_line_hant = first_hant
            work.save(
                update_fields=[
                    "tradition",
                    "literary_form",
                    "difficulty_tier",
                    "theme_tags_json",
                    "sort_order",
                    "pronunciation_dict_json",
                    "source_edition",
                    "provenance_json",
                    "char_count",
                    "first_line_hans",
                    "first_line_hant",
                ]
            )


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("moyun", "0004_readingwork_poetry_ci_fields"),
    ]

    operations = [
        migrations.RunPython(backfill_works, reverse_code=noop_reverse),
    ]
