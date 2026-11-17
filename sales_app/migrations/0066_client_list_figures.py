# The Clients list's Non-Mortgage column, stored from the engine
# (sales_app.models.ClientListFigures). A new table this application owns, so a
# plain CreateModel.
#
# Hand-applied to production; deploy never runs migrate. Until it is, the list
# falls back to the live engine figure for the page it shows, and the
# Non-Mortgage sort and filter find no stored values. Then run
# `manage.py backfill_client_list_figures`.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0065_base_rate_hard_money"),
    ]

    operations = [
        migrations.CreateModel(
            name="ClientListFigures",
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
                (
                    "user_id",
                    models.IntegerField(help_text="users.user_id", unique=True),
                ),
                (
                    "non_mortgage_balance",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        help_text="calculatedData.nonMortgageBalance (all debts). NULL: not computed.",
                        max_digits=15,
                        null=True,
                    ),
                ),
                (
                    "source_financial_status_id",
                    models.IntegerField(
                        blank=True,
                        help_text="The financial_status row it was computed from (the client's newest).",
                        null=True,
                    ),
                ),
                ("computed_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "db_table": "client_list_figures",
                "managed": True,
                "indexes": [
                    models.Index(
                        fields=["non_mortgage_balance"], name="idx_list_fig_nmb"
                    )
                ],
            },
        ),
    ]
