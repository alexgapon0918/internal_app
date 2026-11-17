# Record the cash-out a rep asked for on the Soft pull page.
#
# EXSTNGIMPL-334 shipped a "Cash available" block whose acceptance criterion was
# "Button adds the total cash". The button wrote `data-added-cash` on a div,
# which nothing read, so clicking it changed nothing. There was nowhere to put
# the number -- this column is that place.
#
# Additive only: one nullable column on financial_status. NULL is the existing
# behaviour (no cash-out), so every one of the ~229k existing rows keeps its
# current figures to the cent.
#
# RunSQL rather than AddField because financial_status is managed = False and
# owned by the calculations pipeline -- the same reason 0005, 0011, 0020 and
# 0032 use raw SQL. The SeparateDatabaseAndState wrapper gives the model the
# field in state only, so later makemigrations runs do not re-propose it.
#
# Hand-applied to production (deploy never runs migrate). IF NOT EXISTS /
# IF EXISTS so re-running is safe, and the pipeline's INSERTs name their
# columns explicitly, so it will not trip over the new one.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0040_dnc_blacklist"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS requested_cash_out numeric(14,2) NULL;"
                    ),
                    reverse_sql=(
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS requested_cash_out;"
                    ),
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="financialstatus",
                    name="requested_cash_out",
                    field=models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        help_text=(
                            "Cash-out the rep asked for with the Soft pull "
                            "page's Cash available block. Financed by the new "
                            "loan on top of the debt it consolidates, so it "
                            "raises the loan and the payment but is not current "
                            "debt. NULL = none requested."
                        ),
                        max_digits=14,
                        null=True,
                    ),
                ),
            ],
        ),
    ]
