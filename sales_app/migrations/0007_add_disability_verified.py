# Phone-verified disability (Yes/No); null keeps calculated Possible / Not Identified

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0006_add_cached_monthly_savings"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE financial_status
                ADD COLUMN IF NOT EXISTS disability_verified VARCHAR(10) DEFAULT NULL;
            """,
            reverse_sql="""
                ALTER TABLE financial_status
                DROP COLUMN IF EXISTS disability_verified;
            """,
        ),
    ]
