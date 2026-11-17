"""EXSTNGIMPL-315: mortgage_current_rate stored as a decimal fraction.

The column holds a percent -- 3.00 means 3%. One import (2026-04-21, 10,836 of
the affected rows) wrote the fraction instead: 0.03 for 3%. The vendor column is
"Current Rate %" and the ingest stores it verbatim, so a percent-formatted
spreadsheet column lands as its raw value.

Scope matters more than it looks. The rule first drafted on the ticket was
``rate * 100 where 0 < rate < 0.5``, which would also rewrite the five rows
holding 0.13, 0.13, 0.25, 0.28 and 0.42 into 13%, 25%, 28% and 42% mortgages --
replacing an obviously broken number with a plausibly formatted absurd one.
Only values <= 0.09 multiply into a credible 1%-9%, so only those are touched.
Everything else is left for the unknown-rate fallback to handle.
"""

import unittest
from datetime import date, datetime
from decimal import Decimal

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from sales_app.management.commands.backfill_fraction_mortgage_rate import (
    FRACTION_MAX,
    backup_rows,
    batch_counts,
    fraction_rate_updates_for,
)


class FractionRateUpdatesTests(unittest.TestCase):
    def updates(self, *rates):
        rows = [(index, rate) for index, rate in enumerate(rates)]
        return fraction_rate_updates_for(rows)

    def test_scales_a_fraction_to_a_percent(self):
        self.assertEqual(self.updates(Decimal("0.03")), [(0, Decimal("3.00"))])

    def test_scales_the_whole_credible_band(self):
        self.assertEqual(
            self.updates(Decimal("0.01"), Decimal("0.09")),
            [(0, Decimal("1.00")), (1, Decimal("9.00"))],
        )

    def test_upper_bound_is_inclusive(self):
        self.assertEqual(FRACTION_MAX, Decimal("0.09"))

    def test_leaves_the_ambiguous_tail_alone(self):
        # The five real rows above the band. x100 would make them 13%-42%.
        self.assertEqual(
            self.updates(
                Decimal("0.13"), Decimal("0.25"), Decimal("0.28"), Decimal("0.42")
            ),
            [],
        )

    def test_leaves_values_at_or_above_half_alone(self):
        self.assertEqual(
            self.updates(Decimal("0.50"), Decimal("0.75"), Decimal("0.99")), []
        )

    def test_leaves_a_real_rate_alone(self):
        self.assertEqual(self.updates(Decimal("3.25"), Decimal("6.50")), [])

    def test_leaves_zero_alone(self):
        # 336 rows; they are an unknown-rate question, not a unit error.
        self.assertEqual(self.updates(Decimal("0")), [])

    def test_leaves_the_sentinel_alone(self):
        # -1 belongs to backfill_unknown_mortgage_rate.
        self.assertEqual(self.updates(Decimal("-1")), [])

    def test_leaves_null_alone(self):
        self.assertEqual(self.updates(None), [])

    def test_result_is_exact_to_two_places(self):
        # Decimal arithmetic, not float: 0.07 * 100 must not be 7.000000000001.
        ((_, rate),) = self.updates(Decimal("0.07"))
        self.assertEqual(str(rate), "7.00")


class BatchCountsTests(unittest.TestCase):
    """created_at is a DateField here, but the same column is a datetime in
    other environments/tables, so the summary must survive both."""

    def test_groups_plain_dates(self):
        rows = [
            (1, None, None, date(2026, 4, 21)),
            (2, None, None, date(2026, 4, 21)),
            (3, None, None, date(2026, 1, 22)),
        ]
        self.assertEqual(
            batch_counts(rows, {1, 2, 3}),
            {"2026-04-21": 2, "2026-01-22": 1},
        )

    def test_groups_datetimes(self):
        rows = [(1, None, None, datetime(2026, 4, 21, 13, 45))]
        self.assertEqual(batch_counts(rows, {1}), {"2026-04-21": 1})

    def test_ignores_rows_out_of_scope(self):
        rows = [(1, None, None, date(2026, 4, 21)), (2, None, None, date(2026, 4, 21))]
        self.assertEqual(batch_counts(rows, {1}), {"2026-04-21": 1})

    def test_tolerates_a_missing_date(self):
        rows = [(1, None, None, None)]
        self.assertEqual(batch_counts(rows, {1}), {})


class BackupRowsTests(unittest.TestCase):
    """The backfill rewrites 10,840 prod rows, so it must record what it
    overwrote. Without the old value a reversal would have to guess "divide by
    100 where the rate is 1-9", which would also hit every client who
    legitimately holds a 3% mortgage.
    """

    ROWS = [
        (11, Decimal("0.03"), 900, date(2026, 4, 21)),
        (12, Decimal("0.065"), 901, date(2026, 4, 21)),
        (13, Decimal("0.42"), 902, date(2026, 5, 20)),  # out of scope
        (14, Decimal("4.25"), 903, date(2026, 6, 1)),  # a real rate
    ]

    def test_records_old_and_new_for_every_row_it_will_change(self):
        updates = [(11, Decimal("3.00")), (12, Decimal("6.50"))]
        self.assertEqual(
            backup_rows(self.ROWS, updates),
            [
                (11, Decimal("0.03"), Decimal("3.00")),
                (12, Decimal("0.065"), Decimal("6.50")),
            ],
        )

    def test_excludes_rows_left_untouched(self):
        rows = backup_rows(self.ROWS, [(11, Decimal("3.00"))])
        self.assertEqual([r[0] for r in rows], [11])

    def test_is_empty_when_nothing_changes(self):
        self.assertEqual(backup_rows(self.ROWS, []), [])

    def test_old_value_is_the_exact_stored_decimal(self):
        # 0.065 must round-trip as 0.065, not 0.07 or 0.065000000001.
        ((_, old, _),) = backup_rows(self.ROWS, [(12, Decimal("6.50"))])
        self.assertEqual(str(old), "0.065")


class ApplyRequiresABackupTests(SimpleTestCase):
    """--apply rewrites prod rows, so it refuses to run without somewhere to
    record the previous values."""

    def test_apply_without_a_backup_path_is_refused(self):
        with self.assertRaises(CommandError) as caught:
            call_command("backfill_fraction_mortgage_rate", "--apply")
        self.assertIn("--write-backup-csv", str(caught.exception))

    def test_preview_does_not_need_one(self):
        # No CommandError: a bare run writes nothing, so it needs no backup.
        # (It reaches the database, which this test does not exercise further.)
        try:
            call_command("backfill_fraction_mortgage_rate", "--batch-size", "0")
        except CommandError as exc:
            self.assertIn("--batch-size", str(exc))
