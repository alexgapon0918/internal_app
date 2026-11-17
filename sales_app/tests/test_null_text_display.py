"""The two text fields the NULL->0 blanket still corrupts (EXSTNGIMPL-69).

``combined_data_list`` coerces every None to 0 so ~40 numeric fields survive
float(). PR #260 undid that for ``lender`` and ``wife_husband_names`` by
restoring them from the model after the dict is built, but the restore list
stopped there -- so two leaks from the same cause stayed open:

* ``original_loan_date`` is a CharField too. A NULL one arrives as the integer
  0 and the profile page renders "Recording Date: 0". It is also stored in two
  shapes -- eight digits, and an ``'20210415.0'`` float tail from an earlier
  import -- and services.py only formats the first, so the float tail rendered
  raw. ``_loan_origination_month`` has tolerated both since EXSTNGIMPL-315;
  the display path had not caught up.
* The book email's opening line names the lender mid-sentence. Blanking the
  lender turned "database with 0 who you used" into "database with  who you
  used" -- a hole in a sentence that goes to the customer.

SimpleTestCase throughout: the restore takes objects rather than querysets, and
the email assertions render a template against a hand-built context.
"""

from django.template.loader import render_to_string
from django.test import SimpleTestCase

from sales_app.models import FinancialStatus
from sales_app.services import format_loan_date
from sales_app.views import _restore_text_display_fields


class FormatLoanDateTests(SimpleTestCase):
    """The formatter services.py and the restore now share."""

    def test_eight_digits_become_a_readable_date(self):
        self.assertEqual(format_loan_date("20140121"), "2014-01-21")

    def test_a_float_tail_is_read_as_the_same_date(self):
        self.assertEqual(format_loan_date("20210415.0"), "2021-04-15")

    def test_an_already_formatted_date_is_left_alone(self):
        self.assertEqual(format_loan_date("2014-01-21"), "2014-01-21")

    def test_anything_unreadable_comes_back_untouched(self):
        """Returned, not blanked: an unexpected shape is a data defect to see."""
        self.assertEqual(format_loan_date("sometime in 2014"), "sometime in 2014")

    def test_none_comes_back_as_none(self):
        self.assertIsNone(format_loan_date(None))


class RecordingDateTests(SimpleTestCase):
    """What the "Recording Date" row on user_detail.html ends up showing."""

    def restore(self, stored):
        # 0 is what the positional list handed the engine for a NULL column.
        data = {"financialData": {"originalLoanDate": 0}}
        _restore_text_display_fields(
            data, FinancialStatus(original_loan_date=stored)
        )
        return data["financialData"]["originalLoanDate"]

    def test_a_null_date_renders_blank_not_zero(self):
        """The ticket's symptom: 11,118 clients were shown the digit 0."""
        self.assertEqual(self.restore(None), "")

    def test_an_empty_date_renders_blank(self):
        self.assertEqual(self.restore(""), "")

    def test_a_real_date_survives_the_restore_formatted(self):
        self.assertEqual(self.restore("20140121"), "2014-01-21")

    def test_a_float_tail_row_is_formatted_rather_than_shown_raw(self):
        self.assertEqual(self.restore("20210415.0"), "2021-04-15")

    def test_the_lender_restore_is_unaffected(self):
        data = {"financialData": {"lender": 0, "originalLoanDate": 0}}
        _restore_text_display_fields(
            data, FinancialStatus(lender="ROCKET MORTGAGE", original_loan_date=None)
        )
        self.assertEqual(data["financialData"]["lender"], "ROCKET MORTGAGE")
        self.assertEqual(data["financialData"]["originalLoanDate"], "")


class Blank(dict):
    """Zero for any key not set -- user_detail.html renders dozens of figures.

    Copied from test_leftover_debt_copy: real dict methods must still raise so
    Django falls through to attribute lookup on ``calculatedData.items``.
    """

    def __missing__(self, key):
        if hasattr(dict, key):
            raise KeyError(key)
        return 0


class RecordingDateRowTests(SimpleTestCase):
    """The rendered row, not just the dict the restore produces."""

    def row(self, original_loan_date):
        html = render_to_string(
            "user_detail.html",
            {
                "user": Blank(user_id=154, first_name="ANNETTE", last_name="BAINES"),
                "client_level": 1,
                "calculated_data": {
                    "calculatedData": Blank(),
                    "financialData": Blank(originalLoanDate=original_loan_date),
                    "userData": Blank(),
                },
            },
        )
        after = html.split("Recording Date", 1)[1]
        return after.split("</div>", 2)[1]

    def test_a_blank_date_leaves_the_row_empty(self):
        self.assertNotIn("0", self.row(""))

    def test_a_real_date_still_shows(self):
        self.assertIn("2014-01-21", self.row("2014-01-21"))


class BookEmailOpeningLineTests(SimpleTestCase):
    """The lender is named mid-sentence, so a blank one has to change the copy.

    22,115 clients have no lender on their newest row, and the email is sent to
    them; the profile page can afford an empty cell, this sentence cannot.
    """

    def render(self, lender, year=2017):
        context = {
            "user": {"first_name": "annette"},
            "render_name": "Sam",
            "user_phone_number": "+1 (202) 902-7824",
            "calculated_data": {"financialData": {"lender": lender}},
        }
        if year is not None:
            context["purchase_date_year"] = year
        return render_to_string("book_email_template.html", context)

    def test_a_known_lender_and_year_read_exactly_as_before(self):
        html = self.render("ROCKET MORTGAGE")
        self.assertIn(
            "mutual database with ROCKET MORTGAGE who you used to purchase your "
            "home back in 2017.",
            html,
        )

    def test_a_blank_lender_leaves_no_hole_in_the_sentence(self):
        html = self.render("")
        self.assertNotIn("database with  who", html)
        self.assertIn(
            "mutual database with the lender you used to purchase your home "
            "back in 2017.",
            html,
        )

    def test_a_known_lender_with_no_purchase_year(self):
        html = self.render("ROCKET MORTGAGE", year=None)
        self.assertIn(
            "mutual database with ROCKET MORTGAGE, the lender you used to "
            "purchase your home.",
            html,
        )
        self.assertNotIn("back in", html)

    def test_neither_a_lender_nor_a_year(self):
        html = self.render("", year=None)
        self.assertIn(
            "mutual database with the lender you used to purchase your home.",
            html,
        )
        self.assertNotIn("back in", html)
