# EXSTNGIMPL-314: dedicated HELOC balance column on financial_status

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0021_softpull_check_constraints"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE financial_status
                ADD COLUMN IF NOT EXISTS heloc_balance NUMERIC(15,2) DEFAULT NULL;
            """,
            reverse_sql="""
                ALTER TABLE financial_status
                DROP COLUMN IF EXISTS heloc_balance;
            """,
        ),
    ]
