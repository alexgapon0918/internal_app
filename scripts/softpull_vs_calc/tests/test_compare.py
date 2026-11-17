"""Unit tests for the EXSTNGIMPL-204 comparison rules.

Every expected value here is computed by hand in the test body or its docstring,
so a test failing means the code disagrees with arithmetic rather than with an
earlier run of itself.

Run with:  python -m pytest scripts/softpull_vs_calc/tests -q
"""

from __future__ import annotations

import datetime as dt
import unittest

from scripts.softpull_vs_calc import compare, config, controls, pipeline_side
from scripts.softpull_vs_calc.pipeline_side import sum_cols, to_float
from scripts.softpull_vs_calc.roster import email_key, phone_key


def entry(category, balance=None, payment=None, source=None, include=True, day=15):
    return {
        "id": 1,
        "category": category,
        "balance_amount": balance,
        "payment_amount": payment,
        "source": source,
        "flag_for_including": include,
        "created_at": dt.date(2026, 6, day),
    }


class FakeUser:
    def __init__(self, entries, user_id=1):
        self.user_id = user_id
        self.entries = entries

    @property
    def pull_dates(self):
        return sorted({e["created_at"] for e in self.entries})

    @property
    def last_pull(self):
        return self.pull_dates[-1]

    @property
    def is_prefi(self):
        return any((e.get("source") or "") == "prefi" for e in self.entries)

    @property
    def stratum(self):
        return "prefi" if self.is_prefi else "rep_entered"

    @property
    def excluded_rows(self):
        return sum(1 for e in self.entries if e["flag_for_including"] is False)


class JoinKeyTests(unittest.TestCase):
    def test_phone_key_takes_last_ten_digits(self):
        # All four spellings are the same line: 555-867-5309 with and without a
        # country code and punctuation.
        for raw in ("5558675309", "1-555-867-5309", "(555) 867-5309", "+1 555 867 5309"):
            self.assertEqual(phone_key(raw), "5558675309", raw)

    def test_phone_key_rejects_short_numbers(self):
        # Fewer than ten digits is no key at all. Returning a truncated string
        # would let "867-5309" collide with any number ending in those digits.
        for raw in ("8675309", "555", "", None, "abc"):
            self.assertIsNone(phone_key(raw), raw)

    def test_email_key_normalises_and_rejects_blank(self):
        self.assertEqual(email_key("  Zaur@Example.COM "), "zaur@example.com")
        self.assertIsNone(email_key("   "))
        self.assertIsNone(email_key(None))


class CoercionTests(unittest.TestCase):
    def test_blank_is_none_not_zero(self):
        # The distinction the whole report rests on: "the pipeline reported
        # nothing" is not "the client owes nothing".
        for raw in ("", "   ", "-", "N/A", "None", None):
            self.assertIsNone(to_float(raw), raw)

    def test_currency_formatting_and_parens_negative(self):
        self.assertEqual(to_float("$1,234.50"), 1234.50)
        self.assertEqual(to_float("(250)"), -250.0)
        self.assertEqual(to_float("0"), 0.0)

    def test_sum_cols_ignores_blanks_but_keeps_none_when_all_absent(self):
        row = {"a": "450", "b": ""}
        self.assertEqual(sum_cols(row, ("a", "b")), 450.0)
        self.assertIsNone(sum_cols({"a": "", "b": ""}, ("a", "b")))


class AggregationTests(unittest.TestCase):
    def test_sums_multiple_rows_per_category(self):
        # 1200 + 800 = 2000 balance; 40 + 25 = 65 payment.
        got = compare.aggregate_soft_pull(
            [entry("revolving", 1200, 40), entry("revolving", 800, 25)]
        )
        self.assertEqual(got["revolving"]["balance"], 2000.0)
        self.assertEqual(got["revolving"]["payment"], 65.0)
        self.assertEqual(got["revolving"]["rows"], 2)

    def test_null_balance_with_known_payment_stays_null(self):
        # SoftPullEntry permits a payment with no balance. The balance must come
        # back None, not 0, or the client reads as debt-free while paying $300.
        got = compare.aggregate_soft_pull([entry("student_loan", None, 300)])
        self.assertIsNone(got["student_loan"]["balance"])
        self.assertEqual(got["student_loan"]["payment"], 300.0)

    def test_partial_nulls_sum_only_the_present_values(self):
        # 500 + (null) = 500, not null and not 500+0 treated as complete.
        got = compare.aggregate_soft_pull(
            [entry("auto_loan", 500, 100), entry("auto_loan", None, 150)]
        )
        self.assertEqual(got["auto_loan"]["balance"], 500.0)
        self.assertEqual(got["auto_loan"]["payment"], 250.0)

    def test_excluded_rows_are_counted_in_the_totals(self):
        # flag_for_including is a decision about the offer, not about what the
        # bureau said, so the balance is 1000 + 500 = 1500.
        got = compare.aggregate_soft_pull(
            [entry("revolving", 1000, 30), entry("revolving", 500, 20, include=False)]
        )
        self.assertEqual(got["revolving"]["balance"], 1500.0)


class ThresholdTests(unittest.TestCase):
    """Balance tol: max($50, 2%). Payment tol: max($25, 5%)."""

    def test_balance_within_dollar_floor_is_a_match(self):
        # $40 off a $1,000 balance: under the $50 floor, so a match even though
        # 4% exceeds the 2% share.
        self.assertFalse(compare.is_mismatch(1000.0, 1040.0, "balance"))

    def test_balance_over_both_arms_is_a_mismatch(self):
        # $60 off $1,000 = 6%: over $50 AND over 2%.
        self.assertTrue(compare.is_mismatch(1000.0, 1060.0, "balance"))

    def test_balance_over_dollars_but_under_share_is_a_match(self):
        # $60 off $400,000 = 0.015%: over the floor, under the share.
        self.assertFalse(compare.is_mismatch(400000.0, 400060.0, "balance"))

    def test_payment_boundary_is_inclusive_on_the_dollar_floor(self):
        # Exactly $25 off is not a mismatch; a cent more is, given 5% of $100 is
        # $5 and so the share arm is already exceeded.
        self.assertFalse(compare.is_mismatch(100.0, 125.0, "payment"))
        self.assertTrue(compare.is_mismatch(100.0, 125.01, "payment"))

    def test_symmetric_in_direction(self):
        # Understating must be judged the same as overstating.
        self.assertTrue(compare.is_mismatch(1000.0, 940.0, "balance"))
        self.assertFalse(compare.is_mismatch(1000.0, 960.0, "balance"))

    def test_zero_reference_falls_back_to_the_dollar_floor(self):
        # A reported $0 makes the share undefined. $900 against $0 is a
        # mismatch; $10 against $0 is inside the floor.
        self.assertTrue(compare.is_mismatch(0.0, 900.0, "payment"))
        self.assertFalse(compare.is_mismatch(0.0, 10.0, "payment"))

    def test_missing_either_side_is_not_comparable(self):
        self.assertIsNone(compare.is_mismatch(None, 100.0, "balance"))
        self.assertIsNone(compare.is_mismatch(100.0, None, "balance"))


class PlugDetectorTests(unittest.TestCase):
    """financial_module.py:71-76 assigns ALL26 minus components to installment."""

    def _row(self, installment, mortgage=1000.0, revolving=200.0):
        return {
            config.PLUG_TARGET_COL: str(installment),
            "Monthly Mortgage Payment": str(mortgage),
            "Monthly Revolving Debt Payment": str(revolving),
            "Auto Loan: Highest Payment": "",
            "Auto Loan: Second Highest Payment": "",
            "Student Loan: Payment": "",
            "Home Equity: Monthly Payment For All Balances": "",
        }

    def test_fires_when_installment_equals_the_residual(self):
        # Components 1000 + 200 = 1200. ALL26 2023 => residual 823, the exact
        # figure from the May 2026 ticket comment.
        self.assertTrue(compare.detect_installment_plug(self._row(823.0), all26=2023.0))

    def test_does_not_fire_on_a_genuine_installment_payment(self):
        # Components 1200, ALL26 2023 => residual 823, but the emitted figure is
        # 450, so this is a real parsed payment.
        self.assertFalse(compare.detect_installment_plug(self._row(450.0), all26=2023.0))

    def test_does_not_fire_without_all26(self):
        self.assertFalse(compare.detect_installment_plug(self._row(823.0), all26=None))

    def test_does_not_fire_when_the_residual_is_negative(self):
        # ALL26 below the component sum cannot produce a positive plug.
        self.assertFalse(compare.detect_installment_plug(self._row(823.0), all26=900.0))

    def test_does_not_fire_on_a_zero_installment_payment(self):
        self.assertFalse(compare.detect_installment_plug(self._row(0.0), all26=2023.0))

    def test_tolerates_sub_cent_float_noise(self):
        # Residual 823.0 vs an emitted 823.004 is the same number through a
        # float round-trip.
        self.assertTrue(compare.detect_installment_plug(self._row(823.004), all26=2023.0))


class AutoPaymentTests(unittest.TestCase):
    def test_auto_payment_sums_highest_and_second_and_flags_the_approximation(self):
        # The pipeline stores no auto payment total: 450 + 310 = 760.
        row = {
            "Auto Loan: All Open Balances": "22000",
            "Auto Loan: Highest Payment": "450",
            "Auto Loan: Second Highest Payment": "310",
        }
        balance, payment, bal_flags, pay_flags = compare.pipeline_values(row, "auto_loan")
        self.assertEqual(balance, 22000.0)
        self.assertEqual(payment, 760.0)
        self.assertIn(compare.APPROX_AUTO, pay_flags)
        self.assertEqual(bal_flags, [])

    def test_second_mortgage_payment_is_unmappable_not_zero(self):
        row = {"Estimated 2nd Mortgage: (If Heloc Is 2 mortgage)": "48000"}
        balance, payment, bal_flags, pay_flags = compare.pipeline_values(
            row, "second_mortgage"
        )
        self.assertEqual(balance, 48000.0)
        self.assertIsNone(payment)
        self.assertIn(compare.UNMAPPABLE, pay_flags)
        # The balance IS mappable, so it must not inherit the payment's gap.
        self.assertEqual(bal_flags, [])


class UnpopulatedColumnTests(unittest.TestCase):
    """A column the pipeline never fills is a coverage gap, not a zero."""

    def test_detects_a_column_that_is_blank_or_zero_on_every_row(self):
        rows = [
            {"a": "", "b": "100"},
            {"a": "0", "b": "0"},
            {"a": "0.00", "b": "250"},
        ]
        got = pipeline_side.unpopulated_columns(rows, ("a", "b"))
        self.assertEqual(got, {"a"})  # b has real values on two rows

    def test_a_single_real_value_rescues_a_column(self):
        rows = [{"a": "0"}, {"a": "0"}, {"a": "0.01"}]
        self.assertEqual(pipeline_side.unpopulated_columns(rows, ("a",)), set())

    def test_unpopulated_balance_is_dropped_not_returned_as_zero(self):
        # This is the auto-loan case: the pipeline emits nothing because the
        # vendor file has no auto columns. Returning 0 would score a client's
        # real $22,000 car loan as a $22,000 error by the calculation.
        row = {"Auto Loan: All Open Balances": "", "Auto Loan: Highest Payment": "0"}
        balance, payment, bal_flags, pay_flags = compare.pipeline_values(
            row,
            "auto_loan",
            unpopulated=frozenset(
                {
                    "Auto Loan: All Open Balances",
                    "Auto Loan: Highest Payment",
                    "Auto Loan: Second Highest Payment",
                }
            ),
        )
        self.assertIsNone(balance)
        self.assertIsNone(payment)
        self.assertIn(compare.UNPOPULATED, bal_flags)
        self.assertIn(compare.UNPOPULATED, pay_flags)

    def test_partially_unpopulated_auto_payment_still_scores(self):
        # Only the second-highest column is dead; the highest still carries a
        # figure, so the comparison keeps it rather than discarding the side.
        row = {"Auto Loan: Highest Payment": "450", "Auto Loan: Second Highest Payment": "0"}
        _balance, payment, _bf, pay_flags = compare.pipeline_values(
            row, "auto_loan", unpopulated=frozenset({"Auto Loan: Second Highest Payment"})
        )
        self.assertEqual(payment, 450.0)
        self.assertNotIn(compare.UNPOPULATED, pay_flags)

    def test_unpopulated_record_is_a_coverage_gap_not_a_mismatch(self):
        record = compare.Record(
            user_id=1, batch="root", stratum="prefi",
            pull_date=dt.date(2026, 6, 20), batch_date=dt.date(2026, 6, 17),
            category="auto_loan", side="payment",
            soft_value=450.0, rerun_value=None, frozen_value=None,
            flags=[compare.UNPOPULATED],
        )
        self.assertFalse(record.comparable)
        self.assertTrue(record.coverage_gap)
        self.assertIsNone(record.mismatch)

    def test_unpopulated_records_are_excluded_from_the_mismatch_rate(self):
        # Two scorable records (one bad) plus two coverage gaps. The rate must
        # be 1/2, not 3/4 -- the gaps are not wrong answers.
        def rec(soft, pipe, flags):
            return compare.Record(
                user_id=1, batch="root", stratum="prefi",
                pull_date=dt.date(2026, 6, 20), batch_date=dt.date(2026, 6, 17),
                category="revolving", side="balance",
                soft_value=soft, rerun_value=pipe, frozen_value=pipe, flags=list(flags),
            )
        records = [
            rec(1000.0, 1000.0, []),
            rec(1000.0, 5000.0, []),
            rec(450.0, None, [compare.UNPOPULATED]),
            rec(450.0, None, [compare.UNMAPPABLE]),
        ]
        bad, total, rate = controls.mismatch_rate(records)
        self.assertEqual((bad, total), (1, 2))
        self.assertAlmostEqual(rate, 0.5)


class RecordTests(unittest.TestCase):
    def test_skew_days_and_near_in_time(self):
        record = compare.Record(
            user_id=1, batch="root", stratum="prefi",
            pull_date=dt.date(2026, 9, 1), batch_date=dt.date(2026, 6, 17),
            category="revolving", side="balance",
            soft_value=1000.0, rerun_value=1000.0, frozen_value=1000.0,
        )
        self.assertEqual(record.skew_days, 76)  # Jun 17 -> Sep 1
        self.assertTrue(record.near_in_time)

    def test_far_out_of_time_is_excluded_from_the_headline(self):
        record = compare.Record(
            user_id=1, batch="root", stratum="prefi",
            pull_date=dt.date(2026, 10, 8), batch_date=dt.date(2026, 6, 17),
            category="revolving", side="balance",
            soft_value=1000.0, rerun_value=1000.0, frozen_value=1000.0,
        )
        self.assertEqual(record.skew_days, 113)
        self.assertFalse(record.near_in_time)

    def test_delta_sign_means_the_pipeline_overstates(self):
        record = compare.Record(
            user_id=1, batch="root", stratum="prefi",
            pull_date=dt.date(2026, 6, 20), batch_date=dt.date(2026, 6, 17),
            category="revolving", side="balance",
            soft_value=1000.0, rerun_value=1250.0, frozen_value=1250.0,
        )
        self.assertEqual(record.delta, 250.0)
        self.assertAlmostEqual(record.delta_pct, 0.25)
        self.assertTrue(record.mismatch)

    def test_drift_control_compares_at_a_cent_not_at_the_report_tolerance(self):
        # A $40 drift hides under the $50 balance tolerance but is still a
        # change in the calculator, which is a different question.
        record = compare.Record(
            user_id=1, batch="root", stratum="prefi",
            pull_date=dt.date(2026, 6, 20), batch_date=dt.date(2026, 6, 17),
            category="revolving", side="balance",
            soft_value=1000.0, rerun_value=1000.0, frozen_value=1040.0,
        )
        self.assertFalse(record.frozen_matches_rerun)
        self.assertFalse(record.mismatch)

    def test_build_records_skips_categories_the_client_has_no_rows_for(self):
        # The client has revolving only. The pipeline also reports a mortgage
        # balance, but an absence is not a disagreement about a number.
        user = FakeUser([entry("revolving", 1000, 40)])
        rerun = {
            "Revolving Debt": "1000",
            "Monthly Revolving Debt Payment": "40",
            "Mortgage: Overall Balance": "350000",
            "Monthly Mortgage Payment": "2100",
            config.ROLLUP_BALANCE_COL: "351000",
            config.ROLLUP_PAYMENT_COL: "2140",
        }
        records = compare.build_records(
            user, "root", dt.date(2026, 6, 17), rerun, rerun, all26=None
        )
        categories = {r.category for r in records}
        self.assertEqual(categories, {"revolving", "ALL"})
        self.assertNotIn("mortgage", categories)

    def test_build_records_flags_multi_pull_and_excluded(self):
        user = FakeUser(
            [
                entry("revolving", 1000, 40, day=15),
                entry("revolving", 500, 20, include=False, day=28),
            ]
        )
        records = compare.build_records(
            user, "root", dt.date(2026, 6, 17), {}, {}, all26=None
        )
        flags = records[0].flags
        self.assertIn(compare.MULTI_PULL, flags)
        self.assertIn(compare.HAS_EXCLUDED, flags)
        # The latest pull date is the one compared against.
        self.assertEqual(records[0].pull_date, dt.date(2026, 6, 28))


class ControlTests(unittest.TestCase):
    def _records(self, pairs):
        return [
            compare.Record(
                user_id=i, batch="root", stratum="prefi",
                pull_date=dt.date(2026, 6, 20), batch_date=dt.date(2026, 6, 17),
                category="revolving", side="balance",
                soft_value=soft, rerun_value=pipe, frozen_value=pipe,
            )
            for i, (soft, pipe) in enumerate(pairs)
        ]

    def test_mismatch_rate_counts_only_comparable_records(self):
        records = self._records([(1000.0, 1000.0), (1000.0, 2000.0), (1000.0, None)])
        bad, total, rate = controls.mismatch_rate(records)
        self.assertEqual((bad, total), (1, 2))
        self.assertAlmostEqual(rate, 0.5)

    def test_shuffled_control_mismatches_when_clients_are_far_apart(self):
        # Four clients with wildly different balances, each matching its own
        # figure exactly. True pairing: 0% mismatch. Mispairing any of them
        # must mismatch, so the control rate has to be 100%.
        records = self._records(
            [(1000.0, 1000.0), (50000.0, 50000.0), (250000.0, 250000.0), (9000.0, 9000.0)]
        )
        self.assertEqual(controls.mismatch_rate(records)[2], 0.0)
        bad, total, rate = controls.shuffled_control(records)
        self.assertEqual(total, 4)
        self.assertEqual(rate, 1.0)

    def test_shuffled_control_gives_no_signal_when_everyone_is_identical(self):
        # If every client has the same balance, mispairing is undetectable and
        # the control rate is 0 -- the honest report of a measurement that
        # cannot discriminate.
        records = self._records([(1000.0, 1000.0)] * 4)
        self.assertEqual(controls.shuffled_control(records)[2], 0.0)

    def test_shuffled_control_never_pairs_a_record_with_itself(self):
        # A group of exactly two must swap, so both records get the other's
        # figure: 1000 vs 80000 and 80000 vs 1000, both mismatches.
        records = self._records([(1000.0, 1000.0), (80000.0, 80000.0)])
        bad, total, _ = controls.shuffled_control(records)
        self.assertEqual((bad, total), (2, 2))

    def test_shuffled_control_is_reproducible(self):
        records = self._records([(i * 1000.0, i * 1000.0) for i in range(1, 9)])
        first = controls.shuffled_control(records)
        second = controls.shuffled_control(records)
        self.assertEqual(first, second)

    def test_drift_control_rate(self):
        records = [
            compare.Record(
                user_id=1, batch="root", stratum="prefi",
                pull_date=dt.date(2026, 6, 20), batch_date=dt.date(2026, 6, 17),
                category="revolving", side="balance",
                soft_value=1.0, rerun_value=100.0, frozen_value=100.0,
            ),
            compare.Record(
                user_id=2, batch="root", stratum="prefi",
                pull_date=dt.date(2026, 6, 20), batch_date=dt.date(2026, 6, 17),
                category="revolving", side="balance",
                soft_value=1.0, rerun_value=100.0, frozen_value=175.0,
            ),
        ]
        agree, total, rate = controls.drift_control(records)
        self.assertEqual((agree, total), (1, 2))
        self.assertAlmostEqual(rate, 0.5)


if __name__ == "__main__":
    unittest.main()
