# EXSTNGIMPL-330: record when these balances last came from a bureau.
#
# Additive only: one nullable date column on financial_status. NULL is the
# existing state for every one of the ~225k rows and means "never refreshed
# since import", so nothing changes until a soft pull stamps a row or the
# backfill dates the 749 whose balances were already rewritten.
#
# RunSQL rather than AddField because financial_status is managed = False and
# owned by the calculations pipeline -- the same reason 0005, 0011, 0020 and
# 0032 use raw SQL. AddField would make Django believe it owns the table. The
# model gains the field in state only, which is what the SeparateDatabaseAndState
# wrapper expresses: the DB half is the ALTER, the state half tells the migration
# graph the model has it so later makemigrations runs do not re-propose it.
#
# Hand-applied to production (deploy never runs migrate). IF NOT EXISTS /
# IF EXISTS so re-running is safe, and the pipeline's INSERTs name their columns
# explicitly, so it will not trip over the new one.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        # Numbered 0034, not 0033: EXSTNGIMPL-340 landed
        # 0033_softpull_collections_category on main while this branch was open
        # and it is ALREADY APPLIED IN PRODUCTION (2026-09-09). Two migrations
        # sharing a number give the graph two leaves off 0032, which blocks
        # every deploy until someone merges them by hand.
        ("sales_app", "0033_softpull_collections_category"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS data_as_of date NULL;"
                    ),
                    reverse_sql=(
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS data_as_of;"
                    ),
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="financialstatus",
                    name="data_as_of",
                    field=models.DateField(
                        blank=True,
                        help_text=(
                            "Date these balances last came from a bureau soft "
                            "pull. NULL = never refreshed since import; "
                            "created_at is the import vintage."
                        ),
                        null=True,
                    ),
                ),
            ],
        ),
    ]
