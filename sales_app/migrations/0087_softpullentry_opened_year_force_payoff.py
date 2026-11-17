# soft_pull_entries: the account's opened year, and the rep's "Pay off this
# one too" override for a lien the property rule leaves out (2026-10-26).
#
# Hand-applied to production; deploy never runs migrate. Apply BEFORE the
# code ships -- every soft-pull query selects these columns:
#
#   ALTER TABLE soft_pull_entries
#       ADD COLUMN opened_year smallint NULL CHECK (opened_year >= 0),
#       ADD COLUMN force_payoff boolean NOT NULL DEFAULT false,
#       ADD COLUMN force_payoff_by varchar(150) NULL,
#       ADD COLUMN force_payoff_at timestamp with time zone NULL;
#
# NULL columns and a constant default are metadata-only on Postgres 11+.
#
# Number: 0081. feat/realestate-crossval-title-and-prefi may also add one;
# whoever merges second renumbers and repoints `dependencies`.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0086_master_mismo_file"),
    ]

    operations = [
        migrations.AddField(
            model_name="softpullentry",
            name="opened_year",
            field=models.PositiveSmallIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="softpullentry",
            name="force_payoff",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddField(
            model_name="softpullentry",
            name="force_payoff_by",
            field=models.CharField(blank=True, max_length=150, null=True),
        ),
        migrations.AddField(
            model_name="softpullentry",
            name="force_payoff_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
