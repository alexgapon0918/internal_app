"""Presentation rules for the property timeline page (EXSTNGIMPL-47).

These pin the reading experience, not the arithmetic: that a rep never sees a
database field name, that every figure on the page is punctuated the same
way, and that an unreadable value stays visible instead of being tidied into
a blank.
"""

from datetime import date, datetime

from django.template import Context, Template
from django.test import SimpleTestCase

from sales_app.property_timeline import display


class FieldLabelTests(SimpleTestCase):
    def test_a_database_field_name_becomes_english(self):
        self.assertEqual(display.field_label("original_loan_date"), "Original loan date")
        self.assertEqual(
            display.field_label("original_loan_amount"), "Original loan amount"
        )

    def test_sentence_case_not_title_case(self):
        """"Original Loan Date" reads like a form field, not a fact."""
        self.assertEqual(display.field_label("original_loan_amount"), "Original loan amount")

    def test_an_overridden_label_wins_over_sentence_case(self):
        self.assertEqual(display.field_label("mortgage_rate"), "Interest rate")

    def test_an_unknown_field_still_gets_read_as_english(self):
        """A new finding must never reach the page as a raw key."""
        self.assertEqual(display.field_label("some_new_field"), "Some new field")

    def test_an_empty_field_does_not_raise(self):
        self.assertEqual(display.field_label(None), "")


class KindLabelTests(SimpleTestCase):
    def test_event_kinds_read_as_events(self):
        self.assertEqual(display.kind_label("purchase"), "Bought the home")
        self.assertEqual(display.kind_label("refinance"), "Refinanced")
        self.assertEqual(display.kind_label("transfer_in"), "Title transfer")

    def test_every_kind_build_can_emit_has_a_label(self):
        """Nothing build_timeline produces may fall through to the raw key."""
        for kind in (
            "purchase",
            "transfer_in",
            "sale_out",
            "prior_owner",
            "purchase_loan",
            "refinance",
            "second",
        ):
            self.assertIn(kind, display.KIND_LABELS, kind)

    def test_an_unmapped_kind_is_still_readable(self):
        self.assertEqual(display.kind_label("tax_lien"), "Tax lien")


class DateTests(SimpleTestCase):
    def test_an_iso_date_becomes_readable(self):
        self.assertEqual(display.pretty_date("2003-10-03"), "3 Oct 2003")

    def test_the_leading_zero_is_dropped(self):
        """%-d is not portable to Windows, where this also renders."""
        self.assertEqual(display.pretty_date("2003-10-03"), "3 Oct 2003")
        self.assertEqual(display.pretty_date("2003-10-26"), "26 Oct 2003")

    def test_an_american_slash_date_is_read_month_first(self):
        self.assertEqual(display.pretty_date("03/04/2012"), "4 Mar 2012")

    def test_a_date_object_is_accepted(self):
        self.assertEqual(display.pretty_date(date(2019, 6, 10)), "10 Jun 2019")
        self.assertEqual(display.pretty_date(datetime(2019, 6, 10, 9, 0)), "10 Jun 2019")

    def test_the_compact_vendor_form_is_read(self):
        """original_loan_date really does hold "20190702.0".

        A YYYYMMDD integer that went through a float on the way in is a
        format, not a corruption. Leaving it raw put `20031003` on the page
        beside `3 Oct 2003` for the same loan.
        """
        self.assertEqual(display.pretty_date("20190702.0"), "2 Jul 2019")
        self.assertEqual(display.pretty_date("20031003"), "3 Oct 2003")

    def test_an_eight_digit_number_that_is_not_a_date_stays_unread(self):
        """strptime rejects the impossible day, so nothing is invented."""
        self.assertIsNone(display.parse_date("20031345"))
        self.assertEqual(display.pretty_date("20031345"), "20031345")

    def test_an_unreadable_date_stays_visible(self):
        """A blank would read as "no date on file" -- a different claim."""
        self.assertEqual(display.pretty_date("not a date"), "not a date")

    def test_the_page_and_the_comparison_share_one_parser(self):
        """Otherwise the page shows two tidy dates for a pair never compared.

        Not a style point: if these ever diverge, the page starts making a
        claim of comparability that reconcile did not make. If this fails,
        fix the parser -- do not give display.py its own.
        """
        # Imported from the submodule path, not the package: the package
        # __init__ binds the name `reconcile` to the FUNCTION, so
        # `from sales_app.property_timeline import reconcile` hands back a
        # function with no parse_date on it.
        from sales_app.property_timeline.reconcile import parse_date

        self.assertIs(display.parse_date, parse_date)

    def test_nothing_becomes_an_em_dash(self):
        self.assertEqual(display.pretty_date(None), "—")
        self.assertEqual(display.pretty_date(""), "—")


class MoneyTests(SimpleTestCase):
    def test_thousands_are_separated(self):
        self.assertEqual(display.money(409700.0), "$409,700")
        self.assertEqual(display.money("1124000"), "$1,124,000")

    def test_cents_are_rounded_away_for_display_only(self):
        self.assertEqual(display.money(362051.90), "$362,052")

    def test_a_real_zero_is_a_figure_not_a_blank(self):
        self.assertEqual(display.money(0), "$0")

    def test_nothing_becomes_an_em_dash(self):
        self.assertEqual(display.money(None), "—")
        self.assertEqual(display.money("not a number"), "—")


class RateTests(SimpleTestCase):
    def test_a_rate_carries_its_percent_sign(self):
        self.assertEqual(display.rate(5.75), "5.75%")

    def test_a_deed_eighth_keeps_its_third_decimal(self):
        self.assertEqual(display.rate(6.375), "6.375%")

    def test_trailing_zeros_are_trimmed(self):
        """Padding to a fixed width makes rounding look like disagreement."""
        self.assertEqual(display.rate(6.0), "6%")
        self.assertEqual(display.rate(6.38), "6.38%")

    def test_nothing_becomes_an_em_dash(self):
        self.assertEqual(display.rate(None), "—")


class FindingValueTests(SimpleTestCase):
    def test_each_field_is_printed_in_its_own_units(self):
        self.assertEqual(
            display.finding_value(409700.0, "original_loan_amount"), "$409,700"
        )
        self.assertEqual(
            display.finding_value("2003-10-03", "original_loan_date"), "3 Oct 2003"
        )
        self.assertEqual(display.finding_value(6.375, "mortgage_rate"), "6.375%")

    def test_a_missing_side_is_an_em_dash(self):
        self.assertEqual(display.finding_value(None, "original_loan_amount"), "—")
        self.assertEqual(display.finding_value("", "original_loan_date"), "—")

    def test_every_field_reconcile_emits_knows_its_units(self):
        """A new finding must not land on the page as an unpunctuated float."""
        for field in ("original_loan_amount", "original_loan_date", "mortgage_rate"):
            self.assertNotEqual(display.field_type(field), "text", field)


class TemplateFilterTests(SimpleTestCase):
    """The filters are wrappers, so this only proves they are wired up."""

    def render(self, body, **context):
        return Template("{% load filters %}" + body).render(Context(context)).strip()

    def test_field_label_filter(self):
        self.assertEqual(
            self.render("{{ f|field_label }}", f="original_loan_date"),
            "Original loan date",
        )

    def test_kind_label_filter(self):
        self.assertEqual(self.render("{{ k|kind_label }}", k="refinance"), "Refinanced")

    def test_finding_value_filter_takes_the_field_as_its_argument(self):
        self.assertEqual(
            self.render("{{ v|finding_value:f }}", v=409700.0, f="original_loan_amount"),
            "$409,700",
        )

    def test_money_and_pretty_date_filters(self):
        self.assertEqual(self.render("{{ v|money }}", v=156000), "$156,000")
        self.assertEqual(
            self.render("{{ v|pretty_date }}", v="2024-12-05"), "5 Dec 2024"
        )


class NegativeMoneyTests(SimpleTestCase):
    """The sign goes outside the currency symbol.

    Negative equity -- a client underwater -- is the figure on this page most
    likely to be negative and the one that most needs to read as a number
    rather than a typo.
    """

    def test_the_minus_precedes_the_dollar(self):
        self.assertEqual(display.money(-100000), "-$100,000")

    def test_positive_money_is_unchanged(self):
        self.assertEqual(display.money(100000), "$100,000")

    def test_negative_zero_does_not_grow_a_sign(self):
        self.assertEqual(display.money(-0.4), "$0")
