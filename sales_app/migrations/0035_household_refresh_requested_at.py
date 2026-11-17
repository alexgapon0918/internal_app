# EXSTNGIMPL-330 step 1: record that a newly linked household needs both files
# re-pulled onto a single date.
#
# Additive only: one nullable timestamp on households. NULL is the existing
# state for all 15,584 rows and means "linked before this existed" -- clearing
# that backlog is the re-pull campaign, a business decision, not this migration.
#
# households is managed = True, so a plain AddField is correct here (unlike
# financial_status in 0032/0034, which is managed = False and needs raw SQL).
# But the table was still created by hand-applied SQL rather than by
# manage.py migrate -- AuthRouter.allow_migrate returns False for sales_app on
# the default database -- so this must be hand-applied to production too.
# Deploys never run migrate.
#
# Hand-apply:
#   ALTER TABLE households
#   ADD COLUMN IF NOT EXISTS refresh_requested_at timestamptz NULL;

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0034_financial_status_data_as_of"),
    ]

    operations = [
        migrations.AddField(
            model_name="household",
            name="refresh_requested_at",
            field=models.DateTimeField(
                blank=True,
                help_text=(
                    "When linking asked for both members' files to be "
                    "re-pulled onto one date. NULL for the 15,584 households "
                    "linked before this existed. Satisfied when every member's "
                    "data_as_of reaches it."
                ),
                null=True,
            ),
        ),
    ]
