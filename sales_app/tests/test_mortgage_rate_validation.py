"""
EXSTNGIMPL-160: a rep can type an impossible mortgage rate and save it.

``FinancialStatusForm`` validates the two loan-date fields for format, but
nothing at all guards ``mortgage_current_rate``. A 0 entered by hand is
indistinguishable downstream from a 0 the vendor sent, and it does the same
damage: it wipes out the client's current interest deduction and inflates the
savings we quote them.

The bounds are the ones the provenance dot already uses --
``completeness.status.RATE_MIN`` / ``RATE_MAX`` -- so a value that saves clean
is a value that renders a green dot, and neither can drift from the other.
"""

from decimal import Decimal

from django.test import SimpleTestCase

from sales_app.completeness.status import RATE_MAX, RATE_MIN
from sales_app.forms import FinancialStatusForm

FIELD = "mortgage_current_rate"


class MortgageCurrentRateValidationTests(SimpleTestCase):
    """Only this field's errors are asserted; the rest of the form is ignored."""

    def _errors_for(self, value):
        form = FinancialStatusForm(data={FIELD: value})
        form.is_valid()
        return form.errors.get(FIELD, [])

    def test_a_flat_zero_is_rejected(self):
        self.assertTrue(self._errors_for("0"))

    def test_a_sub_one_percent_rate_is_rejected(self):
        """The fraction class a rep could retype by hand: 0.78 for 7.8%."""
        for value in ("0.13", "0.5", "0.78", "0.99"):
            with self.subTest(value=value):
                self.assertTrue(self._errors_for(value))

    def test_a_negative_rate_is_rejected(self):
        """Including the vendor's own -1 sentinel, if a rep ever copies it in."""
        self.assertTrue(self._errors_for("-1"))

    def test_an_absurdly_high_rate_is_rejected(self):
        """575 for 5.75% -- the decimal-point slip in the other direction."""
        self.assertTrue(self._errors_for("575"))

    def test_a_normal_rate_is_accepted(self):
        self.assertEqual(self._errors_for("5.75"), [])

    def test_the_boundaries_themselves_are_accepted(self):
        self.assertEqual(self._errors_for(str(RATE_MIN)), [])
        self.assertEqual(self._errors_for(str(RATE_MAX)), [])

    def test_a_blank_rate_is_still_allowed(self):
        """The column is nullable and most edits do not touch it."""
        for value in ("", None):
            with self.subTest(value=value):
                self.assertEqual(self._errors_for(value), [])

    def test_the_message_tells_the_rep_what_is_wrong(self):
        """A bare "enter a valid value" leaves them guessing at the bounds."""
        message = " ".join(self._errors_for("0"))
        self.assertIn(str(RATE_MIN), message)
        self.assertIn(str(RATE_MAX), message)

    def test_the_accepted_value_survives_cleaning(self):
        form = FinancialStatusForm(data={FIELD: "5.75"})
        form.is_valid()
        self.assertEqual(form.cleaned_data[FIELD], Decimal("5.75"))


class MortgageRateErrorTests(SimpleTestCase):
    """The edit screen never touches FinancialStatusForm.

    ``extract_financial_status_data`` is the only path from the edit form to
    the column (test_heloc_balance_edit says so in as many words), and it does
    no validation at all -- it converts and returns. So the form's clean method
    guards "add new client" and nothing else. Both AJAX save endpoints have to
    check the extracted value themselves.
    """

    def _error(self, value):
        from sales_app.views import extract_financial_status_data, mortgage_rate_error

        return mortgage_rate_error(extract_financial_status_data({FIELD: value}))

    def test_a_flat_zero_is_rejected(self):
        self.assertIsNotNone(self._error("0"))

    def test_a_sub_one_percent_rate_is_rejected(self):
        for value in ("0.13", "0.5", "0.78", "0.99"):
            with self.subTest(value=value):
                self.assertIsNotNone(self._error(value))

    def test_a_negative_rate_is_rejected(self):
        self.assertIsNotNone(self._error("-1"))

    def test_an_absurdly_high_rate_is_rejected(self):
        self.assertIsNotNone(self._error("575"))

    def test_a_normal_rate_passes(self):
        self.assertIsNone(self._error("5.75"))

    def test_the_boundaries_themselves_pass(self):
        self.assertIsNone(self._error(str(RATE_MIN)))
        self.assertIsNone(self._error(str(RATE_MAX)))

    def test_a_blank_rate_passes(self):
        """Most edits never touch the field; it must not become required."""
        self.assertIsNone(self._error(""))

    def test_an_absent_key_passes(self):
        """A POST that omits the field entirely is the common case."""
        from sales_app.views import mortgage_rate_error

        self.assertIsNone(mortgage_rate_error({}))

    def test_an_explicit_none_passes(self):
        """The extractor writes None for a cleared nullable field."""
        from sales_app.views import mortgage_rate_error

        self.assertIsNone(mortgage_rate_error({FIELD: None}))

    def test_the_message_names_the_bounds(self):
        self.assertIn(str(RATE_MAX), self._error("0"))
