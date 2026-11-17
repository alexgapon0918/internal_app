# EXSTNGIMPL-384. Two nullable columns for the VA funding fee: whether the
# benefit has been used before (2.15% vs 3.3%) and whether the veteran is
# exempt on a ground other than the disability already recorded.
#
# Additive only, both NULL. NULL on va_benefit_used_before means "unknown",
# which George's rule charges at 3.3%; NULL on va_funding_fee_exempt means
# nobody has recorded an exemption, which is the behaviour shipped before
# this. So every existing row keeps its current figures until a rep fills one
# in.
#
# RunSQL rather than AddField because financial_status is managed = False and
# owned by the calculations pipeline -- same reason as 0005, 0011, 0020, 0032,
# 0041 and 0042. SeparateDatabaseAndState gives the model the fields in state
# only.
#
# Hand-applied to production; deploy never runs migrate.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0047_client_saved_views"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS va_benefit_used_before varchar(10) NULL; "
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS va_funding_fee_exempt varchar(10) NULL;"
                    ),
                    reverse_sql=(
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS va_benefit_used_before; "
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS va_funding_fee_exempt;"
                    ),
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="financialstatus",
                    name="va_benefit_used_before",
                    field=models.CharField(
                        blank=True,
                        null=True,
                        max_length=10,
                        help_text=(
                            "Has this veteran used their VA home loan benefit "
                            "before? 'yes' or 'no'. NULL = unknown, charged at "
                            "3.3%."
                        ),
                    ),
                ),
                migrations.AddField(
                    model_name="financialstatus",
                    name="va_funding_fee_exempt",
                    field=models.CharField(
                        blank=True,
                        null=True,
                        max_length=10,
                        help_text=(
                            "'yes' when the veteran owes no funding fee on a "
                            "ground other than the disability already in "
                            "disability_verified."
                        ),
                    ),
                ),
            ],
        ),
    ]
