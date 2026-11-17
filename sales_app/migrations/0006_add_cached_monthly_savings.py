# Add cached_monthly_savings to financial_status for database-level sorting

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0005_add_client_campaign"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE financial_status 
                ADD COLUMN IF NOT EXISTS cached_monthly_savings DECIMAL(15,2) DEFAULT NULL;
                
                CREATE INDEX IF NOT EXISTS idx_fs_cached_savings 
                ON financial_status(cached_monthly_savings DESC NULLS LAST);
            """,
            reverse_sql="""
                DROP INDEX IF EXISTS idx_fs_cached_savings;
                
                ALTER TABLE financial_status 
                DROP COLUMN IF EXISTS cached_monthly_savings;
            """,
        ),
    ]
