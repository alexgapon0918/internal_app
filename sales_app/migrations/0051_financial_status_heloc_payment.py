# The rep-entered HELOC payment, beside heloc_balance on Edit Profile.
#
# Additive and NULL: NULL means "no figure typed", which estimates the payment
# exactly as before, so every existing row keeps its current figures.
#
# Added LAST. services.py reads financial_status by position out of __dict__,
# so the column has to land at the end of the table as well as the model
# (test_positional_contract).
#
# RunSQL rather than AddField because financial_status is managed = False and
# owned by the calculations pipeline -- same reason as 0041, 0042 and 0048.
# SeparateDatabaseAndState gives the model the field in state only.
#
# Hand-applied to production; deploy never runs migrate:
#
#   ALTER TABLE financial_status
#       ADD COLUMN IF NOT EXISTS heloc_payment NUMERIC(15,2) NULL;

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0050_alter_dncblacklist_reason"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS heloc_payment NUMERIC(15,2) NULL;"
                    ),
                    reverse_sql=(
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS heloc_payment;"
                    ),
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="financialstatus",
                    name="heloc_payment",
                    field=models.DecimalField(
                        blank=True,
                        null=True,
                        max_digits=15,
                        decimal_places=2,
                        help_text=(
                            "Monthly HELOC payment entered by a rep. NULL = "
                            "estimate it."
                        ),
                    ),
                ),
            ],
        ),
    ]
