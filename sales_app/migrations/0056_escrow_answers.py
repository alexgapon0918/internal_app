# Two nullable columns for a rep's answer to the escrow check
# (sales_app/escrow_check.py): whether the homestead is property-tax exempt
# (a 100% P&T disabled veteran or surviving spouse), and whether homeowners
# insurance is paid through escrow.
#
# Additive only, both NULL, and NULL keeps today's behaviour: the tax stays in
# the escrow and insurance is assumed escrowed. Nothing changes for a client
# until a rep records an answer.
#
# RunSQL rather than AddField because financial_status is managed = False and
# owned by the calculations pipeline -- same as 0048. SeparateDatabaseAndState
# gives the model the fields in state only.
#
# Hand-applied to production; deploy never runs migrate.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0055_client_base_rate_override"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS property_tax_exempt varchar(10) NULL; "
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS insurance_escrowed varchar(10) NULL;"
                    ),
                    reverse_sql=(
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS property_tax_exempt; "
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS insurance_escrowed;"
                    ),
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="financialstatus",
                    name="property_tax_exempt",
                    field=models.CharField(
                        blank=True, null=True, max_length=10,
                        help_text="'yes' when the homestead pays no property tax (100% P&T veteran).",
                    ),
                ),
                migrations.AddField(
                    model_name="financialstatus",
                    name="insurance_escrowed",
                    field=models.CharField(
                        blank=True, null=True, max_length=10,
                        help_text="'no' when homeowners insurance is paid outside escrow.",
                    ),
                ),
            ],
        ),
    ]
