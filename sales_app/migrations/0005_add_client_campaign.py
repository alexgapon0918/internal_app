# Add campaign_date to financial_status (date client received/will receive a book)

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0004_create_cache_table"),
    ]

    operations = [
        migrations.RunSQL(
            sql="ALTER TABLE financial_status ADD COLUMN IF NOT EXISTS campaign_date DATE NULL;",
            reverse_sql="ALTER TABLE financial_status DROP COLUMN IF EXISTS campaign_date;",
        ),
    ]
