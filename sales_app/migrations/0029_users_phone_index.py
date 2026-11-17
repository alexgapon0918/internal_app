# CallTools screen pop: the phone fallback filters users.phone_number, which
# had no index -- a 42ms parallel seq scan on production, per pop, burning two
# extra workers each time.
#
# RunSQL, not AddIndex: Users is managed = False, so Django's schema editor
# no-ops index operations on it. Idempotent so it is safe to re-run, matching
# the pattern in 0022.
#
# NOT written CONCURRENTLY: migrations run inside a transaction here, and
# CREATE INDEX CONCURRENTLY cannot. Production gets the concurrent build by
# hand -- deploys here do not run migrations. See the plan's Task 3 Step 4.

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("sales_app", "0028_users_zipcodefield"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                CREATE INDEX IF NOT EXISTS idx_users_phone_number
                ON users (phone_number);
            """,
            reverse_sql="""
                DROP INDEX IF EXISTS idx_users_phone_number;
            """,
        ),
    ]
