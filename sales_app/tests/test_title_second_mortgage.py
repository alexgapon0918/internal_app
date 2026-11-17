"""A second mortgage the title records and the file doesn't carry, priced from the deed.

The bureau often reports a closed-end second as an installment loan, so the
file models it as consumer debt and shows no second mortgage. When the title
records one, the modeled debt is replaced by, and up to, its balance, and the
second mortgage is priced from the deed (sales_app/title_second_mortgage.py).

Fixture: a $60,000 second at 8.5% over 240 months, signed 10/01/2024 behind a
VA first. On 10/19/2026, 24 payments in:

    payment   60,000 x r / (1 - (1 + r)^-240), r = 8.5% / 12   = 520.69
    balance   after 24 payments                                 = 57,506.17
"""

import datetime
from decimal import Decimal
from unittest.mock import patch

from django.db.models.signals import post_save
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from sales_app import services, title_second_mortgage as tsm, views
from sales_app.models import FinancialStatus, PropertyRecord, SoftPullEntry, Users
from sales_app.signals import financial_status_refresh_cached_savings
from sales_app.tests.test_title_check import _data, _loan

AS_OF = datetime.date(2026, 10, 19)
PAYMENT = 520.69
BALANCE = 57506.17

SECOND = _loan(
    position="Second",
    loanType="Conventional",
    loanTypeCode="CNV",
    amount=60000,
    interestRate=8.5,
    term="240",
    lenderName="Pentagon Fcu",
    documentDate="2024-10-01T00:00:00.000Z",
)
LINE = _loan(
    position="Second",
    loanType="Credit Line (Revolving) / Heloc",
    loanTypeCode="LOC",
    amount=50000,
)


def _payload(*loans):
    return {"data": _data(loans=[_loan(), *loans])}


class Pricing(SimpleTestCase):
    def test_the_deed_gives_the_payment_and_what_is_still_owed(self):
        second = tsm.title_second_mortgage(_payload(SECOND), as_of=AS_OF)
        self.assertEqual(second.payment, PAYMENT)
        self.assertEqual(second.balance, BALANCE)
        self.assertAlmostEqual(
            tsm.amortized_payment(60000, 8.5, 240), 520.6939, places=4
        )
        self.assertAlmostEqual(
            tsm.balance_after(60000, 8.5, 240, 24), 57506.1741, places=4
        )
        self.assertEqual((second.rate, second.rate_from_title), (8.5, True))
        self.assertEqual((second.term_months, second.remaining_months), (240, 216))
        self.assertEqual(second.lender, "Pentagon Fcu")

    def test_a_blank_rate_is_priced_at_the_home_equity_rate(self):
        second = tsm.title_second_mortgage(
            _payload({**SECOND, "interestRate": None}), as_of=AS_OF
        )
        self.assertEqual(
            (second.rate, second.rate_from_title),
            (float(services.DEFAULT_HELOC_RATE), False),
        )

    def test_a_rate_no_loan_carries_is_ignored(self):
        second = tsm.title_second_mortgage(
            _payload({**SECOND, "interestRate": 85}), as_of=AS_OF
        )
        self.assertFalse(second.rate_from_title)

    def test_a_blank_term_comes_from_the_maturity_date(self):
        entry = {**SECOND, "term": None, "maturityDate": "2039-10-01T00:00:00.000Z"}
        self.assertEqual(
            tsm.title_second_mortgage(_payload(entry), as_of=AS_OF).term_months, 180
        )

    def test_the_default_term_matches_the_engine(self):
        self.assertEqual(tsm.DEFAULT_SECOND_MORTGAGE_TERM, services.DEFAULT_LOAN_TERM)
        entry = {**SECOND, "term": None}
        self.assertEqual(
            tsm.title_second_mortgage(_payload(entry), as_of=AS_OF).term_months, 360
        )

    def test_a_loan_past_its_term_is_paid_off(self):
        entry = {**SECOND, "documentDate": "2001-01-01T00:00:00.000Z"}
        self.assertIsNone(tsm.title_second_mortgage(_payload(entry), as_of=AS_OF))

    def test_credit_lines_are_left_to_the_heloc_split(self):
        self.assertIsNone(tsm.title_second_mortgage(_payload(LINE), as_of=AS_OF))

    def test_open_end_mortgages_are_left_to_the_heloc_split(self):
        entry = {**SECOND, "loanTypeCode": "W", "loanType": "Open End Mortgage"}
        self.assertIsNone(tsm.title_second_mortgage(_payload(entry), as_of=AS_OF))


class TitleFirst(SimpleTestCase):
    """A second lien counts by loan type, recorded by the credit file's date (2026-10-26)."""

    REFI = _loan(
        position="Second", amount=1134000, documentDate="2026-02-10T00:00:00.000Z"
    )

    def entries(self, *loans, file_date=None):
        return tsm.second_mortgage_entries(
            {"data": _data(loans=list(loans))}, file_date
        )

    def test_a_lien_recorded_after_the_credit_file_is_left_out(self):
        self.assertEqual(self.entries(_loan(), SECOND, file_date="2024-09-30"), [])
        self.assertEqual(
            self.entries(_loan(), SECOND, file_date=datetime.date(2024, 10, 1)),
            [SECOND],
        )
        self.assertIsNone(
            tsm.title_second_mortgage(
                _payload(SECOND), as_of=AS_OF, file_date="2024-09-30"
            )
        )

    def test_the_vendors_position_is_ignored(self):
        # Soft-pull pid 462: a stand-alone second filed "First", a VA refinance "Second".
        sas = _loan(
            position="First",
            loanTypeCode="SAS",
            amount=100000,
            documentDate="2024-11-25T00:00:00.000Z",
        )
        self.assertEqual(self.entries(sas, self.REFI), [sas])
        # No first filed "First" at all: the second still counts.
        self.assertEqual(self.entries(_loan(position=""), SECOND), [SECOND])

    def test_a_later_larger_first_type_loan_is_a_refinance(self):
        self.assertEqual(self.entries(_loan(), self.REFI), [])

    def test_a_later_smaller_first_type_loan_is_a_second(self):
        partial_claim = _loan(
            position="Third",
            amount=19256,
            lenderName="Department Of Veterans Affairs",
            documentDate="2023-03-21T00:00:00.000Z",
        )
        self.assertEqual(self.entries(_loan(), partial_claim), [partial_claim])
        # Recorded before the larger loan: that one replaced it, it is not behind it.
        older = {**partial_claim, "documentDate": "2010-01-01T00:00:00.000Z"}
        self.assertEqual(self.entries(_loan(), older), [])

    def test_a_down_payment_second_counts(self):
        sdp = _loan(
            position="Second",
            loanTypeCode="SDP",
            amount=99950,
            documentDate="2025-01-24T00:00:00.000Z",
        )
        self.assertEqual(self.entries(_loan(), sdp), [sdp])

    def test_a_second_already_in_the_mortgage_total(self):
        self.assertTrue(tsm.in_mortgage_total(BALANCE, 245337 + 57000, 245337))
        self.assertFalse(tsm.in_mortgage_total(BALANCE, 245337 + 20000, 245337))
        self.assertFalse(tsm.in_mortgage_total(BALANCE, 245337, 245337))
        self.assertFalse(tsm.in_mortgage_total(BALANCE, 245337, None))

    def test_two_seconds_add_up(self):
        other = {**SECOND, "amount": 20000, "interestRate": 10.0}
        second = tsm.title_second_mortgage(_payload(SECOND, other), as_of=AS_OF)
        one = tsm.price_entry(SECOND, AS_OF)
        two = tsm.price_entry(other, AS_OF)
        self.assertEqual(second.count, 2)
        self.assertAlmostEqual(second.balance, one.balance + two.balance, places=4)
        self.assertAlmostEqual(second.payment, one.payment + two.payment, places=4)
        self.assertTrue(8.5 < second.rate < 10.0)


class Replacement(SimpleTestCase):
    def test_installment_holding_the_second_gives_up_its_balance_and_payment(self):
        moved = tsm.replace_modeled_debt(BALANCE, PAYMENT, 75000, 1100, 20000, 600)
        self.assertAlmostEqual(moved.from_installment, BALANCE, places=4)
        self.assertAlmostEqual(moved.from_installment_payment, PAYMENT, places=4)
        self.assertEqual(moved.from_revolving, 0.0)

    def test_never_more_than_the_debt_modeled(self):
        moved = tsm.replace_modeled_debt(BALANCE, PAYMENT, 30000, 500, 40000, 1200)
        self.assertEqual(moved.from_installment, 30000)
        self.assertAlmostEqual(
            moved.from_installment_payment, PAYMENT * 30000 / BALANCE, places=4
        )
        # No card balance on file: revolving can't be told apart from cards.
        self.assertEqual(moved.from_revolving, 0.0)

    def test_revolving_gives_up_only_what_sits_above_the_cards(self):
        moved = tsm.replace_modeled_debt(
            BALANCE, PAYMENT, 30000, 500, 40000, 1200, bankcard=35000
        )
        self.assertEqual(moved.from_installment, 30000)
        self.assertEqual(moved.from_revolving, 5000)
        self.assertAlmostEqual(moved.balance, 35000, places=4)

    def test_a_bucket_never_gives_up_more_payment_than_it_carries(self):
        moved = tsm.replace_modeled_debt(BALANCE, PAYMENT, 75000, 200, 0, 0)
        self.assertEqual(moved.from_installment_payment, 200)

    def test_a_derived_heloc_balance_goes_first(self):
        moved = tsm.replace_modeled_debt(
            BALANCE,
            PAYMENT,
            75000,
            1100,
            0,
            0,
            derived_heloc=50000,
            derived_heloc_payment=440,
        )
        self.assertEqual(moved.from_heloc, 50000)
        self.assertAlmostEqual(moved.from_installment, BALANCE - 50000, places=4)
        self.assertAlmostEqual(moved.balance, BALANCE, places=4)


class Gate(SimpleTestCase):
    FD = {
        "installmentDebt": 75000,
        "installmentDebtWoStudentDebt": 75000,
        "installmentTotalMonthlyPayment": 1100,
        "revolvingDebt": 0,
        "revolvingDebtMonthlyPayment": 0,
    }

    def gate(self, fd=None, soft_pulled=False, **kw):
        second = tsm.title_second_mortgage(_payload(SECOND), as_of=AS_OF)
        with patch.object(services.SoftPullEntry.objects, "filter") as rows:
            rows.return_value.exists.return_value = soft_pulled
            return services.title_second_mortgage_replacing_debt(
                1, second, fd or dict(self.FD), **kw
            )

    def test_a_file_without_a_second_mortgage_is_rebuilt(self):
        self.assertAlmostEqual(self.gate().from_installment, BALANCE, places=4)

    def test_a_file_with_a_second_mortgage_balance_is_left_alone(self):
        self.assertIsNone(self.gate({**self.FD, "secondMortgageBalance": 40000}))

    def test_a_file_counting_a_second_lien_is_left_alone(self):
        self.assertIsNone(self.gate(mortgage_secondary_number=1))

    def test_a_soft_pulled_client_is_left_alone(self):
        self.assertIsNone(self.gate(soft_pulled=True))

    def test_a_second_already_in_the_mortgage_total_is_not_counted_twice(self):
        fd = {
            **self.FD,
            "mortgageOverallBalance": 245337 + 57000,
            "mortgageHighestBalance": 245337,
        }
        self.assertIsNone(self.gate(fd))
        fd["mortgageOverallBalance"] = 245337
        self.assertAlmostEqual(self.gate(fd).from_installment, BALANCE, places=4)

    @override_settings(SECOND_MORTGAGE_FROM_TITLE=False)
    def test_the_switch_turns_it_off(self):
        self.assertIsNone(self.gate())

    def test_only_a_derived_heloc_is_replaced(self):
        fd = {**self.FD, "helocBalance": 50000, "helocMonthlyPayment": 440}
        self.assertEqual(self.gate(fd, heloc_source="all_balances").from_heloc, 50000)
        self.assertEqual(self.gate(fd, heloc_source="rep").from_heloc, 0.0)
        self.assertEqual(self.gate(fd, heloc_source="title").from_heloc, 0.0)


BASE = dict(
    created_at="2026-01-20",
    level=1,
    new_term_with_goodloan=360,
    home_market_value=Decimal("567061"),
    home_market_value_source="manual",
    purchase_price=Decimal("305000"),
    mortgage_overall_balance=Decimal("245337"),
    mortgage_highest_balance=Decimal("245337"),
    mortgage_monthly_payment=Decimal("1541"),
    mortgage_current_rate=Decimal("2.70"),
    mortgage_term_length=360,
    # The second mortgage, reported as installment.
    installment_debt=Decimal("75000"),
    installment_debt_wo_student_loan=Decimal("75000"),
    installment_total_monthly_payment=Decimal("1100"),
    installment_estimated_monthly_payment=Decimal("0"),
    student_loan_balance=Decimal("0"),
    student_loan_payment=Decimal("0"),
    auto_loan_total_balance=Decimal("0"),
    non_mortgage_heloc_balances=None,
    bankcard_balance=None,
    heloc_balance=None,
    mortgage_secondary_number=None,
    resolving_debt=Decimal("20000"),
    resolving_debt_monthly_payment=Decimal("600"),
    # mortgage + installment + revolving exactly: no bureau home equity.
    all_balances=Decimal("340337"),
    current_balances=Decimal("340337"),
    monthly_payment=Decimal("3241"),
)


class ClientWithATitleSecond(TestCase):
    databases = ["default", "for_auth"]
    USER_ID = 930021

    def setUp(self):
        Users.objects.create(
            user_id=self.USER_ID,
            first_name="CORTENIA",
            last_name="JUSTBOURGEOIS",
            address="9606 PORTAL CT",
            city="SUMMERVILLE",
            state="SC",
            zip_code="29485",
            fico=742,
        )
        post_save.disconnect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )
        try:
            self.fs = FinancialStatus.objects.create(user_id=self.USER_ID, **BASE)
        finally:
            post_save.connect(
                financial_status_refresh_cached_savings, sender=FinancialStatus
            )
        PropertyRecord.objects.create(
            user_id=self.USER_ID,
            address_used="9606 PORTAL CT, SUMMERVILLE SC 29485",
            outcome=PropertyRecord.Outcome.HIT,
            payload=_payload(SECOND),
            name_confirmed=True,
            fetched_at=timezone.now(),
        )
        # The engine prices as of today; so does the expectation.
        self.second = tsm.title_second_mortgage(_payload(SECOND))

    def calc(self):
        return views.get_user_financial_data(self.USER_ID)["calculated_data"]

    def test_the_second_mortgage_is_priced_from_the_deed(self):
        fd = self.calc()["financialData"]
        self.assertEqual(fd["secondMortgageSource"], "title")
        self.assertAlmostEqual(
            float(fd["secondMortgageBalance"]), self.second.balance, places=1
        )
        self.assertAlmostEqual(
            float(fd["secondMortgageMonthlyPayment"]), self.second.payment, places=1
        )
        self.assertEqual(float(fd["secondMortgageCurrentRate"]), 8.5)

    def test_installment_gives_the_second_mortgage_back(self):
        fd = self.calc()["financialData"]
        self.assertAlmostEqual(
            float(fd["installmentDebtWoStudentDebt"]),
            75000 - self.second.balance,
            places=1,
        )
        self.assertAlmostEqual(
            float(fd["installmentTotalMonthlyPayment"]),
            1100 - self.second.payment,
            places=1,
        )
        self.assertAlmostEqual(
            float(fd["secondMortgageFromInstallment"]), self.second.balance, places=1
        )

    def test_the_whole_file_is_recalculated_on_it(self):
        on = self.calc()["calculatedData"]
        with override_settings(SECOND_MORTGAGE_FROM_TITLE=False):
            off = self.calc()["calculatedData"]
        # The debt moved from consumer debt to the mortgage side, not added.
        self.assertAlmostEqual(
            on["totalCurrentBalance"], off["totalCurrentBalance"], places=0
        )
        self.assertAlmostEqual(
            on["nonMortgageBalance"],
            off["nonMortgageBalance"] - self.second.balance,
            places=0,
        )

    def test_a_file_that_already_carries_a_second_is_left_alone(self):
        FinancialStatus.objects.filter(pk=self.fs.pk).update(
            second_mortgage_balance=Decimal("40000"),
            second_mortgage_monthly_payment=Decimal("400"),
        )
        fd = self.calc()["financialData"]
        self.assertEqual(fd["secondMortgageSource"], "file")
        self.assertEqual(float(fd["secondMortgageBalance"]), 40000)

    def test_a_soft_pulled_client_is_left_alone(self):
        SoftPullEntry.objects.create(
            user_id=self.USER_ID,
            user_fin_id=self.fs.financial_status_id,
            category=SoftPullEntry.Category.INSTALLMENT,
            balance_amount=Decimal("75000"),
            payment_amount=Decimal("1100"),
            flag_for_including=True,
        )
        self.assertNotEqual(
            self.calc()["financialData"]["secondMortgageSource"], "title"
        )

    def test_a_second_recorded_after_the_credit_file_is_not_used(self):
        # The file is dated 2026-01-20 (created_at); a later refresh moves it.
        PropertyRecord.objects.filter(user_id=self.USER_ID).update(
            payload=_payload({**SECOND, "documentDate": "2026-03-02T00:00:00.000Z"})
        )
        self.assertNotEqual(
            self.calc()["financialData"]["secondMortgageSource"], "title"
        )
        FinancialStatus.objects.filter(pk=self.fs.pk).update(
            data_as_of=datetime.date(2026, 4, 1)
        )
        self.assertEqual(self.calc()["financialData"]["secondMortgageSource"], "title")

    def test_an_unconfirmed_record_is_not_used(self):
        PropertyRecord.objects.filter(user_id=self.USER_ID).update(name_confirmed=False)
        self.assertNotEqual(
            self.calc()["financialData"]["secondMortgageSource"], "title"
        )
