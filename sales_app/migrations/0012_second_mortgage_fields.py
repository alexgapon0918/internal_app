# EXSTNGIMPL-259: Second mortgage fields on financial_status

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0011_campaign_charfield"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE financial_status
                ADD COLUMN IF NOT EXISTS second_mortgage_balance NUMERIC(15,2) DEFAULT NULL,
                ADD COLUMN IF NOT EXISTS second_mortgage_monthly_payment NUMERIC(15,2) DEFAULT NULL,
                ADD COLUMN IF NOT EXISTS second_mortgage_current_rate NUMERIC(15,2) DEFAULT NULL,
                ADD COLUMN IF NOT EXISTS second_mortgage_term_length INTEGER DEFAULT NULL;
            """,
            reverse_sql="""
                ALTER TABLE financial_status
                DROP COLUMN IF EXISTS second_mortgage_balance,
                DROP COLUMN IF EXISTS second_mortgage_monthly_payment,
                DROP COLUMN IF EXISTS second_mortgage_current_rate,
                DROP COLUMN IF EXISTS second_mortgage_term_length;
            """,
        ),
    ]
