# soft_pull_entries.omitted: a debt the rep leaves out of the payoff AND the
# DTI (2026-10-22). Unticked alone still means "left over, in the DTI".
#
# Hand-applied to production; deploy never runs migrate. Apply BEFORE the
# code ships -- every soft-pull query selects this column:
#
#   ALTER TABLE soft_pull_entries
#       ADD COLUMN omitted boolean NOT NULL DEFAULT false;
#
# A constant default is a metadata-only change on Postgres 11+, so it does not
# rewrite or lock the table for long.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0067_title_check_auto_applied"),
    ]

    operations = [
        migrations.AddField(
            model_name="softpullentry",
            name="omitted",
            field=models.BooleanField(db_default=False, default=False),
        ),
    ]
