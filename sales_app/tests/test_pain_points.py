"""EXSTNGIMPL-302: student loan debt pain point ($50K tiers)."""

import unittest
from decimal import Decimal

from pathlib import Path

from sales_app.pain_points import (
    STUDENT_LOAN_PAIN_MAX_LEVEL,
    STUDENT_LOAN_PAIN_TIER,
    student_loan_balance_from_rows,
    student_loan_pain_level,
    student_loan_pain_payload,
)

_TEMPLATES = Path(__file__).resolve().parents[2] / "templates"


class StudentLoanPainLevelTests(unittest.TestCase):
    def test_below_tier_is_not_a_pain_point(self):
        self.assertEqual(student_loan_pain_level(0), 0)
        self.assertEqual(student_loan_pain_level(49_999), 0)
        self.assertFalse(student_loan_pain_payload(49_999)["isPainPoint"])

    def test_exactly_one_tier(self):
        self.assertEqual(student_loan_pain_level(50_000), 1)
        self.assertEqual(student_loan_pain_level(STUDENT_LOAN_PAIN_TIER), 1)

    def test_ticket_examples(self):
        # $50k → 1x, $100k → 2x, $250k → 5x, $500k → 10x
        self.assertEqual(student_loan_pain_level(50_000), 1)
        self.assertEqual(student_loan_pain_level(100_000), 2)
        self.assertEqual(student_loan_pain_level(250_000), 5)
        self.assertEqual(student_loan_pain_level(500_000), 10)

    def test_floor_division(self):
        self.assertEqual(student_loan_pain_level(99_999), 1)
        self.assertEqual(student_loan_pain_level(149_999), 2)

    def test_payload_shape(self):
        payload = student_loan_pain_payload(Decimal("175000"))
        self.assertEqual(payload["balance"], 175000.0)
        self.assertEqual(payload["level"], 3)
        self.assertEqual(payload["multiplier"], 3)
        self.assertTrue(payload["isPainPoint"])

    def test_none_and_invalid(self):
        self.assertEqual(student_loan_pain_level(None), 0)
        self.assertEqual(student_loan_pain_level(""), 0)
        self.assertEqual(student_loan_pain_level("not-a-number"), 0)

    def test_nan_and_infinity_degrade_to_zero(self):
        for bad in ("nan", "NaN", "inf", "Infinity", "-inf", float("nan"), float("inf")):
            with self.subTest(value=bad):
                self.assertEqual(student_loan_pain_level(bad), 0)
                self.assertFalse(student_loan_pain_payload(bad)["isPainPoint"])

        self.assertEqual(student_loan_pain_level(Decimal("NaN")), 0)
        self.assertEqual(student_loan_pain_level(Decimal("Infinity")), 0)

    def test_overflow_magnitudes_degrade_to_zero(self):
        """is_finite() is True for 1e33; // then raises DivisionImpossible."""
        for huge in (1e33, 1e35, 1e308, Decimal("1E+40"), "1e33"):
            with self.subTest(value=huge):
                self.assertEqual(student_loan_pain_level(huge), 0)
                payload = student_loan_pain_payload(huge)
                self.assertFalse(payload["isPainPoint"])
                self.assertEqual(payload["level"], 0)

    def test_currency_and_comma_strings_parse(self):
        self.assertEqual(student_loan_pain_level("50,000"), 1)
        self.assertEqual(student_loan_pain_level("$50,000"), 1)
        self.assertEqual(student_loan_pain_level("125,500.00"), 2)
        self.assertTrue(student_loan_pain_payload("$50,000")["isPainPoint"])

    def test_absurd_balance_is_capped_not_19999x(self):
        level = student_loan_pain_level(999_999_999)
        self.assertEqual(level, STUDENT_LOAN_PAIN_MAX_LEVEL)
        self.assertLessEqual(level, STUDENT_LOAN_PAIN_MAX_LEVEL)
        self.assertTrue(student_loan_pain_payload(999_999_999)["isPainPoint"])

    def test_badge_templates_load_humanize(self):
        for name in ("household.html", "user_detail.html"):
            source = (_TEMPLATES / name).read_text()
            self.assertIn(
                "{% load humanize %}",
                source,
                f"{name} uses |intcomma and must load humanize",
            )


class StudentLoanBalanceFromRowsTests(unittest.TestCase):
    def test_sums_student_loans_including_unticked(self):
        rows = [
            {
                "category": "student_loan",
                "balance_amount": Decimal("80000"),
                "flag_for_including": False,
            },
            {
                "category": "student_loan",
                "balance_amount": Decimal("20000"),
                "flag_for_including": True,
            },
            {
                "category": "revolving",
                "balance_amount": Decimal("99999"),
                "flag_for_including": True,
            },
        ]
        self.assertEqual(student_loan_balance_from_rows(rows), Decimal("100000"))

    def test_joint_row_counted_once(self):
        # merge_entries already collapses joints to one row; we only sum rows.
        rows = [
            {
                "category": "student_loan",
                "balance_amount": Decimal("120000"),
                "is_joint": True,
                "flag_for_including": False,
            },
        ]
        self.assertEqual(student_loan_balance_from_rows(rows), Decimal("120000"))
        self.assertEqual(student_loan_pain_level(120_000), 2)


if __name__ == "__main__":
    unittest.main()
