# 0081 (was 0064 on the branch; renumbered after main, 2026-10-24).
# "The Household is the dominant profile" (2026-10-21): the household's own
# figures, written by Django and read by the client Dashboard Lambda
# (lambdas/getgoodloanaiuser). See HouseholdProfile and
# docs/superpowers/specs/2026-10-21-household-dominant-profile-design.md.
#
# A new table this application owns, so a plain CreateModel, in the same
# database and router alias as `households` (sales_app -> "default").
#
# The contract says ON DELETE CASCADE at the DATABASE level, so that a
# household removed by hand-written SQL cannot leave an orphan row for the
# Lambda to read. Django only emulates CASCADE in the ORM, so the RunSQL below
# replaces the foreign key it creates with one that cascades.
#
# Hand-applied to production; deploy never runs migrate. Until it is, every
# reader and writer fails open (sales_app/household_sync.py): the portal and
# the Dashboard keep each person's own numbers. Hand-apply:
#
#   CREATE TABLE IF NOT EXISTS household_profiles (
#       household_id    bigint PRIMARY KEY
#                       REFERENCES households(id) ON DELETE CASCADE
#                       DEFERRABLE INITIALLY DEFERRED,
#       fields          jsonb NOT NULL,
#       member_user_ids jsonb NOT NULL,
#       computed_at     timestamptz NOT NULL,
#       version         smallint NOT NULL DEFAULT 1
#   );
#
# The Lambda's DB role needs SELECT on it (and on household_members).

import django.db.models.deletion
from django.db import migrations, models

_CASCADE_FK = """
DO $$
DECLARE c text;
BEGIN
    FOR c IN
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'household_profiles'::regclass AND contype = 'f'
    LOOP
        EXECUTE format('ALTER TABLE household_profiles DROP CONSTRAINT %I', c);
    END LOOP;
END $$;
ALTER TABLE household_profiles
    ADD CONSTRAINT household_profiles_household_id_fk
    FOREIGN KEY (household_id) REFERENCES households(id)
    ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0081_painpoint_profile_flags"),
    ]

    operations = [
        migrations.CreateModel(
            name="HouseholdProfile",
            fields=[
                (
                    "household",
                    models.OneToOneField(
                        db_column="household_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        primary_key=True,
                        related_name="profile",
                        serialize=False,
                        to="sales_app.household",
                    ),
                ),
                (
                    "fields",
                    models.JSONField(
                        help_text="financial_status-shaped overlay: the household's values."
                    ),
                ),
                (
                    "member_user_ids",
                    models.JSONField(
                        help_text="[primary_user_id, spouse_user_id] when computed."
                    ),
                ),
                ("computed_at", models.DateTimeField()),
                ("version", models.SmallIntegerField(db_default=1, default=1)),
            ],
            options={
                "db_table": "household_profiles",
                "managed": True,
            },
        ),
        migrations.RunSQL(_CASCADE_FK, reverse_sql=migrations.RunSQL.noop),
    ]
