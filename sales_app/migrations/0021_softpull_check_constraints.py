# Hand-written. Restores the two CHECK constraints on soft_pull_entries.
#
# WHY A NEW MIGRATION AND NOT AN EDIT TO 0020. 0020 had already been applied
# in an earlier CI run. Django records migrations by NAME, so editing an
# applied migration's body changes nothing -- it is simply skipped. Appending
# the constraint work to 0020 therefore looked correct locally (where 0020 had
# not yet run in that form) and silently did nothing in CI. Anything that must
# reach a database which already ran 0020 needs its own migration.
#
# WHAT WAS WRONG. soft_pull_entries is managed=True, but its table is created
# by RAW SQL in 0003 rather than by Django, so it drifts exactly like the
# managed=False tables. The CI database recorded 0015 as applied without ever
# gaining the CHECK constraint that migration declares. Two pre-existing
# rollback tests force a negative balance to prove a partial write rolls back;
# with no constraint, no IntegrityError is raised and those tests had silently
# stopped testing anything.
#
# ADD CONSTRAINT has no IF NOT EXISTS, so both are guarded by a DO block that
# also checks the table is present. Verified: skips cleanly when the table is
# absent, adds both when present, and runs twice with no error. Definitions
# copied verbatim from production, which has both.

from django.db import migrations

FORWARD = r"""
-- soft_pull_entries is managed=True, but its table is created by RAW SQL in
-- 0003 rather than by Django, so it drifts the same way the managed=False
-- tables do. CI's persistent test database recorded 0015 as applied without
-- ever gaining the CHECK constraint that migration declares, which made two
-- pre-existing rollback tests silently stop testing anything: they force a
-- negative balance to trigger an IntegrityError, and with no constraint no
-- error is raised. Definitions copied verbatim from production.
DO $$
BEGIN
    IF to_regclass('soft_pull_entries') IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM pg_constraint
                       WHERE conname = 'softpull_nonnegative_amounts') THEN
        ALTER TABLE soft_pull_entries ADD CONSTRAINT softpull_nonnegative_amounts
            CHECK (((balance_amount >= 0) OR (balance_amount IS NULL))
               AND ((payment_amount >= 0) OR (payment_amount IS NULL)));
    END IF;
    IF to_regclass('soft_pull_entries') IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM pg_constraint
                       WHERE conname = 'soft_pull_entries_category_check') THEN
        ALTER TABLE soft_pull_entries ADD CONSTRAINT soft_pull_entries_category_check
            CHECK ((category)::text = ANY (ARRAY['mortgage','second_mortgage','heloc',
                'revolving','installment','auto_loan','student_loan']::text[]));
    END IF;
END $$;

"""


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0020_reconcile_unmanaged_tables"),
    ]

    operations = [
        migrations.RunSQL(sql=FORWARD, reverse_sql=migrations.RunSQL.noop),
    ]
