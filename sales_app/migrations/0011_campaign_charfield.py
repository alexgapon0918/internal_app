# EXSTNGIMPL-262: store campaign name (e.g. CheckSnap_Jun2026) instead of date

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0010_purchase_client_type"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
            ALTER TABLE financial_status ADD COLUMN IF NOT EXISTS campaign VARCHAR(64) NULL;
            UPDATE financial_status
            SET campaign = to_char(campaign_date, 'YYYY-MM-DD')
            WHERE campaign_date IS NOT NULL
              AND (campaign IS NULL OR campaign = '');
            ALTER TABLE financial_status DROP COLUMN IF EXISTS campaign_date;
            """,
            reverse_sql="""
            ALTER TABLE financial_status ADD COLUMN IF NOT EXISTS campaign_date DATE NULL;
            UPDATE financial_status
            SET campaign_date = campaign::date
            WHERE campaign IS NOT NULL
              AND campaign ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$';
            ALTER TABLE financial_status DROP COLUMN IF EXISTS campaign;
            """,
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
                migrations.AddField(
                    model_name="financialstatus",
                    name="campaign",
                    field=models.CharField(
                        blank=True,
                        help_text=(
                            "Active marketing campaign for this client "
                            "(e.g. CheckSnap_Jun2026 or a book mailer date)."
                        ),
                        max_length=64,
                        null=True,
                    ),
                ),
            ],
        ),
    ]
