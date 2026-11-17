# EXSTNGIMPL-340: add the "collections" soft-pull category.
#
# Two operations, and the second is the one that matters.
#
# AlterField only refreshes Django's copy of the choices; it emits no DDL for a
# CharField whose max_length is unchanged, so on its own this migration would
# look applied and every insert would still fail.
#
# The blocker is soft_pull_entries_category_check, a CHECK constraint that
# enumerates the seven original categories by name (added in 0013, restored in
# 0021 after CI drift). Postgres rejects 'collections' against it, so the
# constraint has to be dropped and rebuilt with the eighth value.
#
# Guarded the same way 0021 is, and for the same reason: soft_pull_entries is
# managed=True but its table is created by RAW SQL in 0003, so it drifts like
# the managed=False tables. Some databases have the constraint, some never
# gained it. DROP ... IF EXISTS covers both, and the rebuild is wrapped in a
# to_regclass check so this skips cleanly where the table is absent.
#
# Reverse re-narrows the constraint. It will fail if any 'collections' row
# exists by then, which is correct -- silently deleting client debt rows to make
# a rollback succeed would be worse than a failed rollback.

from django.db import migrations, models

FORWARD = r"""
DO $$
BEGIN
    IF to_regclass('soft_pull_entries') IS NOT NULL THEN
        ALTER TABLE soft_pull_entries
            DROP CONSTRAINT IF EXISTS soft_pull_entries_category_check;
        ALTER TABLE soft_pull_entries ADD CONSTRAINT soft_pull_entries_category_check
            CHECK ((category)::text = ANY (ARRAY['mortgage','second_mortgage','heloc',
                'revolving','installment','auto_loan','student_loan',
                'collections']::text[]));
    END IF;
END $$;
"""

REVERSE = r"""
DO $$
BEGIN
    IF to_regclass('soft_pull_entries') IS NOT NULL THEN
        ALTER TABLE soft_pull_entries
            DROP CONSTRAINT IF EXISTS soft_pull_entries_category_check;
        ALTER TABLE soft_pull_entries ADD CONSTRAINT soft_pull_entries_category_check
            CHECK ((category)::text = ANY (ARRAY['mortgage','second_mortgage','heloc',
                'revolving','installment','auto_loan','student_loan']::text[]));
    END IF;
END $$;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0032_financial_status_quoted_terms"),
    ]

    operations = [
        migrations.AlterField(
            model_name="softpullentry",
            name="category",
            field=models.CharField(
                choices=[
                    ("mortgage", "Mortgage"),
                    ("second_mortgage", "Second Mortgage"),
                    ("heloc", "HELOC"),
                    ("revolving", "Revolving"),
                    ("installment", "Installment"),
                    ("auto_loan", "Auto Loan"),
                    ("student_loan", "Student Loan"),
                    ("collections", "Collections, Judgements and Liens"),
                ],
                max_length=20,
            ),
        ),
        migrations.RunSQL(sql=FORWARD, reverse_sql=REVERSE),
    ]
