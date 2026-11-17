# EXSTNGIMPL-299: the fields the DSCR dashboard needs a rep to be able to fill.
#
# Hand-written rather than generated, and if you regenerate it note that
# makemigrations ALSO proposes two unrelated operations that must be removed:
#   - CreateModel FhaCalculation      (managed=False; state-only, creates no table)
#   - AlterField baserate.client_type (real, unrelated drift on base_rates)
#
# Same trim as 0014, 0018 and 0031, for the same reason: migration 0020 uses
# RunSQL rather than CreateModel/AddField for unmanaged tables precisely so
# Django does not believe it owns tables it does not. Those two are re-proposed
# on every run by design and are never to be applied. This migration is applied
# to production BY HAND -- the deploy pipeline never runs `migrate` -- so an
# unrelated ALTER must not ride along inside it.
#
# Everything here is additive. Three new columns on soft_pull_entries, five on
# property_entries, and one widened CHECK constraint. No existing column
# changes type, and no existing row changes value.
#
# The CHECK rebuild is the operation that matters, exactly as in 0033. The
# AlterField on `category` only refreshes Django's copy of the choices -- it
# emits no DDL for a CharField whose max_length is unchanged, so on its own
# this migration would look applied and every business-debt insert would still
# fail against soft_pull_entries_category_check, which enumerates the permitted
# categories by name.
#
# Guarded with to_regclass and DROP ... IF EXISTS the way 0021 and 0033 are:
# soft_pull_entries is managed=True but its table is created by RAW SQL in
# 0003, so it drifts like the managed=False tables and some databases never
# gained the constraint at all.
#
# Reverse re-narrows the constraint to the eight categories 0033 left. It will
# fail if any business-debt row exists by then, which is correct -- silently
# deleting a rep's entered debt to make a rollback succeed would be worse than
# a failed rollback.

from django.db import migrations, models

CATEGORIES_AFTER = (
    "'mortgage','second_mortgage','heloc','revolving','installment',"
    "'auto_loan','student_loan','collections',"
    "'business_loan','business_loc','equipment_loan'"
)

CATEGORIES_BEFORE = (
    "'mortgage','second_mortgage','heloc','revolving','installment',"
    "'auto_loan','student_loan','collections'"
)


def _rebuild_category_check(values):
    return r"""
DO $$
BEGIN
    IF to_regclass('soft_pull_entries') IS NOT NULL THEN
        ALTER TABLE soft_pull_entries
            DROP CONSTRAINT IF EXISTS soft_pull_entries_category_check;
        ALTER TABLE soft_pull_entries ADD CONSTRAINT soft_pull_entries_category_check
            CHECK ((category)::text = ANY (ARRAY[%s]::text[]));
    END IF;
END $$;
""" % values


# The two new soft_pull_entries columns are added with IF NOT EXISTS rather
# than through AddField, for the reason 0021 and 0033 guard their constraint
# work: this table is managed=True but its table is created by RAW SQL in 0003,
# so it drifts and different databases genuinely disagree about what it holds.
# The shared test database already carried both of these columns, added out of
# band, with django_migrations stopped at 0036 -- a plain AddField aborts the
# whole migration there and nothing after it lands.
#
# state_operations tells Django the model state these statements produce, so
# the migration graph stays correct and a later autodetector run does not
# re-propose them. The DDL is idempotent; the recorded state is not optional.
ADD_COLUMNS = r"""
DO $$
BEGIN
    IF to_regclass('soft_pull_entries') IS NOT NULL THEN
        ALTER TABLE soft_pull_entries
            ADD COLUMN IF NOT EXISTS interest_rate NUMERIC(6,3) NULL;
        ALTER TABLE soft_pull_entries
            ADD COLUMN IF NOT EXISTS ownership VARCHAR(8) NOT NULL DEFAULT 'personal';
    END IF;
END $$;
"""

DROP_COLUMNS = r"""
DO $$
BEGIN
    IF to_regclass('soft_pull_entries') IS NOT NULL THEN
        ALTER TABLE soft_pull_entries DROP COLUMN IF EXISTS interest_rate;
        ALTER TABLE soft_pull_entries DROP COLUMN IF EXISTS ownership;
    END IF;
END $$;
"""

# Same story for the range check: DROP ... IF EXISTS then ADD, so this is
# correct whether or not the drifted database already grew one.
ADD_RATE_CHECK = r"""
DO $$
BEGIN
    IF to_regclass('soft_pull_entries') IS NOT NULL THEN
        ALTER TABLE soft_pull_entries
            DROP CONSTRAINT IF EXISTS softpull_interest_rate_range;
        ALTER TABLE soft_pull_entries ADD CONSTRAINT softpull_interest_rate_range
            CHECK (interest_rate IS NULL
                   OR (interest_rate >= 0 AND interest_rate <= 100));
    END IF;
END $$;
"""

DROP_RATE_CHECK = r"""
DO $$
BEGIN
    IF to_regclass('soft_pull_entries') IS NOT NULL THEN
        ALTER TABLE soft_pull_entries
            DROP CONSTRAINT IF EXISTS softpull_interest_rate_range;
    END IF;
END $$;
"""


CATEGORY_CHOICES = [
    ("mortgage", "Mortgage"),
    ("second_mortgage", "Second Mortgage"),
    ("heloc", "HELOC"),
    ("revolving", "Revolving"),
    ("installment", "Installment"),
    ("auto_loan", "Auto Loan"),
    ("student_loan", "Student Loan"),
    ("collections", "Collections, Judgements and Liens"),
    ("business_loan", "Business Loan"),
    ("business_loc", "Business Line of Credit"),
    ("equipment_loan", "Equipment Loan"),
]


class Migration(migrations.Migration):

    dependencies = [
        ("sales_app", "0036_financial_status_review_flags"),
    ]

    operations = [
        # --- soft_pull_entries -------------------------------------------- #
        migrations.AlterField(
            model_name="softpullentry",
            name="category",
            field=models.CharField(choices=CATEGORY_CHOICES, max_length=20),
        ),
        migrations.RunSQL(
            sql=_rebuild_category_check(CATEGORIES_AFTER),
            reverse_sql=_rebuild_category_check(CATEGORIES_BEFORE),
        ),
        migrations.RunSQL(
            sql=ADD_COLUMNS,
            reverse_sql=DROP_COLUMNS,
            state_operations=[
                migrations.AddField(
                    model_name="softpullentry",
                    name="interest_rate",
                    field=models.DecimalField(
                        blank=True,
                        decimal_places=3,
                        help_text=(
                            "Annual rate as a percentage, e.g. 7.250. NULL "
                            "means unknown, not 0%."
                        ),
                        max_digits=6,
                        null=True,
                    ),
                ),
                migrations.AddField(
                    model_name="softpullentry",
                    name="ownership",
                    field=models.CharField(
                        choices=[
                            ("personal", "Personal"),
                            ("business", "Business"),
                        ],
                        default="personal",
                        help_text=(
                            "Who is liable for this debt. Defaults to personal "
                            "because every row that predates EXSTNGIMPL-299 "
                            "came from a consumer credit pull, which is what "
                            "personal means -- so the default is true of all "
                            "backfilled data rather than merely convenient."
                        ),
                        max_length=8,
                    ),
                ),
            ],
        ),
        migrations.RunSQL(
            sql=ADD_RATE_CHECK,
            reverse_sql=DROP_RATE_CHECK,
            state_operations=[
                migrations.AddConstraint(
                    model_name="softpullentry",
                    constraint=models.CheckConstraint(
                        check=(
                            models.Q(("interest_rate__isnull", True))
                            | (
                                models.Q(("interest_rate__gte", 0))
                                & models.Q(("interest_rate__lte", 100))
                            )
                        ),
                        name="softpull_interest_rate_range",
                    ),
                ),
            ],
        ),
        # --- property_entries --------------------------------------------- #
        migrations.AddField(
            model_name="propertyentry",
            name="monthly_taxes",
            field=models.DecimalField(
                blank=True, decimal_places=2, max_digits=15, null=True
            ),
        ),
        migrations.AddField(
            model_name="propertyentry",
            name="monthly_insurance",
            field=models.DecimalField(
                blank=True, decimal_places=2, max_digits=15, null=True
            ),
        ),
        migrations.AddField(
            model_name="propertyentry",
            name="monthly_hoa",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text=(
                    "Association dues. The amount `has_hoa` asserts the "
                    "existence of."
                ),
                max_digits=15,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="propertyentry",
            name="expenses_captured_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="propertyentry",
            name="source",
            field=models.CharField(
                default="prefi",
                help_text="prefi (vendor-supplied) | manual (rep-added).",
                max_length=16,
            ),
        ),
    ]
