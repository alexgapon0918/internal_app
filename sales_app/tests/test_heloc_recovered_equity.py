"""A bureau HELOC the portal already holds must be found, and counted once.

The bureau's home-equity balance (EQUITY08) is not stored by name, but the
pipeline folds it into all_balances:

    all_balances = MTG08 + REV16 + INSTAL16 + AUTO08 + EQUITY08

so all_balances - mortgage - revolving - installment - auto recovers it. On the
2026-02-04 prod snapshot that equals the vendor EQUITY08 exactly on all 19,708
overlapping rows where it is over $1k, and 39,546 of 102,135 rows carry one.

The app instead derived HELOC from non_mortgage_heloc_balances, NULL on 85% of
rows, so it found 2 of 61 junior liens on 204 soft-pull-verified clients. The
recovered balance finds 53 of 61 (prescreen-validation/s06_ltv_lien_test).

A revolving HELOC also sits inside REV16, so once found it leaves revolving.
With the card balance (BC16) on file, no further than the non-card part of
revolving; on older loads, where bankcard_balance is empty, no further than the
remaining REV24 can support as card debt (3% of balance). Its payment is 0.88%
of balance, the median the soft pulls show (0.87%).

Fixture (bureau-loaded, no soft pull):
    mortgage 250,000 / 1,800   cards 20,000 / 539   HELOC 60,000 / 528
    installment 10,000 / 300   -> REV16 80,000 / 1,067
"""

from decimal import Decimal

from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase, override_settings

from sales_app.models import FinancialStatus, SoftPullEntry, Users
from sales_app.services import (
    peel_bureau_heloc,
    peel_heloc_by_payment,
    recovered_home_equity,
)
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.views import get_user_financial_data

BASE = dict(
    created_at="2026-01-20", level=1, new_term_with_goodloan=360,
    home_market_value=Decimal("600000"), home_market_value_source="manual",
    purchase_price=Decimal("400000"), mortgage_overall_balance=Decimal("250000"),
    mortgage_highest_balance=Decimal("250000"), mortgage_monthly_payment=Decimal("1800"),
    mortgage_current_rate=Decimal("4.00"), mortgage_term_length=360,
    installment_debt=Decimal("10000"), installment_debt_wo_student_loan=Decimal("10000"),
    installment_estimated_monthly_payment=Decimal("300"),
    student_loan_balance=Decimal("0"), student_loan_payment=Decimal("0"),
    auto_loan_total_balance=Decimal("0"), non_mortgage_heloc_balances=None,
    bankcard_balance=None, heloc_balance=None,
)
# HELOC inside revolving: all_balances counts it twice (REV16 and EQUITY08).
REVOLVING_HELOC = dict(
    resolving_debt=Decimal("80000"), resolving_debt_monthly_payment=Decimal("1067"),
    all_balances=Decimal("400000"), current_balances=Decimal("400000"),
    monthly_payment=Decimal("3167"),
)
# Closed-end home-equity loan: in EQUITY08, not in revolving.
CLOSED_END = dict(
    resolving_debt=Decimal("20000"), resolving_debt_monthly_payment=Decimal("600"),
    all_balances=Decimal("340000"), current_balances=Decimal("340000"),
    monthly_payment=Decimal("2700"),
)
# Only part of the bureau HELOC sits in revolving: 50k cards + 30k of a 60k
# home-equity balance (the rest is closed-end). REV24 = 1,500 + 264. The card
# balance is on file, so the card peel moves 30k; the payment peel would leave
# 41,200 and take 8,800 of real card debt with it.
PARTLY_IN_REVOLVING = dict(
    resolving_debt=Decimal("80000"), resolving_debt_monthly_payment=Decimal("1764"),
    bankcard_balance=Decimal("50000"),
    all_balances=Decimal("400000"), current_balances=Decimal("400000"),
    monthly_payment=Decimal("3864"),
)
NO_HELOC = dict(
    resolving_debt=Decimal("20000"), resolving_debt_monthly_payment=Decimal("600"),
    all_balances=Decimal("280000"), current_balances=Decimal("280000"),
    monthly_payment=Decimal("2700"),
)


class _Case(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 0
    ROW = {}

    def setUp(self):
        Users.objects.create(
            user_id=self.USER_ID, first_name="TEST", last_name="EQUITY",
            address="1 MAIN ST", city="NEWARK", state="NJ", zip_code="07001", fico=720,
        )
        post_save.disconnect(financial_status_refresh_cached_savings, sender=FinancialStatus)
        try:
            self.fs = FinancialStatus.objects.create(user_id=self.USER_ID, **{**BASE, **self.ROW})
        finally:
            post_save.connect(financial_status_refresh_cached_savings, sender=FinancialStatus)

    def calc(self):
        return get_user_financial_data(self.USER_ID)["calculated_data"]


class TestRevolvingHelocIsFoundAndCountedOnce(_Case):
    USER_ID = 920001
    ROW = REVOLVING_HELOC

    def test_heloc_is_found(self):
        fd = self.calc()["financialData"]
        self.assertEqual(fd["helocProvenance"], "derived")
        self.assertEqual(fd["helocSource"], "all_balances")
        self.assertAlmostEqual(fd["helocBalance"], 60000.0, places=2)
        self.assertAlmostEqual(fd["helocMonthlyPayment"], 528.0, places=2)

    def test_it_leaves_revolving(self):
        fd = self.calc()["financialData"]
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 20000.0, places=2)
        self.assertAlmostEqual(float(fd["revolvingDebtMonthlyPayment"]), 539.0, places=2)
        self.assertAlmostEqual(float(fd["revolvingDebtReported"]), 80000.0, places=2)

    def test_debt_and_payment_count_it_once(self):
        cd = self.calc()["calculatedData"]
        self.assertAlmostEqual(cd["totalCurrentBalance"], 340000.0, places=2)
        self.assertAlmostEqual(cd["totalMonthlyPayment"], 3167.0, places=2)

    @override_settings(HELOC_RECOVER_FROM_ALL_BALANCES=False)
    def test_switch_off_restores_the_old_figures(self):
        fd = self.calc()["financialData"]
        self.assertEqual(fd["helocProvenance"], "unknown")
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 80000.0, places=2)


class TestClosedEndHomeEquityLoanIsAddedNotPeeled(_Case):
    """Bigger than revolving, so it cannot be inside it. Today it is dropped."""

    USER_ID = 920002
    ROW = CLOSED_END

    def test_loan_is_counted_and_revolving_is_untouched(self):
        calc = self.calc()
        fd, cd = calc["financialData"], calc["calculatedData"]
        self.assertAlmostEqual(fd["helocBalance"], 60000.0, places=2)
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 20000.0, places=2)
        self.assertAlmostEqual(cd["totalCurrentBalance"], 340000.0, places=2)


class TestCardBalanceBoundsThePeel(_Case):
    """With BC16 on file the card debt is measured, so the peel never takes it."""

    USER_ID = 920006
    ROW = PARTLY_IN_REVOLVING

    def test_only_the_non_card_part_leaves(self):
        fd = self.calc()["financialData"]
        self.assertAlmostEqual(fd["helocMovedFromRevolving"], 30000.0, places=2)
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 50000.0, places=2)
        self.assertAlmostEqual(float(fd["revolvingDebtMonthlyPayment"]), 1500.0, places=2)

    def test_debt_counts_cards_and_heloc_once(self):
        cd = self.calc()["calculatedData"]
        # 250k mortgage + 60k HELOC + 50k cards + 10k installment.
        self.assertAlmostEqual(cd["totalCurrentBalance"], 370000.0, places=2)


class TestNoRecoveryWithoutAHomeEquityBalance(_Case):
    USER_ID = 920003
    ROW = NO_HELOC

    def test_figures_are_unchanged(self):
        with self.settings(HELOC_RECOVER_FROM_ALL_BALANCES=False):
            before = self.calc()["calculatedData"]
        after = self.calc()
        self.assertEqual(after["financialData"]["helocProvenance"], "unknown")
        self.assertEqual(after["calculatedData"], before)


class TestSoftPulledRowsAreNotRecovered(_Case):
    """After a soft-pull save, all_balances is rebuilt from rows and also holds
    student loans and second mortgages -- the residual is no longer EQUITY08."""

    USER_ID = 920004
    ROW = dict(REVOLVING_HELOC)

    def test_a_client_with_soft_pull_rows_is_left_alone(self):
        SoftPullEntry.objects.create(
            user_id=self.USER_ID, user_fin_id=self.fs.financial_status_id,
            category=SoftPullEntry.Category.STUDENT_LOAN,
            balance_amount=Decimal("60000"), payment_amount=Decimal("0"),
            flag_for_including=False,
        )
        fd = self.calc()["financialData"]
        self.assertEqual(fd["helocProvenance"], "unknown")
        self.assertAlmostEqual(float(fd["revolvingDebt"]), 80000.0, places=2)


class TestPrecedence(_Case):
    USER_ID = 920005
    ROW = dict(REVOLVING_HELOC, non_mortgage_heloc_balances=Decimal("90000"))

    def test_recovered_balance_beats_an_empty_nmh_residual(self):
        # nmh residual: 90,000 - 80,000 - 10,000 = 0. The bureau says 60,000.
        self.assertAlmostEqual(self.calc()["financialData"]["helocBalance"], 60000.0, places=2)

    def test_a_rep_figure_still_wins(self):
        FinancialStatus.objects.filter(user_id=self.USER_ID).update(
            heloc_balance=Decimal("55000"), heloc_payment=Decimal("450"))
        fd = self.calc()["financialData"]
        self.assertEqual(fd["helocProvenance"], "measured")
        self.assertAlmostEqual(fd["helocBalance"], 55000.0, places=2)


class TestArithmetic(SimpleTestCase):
    def test_recovered_home_equity(self):
        self.assertEqual(recovered_home_equity(400000, 250000, 80000, 10000, 0), 60000.0)
        self.assertEqual(recovered_home_equity(285000, 250000, 20000, 10000, 0), 0.0)  # $5k: noise
        self.assertIsNone(recovered_home_equity(None, 250000, 80000, 10000, 0))

    def test_peel_stops_at_the_card_debt_the_payment_supports(self):
        # REV24 3,000 less 0.88% x 60k = 2,472 left -> supports 82,400 of cards,
        # more than REV16 itself, so nothing can be HELOC.
        self.assertEqual(peel_heloc_by_payment(80000, 3000, 60000), (80000.0, 3000.0, 0.0, 0.0))
        # REV24 1,067 -> 539 left -> 17,967 of cards; 20,000 remain, 60,000 moves.
        rev, pmt, moved, moved_pmt = peel_heloc_by_payment(80000, 1067, 60000)
        self.assertEqual((rev, moved), (20000.0, 60000.0))
        self.assertAlmostEqual(moved_pmt, 528.0, places=2)

    def test_a_balance_bigger_than_revolving_is_not_peeled(self):
        self.assertEqual(peel_heloc_by_payment(20000, 600, 60000), (20000.0, 600.0, 0.0, 0.0))

    def test_bureau_peel_uses_the_card_balance_when_known(self):
        self.assertEqual(
            peel_bureau_heloc(80000, 1764, 50000, 60000, 528),
            (50000.0, 1500.0, 30000.0, 264.0),
        )
        # The payment peel on the same row eats 8,800 of the 50,000 in cards.
        self.assertAlmostEqual(peel_heloc_by_payment(80000, 1764, 60000)[0], 41200.0, places=2)

    def test_bureau_peel_leaves_a_closed_end_loan_alone_even_with_cards(self):
        self.assertEqual(
            peel_bureau_heloc(20000, 600, 15000, 60000, 528), (20000.0, 600.0, 0.0, 0.0)
        )

    def test_bureau_peel_falls_back_to_the_payment_without_cards(self):
        for bankcard in (None, 0):
            self.assertEqual(
                peel_bureau_heloc(80000, 1067, bankcard, 60000, 528),
                peel_heloc_by_payment(80000, 1067, 60000),
            )
