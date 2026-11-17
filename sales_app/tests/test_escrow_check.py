"""The escrow check (sales_app/escrow_check.py) and a rep's answers to it.

Government loans are escrowed, so P&I + tax + a believable premium should land
on the reported payment. Worked case, an Orlando VA refinance:

    $287,300 recorded 03/02/2021, 360 months, bought 2015 -> 2.25% VA IRRRL anchor
    P&I 1,098.19; county tax 4,878 -> 406.50 a month; payment 1,549
    room for insurance: 1,549 - 1,098.19 - 406.50 = 44.31 a month ($532 a year)
    modeled FL premium on the house: about $4,133 a year

$532 can't be a Florida premium, so the file is flagged. Without the tax the
payment leaves $5,410 a year for insurance and assessments, which fits: a
100% P&T disabled veteran's Florida homestead pays no property tax.
"""

from datetime import date
from decimal import Decimal

from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase

from sales_app import title_check
from sales_app.escrow_check import check_escrow
from sales_app.models import FinancialStatus, Users
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.tests.test_title_check import NOW, _data, _file, _loan, _record
from sales_app.views import get_user_financial_data

GINGER = dict(loan_type="VA", state="FL", payment=1549, amount=287300, term=360, rate=2.70,
              origination=date(2021, 3, 2), purchase_date=date(2015, 3, 30), tax_annual=4878,
              home_value=567061, current_balance=245337)


def keys(check):
    return [e.key for e in check.explanations]


class TheCheck(SimpleTestCase):
    def test_a_payment_that_cannot_hold_piti_is_flagged_with_the_explanations_that_fit(self):
        c = check_escrow(**GINGER)
        self.assertFalse(c.consistent)
        self.assertEqual(c.rate, 2.25)
        self.assertEqual(c.rate_basis, "the VA IRRRL anchor for a 2020-21 VA refinance")
        self.assertAlmostEqual(c.principal_interest, 1098.19, places=2)
        self.assertAlmostEqual(c.room_monthly, 44.31, places=2)
        self.assertAlmostEqual(c.room_monthly_no_tax * 12, 5409.72, places=1)
        # A recast would imply a loan below what's still owed, so it's ruled out.
        self.assertEqual(keys(c), ["tax_exempt", "not_escrowed"])
        self.assertIn("F.S. 196.081", c.explanations[0].detail)

    def test_a_confirmed_exemption_makes_the_file_consistent(self):
        self.assertTrue(check_escrow(**{**GINGER, "tax_exempt_confirmed": "yes"}).consistent)

    def test_confirmed_insurance_outside_escrow_makes_it_consistent(self):
        self.assertTrue(check_escrow(**{**GINGER, "insurance_escrowed_confirmed": "no"}).consistent)

    def test_a_textbook_escrowed_payment_passes(self):
        self.assertTrue(check_escrow(**{**GINGER, "payment": 1098.19 + 406.50 + 344.39}).consistent)

    def test_texas_has_the_exemption_and_a_state_without_one_does_not_offer_it(self):
        tx = check_escrow(**{**GINGER, "state": "TX"})
        self.assertIn("tax_exempt", keys(tx))
        self.assertIn("Tax Code 11.131", tx.explanations[0].detail)
        self.assertNotIn("tax_exempt", keys(check_escrow(**{**GINGER, "state": "GA"})))

    def test_a_recast_fits_when_the_implied_loan_is_still_above_the_balance(self):
        c = check_escrow(**{**GINGER, "current_balance": 200000})
        self.assertIn("recast", keys(c))

    def test_fha_carries_mip_in_the_rebuilt_payment(self):
        c = check_escrow(**{**GINGER, "loan_type": "FHA", "origination": date(2019, 6, 10),
                            "purchase_date": date(2019, 6, 10), "rate": 4.0})
        self.assertAlmostEqual(c.mip_monthly, 0.0085 * 245337 / 12, places=2)

    def test_a_payment_far_above_piti_is_its_own_explanation(self):
        c = check_escrow(**{**GINGER, "payment": 3200})
        self.assertEqual(keys(c), ["more_than_piti"])

    def test_not_run_without_a_tax_bill_or_on_a_conventional_loan(self):
        self.assertIsNone(check_escrow(**{**GINGER, "tax_annual": None}))
        self.assertIsNone(check_escrow(**{**GINGER, "loan_type": "Conventional"}))


class DataValidationFinding(SimpleTestCase):
    def test_the_finding_names_the_fits_and_where_to_answer(self):
        loan = _loan(amount=287300, documentDate="2021-03-02T00:00:00.000Z", term="360")
        record = _record(_data(loans=[loan], lastSale={"saleDate": "2015-03-30T00:00:00.000Z"},
                               estimatedMortgageBalance="245000"))
        fs = _file(original_loan_amount=Decimal("287300"), original_loan_date="20210302",
                   mortgage_current_rate=Decimal("2.70"), mortgage_monthly_payment=Decimal("1549"),
                   property_taxes=Decimal("4878"), home_market_value=Decimal("567061"),
                   mortgage_highest_balance=Decimal("245337"), mortgage_overall_balance=Decimal("245337"))
        user = type("U", (), {"first_name": "CORTENIA", "last_name": "JUSTBOURGEOIS",
                              "address": "9606 PORTAL CT", "state": "FL"})()
        finding = {f.key: f for f in title_check.run_checks(user, fs, record, now=NOW)}["escrow"]
        self.assertEqual(finding.severity, title_check.WARNING)
        self.assertEqual(finding.title_display, "Property-tax exempt (100% P&T veteran); Insurance paid outside escrow")
        self.assertIn("leaves $44 a month", finding.message)
        self.assertIn("Soft Pull page", finding.message)

    def test_a_file_without_a_tax_bill_is_not_checked(self):
        findings = {f.key for f in title_check.run_checks(
            type("U", (), {"first_name": "CORTENIA", "last_name": "JUSTBOURGEOIS", "address": "9606 PORTAL CT", "state": "FL"})(),
            _file(mortgage_monthly_payment=Decimal("2310")), _record(), now=NOW)}
        self.assertNotIn("escrow", findings)


BASE = dict(
    created_at="2026-01-20", level=1, new_term_with_goodloan=360,
    home_market_value=Decimal("567061"), home_market_value_source="manual",
    purchase_price=Decimal("305000"), property_taxes=Decimal("4878"),
    mortgage_overall_balance=Decimal("245337"), mortgage_highest_balance=Decimal("245337"),
    mortgage_monthly_payment=Decimal("1549"), mortgage_current_rate=Decimal("2.70"), mortgage_term_length=360,
    installment_debt=Decimal("0"), installment_debt_wo_student_loan=Decimal("0"),
    installment_estimated_monthly_payment=Decimal("0"), student_loan_balance=Decimal("0"),
    student_loan_payment=Decimal("0"), auto_loan_total_balance=Decimal("0"),
    resolving_debt=Decimal("6300"), resolving_debt_monthly_payment=Decimal("63"),
    all_balances=Decimal("251637"), current_balances=Decimal("251637"), monthly_payment=Decimal("1612"),
)


class RepAnswersInTheEngine(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 932001

    def setUp(self):
        Users.objects.create(
            user_id=self.USER_ID, first_name="TEST", last_name="ESCROW",
            address="5 HIDDEN WAY", city="ORLANDO", state="FL", zip_code="32819", fico=757,
        )
        post_save.disconnect(financial_status_refresh_cached_savings, sender=FinancialStatus)
        try:
            FinancialStatus.objects.create(user_id=self.USER_ID, **BASE)
        finally:
            post_save.connect(financial_status_refresh_cached_savings, sender=FinancialStatus)

    def calc(self):
        return get_user_financial_data(self.USER_ID)["calculated_data"]

    def answer(self, **fields):
        FinancialStatus.objects.filter(user_id=self.USER_ID).update(**fields)

    def test_no_answer_changes_nothing(self):
        fd = self.calc()["financialData"]
        self.assertFalse(fd["propertyTaxExempt"])
        self.assertEqual(float(fd["propertyTaxes"]), 4878.0)
        self.assertEqual(fd["insuranceAddedToCurrentPayment"], 0.0)

    def test_a_confirmed_exemption_takes_the_tax_out_of_the_new_escrow(self):
        before = self.calc()["calculatedData"]
        self.answer(property_tax_exempt="yes")
        after = self.calc()
        self.assertEqual(float(after["financialData"]["propertyTaxes"]), 0.0)
        self.assertEqual(float(after["financialData"]["propertyTaxesBilled"]), 4878.0)
        # $4,878 a year is $406.50 a month less escrow on the new payment...
        self.assertAlmostEqual(
            before["estimatedMonthlyEscrow"] - after["calculatedData"]["estimatedMonthlyEscrow"], 406.50, places=2
        )
        # ...and a 100% P&T rating waives the funding fee, so the loan is smaller too.
        self.assertLess(after["calculatedData"]["newLoanAmountGoodLoan"], before["newLoanAmountGoodLoan"])

    def test_insurance_paid_outside_escrow_joins_the_current_outlay(self):
        before = self.calc()["calculatedData"]["totalMonthlyPayment"]
        self.answer(insurance_escrowed="no")
        after = self.calc()
        added = after["financialData"]["insuranceAddedToCurrentPayment"]
        self.assertAlmostEqual(added, after["financialData"]["homeownersInsuranceUsed"] / 12, places=2)
        self.assertAlmostEqual(after["calculatedData"]["totalMonthlyPayment"] - before, added, places=2)
