"""EXSTNGIMPL-389 -- the legal page's TILA payment example.

Both books printed "$300,000 at 6.75% (7.02% APR) ... $1,946.49" as typed
text. $300,000 at 6.75% over 360 months is $1,945.79, and the rate never
followed the base rate the portal sets. The figures now come from
sales_app/tila_example.py through one partial both books include.

2026-10-21 (single source of truth, wave 2): the example uses the engine's APR
basis -- 4% prepaid finance charges (services.APR_CLOSING_COST_RATE) and
services.annual_percentage_rate -- instead of 2 discount points, and prints
rates to 3 decimals and the payment in whole dollars (figures.py).
"""

from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.services import (
    APR_CLOSING_COST_RATE,
    annual_percentage_rate,
    calculate_payment_without_escrow,
)
from sales_app.tila_example import (
    EXAMPLE_LOAN_AMOUNT,
    EXAMPLE_TERM_MONTHS,
    build_tila_example,
)


def monthly_payment(annual_rate, months, principal):
    return calculate_payment_without_escrow(annual_rate, principal, months)


TEMPLATES = Path(settings.BASE_DIR) / "templates"
BOOK_LEGAL_TEMPLATES = (
    "pdf_book.html",
    "partials/short_book/legal_disclosure_page.html",
)


class PaymentTests(SimpleTestCase):
    def test_pmt_to_the_cent(self):
        self.assertEqual(round(monthly_payment(0.0675, 360, 300_000), 2), 1945.79)

    def test_the_printed_figure_was_wrong(self):
        self.assertNotEqual(round(monthly_payment(0.0675, 360, 300_000), 2), 1946.49)

    def test_other_known_values(self):
        self.assertEqual(round(monthly_payment(0.07, 360, 300_000), 2), 1995.91)
        self.assertEqual(round(monthly_payment(0.06875, 360, 300_000), 2), 1970.79)


class AprTests(SimpleTestCase):
    def test_apr_repays_the_amount_financed(self):
        """The defining property: at the APR, the payment exactly amortizes
        the loan net of the engine's 4% prepaid finance charge."""
        example = build_tila_example(0.0675)
        financed = 300_000 * (1 - APR_CLOSING_COST_RATE)
        payment = monthly_payment(0.0675, 360, 300_000)
        self.assertAlmostEqual(
            monthly_payment(example["apr"], 360, financed), payment, places=6
        )

    def test_the_engines_basis_on_675(self):
        example = build_tila_example(0.0675)
        self.assertEqual(example["finance_charge"], Decimal("12000"))
        self.assertEqual(example["finance_charge_percent"], 4)
        self.assertEqual(example["apr_percent"], Decimal("7.153"))
        self.assertAlmostEqual(
            example["apr"],
            annual_percentage_rate(288_000, monthly_payment(0.0675, 360, 300_000), 360),
            places=12,
        )

    def test_apr_is_above_the_note_rate(self):
        for rate in (0.055, 0.0675, 0.07125, 0.08):
            example = build_tila_example(rate)
            self.assertGreater(example["apr_percent"], example["rate"] * 100)


class BuildExampleTests(SimpleTestCase):
    def test_display_strings(self):
        example = build_tila_example(0.0675)
        self.assertTrue(example["from_base_rate"])
        self.assertEqual(example["rate_display"], "6.750%")
        self.assertEqual(example["apr_display"], "7.153%")
        self.assertEqual(example["payment_display"], "$1,946")
        self.assertEqual(example["loan_amount_display"], "$300,000")
        self.assertEqual(example["term_months"], EXAMPLE_TERM_MONTHS)
        self.assertEqual(EXAMPLE_LOAN_AMOUNT, 300_000)

    def test_follows_the_base_rate(self):
        example = build_tila_example(Decimal("0.07000"))  # BaseRate.base_rate shape
        self.assertEqual(example["rate_display"], "7.000%")
        self.assertEqual(example["payment_display"], "$1,996")

    def test_three_decimal_rate(self):
        self.assertEqual(build_tila_example(0.06875)["rate_display"], "6.875%")

    def test_unusable_rates_fall_back_to_static_example(self):
        for bad in (None, 0, -0.01, 6.75, "abc", True, float("nan")):
            with self.subTest(bad=bad):
                example = build_tila_example(bad)
                self.assertFalse(example["from_base_rate"])
                self.assertEqual(example["rate_display"], "6.750%")
                self.assertEqual(example["payment_display"], "$1,946")
                self.assertEqual(example["apr_display"], "7.153%")


class TemplateTests(SimpleTestCase):
    def test_no_hard_coded_example_left_in_templates(self):
        for path in TEMPLATES.rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=str(path.relative_to(TEMPLATES))):
                self.assertNotIn("1,946.49", text)
                self.assertNotIn("7.02%", text)

    def test_both_books_use_the_shared_partial(self):
        for name in BOOK_LEGAL_TEMPLATES:
            text = (TEMPLATES / name).read_text(encoding="utf-8")
            with self.subTest(template=name):
                for part in ("apr", "points", "payment"):
                    self.assertIn(
                        f'{{% include "partials/print_legal_tila_example.html" with part="{part}" %}}',
                        text,
                    )

    def test_short_book_legal_page_renders_the_example(self):
        html = render_to_string(
            "partials/short_book/legal_disclosure_page.html",
            {"tila_example": build_tila_example(0.07)},
        ).replace("\xa0", " ")
        self.assertIn(
            "A $300,000 loan with a 30-year fixed rate of 7.000% (7.409% APR) would "
            "result in 360 monthly payments of $1,996, excluding taxes and insurance.",
            html,
        )
        self.assertIn(
            "The advertised rate of 7.000% assumes prepaid finance charges "
            "(closing costs) of 4% of the loan amount",
            html,
        )
        self.assertIn("applicable fees, is 7.409%.", html)
        self.assertNotIn("1,946.49", html)
