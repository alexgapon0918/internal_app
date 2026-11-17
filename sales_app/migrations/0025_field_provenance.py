"""The field_provenance table (EXSTNGIMPL-315).

TRIMMED BY HAND. `makemigrations` also proposed creating FhaCalculation and
altering baserate.client_type; both are pre-existing drift between models.py
and the real database, not changes this branch makes. Only the CreateModel
below was kept -- see 0023 and 0024, which were trimmed the same way, and the
repo's standing note that makemigrations re-proposes those two every time.
"""

import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0024_property_record_document_date_and_heloc"),
    ]

    operations = [
        migrations.CreateModel(
            name="FieldProvenance",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("user_id", models.IntegerField(help_text="FK to users.user_id")),
                (
                    "field_key",
                    models.CharField(
                        help_text="The rendered field name, e.g. 'mortgageCurrentRate'.",
                        max_length=64,
                    ),
                ),
                (
                    "source",
                    models.CharField(
                        help_text=(
                            "A sales_app.provenance key: record / file / "
                            "estimated / unavailable."
                        ),
                        max_length=20,
                    ),
                ),
                (
                    "note",
                    models.CharField(
                        blank=True,
                        help_text="Why this client differs. Internal only -- never rendered.",
                        max_length=255,
                        null=True,
                    ),
                ),
                (
                    "recorded_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
            ],
            options={
                "db_table": "field_provenance",
                "managed": True,
                "indexes": [
                    models.Index(fields=["user_id"], name="idx_field_provenance_user")
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("user_id", "field_key"), name="uniq_field_provenance"
                    )
                ],
            },
        ),
    ]
