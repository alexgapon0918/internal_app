"""Modeled homeowners insurance for files with no premium (sales_app/insurance_model.py).

A blank premium used to read as $0.00 on both pages while the quote priced a
flat $125 a month. Now a premium on file wins; a blank one is modeled from the
state and the dwelling; the flat default is the last resort; and the pages say
which.

Worked case (an Orlando file, home value $567,061, no improvement value):
    coverage  = 75% x 567,061             = $425,296
    NAIC 2023 FL HO-3, $400-450k band     = $2,563.68 (after the isotonic fit)
    x FL calibration 1.612                = $4,132.66 a year, $344.39 a month
"""

from decimal import Decimal

from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase, override_settings

from sales_app import insurance_model as im
from sales_app.models import FinancialStatus, Users
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.views import get_user_financial_data


class TheModel(SimpleTestCase):
    def test_a_florida_home_without_an_improvement_value(self):
        m = im.modeled_insurance("FL", 567061)
        self.assertEqual(m.coverage_basis, "75% of home value")
        self.assertAlmostEqual(m.coverage, 425295.75, places=2)
        self.assertAlmostEqual(m.naic_premium, 2564.0, delta=1)
        self.assertEqual((m.factor, m.factor_basis), (1.612, "state"))
        self.assertAlmostEqual(m.annual, 4132.66, places=2)

    def test_the_title_improvement_value_is_the_coverage_when_present(self):
        m = im.modeled_insurance("FL", 567061, improvement_value=310000)
        self.assertEqual((m.coverage, m.coverage_basis), (310000.0, "title improvement value"))

    def test_a_state_without_a_calibration_uses_the_national_factor(self):
        m = im.modeled_insurance("WI", 300000)
        self.assertEqual((m.factor, m.factor_basis), (im.NATIONAL_FACTOR, "national"))

    def test_nothing_to_model_without_a_state_or_a_value(self):
        self.assertIsNone(im.modeled_insurance("", 300000))
        self.assertIsNone(im.modeled_insurance("FL", None))
        self.assertIsNone(im.modeled_insurance("ZZ", 300000))

    def test_premiums_never_fall_as_coverage_rises(self):
        for state, bands in im._bands().items():
            premiums = [p for _, _, p in bands]
            self.assertEqual(premiums, sorted(premiums), state)


BASE = dict(
    created_at="2026-01-20", level=1, new_term_with_goodloan=360,
    home_market_value=Decimal("567061"), home_market_value_source="manual",
    purchase_price=Decimal("305000"), property_taxes=Decimal("4878"),
    mortgage_overall_balance=Decimal("245337"), mortgage_highest_balance=Decimal("245337"),
    mortgage_monthly_payment=Decimal("1541"), mortgage_current_rate=Decimal("2.70"), mortgage_term_length=360,
    installment_debt=Decimal("0"), installment_debt_wo_student_loan=Decimal("0"),
    installment_estimated_monthly_payment=Decimal("0"), student_loan_balance=Decimal("0"),
    student_loan_payment=Decimal("0"), auto_loan_total_balance=Decimal("0"),
    resolving_debt=Decimal("6300"), resolving_debt_monthly_payment=Decimal("63"),
    all_balances=Decimal("251637"), current_balances=Decimal("251637"), monthly_payment=Decimal("1604"),
    homeowners_insurance_annual=None,
)


class EngineAndPages(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 931001

    def setUp(self):
        Users.objects.create(
            user_id=self.USER_ID, first_name="TEST", last_name="INSURED",
            address="5 HIDDEN WAY", city="ORLANDO", state="FL", zip_code="32819", fico=757,
        )
        post_save.disconnect(financial_status_refresh_cached_savings, sender=FinancialStatus)
        try:
            self.fs = FinancialStatus.objects.create(user_id=self.USER_ID, **BASE)
        finally:
            post_save.connect(financial_status_refresh_cached_savings, sender=FinancialStatus)

    def fd(self):
        return get_user_financial_data(self.USER_ID)["calculated_data"]["financialData"]

    def test_a_blank_premium_is_modeled_and_shown_as_not_on_file(self):
        fd = self.fd()
        self.assertIsNone(fd["homeownersInsuranceAnnual"])
        self.assertEqual(fd["homeownersInsuranceSource"], "modeled")
        self.assertAlmostEqual(fd["homeownersInsuranceUsed"], 4132.66, places=2)
        self.assertEqual(fd["homeownersInsuranceModel"]["state"], "FL")

    def test_a_premium_on_file_wins(self):
        FinancialStatus.objects.filter(user_id=self.USER_ID).update(homeowners_insurance_annual=Decimal("5200"))
        fd = self.fd()
        self.assertEqual((fd["homeownersInsuranceSource"], fd["homeownersInsuranceUsed"]), ("file", 5200.0))

    @override_settings(INSURANCE_MODEL_ENABLED=False)
    def test_switched_off_it_is_the_flat_default_again(self):
        fd = self.fd()
        self.assertEqual((fd["homeownersInsuranceSource"], fd["homeownersInsuranceUsed"]), ("default", 1500.0))

    def test_the_modeled_premium_is_what_the_new_payment_escrows(self):
        with override_settings(INSURANCE_MODEL_ENABLED=False):
            flat = get_user_financial_data(self.USER_ID)["calculated_data"]["calculatedData"]
        modeled = get_user_financial_data(self.USER_ID)["calculated_data"]["calculatedData"]
        # $344.39 modeled against $125 a month flat: $219.39 more escrow.
        self.assertAlmostEqual(modeled["newTotalPaymentGoodLoan"] - flat["newTotalPaymentGoodLoan"], 219.39, delta=0.5)
