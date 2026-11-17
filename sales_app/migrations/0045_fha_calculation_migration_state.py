"""Record FhaCalculation in migration state. STATE ONLY -- no DDL.

Pre-existing drift, unrelated to the change in 0046: the `FhaCalculation` model
exists and `fha_calculations` exists in every database, but no migration ever
recorded the model, so `makemigrations` proposes creating it every time anyone
runs it. The next person's unrelated migration picks it up as noise.

The model is `managed = False`, so `CreateModel` here produces no SQL at all --
Django skips DDL for unmanaged models. This only brings the recorded state in
line with reality.

It is deliberately its own migration so that reverting the estimated-income work
does not also revert this, and so a reviewer can see at a glance that the
EXSTNGIMPL-321 migration creates exactly one table.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0044_datamoon_enrichment"),
    ]

    operations = [
        migrations.CreateModel(
            name="FhaCalculation",
            fields=[
                ("user_id", models.BigIntegerField(primary_key=True, serialize=False)),
                ("loan_type", models.TextField(null=True)),
                ("county_name", models.TextField(null=True)),
                ("county_fips", models.TextField(null=True)),
                ("fha_limit", models.DecimalField(decimal_places=2, max_digits=14, null=True)),
                ("ufmip_amount", models.DecimalField(decimal_places=2, max_digits=14, null=True)),
                ("monthly_mip", models.DecimalField(decimal_places=2, max_digits=14, null=True)),
                ("annual_mip_rate", models.DecimalField(decimal_places=4, max_digits=6, null=True)),
                ("loan_capped", models.BooleanField(null=True)),
                ("limit_year", models.IntegerField(null=True)),
                ("base_loan_amount", models.DecimalField(decimal_places=2, max_digits=14, null=True)),
                ("new_offered_loan_amount", models.DecimalField(decimal_places=2, max_digits=14, null=True)),
            ],
            options={
                "db_table": "fha_calculations",
                "managed": False,
            },
        ),
    ]
