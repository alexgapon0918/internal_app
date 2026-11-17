"""EXSTNGIMPL-321: materialise the client's estimated annual income.

One new MANAGED table. Not a column on `financial_status`: that table is
`managed = False`, so Django emits no DDL for it and the column would have to be
applied to prod by hand, and `_user_positional_data` reads its columns BY
POSITION, which makes the model's field order a contract.

See `sales_app.models.ClientEstimatedIncome` for why the figure is stored rather
than computed in SQL.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0045_fha_calculation_migration_state"),
    ]

    operations = [
        migrations.CreateModel(
            name="ClientEstimatedIncome",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("user_id", models.IntegerField(help_text="users.user_id", unique=True)),
                (
                    "annual_income",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        help_text=(
                            "NULL means undefined, not zero: the derivation needs a "
                            "non-zero debt-to-income and a non-zero payment total. A "
                            "zero would answer every 'income >=' filter at the bottom "
                            "of the range."
                        ),
                        max_digits=15,
                        null=True,
                    ),
                ),
                (
                    "source_financial_status_id",
                    models.IntegerField(
                        blank=True,
                        help_text=(
                            "Which financial_status row this was computed from, so "
                            "staleness is visible."
                        ),
                        null=True,
                    ),
                ),
                ("computed_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "client_estimated_income",
                "managed": True,
                "indexes": [
                    models.Index(fields=["annual_income"], name="idx_est_income_amount")
                ],
            },
        ),
    ]
