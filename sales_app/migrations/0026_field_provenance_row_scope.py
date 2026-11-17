"""Scope a provenance exception to one financial_status row (EXSTNGIMPL-315).

TRIMMED BY HAND, like 0023, 0024 and 0025 before it. `makemigrations` also
proposed creating FhaCalculation and altering baserate.client_type; both are
pre-existing drift between models.py and the real database, not changes this
branch makes, and it re-proposes them every time. Only the AddField was kept.

Additive and nullable on purpose. The 8,043 rows already in production name no
row, and NULL keeps meaning "any row" -- so this migration on its own changes
nothing anyone sees, and the code that reads it stays a no-op until the
backfill runs. Postgres adds a nullable column with no default without
rewriting the table.
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0025_field_provenance"),
    ]

    operations = [
        migrations.AddField(
            model_name="fieldprovenance",
            name="financial_status_id",
            field=models.IntegerField(
                blank=True,
                null=True,
                help_text=(
                    "The financial_status row this describes. A client can "
                    "have several, and the profile renders only the newest -- "
                    "so an exception that names no row lands on whichever row "
                    "happens to be shown. NULL means 'any row', which is how "
                    "the original 8,043 rows were written and why 168 clients "
                    "showed a yellow dot on a genuinely reported rate."
                ),
            ),
        ),
    ]
