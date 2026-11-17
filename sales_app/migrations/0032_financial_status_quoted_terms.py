# Record the loan terms underwriting actually quoted.
#
# Additive only: two nullable columns on financial_status. NULL is the existing
# behaviour (derive the loan from total debt x 1.04 and the rate from the
# base_rates grid), so every one of the ~225k existing rows keeps its current
# numbers to the cent. Only a row that is explicitly given values changes.
#
# RunSQL rather than AddField because financial_status is managed = False and
# owned by the calculations pipeline -- the same reason 0005, 0011 and 0020 use
# raw SQL. AddField would make Django believe it owns the table. The model gains
# the two fields in state only, which is why there is a SeparateDatabaseAndState
# wrapper: the DB half is the ALTER, the state half tells the migration graph the
# model now has them so later makemigrations runs do not re-propose them.
#
# Hand-applied to production (deploy never runs migrate). Both columns are
# IF NOT EXISTS / IF EXISTS so re-running is safe, and the pipeline's INSERTs
# name their columns explicitly, so it will not trip over the new ones.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0031_property_entry"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS quoted_loan_amount numeric(14,2) NULL;"
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS quoted_rate numeric(6,4) NULL;"
                    ),
                    reverse_sql=(
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS quoted_loan_amount;"
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS quoted_rate;"
                    ),
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="financialstatus",
                    name="quoted_loan_amount",
                    field=models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        help_text=(
                            "Loan amount as quoted by underwriting. Overrides the "
                            "derived total-debt x 1.04 figure when set. NULL = derive."
                        ),
                        max_digits=14,
                        null=True,
                    ),
                ),
                migrations.AddField(
                    model_name="financialstatus",
                    name="quoted_rate",
                    field=models.DecimalField(
                        blank=True,
                        decimal_places=4,
                        help_text=(
                            "Quoted annual interest rate as a PERCENT (7.3750 = "
                            "7.375%), the same convention as mortgage_current_rate. "
                            "Overrides the base_rates grid when set. NULL = derive."
                        ),
                        max_digits=6,
                        null=True,
                    ),
                ),
            ],
        ),
    ]
