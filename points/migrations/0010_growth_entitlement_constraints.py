# Add MySQL 8.0 / 8.4 compatible unique constraints after 0009 backfill/dedup.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("points", "0009_growth_entitlement_backfill"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="applicationuserlevel",
            constraint=models.UniqueConstraint(
                fields=("tenant", "application", "default_slot"),
                name="uniq_app_level_default_slot",
            ),
        ),
        migrations.AddConstraint(
            model_name="checkinconfig",
            constraint=models.UniqueConstraint(
                fields=("tenant", "scope_key"),
                name="uniq_checkin_cfg_tenant_scope",
            ),
        ),
        migrations.AddConstraint(
            model_name="usercheckinrecord",
            constraint=models.UniqueConstraint(
                fields=("tenant", "scope_key", "member", "checkin_date"),
                name="uniq_checkin_rec_tenant_scope_member_date",
            ),
        ),
        migrations.AddConstraint(
            model_name="usercheckinstreak",
            constraint=models.UniqueConstraint(
                fields=("tenant", "scope_key", "member"),
                name="uniq_checkin_streak_tenant_scope_member",
            ),
        ),
        migrations.AddConstraint(
            model_name="usertypetag",
            constraint=models.UniqueConstraint(
                fields=("scope_key", "tag_code"),
                name="uniq_user_type_tag_scope_code",
            ),
        ),
    ]
