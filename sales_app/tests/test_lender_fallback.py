"""A blank bureau lender falls back to the public deed record.

The two are different facts -- a bureau tradeline names the current servicer,
a deed names who wrote the loan -- and they legitimately differ when a loan is
sold. So the fallback is labelled rather than silently substituted, and it
never overwrites a bureau value that exists.

lender feeds NO calculation: it appears once in services.py (the data[25]
assignment) and is otherwise pure display. That is what makes this safe.

SimpleTestCase: FinancialStatus is managed=False so instances are unsaved, and
the property record is a stub -- this function takes objects, not querysets.
"""

from django.test import SimpleTestCase

from sales_app.models import FinancialStatus
from sales_app.views import _restore_text_display_fields


class StubRecord:
    def __init__(
        self, lender_name="DEED LENDER LLC", loan_type=None, name_confirmed=True
    ):
        self.lender_name = lender_name
        self.loan_type = loan_type
        self.name_confirmed = name_confirmed


def calculated():
    return {"financialData": {"lender": 0, "spouseName": 0}}


class LenderFallbackTests(SimpleTestCase):
    def test_a_bureau_lender_is_never_overwritten(self):
        data = calculated()
        _restore_text_display_fields(
            data, FinancialStatus(lender="ROCKET MORTGAGE"), StubRecord()
        )
        self.assertEqual(data["financialData"]["lender"], "ROCKET MORTGAGE")
        self.assertNotIn("lenderSource", data["financialData"])

    def test_a_null_bureau_lender_falls_back(self):
        data = calculated()
        _restore_text_display_fields(data, FinancialStatus(lender=None), StubRecord())
        self.assertEqual(data["financialData"]["lender"], "DEED LENDER LLC")
        self.assertEqual(data["financialData"]["lenderSource"], "deed")

    def test_a_zero_bureau_lender_falls_back(self):
        """The literal symptom on the ticket: a 0 where a name belongs."""
        data = calculated()
        _restore_text_display_fields(data, FinancialStatus(lender="0"), StubRecord())
        self.assertEqual(data["financialData"]["lender"], "DEED LENDER LLC")

    def test_an_unconfirmed_record_is_not_used(self):
        """Fails closed: the address may have resolved to another household."""
        data = calculated()
        _restore_text_display_fields(
            data, FinancialStatus(lender=None), StubRecord(name_confirmed=False)
        )
        self.assertEqual(data["financialData"]["lender"], "")
        self.assertNotIn("lenderSource", data["financialData"])

    def test_a_record_with_no_lender_name_leaves_it_blank(self):
        data = calculated()
        _restore_text_display_fields(
            data, FinancialStatus(lender=None), StubRecord(lender_name=None)
        )
        self.assertEqual(data["financialData"]["lender"], "")

    def test_no_record_at_all_behaves_exactly_as_before(self):
        data = calculated()
        _restore_text_display_fields(data, FinancialStatus(lender=None), None)
        self.assertEqual(data["financialData"]["lender"], "")

    def test_the_two_argument_call_still_works(self):
        """Three existing call sites and test_positional_contract use it."""
        data = calculated()
        _restore_text_display_fields(data, FinancialStatus(lender="BUREAU BANK"))
        self.assertEqual(data["financialData"]["lender"], "BUREAU BANK")

    def test_spouse_name_is_still_restored(self):
        data = calculated()
        _restore_text_display_fields(
            data, FinancialStatus(wife_husband_names="JANE DOE"), None
        )
        self.assertEqual(data["financialData"]["spouseName"], "JANE DOE")

    def test_the_deed_loan_type_is_exposed_when_present(self):
        data = calculated()
        _restore_text_display_fields(
            data, FinancialStatus(lender=None), StubRecord(loan_type="FHA")
        )
        self.assertEqual(data["financialData"]["deedLoanType"], "FHA")

    def test_an_unconfirmed_record_does_not_expose_a_loan_type(self):
        data = calculated()
        _restore_text_display_fields(
            data,
            FinancialStatus(lender=None),
            StubRecord(loan_type="FHA", name_confirmed=False),
        )
        self.assertNotIn("deedLoanType", data["financialData"])
