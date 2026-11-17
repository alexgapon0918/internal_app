# Record that a HUMAN set home_market_value.
#
# 0041 shipped alongside a change preferring the Pre-Fi property AVM over
# financial_status.home_market_value. That was implemented as "the vendor always
# wins", and nothing recorded that a rep had entered a value -- so a rep could
# edit the field, watch it save, and have every figure keep ignoring it.
# Measured on client 356150: typing 1,250,000 or 700,000 both rendered 836,000.
#
# It cannot be inferred from the column. A pipeline placeholder (hers was an
# exact $1,000,000) and a considered entry are indistinguishable there, which is
# the whole reason the vendor was preferred in the first place. So the fact of a
# human entry needs its own home.
#
# Precedence becomes: rep entry > vendor AVM > stored pipeline value.
#
# Additive only: one nullable column. NULL = nobody has touched it = the
# behaviour shipped in 0041, so every existing row keeps its current figures.
#
# RunSQL rather than AddField because financial_status is managed = False and
# owned by the calculations pipeline -- same reason as 0005, 0011, 0020, 0032
# and 0041. SeparateDatabaseAndState gives the model the field in state only.
#
# Hand-applied to production; deploy never runs migrate.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0041_financial_status_requested_cash_out"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS home_market_value_source varchar(16) NULL;"
                    ),
                    reverse_sql=(
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS home_market_value_source;"
                    ),
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="financialstatus",
                    name="home_market_value_source",
                    field=models.CharField(
                        blank=True,
                        help_text=(
                            "'manual' when a human typed home_market_value, "
                            "which then beats the Pre-Fi property AVM. NULL = "
                            "nobody has touched it, so the vendor value is "
                            "preferred. It cannot be inferred from the column "
                            "itself: a pipeline placeholder and a considered "
                            "entry look identical there."
                        ),
                        max_length=16,
                        null=True,
                    ),
                ),
            ],
        ),
    ]
