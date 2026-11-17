"""A second mortgage or HELOC typed on Edit Profile is counted once.

The credit file already carries the lien somewhere: as a mortgage trade (the
mortgage total's SUM over its MAX), a home-equity balance, installment or
non-card revolving. A typed figure replaces the bureau's, never adds to it.

Truth in every case: a first of 300,000 / 2,000, one junior lien of
50,000 / 500 and cards of 10,000 / 300. Total debt 360,000.

Shaped too on a real file (OH, VA first): the engine derives a 28,817
home-equity balance from all_balances; a second typed on top of it replaces it.
"""

from decimal import Decimal

from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase

from sales_app import views
from sales_app.models import FinancialStatus, SoftPullEntry, Users
from sales_app.services import stated_lien_in_mortgage_total
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.tests.test_title_heloc_split import BASE

FIRST, FIRST_P, LIEN, LIEN_P, CARDS, CARDS_P = 300000, 2000, 50000, 500, 10000, 300
TRUTH = FIRST + LIEN + CARDS

COMMON = dict(
    BASE,
    home_market_value=Decimal("600000"),
    mortgage_overall_balance=FIRST,
    mortgage_highest_balance=FIRST,
    mortgage_monthly_payment=FIRST_P,
    resolving_debt=CARDS,
    resolving_debt_monthly_payment=CARDS_P,
    bankcard_balance=Decimal(CARDS),
    installment_total_monthly_payment=Decimal("0"),
    all_balances=TRUTH,
    current_balances=TRUTH,
    monthly_payment=FIRST_P + LIEN_P + CARDS_P,
)
# Where the bureau files the junior lien.
IN_MORTGAGE_TOTAL = dict(
    mortgage_overall_balance=FIRST + LIEN, mortgage_monthly_payment=FIRST_P + LIEN_P
)
IN_INSTALLMENT = dict(
    installment_debt=LIEN,
    installment_debt_wo_student_loan=LIEN,
    installment_total_monthly_payment=LIEN_P,
)
NOT_ON_FILE = dict(
    all_balances=FIRST + CARDS,
    current_balances=FIRST + CARDS,
    monthly_payment=FIRST_P + CARDS_P,
)
TYPED_SECOND = dict(
    second_mortgage_balance=LIEN, second_mortgage_monthly_payment=LIEN_P
)
TYPED_HELOC = dict(heloc_balance=LIEN, heloc_payment=LIEN_P)

# The real file: all_balances leaves 28,817 over its parts, no card balance on file.
HOME_EQUITY_IN_INSTALLMENT = dict(
    BASE,
    home_market_value=Decimal("464262"),
    mortgage_overall_balance=Decimal("180138"),
    mortgage_highest_balance=Decimal("180138"),
    mortgage_monthly_payment=Decimal("1397"),
    mortgage_current_rate=Decimal("2.90"),
    resolving_debt=Decimal("35661"),
    resolving_debt_monthly_payment=Decimal("1358"),
    installment_debt=Decimal("28817"),
    installment_debt_wo_student_loan=None,
    installment_total_monthly_payment=None,
    installment_estimated_monthly_payment=Decimal("309.67"),
    all_balances=Decimal("273433"),
    current_balances=None,
    monthly_payment=Decimal("3064.67"),
)


class TheHelpers(SimpleTestCase):
    def test_the_mortgage_total_gives_up_what_it_holds_of_a_stated_lien(self):
        self.assertEqual(
            stated_lien_in_mortgage_total(350000, 300000, 2500, 50000, 500),
            (50000.0, 500.0),
        )
        # A bigger stated lien takes only the gap, and its payment's share.
        self.assertEqual(
            stated_lien_in_mortgage_total(330000, 300000, 2300, 60000, 600),
            (30000.0, 300.0),
        )

    def test_no_gap_or_no_largest_trade_gives_nothing(self):
        self.assertEqual(
            stated_lien_in_mortgage_total(300000, 300000, 2000, 50000, 500), (0.0, 0.0)
        )
        self.assertEqual(
            stated_lien_in_mortgage_total(350000, None, 2500, 50000, 500), (0.0, 0.0)
        )


class TypedLiensCountOnce(TestCase):
    databases = ["default", "for_auth"]
    next_id = 931000

    def client_with(self, **columns):
        TypedLiensCountOnce.next_id += 1
        uid = TypedLiensCountOnce.next_id
        Users.objects.create(
            user_id=uid,
            first_name="TEST",
            last_name="LIEN",
            address=f"{uid} LIEN RD",
            city="DAYTON",
            state="OH",
            zip_code="45177",
            fico=700,
        )
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            FinancialStatus.objects.create(user_id=uid, **dict(COMMON, **columns))
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )
        return uid

    def calc(self, uid):
        return views.get_user_financial_data(uid)["calculated_data"]

    def assert_counted_once(self, uid, total=TRUTH):
        cd = self.calc(uid)["calculatedData"]
        self.assertAlmostEqual(cd["totalCurrentBalance"], total, places=2)
        return cd

    def test_a_typed_second_the_bureau_files_as_a_mortgage_leaves_the_first(self):
        uid = self.client_with(**IN_MORTGAGE_TOTAL, **TYPED_SECOND)
        cd = self.assert_counted_once(uid)
        fd = self.calc(uid)["financialData"]
        self.assertAlmostEqual(float(fd["mortgageOverallBalance"]), FIRST, places=2)
        self.assertAlmostEqual(float(fd["mortgageMonthlyPayment"]), FIRST_P, places=2)
        self.assertAlmostEqual(cd["totalMortgagePayment"], FIRST_P + LIEN_P, places=2)

    def test_installment_keeps_its_debt_against_a_typed_second(self):
        # No evidence ties installment to the lien: taken out, it was further
        # from the soft pull 3 times in 5. The rep removes it there if it is.
        uid = self.client_with(**IN_INSTALLMENT, **TYPED_SECOND)
        self.assert_counted_once(uid, total=TRUTH + LIEN)
        self.assertEqual(
            self.calc(uid)["financialData"]["secondMortgageFromInstallment"], 0
        )

    def test_a_typed_heloc_leaves_the_mortgage_total_only_when_the_gap_is_that_line(
        self,
    ):
        # A 120,000 gap against a 50,000 line is another property's mortgage.
        uid = self.client_with(
            mortgage_overall_balance=FIRST + 120000,
            mortgage_monthly_payment=FIRST_P + 900,
            **NOT_ON_FILE,
            **TYPED_HELOC,
        )
        self.assert_counted_once(uid, total=FIRST + 120000 + LIEN + CARDS)

    def test_a_typed_second_the_file_does_not_carry_is_added(self):
        uid = self.client_with(**NOT_ON_FILE, **TYPED_SECOND)
        self.assert_counted_once(uid)

    def test_a_typed_heloc_the_bureau_files_as_a_mortgage_leaves_the_first(self):
        uid = self.client_with(**IN_MORTGAGE_TOTAL, **TYPED_HELOC)
        self.assert_counted_once(uid)
        fd = self.calc(uid)["financialData"]
        self.assertAlmostEqual(float(fd["mortgageOverallBalance"]), FIRST, places=2)
        self.assertEqual(fd["helocMovedFromMortgage"], LIEN)

    def test_a_typed_heloc_the_file_does_not_carry_is_added(self):
        uid = self.client_with(**NOT_ON_FILE, **TYPED_HELOC)
        self.assert_counted_once(uid)

    def test_soft_pull_second_mortgage_rows_are_their_own_trade(self):
        uid = self.client_with(**IN_MORTGAGE_TOTAL, **TYPED_SECOND)
        SoftPullEntry.objects.create(
            user_id=uid,
            category=SoftPullEntry.Category.SECOND_MORTGAGE,
            balance_amount=Decimal(LIEN),
            payment_amount=Decimal(LIEN_P),
            flag_for_including=True,
        )
        fd = self.calc(uid)["financialData"]
        self.assertAlmostEqual(
            float(fd["mortgageOverallBalance"]), FIRST + LIEN, places=2
        )

    def test_a_typed_second_replaces_the_derived_home_equity_balance(self):
        bare = self.calc(self.client_with(**HOME_EQUITY_IN_INSTALLMENT))
        self.assertEqual(bare["financialData"]["helocSource"], "all_balances")
        uid = self.client_with(
            **dict(
                HOME_EQUITY_IN_INSTALLMENT,
                second_mortgage_balance=28817,
                second_mortgage_monthly_payment=Decimal("309.67"),
            )
        )
        calc = self.calc(uid)
        self.assertEqual(calc["financialData"]["secondMortgageFromHeloc"], 28817)
        self.assertAlmostEqual(
            calc["calculatedData"]["totalCurrentBalance"],
            bare["calculatedData"]["totalCurrentBalance"],
            places=2,
        )
