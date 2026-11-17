from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0003_create_softpullentry"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
            CREATE TABLE IF NOT EXISTS django_cache_table (
                cache_key VARCHAR(255) PRIMARY KEY,
                value TEXT NOT NULL,
                expires TIMESTAMPTZ NOT NULL
            );
            CREATE INDEX IF NOT EXISTS django_cache_table_expires_idx ON django_cache_table(expires);
            """,
            reverse_sql="DROP TABLE IF EXISTS django_cache_table CASCADE;",
        )
    ]

