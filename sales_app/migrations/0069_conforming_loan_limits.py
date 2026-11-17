# conforming_loan_limits: the conforming loan limits, edited on the Base Rates
# page instead of in sales_app/loan_limits.py (2026-10-23).
#
# Hand-applied to production; deploy never runs migrate. The code may ship
# first: until the table exists, loan_limits.py prices from its own copy of the
# 2025 and 2026 rows. Apply with:
#
#   CREATE TABLE conforming_loan_limits (
#       effective date PRIMARY KEY,
#       baseline integer NOT NULL CHECK (baseline >= 0),
#       high_baseline integer NOT NULL CHECK (high_baseline >= 0)
#   );
#   INSERT INTO conforming_loan_limits VALUES
#       ('2024-10-01', 806500, 1209750),
#       ('2025-10-01', 832750, 1249125);

import datetime

from django.db import migrations, models


def seed(apps, schema_editor):
    ConformingLoanLimit = apps.get_model("sales_app", "ConformingLoanLimit")
    for effective, baseline, high_baseline in (
        (datetime.date(2024, 10, 1), 806_500, 1_209_750),  # 2025 limits
        (datetime.date(2025, 10, 1), 832_750, 1_249_125),  # 2026 limits
    ):
        ConformingLoanLimit.objects.get_or_create(
            effective=effective,
            defaults={"baseline": baseline, "high_baseline": high_baseline},
        )


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0068_softpullentry_omitted"),
    ]

    operations = [
        migrations.CreateModel(
            name="ConformingLoanLimit",
            fields=[
                ("effective", models.DateField(primary_key=True, serialize=False)),
                ("baseline", models.PositiveIntegerField()),
                (
                    "high_baseline",
                    models.PositiveIntegerField(
                        help_text="The baseline in AK, HI, GU and VI: 150% of the national one."
                    ),
                ),
            ],
            options={
                "db_table": "conforming_loan_limits",
                "ordering": ["effective"],
            },
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
