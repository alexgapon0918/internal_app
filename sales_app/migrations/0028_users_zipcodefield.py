# EXSTNGIMPL-323: Users.zip_code is ZipCodeField (CharField subclass).
#
# Users is managed=False — Django must not believe it owns the table. The live
# column is already varchar(5) on production (0020). This migration:
#   * updates migration *state* to ZipCodeField
#   * only runs DDL when zip_code has drifted to a numeric type (casts to text
#     without inventing leading zeros — backfill_truncated_zip_codes does the
#     state-validated repair)
#
# Renumbered 0023 -> 0028 and re-pointed onto 0027_elementix_prospect. As
# 0023 depending on 0022_heloc_balance it was a SECOND leaf of the graph
# alongside 0027, and Django refuses to run at all with two leaves:
#
#   CommandError: Conflicting migrations detected; multiple leaf nodes in the
#   migration graph: (0023_users_zipcodefield, 0027_elementix_prospect ...)
#
# That turned beanstalk red the moment #291 merged and skipped every deploy
# after it. Moving it to the end of the chain is behaviour-preserving: nothing
# in 0023_property_records..0027 touches users.zip_code, so the resulting
# field state is identical.

import sales_app.utils.fields
from django.db import migrations


FORWARD_NUMERIC_TO_VARCHAR = r"""
DO $$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM information_schema.columns
    WHERE table_schema = current_schema()
      AND table_name = 'users'
      AND column_name = 'zip_code'
      AND data_type IN (
        'integer', 'bigint', 'smallint', 'numeric',
        'double precision', 'real'
      )
  ) THEN
    -- Cast only. Do NOT lpad here: that would turn truncated 1720 into a
    -- guessed 01720 (or worse) with no city/state check.
    ALTER TABLE users
      ALTER COLUMN zip_code TYPE varchar(5)
      USING left(zip_code::text, 5);
  END IF;
END $$;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0027_elementix_prospect"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=FORWARD_NUMERIC_TO_VARCHAR,
                    reverse_sql=migrations.RunSQL.noop,
                ),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="users",
                    name="zip_code",
                    field=sales_app.utils.fields.ZipCodeField(
                        blank=True,
                        help_text="Home ZIP code.",
                        max_length=5,
                        null=True,
                    ),
                ),
            ],
        ),
    ]
