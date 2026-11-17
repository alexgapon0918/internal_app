import unittest
from decimal import Decimal

from django.test import override_settings

from sales_app.client_types import (
    CONVENTIONAL_MAX_LTV,
    DEFAULT_MAX_LTV,
    FHA_CASHOUT_MAX_LTV,
    LEVEL_CASHOUT_GENERAL,
    LEVEL_CASHOUT,
    LEVEL_FHA,
    LEVEL_HELOC,
    LEVEL_IRRRL,
    DSCR_MAX_LTV,
    LEVEL_CONVENTIONAL,
    LEVEL_DSCR,
    LEVEL_PURCHASE,
    PORTAL_TYPE_CHOICES,
    current_loan_type_display,
    dscr_combined_mortgage_balance,
    dscr_combined_mortgage_payment,
    enrich_financial_data_for_dscr,
    is_dscr_level,
    is_fha_level,
    is_purchase_level,
    max_ltv_cap_for_level,
    supports_book_materials,
    supports_customer_dashboard,
    type_field_to_level,
)


class ClientTypesTests(unittest.TestCase):
    def test_type_field_to_level(self):
        self.assertEqual(type_field_to_level("DSCR"), LEVEL_DSCR)
        self.assertEqual(type_field_to_level("CONVENTIONAL"), LEVEL_CONVENTIONAL)
        self.assertEqual(type_field_to_level("PURCHASE"), LEVEL_PURCHASE)
        self.assertEqual(type_field_to_level("CASH-OUT"), 1)
        self.assertEqual(type_field_to_level("unknown", default=2), 2)

    def test_an_unchosen_type_is_fha_not_cash_out_or_conventional(self):
        """EXSTNGIMPL-337: this asserted 1 (cash-out) and that was the bug.

        Cash-out is a VA product, so a blank or unrecognised selector filed the
        client as a veteran in every printed document and priced them at the
        cash-out rate. jane then chose Conventional as the base category.

        ISA-19 (Salvador, 2026-10-20): the default program is VA or FHA
        cash-out. The views now default from the client's VA evidence
        (test_default_level); this function cannot see evidence, so its
        fallback is the no-evidence answer, FHA.
        """
        self.assertEqual(type_field_to_level(""), LEVEL_FHA)
        self.assertEqual(type_field_to_level(None), LEVEL_FHA)
        self.assertEqual(type_field_to_level("   "), LEVEL_FHA)
        self.assertEqual(type_field_to_level("NOT_A_PRODUCT"), LEVEL_FHA)

    def test_an_unchosen_type_no_longer_reads_as_a_va_product(self):
        """The property that matters, stated independently of the constant:
        whatever the default becomes, it must not be a level that resolves to
        the VA copy pack."""
        from sales_app.print_copy import resolve_print_variant

        self.assertNotEqual(resolve_print_variant(type_field_to_level("")), "va")

    def test_portal_type_choices_include_conventional_dscr_and_purchase(self):
        values = [value for value, _ in PORTAL_TYPE_CHOICES]
        self.assertIn("CONVENTIONAL", values)
        self.assertIn("DSCR", values)
        self.assertIn("PURCHASE", values)

    def test_is_dscr_level(self):
        self.assertTrue(is_dscr_level(5))
        self.assertFalse(is_dscr_level(1))
        self.assertFalse(is_dscr_level(None))

    def test_is_purchase_level(self):
        self.assertTrue(is_purchase_level(7))
        self.assertFalse(is_purchase_level(1))
        self.assertFalse(is_purchase_level(None))

    def test_purchase_skips_book_and_dashboard(self):
        self.assertFalse(supports_book_materials(LEVEL_PURCHASE))
        self.assertFalse(supports_customer_dashboard(LEVEL_PURCHASE))
        self.assertTrue(supports_book_materials(LEVEL_CONVENTIONAL))

    def test_fha_cashout_is_capped_at_80_percent(self):
        """ISA-08: HUD 4000.1 caps an FHA cash-out at 80%; it fell through to 100%."""
        self.assertEqual(FHA_CASHOUT_MAX_LTV, 0.8)
        self.assertEqual(max_ltv_cap_for_level(LEVEL_FHA), 0.8)
        self.assertEqual(max_ltv_cap_for_level("3"), 0.8)

    @override_settings(FHA_CASHOUT_LTV_CAP_ENABLED=False)
    def test_fha_cap_can_be_switched_off(self):
        self.assertEqual(max_ltv_cap_for_level(LEVEL_FHA), DEFAULT_MAX_LTV)

    def test_the_fha_cap_leaves_every_other_level_alone(self):
        expected = {
            LEVEL_CASHOUT: DEFAULT_MAX_LTV,
            LEVEL_IRRRL: DEFAULT_MAX_LTV,
            LEVEL_HELOC: 0.8,
            LEVEL_DSCR: DSCR_MAX_LTV,
            LEVEL_CONVENTIONAL: CONVENTIONAL_MAX_LTV,
            LEVEL_PURCHASE: DEFAULT_MAX_LTV,
            LEVEL_CASHOUT_GENERAL: CONVENTIONAL_MAX_LTV,
            None: DEFAULT_MAX_LTV,
        }
        for level, cap in expected.items():
            with self.subTest(level=level):
                self.assertEqual(max_ltv_cap_for_level(level), cap)

    def test_is_fha_level(self):
        self.assertTrue(is_fha_level(LEVEL_FHA))
        self.assertTrue(is_fha_level("3"))
        self.assertFalse(is_fha_level(LEVEL_CASHOUT))
        self.assertFalse(is_fha_level(None))
        self.assertFalse(is_fha_level("x"))

    def test_max_ltv_cap_for_level(self):
        self.assertEqual(max_ltv_cap_for_level(LEVEL_DSCR), DSCR_MAX_LTV)
        self.assertEqual(
            max_ltv_cap_for_level(LEVEL_CONVENTIONAL), CONVENTIONAL_MAX_LTV
        )
        self.assertEqual(max_ltv_cap_for_level(1), 1.0)
        self.assertEqual(max_ltv_cap_for_level(None), 1.0)

    def test_dscr_combined_mortgage_does_not_double_count_the_largest_loan(self):
        """EXSTNGIMPL-313: mortgageHighestBalance is not a second loan.

        calculate_soft_pull_totals writes mortgageOverallBalance as the SUM of
        the client's mortgage tradelines and mortgageHighestBalance as the MAX
        of that same set (views.py:7043-7048). This function used to add them
        together and call the result primary + investment, which counted the
        biggest mortgage twice. Same for the payment pair.
        """
        fd = {
            "level": 5,
            "mortgageOverallBalance": Decimal("100000"),
            "mortgageHighestBalance": Decimal("50000"),
            "mortgageMonthlyPayment": Decimal("800"),
            "mortgageHighestPayment": Decimal("400"),
        }
        self.assertEqual(dscr_combined_mortgage_balance(fd), 100000.0)
        self.assertEqual(dscr_combined_mortgage_payment(fd), 800.0)

    def test_dscr_combined_mortgage_adds_the_second_mortgage_once(self):
        fd = {
            "level": 5,
            "mortgageOverallBalance": Decimal("100000"),
            "mortgageHighestBalance": Decimal("50000"),
            "mortgageMonthlyPayment": Decimal("800"),
            "mortgageHighestPayment": Decimal("400"),
            "secondMortgageBalance": Decimal("25000"),
            "secondMortgageMonthlyPayment": Decimal("200"),
        }
        self.assertEqual(dscr_combined_mortgage_balance(fd), 125000.0)
        self.assertEqual(dscr_combined_mortgage_payment(fd), 1000.0)

    def test_enrich_emits_no_investment_mortgage_figures(self):
        """No data source distinguishes a primary from an investment mortgage.

        The credit report lists real-estate accounts flat, ungrouped
        (prefi/mapping.py), so from these aggregates an investment figure can
        only be a copy of the primary one and must not be emitted at all.

        The grouping itself now exists -- PropertyEntry preserves Properties[]
        and sales_app/dscr.py splits primary from doors for the DSCR dashboard
        (EXSTNGIMPL-299). That does not change this function: it reads the flat
        financial_status columns, which still cannot express the split.
        """
        fd = {
            "level": 5,
            "mortgageOverallBalance": Decimal("100000"),
            "mortgageHighestBalance": Decimal("50000"),
            "mortgageMonthlyPayment": Decimal("800"),
            "mortgageHighestPayment": Decimal("400"),
        }
        enriched = enrich_financial_data_for_dscr(fd)
        self.assertTrue(enriched["isDscrClient"])
        self.assertEqual(enriched["primaryMortgageBalance"], 100000.0)
        self.assertEqual(enriched["primaryMortgagePayment"], 800.0)
        self.assertEqual(enriched["combinedMortgageBalance"], 100000.0)
        self.assertEqual(enriched["combinedMortgagePayment"], 800.0)
        self.assertNotIn("investmentMortgageBalance", enriched)
        self.assertNotIn("investmentMortgagePayment", enriched)


class CurrentLoanTypeDisplayTests(unittest.TestCase):
    """EXSTNGIMPL-315: the Mortgage History "Loan Type" row.

    The row was a hardcoded "VA Loan" literal for all 225,462 clients.
    financial_status.loan_type exists but is NULL in all 229,065 rows, so the
    only signal available is FinancialStatus.level — the GoodLoan *program*,
    which implies the loan the client currently holds for the products that
    require one (an IRRRL refinances a VA loan, FHA streamline an FHA loan).

    Where the level does not imply an existing first mortgage type, this must
    return "" rather than guess. Guessing is what produced the bug.
    """

    def test_va_products_report_va_loan(self):
        self.assertEqual(current_loan_type_display(LEVEL_CASHOUT), "VA Loan")
        self.assertEqual(current_loan_type_display(LEVEL_IRRRL), "VA Loan")

    def test_fha_reports_fha_loan(self):
        self.assertEqual(current_loan_type_display(LEVEL_FHA), "FHA Loan")

    def test_conventional_and_dscr_report_their_own_type(self):
        self.assertEqual(current_loan_type_display(LEVEL_CONVENTIONAL), "Conventional")
        self.assertEqual(current_loan_type_display(LEVEL_DSCR), "DSCR")

    def test_heloc_level_is_blank_because_first_mortgage_type_is_unknown(self):
        # A HELOC candidate's HELOC is a second lien. It says nothing about the
        # first mortgage this card describes.
        self.assertEqual(current_loan_type_display(LEVEL_HELOC), "")

    def test_purchase_level_is_blank_because_there_is_no_existing_mortgage(self):
        self.assertEqual(current_loan_type_display(LEVEL_PURCHASE), "")

    def test_missing_level_is_blank(self):
        # 11,090 rows in prod carry level NULL.
        self.assertEqual(current_loan_type_display(None), "")

    def test_unknown_level_is_blank_not_va(self):
        self.assertEqual(current_loan_type_display(99), "")

    def test_level_accepts_string_input(self):
        self.assertEqual(current_loan_type_display("3"), "FHA Loan")
        self.assertEqual(current_loan_type_display("1"), "VA Loan")

    def test_garbage_input_is_blank(self):
        self.assertEqual(current_loan_type_display("not a level"), "")
