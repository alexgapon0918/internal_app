# EXSTNGIMPL-47: record what the pipeline knew, instead of discarding it.
#
# Four additive nullable columns on financial_status. NULL is the existing state
# for every one of the ~229k rows and means "never evaluated", so nothing changes
# until the next pipeline load writes them.
#
# RunSQL rather than AddField because financial_status is managed = False and
# owned by the calculations pipeline -- the same reason 0005, 0011, 0020, 0032
# and 0034 use raw SQL. AddField would make Django believe it owns the table.
# The model gains the fields in state only, which is what the
# SeparateDatabaseAndState wrapper expresses: the DB half is the ALTER, the
# state half tells the migration graph the model has them so later
# makemigrations runs do not re-propose them.
#
# Hand-applied to production (deploy never runs migrate). IF NOT EXISTS /
# IF EXISTS so re-running is safe, and the pipeline's INSERTs name their columns
# explicitly, so it will not trip over the new ones.
#
# The partial index carries the queue's only query: needs_review is TRUE for a
# small minority (27,760 of 225,462 measured on prod), so a partial index is a
# fraction of the size of a full one and is the only thing the review page reads.
#
# ⚠️ NUMBERING: open PR #342 (EXSTNGIMPL-339) also adds a 0036, and both depend
# on 0035. Two migrations sharing a parent give the graph two leaves, which
# blocks every deploy until someone merges them by hand -- exactly what the note
# in 0034 describes. Whichever of the two merges second must be renumbered to
# 0037 and re-pointed at the other.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0035_household_refresh_requested_at"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(
                    sql=(
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS original_loan_date_imputed boolean NULL; "
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS mortgage_current_rate_imputed boolean NULL; "
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS needs_review boolean NULL; "
                        "ALTER TABLE financial_status "
                        "ADD COLUMN IF NOT EXISTS review_reasons text NULL; "
                        "CREATE INDEX IF NOT EXISTS idx_financial_status_needs_review "
                        "ON financial_status (user_id) WHERE needs_review;"
                    ),
                    reverse_sql=(
                        "DROP INDEX IF EXISTS idx_financial_status_needs_review; "
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS review_reasons; "
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS needs_review; "
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS mortgage_current_rate_imputed; "
                        "ALTER TABLE financial_status "
                        "DROP COLUMN IF EXISTS original_loan_date_imputed;"
                    ),
                ),
            ],
            state_operations=[
                migrations.AddField(
                    model_name="financialstatus",
                    name="original_loan_date_imputed",
                    field=models.BooleanField(
                        blank=True,
                        help_text=(
                            "TRUE = Step 5.8 manufactured original_loan_date "
                            "from a median rather than reading it. NULL = "
                            "unknown (Step 5.8 did not run)."
                        ),
                        null=True,
                    ),
                ),
                migrations.AddField(
                    model_name="financialstatus",
                    name="mortgage_current_rate_imputed",
                    field=models.BooleanField(
                        blank=True,
                        help_text=(
                            "TRUE = Step 5.8 manufactured mortgage_current_rate "
                            "from a median rather than reading it. NULL = "
                            "unknown (Step 5.8 did not run)."
                        ),
                        null=True,
                    ),
                ),
                migrations.AddField(
                    model_name="financialstatus",
                    name="needs_review",
                    field=models.BooleanField(
                        blank=True,
                        help_text=(
                            "TRUE = a reason was found (see review_reasons). "
                            "FALSE = checked and clean. NULL = never evaluated."
                        ),
                        null=True,
                    ),
                ),
                migrations.AddField(
                    model_name="financialstatus",
                    name="review_reasons",
                    field=models.TextField(
                        blank=True,
                        help_text=(
                            'Comma-separated reason codes, e.g. '
                            '"missing_purchase_date,name_mismatch". NULL when '
                            "there are none."
                        ),
                        null=True,
                    ),
                ),
            ],
        ),
    ]
