# A per-client base rate, so editing the rate on a client page reprices that
# client only. See ClientBaseRateOverride.
#
# A new table this application owns, so a plain CreateModel. Nothing reads it
# until a rep sets a rate, and an absent row prices exactly as before.
#
# Hand-applied to production; deploy never runs migrate. Until it is, the
# client page cannot save a per-file rate.

import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0054_benefit_override_and_field_edit"),
    ]

    operations = [
        migrations.CreateModel(
            name="ClientBaseRateOverride",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                (
                    "user_id",
                    models.IntegerField(help_text="FK to users.user_id", unique=True),
                ),
                ("base_rate", models.DecimalField(decimal_places=5, max_digits=10)),
                ("set_by", models.CharField(max_length=150)),
                ("set_at", models.DateTimeField(default=django.utils.timezone.now)),
            ],
            options={
                "db_table": "client_base_rate_overrides",
                "managed": True,
            },
        ),
    ]
