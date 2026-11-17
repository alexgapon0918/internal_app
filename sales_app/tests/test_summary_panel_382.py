"""EXSTNGIMPL-382: the summary panel's rules, without a database.

What each field accepts, how it is stored and shown, and how the benefit
cards render with and without a rep's override. The endpoint tests beside
this file (test_soft_pull_summary_edits_382) cover the writes.
"""

import datetime
from decimal import Decimal
from types import SimpleNamespace

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase

from sales_app.figures import with_display
from sales_app import summary_panel
from sales_app.summary_panel import (
    SummaryEditError,
    clean_benefit_overrides,
    clean_user_details,
)


class CleanUserDetailsTests(SimpleTestCase):
    def assertRejected(self, payload, field):
        with self.assertRaises(SummaryEditError) as caught:
            clean_user_details(payload)
        self.assertEqual(caught.exception.field, field)
        self.assertTrue(str(caught.exception))

    def test_only_the_fields_sent_come_back(self):
        self.assertEqual(clean_user_details({"city": " Raleigh "}), {"city": "Raleigh"})
        self.assertEqual(clean_user_details({}), {})

    def test_names_are_required_and_fit_the_column(self):
        self.assertRejected({"first_name": "  "}, "first_name")
        self.assertRejected({"last_name": ""}, "last_name")
        self.assertRejected({"first_name": "A" * 51}, "first_name")
        self.assertEqual(clean_user_details({"last_name": "Ng"}), {"last_name": "Ng"})

    def test_email(self):
        self.assertEqual(clean_user_details({"email": ""}), {"email": None})
        self.assertEqual(
            clean_user_details({"email": "pat@example.com"}),
            {"email": "pat@example.com"},
        )
        self.assertRejected({"email": "pat@"}, "email")
        self.assertRejected({"email": "a" * 40 + "@example.com"}, "email")

    def test_phone_is_stored_in_the_compact_form(self):
        self.assertEqual(
            clean_user_details({"phone_number": "(919) 555-0142"}),
            {"phone_number": "+19195550142"},
        )
        self.assertEqual(
            clean_user_details({"phone_number": ""}), {"phone_number": None}
        )
        self.assertRejected({"phone_number": "555-0142"}, "phone_number")
        self.assertRejected({"phone_number": "abc"}, "phone_number")
        self.assertRejected({"phone_number": "(119) 555-0142"}, "phone_number")

    def test_birth_date_is_month_and_year(self):
        self.assertEqual(
            clean_user_details({"birth_date": "04/1968"}), {"birth_date": "196804"}
        )
        self.assertEqual(
            clean_user_details({"birth_date": "4/1968"}), {"birth_date": "196804"}
        )
        for bad in ("", "1968-04", "13/1968", "April 1968", "04/1868"):
            with self.subTest(bad):
                self.assertRejected({"birth_date": bad}, "birth_date")

    def test_birth_date_cannot_be_in_the_future(self):
        next_year = datetime.date.today().year + 1
        self.assertRejected({"birth_date": f"01/{next_year}"}, "birth_date")

    def test_fico(self):
        self.assertEqual(clean_user_details({"fico": "720"}), {"fico": 720})
        for bad in ("", "299", "851", "720.5", "seven"):
            with self.subTest(bad):
                self.assertRejected({"fico": bad}, "fico")

    def test_state_must_be_a_us_state(self):
        self.assertEqual(clean_user_details({"state": "nc"}), {"state": "NC"})
        self.assertEqual(clean_user_details({"state": ""}), {"state": None})
        self.assertRejected({"state": "ZZ"}, "state")

    def test_zip(self):
        self.assertEqual(
            clean_user_details({"zip_code": "27601"}), {"zip_code": "27601"}
        )
        self.assertEqual(
            clean_user_details({"zip_code": "27601-1234"}), {"zip_code": "27601"}
        )
        self.assertEqual(clean_user_details({"zip_code": ""}), {"zip_code": None})
        self.assertRejected({"zip_code": "2760"}, "zip_code")

    def test_address_and_spouse(self):
        self.assertEqual(
            clean_user_details({"address": "", "spouse_name": " Rebecca "}),
            {"address": None, "spouse_name": "Rebecca"},
        )
        self.assertRejected({"address": "x" * 101}, "address")

    def test_an_unknown_field_is_refused(self):
        self.assertRejected({"ssn": "123"}, "ssn")

    def test_the_first_bad_field_rejects_the_whole_edit(self):
        with self.assertRaises(SummaryEditError):
            clean_user_details({"city": "Raleigh", "fico": "12"})


class CleanBenefitOverridesTests(SimpleTestCase):
    def test_figures_are_kept_to_the_cent(self):
        self.assertEqual(
            clean_benefit_overrides(
                {"payment_reduction": "585.236", "rate_reduction": "1.25"}
            ),
            {"payment_reduction": Decimal("585.24"), "rate_reduction": Decimal("1.25")},
        )

    def test_blank_or_none_resets_the_card(self):
        self.assertEqual(
            clean_benefit_overrides({"term_reduction": None, "tax_difference": ""}),
            {"term_reduction": None, "tax_difference": None},
        )

    def test_currency_punctuation_is_tolerated(self):
        self.assertEqual(
            clean_benefit_overrides({"tax_difference": "$1,200"}),
            {"tax_difference": Decimal("1200.00")},
        )

    def test_bad_figures_are_refused(self):
        for key, raw in (
            ("payment_reduction", "-5"),
            ("payment_reduction", "lots"),
            ("payment_reduction", "NaN"),
            ("term_reduction", "400"),
            ("rate_reduction", "90"),
            ("monthly_savings", "10"),
        ):
            with self.subTest(key=key, raw=raw):
                with self.assertRaises(SummaryEditError) as caught:
                    clean_benefit_overrides({key: raw})
                self.assertEqual(caught.exception.field, key)


class PanelValuesTests(SimpleTestCase):
    def _user(self, **fields):
        base = dict(
            first_name="Pat",
            last_name="Ng",
            email=None,
            phone_number="+19195550142",
            birth_date="196804",
            fico=720,
            address="1 Main St",
            city="Raleigh",
            state="NC",
            zip_code="1720",
        )
        base.update(fields)
        return SimpleNamespace(**base)

    def test_inputs_hold_what_the_rep_types(self):
        values = summary_panel.panel_values(self._user(), "Rebecca", 58)
        self.assertEqual(values["inputs"]["birth_date"], "04/1968")
        self.assertEqual(values["inputs"]["fico"], "720")
        self.assertEqual(values["inputs"]["email"], "")
        self.assertEqual(values["inputs"]["spouse_name"], "Rebecca")
        # A legacy truncated ZIP shows padded, the way the page always showed it.
        self.assertEqual(values["inputs"]["zip_code"], "01720")

    def test_displays(self):
        values = summary_panel.panel_values(self._user(), None, 58)
        self.assertEqual(values["displays"]["name"], "Pat Ng")
        self.assertEqual(values["displays"]["birth_date"], "58 years")
        self.assertEqual(values["displays"]["spouse_name"], "")

    def test_no_age_falls_back_to_the_stored_birth_date(self):
        values = summary_panel.panel_values(self._user(birth_date="bad"), None, None)
        self.assertEqual(values["displays"]["birth_date"], "bad")

    def test_audit_text(self):
        self.assertEqual(summary_panel.audit_text("birth_date", "196804"), "04/1968")
        self.assertEqual(summary_panel.audit_text("fico", 720), "720")
        self.assertEqual(summary_panel.audit_text("email", None), "")


def _calculated(**figures):
    calc = {
        "termReductionWithSavingsAppliedToRemainingTerm": 5,
        "paymentReduction": 585.23,
        "yearlyTaxBenefitDifference": 1200,
    }
    calc.update(figures)
    return with_display({"calculatedData": calc})


class BenefitCardsTests(SimpleTestCase):
    def _render(self, editable=True, overrides=None, **figures):
        context = {
            "calculated_data": _calculated(**figures),
            "rate_difference": 1.25,
            "benefit_overrides": overrides or {},
            "benefits_editable": editable,
            "request": RequestFactory().get("/"),
        }
        return render_to_string("partials/soft_pull_benefits.html", context)

    def test_the_soft_pull_page_gets_the_controls(self):
        html = self._render()
        for key in summary_panel.BENEFITS:
            self.assertIn(f'data-benefit-key="{key}"', html)
        self.assertEqual(html.count("data-benefit-edit"), 4)
        self.assertNotIn("Manual", html)

    def test_the_household_view_does_not(self):
        html = self._render(editable=False)
        self.assertNotIn("data-benefit-key", html)
        self.assertNotIn("data-benefit-input", html)

    def test_an_override_shows_beside_the_calculated_figure(self):
        override = SimpleNamespace(value=Decimal("700.00"), set_by="rep382")
        html = self._render(overrides={"payment_reduction": override})
        self.assertIn("$700", html)
        self.assertIn("Manual", html)
        self.assertIn("Calculated:", html)
        self.assertIn("$585", html)  # whole dollars
        self.assertIn("data-benefit-reset", html)
        self.assertEqual(html.count("soft-pull-benefit-card--manual"), 1)

    def test_an_override_can_turn_a_loss_into_a_figure(self):
        override = SimpleNamespace(value=Decimal("3"), set_by="rep382")
        html = self._render(
            overrides={"term_reduction": override},
            termReductionWithSavingsAppliedToRemainingTerm=-9.5,
        )
        self.assertIn("3 Years", html)
        # The calculated loss is named, never printed with its sign.
        self.assertIn("Calculated:", html)
        self.assertIn("no benefit", html)
        self.assertNotIn("-9", html)

    def test_the_input_starts_at_the_figure_shown(self):
        html = self._render()
        # The card shows the display figure, $585; the editor starts there.
        self.assertIn('value="585.00"', html)

    def test_a_household_include_without_overrides_still_renders(self):
        context = {
            "calculated_data": _calculated(),
            "rate_difference": 1.25,
            "request": RequestFactory().get("/"),
        }
        html = render_to_string("partials/soft_pull_benefits.html", context)
        for figure in ("5 Years", "$585", "1.250%", "$1,200"):
            self.assertIn(figure, html)


class DetailRowTests(SimpleTestCase):
    def test_a_plain_row_keeps_its_stored_value_as_the_original(self):
        html = render_to_string(
            "partials/_soft_pull_detail_row.html",
            {
                "row": "email",
                "label": "Email",
                "field": "email",
                "display": "pat@example.com",
                "value": "pat@example.com",
                "input_type": "email",
                "maxlength": 50,
            },
        )
        self.assertIn('data-detail-row="email"', html)
        self.assertIn('data-detail-input="email"', html)
        self.assertIn('data-original="pat@example.com"', html)
        self.assertIn('maxlength="50"', html)

    def test_the_name_row_has_two_inputs(self):
        html = render_to_string(
            "partials/_soft_pull_detail_row.html",
            {
                "row": "name",
                "label": "Name",
                "kind": "name",
                "display": "Pat Ng",
                "first": "Pat",
                "last": "Ng",
            },
        )
        self.assertIn('data-detail-input="first_name"', html)
        self.assertIn('data-detail-input="last_name"', html)

    def test_the_state_row_is_a_dropdown_with_the_stored_state_selected(self):
        html = render_to_string(
            "partials/_soft_pull_detail_row.html",
            {
                "row": "state",
                "label": "State",
                "kind": "state",
                "field": "state",
                "value": "NC",
                "us_states": [("NC", "North Carolina"), ("SC", "South Carolina")],
            },
        )
        self.assertIn('<option value="NC" selected>', html)
        self.assertIn('<option value="SC" >', html)


class MissedPaymentBadgeTests(SimpleTestCase):
    """The badge on a soft pull account row that went late."""

    def _item(self, count, worst, truncated=False):
        return SimpleNamespace(
            event_count=count, worst_severity_days=worst, events_truncated=truncated
        )

    def _render(self, late_pays):
        from sales_app.views import missed_payment_summary

        entry = SimpleNamespace(missed_payments=missed_payment_summary(late_pays))
        return render_to_string(
            "partials/_missed_payment_badge.html", {"entry": entry}
        ).strip()

    def test_no_late_pays_no_badge(self):
        self.assertEqual(self._render([]), "")

    def test_count_and_worst(self):
        html = self._render([self._item(2, 60)])
        self.assertIn("softpull-missed", html)
        self.assertIn("2 missed &middot; 60d", html)
        self.assertIn(
            "2 missed payments reported on this account, worst 60 days late", html
        )

    def test_items_on_one_account_add_up_and_keep_the_worst(self):
        html = self._render([self._item(1, 30), self._item(2, 90)])
        self.assertIn("3 missed &middot; 90d", html)

    def test_a_truncated_list_says_plus(self):
        html = self._render([self._item(5, 30, truncated=True)])
        self.assertIn("5+ missed", html)

    def test_an_item_with_no_count_still_shows(self):
        html = self._render([self._item(None, None)])
        self.assertIn(">missed</span>", html)
        self.assertNotIn("0 missed", html)

    def test_every_account_row_on_the_page_carries_the_badge(self):
        from pathlib import Path

        page = (
            Path(__file__).resolve().parents[2] / "templates" / "soft_pull.html"
        ).read_text()
        markers = page.count('{% include "partials/_softpull_origin_marker.html" %}')
        badges = page.count('{% include "partials/_missed_payment_badge.html" %}')
        self.assertGreater(markers, 0)
        self.assertEqual(markers, badges)


class LatePaymentLineTests(SimpleTestCase):
    """The late-pay line under an account row, laid out as chips."""

    def _item(self, **fields):
        base = dict(
            event_count=2,
            events_truncated=False,
            worst_severity_days=60,
            history_shape="dated",
            latest_event_month=datetime.date(2026, 3, 1),
            account_status="Open",
            account_closed_date=None,
            detail="30 - 03/26, 60 - 02/25",
        )
        base.update(fields)
        return SimpleNamespace(**base)

    def _render(self, **fields):
        return render_to_string(
            "partials/adverse_row_item.html", {"item": self._item(**fields)}
        )

    def test_each_late_payment_is_its_own_chip(self):
        html = self._render()
        self.assertIn("2 late payments", html)
        self.assertIn('late-chip--30">Mar 2026 &middot; 30 days late</span>', html)
        self.assertIn('late-chip--60">Feb 2025 &middot; 60 days late</span>', html)
        self.assertIn("Account open", html)

    def test_the_report_text_is_kept_as_the_tooltip(self):
        html = self._render()
        self.assertIn('title="As the report lists it: 30 - 03/26, 60 - 02/25"', html)
        self.assertNotIn("household-adverse-detail", html)

    def test_ninety_and_worse_is_red(self):
        html = self._render(
            detail="120 - 05/25, 90 - 04/25,...", event_count=2, events_truncated=True
        )
        self.assertIn('late-chip--90">May 2025 &middot; 120 days late', html)
        self.assertIn("2+ late payments", html)
        self.assertIn("and more", html)

    def test_an_unreadable_month_is_said_not_guessed(self):
        html = self._render(detail="30 - 13/26", event_count=1, latest_event_month=None)
        self.assertIn("date not readable &middot; 30 days late", html)
        self.assertNotIn("over 2 years ago", html)

    def test_the_undated_shape_says_over_2_years_ago_once(self):
        html = self._render(
            detail="Lates +2yr: 2/30, 1/60",
            history_shape="aggregate",
            event_count=3,
            latest_event_month=None,
        )
        self.assertEqual(html.count("over 2 years ago"), 1)
        self.assertIn("2&times; 30 days late", html)
        self.assertIn("1&times; 60 days late", html)
        self.assertIn("Lates +2yr: 2/30, 1/60", html)

    def test_a_closed_account_says_when(self):
        html = self._render(
            account_status="Closed", account_closed_date=datetime.date(2025, 6, 2)
        )
        self.assertIn("Account closed Jun 2025", html)

    def test_text_in_neither_shape_is_printed_as_it_came(self):
        html = self._render(detail="SEE REPORT", event_count=1)
        self.assertIn("SEE REPORT</span>", html)
        self.assertIn("worst 60 days late", html)
