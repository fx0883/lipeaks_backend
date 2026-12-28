from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("moyun", "0003_course_v2_pedagogy"),
    ]

    operations = [
        migrations.AddField(
            model_name="readingwork",
            name="char_count",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="cipai_en",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="cipai_hans",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="cipai_hant",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="difficulty_tier",
            field=models.PositiveSmallIntegerField(default=1),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="first_line_hans",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="first_line_hant",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="literary_form",
            field=models.CharField(
                choices=[
                    ("jueju_5", "5-Char Quatrain"),
                    ("jueju_7", "7-Char Quatrain"),
                    ("lushi_5", "5-Char Regulated"),
                    ("lushi_7", "7-Char Regulated"),
                    ("gushi", "Old-Style Verse"),
                    ("ci_xiaoling", "Ci · Xiaoling"),
                    ("ci_zhongdiao", "Ci · Zhongdiao"),
                    ("ci_changdiao", "Ci · Changdiao"),
                    ("primer", "Primer"),
                ],
                default="jueju_5",
                max_length=32,
            ),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="preface_en",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="preface_hans",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="preface_hant",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="pronunciation_dict_json",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="provenance_json",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="sort_order",
            field=models.IntegerField(default=100),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="source_edition",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="subtitle_en",
            field=models.CharField(blank=True, default="", max_length=160),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="subtitle_hans",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="subtitle_hant",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="theme_tags_json",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="readingwork",
            name="tradition",
            field=models.CharField(
                choices=[
                    ("tang_shi", "Tang Poetry"),
                    ("song_ci", "Song Ci"),
                    ("mengxue", "Mengxue Primer"),
                ],
                default="tang_shi",
                max_length=24,
            ),
        ),
        migrations.AddConstraint(
            model_name="readingwork",
            constraint=models.CheckConstraint(
                condition=models.Q(("tradition__in", ["tang_shi", "song_ci", "mengxue"])),
                name="ck_moyun_work_tradition",
            ),
        ),
        migrations.AddConstraint(
            model_name="readingwork",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "literary_form__in",
                        [
                            "jueju_5",
                            "jueju_7",
                            "lushi_5",
                            "lushi_7",
                            "gushi",
                            "ci_xiaoling",
                            "ci_zhongdiao",
                            "ci_changdiao",
                            "primer",
                        ],
                    )
                ),
                name="ck_moyun_work_form",
            ),
        ),
        migrations.AddConstraint(
            model_name="readingwork",
            constraint=models.CheckConstraint(
                condition=models.Q(("difficulty_tier__gte", 1), ("difficulty_tier__lte", 3)),
                name="ck_moyun_work_tier",
            ),
        ),
        migrations.AddIndex(
            model_name="readingwork",
            index=models.Index(
                fields=["tenant", "channel", "status", "tradition", "sort_order"],
                name="idx_moyun_work_catalog",
            ),
        ),
    ]
