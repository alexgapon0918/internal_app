"""Render the two Elementix templates against real normalized data.

These catch the failure that unit-testing the mapping alone cannot: a template
referencing a key the normalizer does not produce. Django templates fail
silently on a missing variable, so each test asserts on content that can only
appear if the data actually arrived.

Rendered directly rather than through the test client because the views are
behind @login_required plus global 2FA middleware, and the thing worth testing
here is the template/context contract, not Django's auth.
"""

import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.templatetags.filters import as_percent
from sales_app.utils.elementix import source
from sales_app.utils.elementix.errors import ElementixError

PERSON_ID = "f1a2b3c4-0000-4000-8000-000000000001"


class AsPercentFilterTests(SimpleTestCase):
    """The one place a fraction becomes a percent, and None becomes an em
    dash instead of a fabricated 0%."""

    def test_none_renders_as_an_em_dash(self):
        self.assertEqual(as_percent(None), "—")

    def test_a_fraction_is_scaled_and_formatted(self):
        self.assertEqual(as_percent(0.8), "80%")

    def test_digits_argument_controls_precision(self):
        self.assertEqual(as_percent(4650 * 12 / 350000, 1), "15.9%")

    def test_non_numeric_input_renders_as_an_em_dash(self):
        self.assertEqual(as_percent("not-a-number"), "—")


def _search_context(**overrides):
    result = source._fixture_search({"state": "TX"}, "trial key rejected")
    context = {
        "filters": {
            "state": "TX",
            "min_loan_count": None,
            "lender_type": "",
            "window_months": None,
            "per_page": 25,
        },
        "submitted": True,
        "window_choices": source.WINDOW_CHOICES,
        "lender_type_choices": source.LENDER_TYPE_CHOICES,
        "people": result["people"],
        "source": result["source"],
        "notice": result["notice"],
        "error": None,
    }
    context.update(overrides)
    return context


class SearchTemplateTests(SimpleTestCase):
    def test_renders_investor_rows(self):
        html = render_to_string("elementix_search.html", _search_context())
        self.assertIn("Marcus Delgado", html)
        self.assertIn("Adaeze Okonkwo", html)

    def test_money_columns_are_populated_and_formatted(self):
        html = render_to_string("elementix_search.html", _search_context())
        self.assertIn("$12,400,000", html)  # total volume
        self.assertIn("$302,439", html)  # average loan size

    def test_exposure_is_not_shown_on_the_list(self):
        """currentExposure is absent from /people rows -- it exists only on
        GET /person/{id}. A column for it would print $0 for every investor."""
        html = render_to_string("elementix_search.html", _search_context())
        self.assertNotIn("Exposure", html)

    def test_no_template_comment_leaks_into_the_page(self):
        """Django only honours {# #} on a SINGLE line; a multi-line one renders
        as visible text. This covers the search page; the person page has its
        own twin, test_no_template_comment_leaks_into_the_person_page."""
        for template in ("elementix_search.html",):
            html = render_to_string(template, _search_context())
            self.assertNotIn("{#", html)
            self.assertNotIn("#}", html)
            self.assertNotIn("Data-quality flags are shown", html)

    def test_fixture_data_is_labelled_on_screen(self):
        """The single most important property of the whole prototype."""
        html = render_to_string("elementix_search.html", _search_context())
        self.assertIn("Showing sample data, not live Elementix results", html)
        self.assertIn("trial key rejected", html)

    def test_live_data_is_not_labelled_as_sample(self):
        html = render_to_string(
            "elementix_search.html", _search_context(source="live", notice=None)
        )
        self.assertNotIn("Showing sample data", html)
        self.assertIn("Live Elementix data", html)

    def test_fcra_warning_is_always_present(self):
        html = render_to_string("elementix_search.html", _search_context())
        self.assertIn("Prospecting only", html)
        self.assertIn("FCRA", html)

    def test_data_quality_flags_surface(self):
        """Robert Chen is flagged as a title agent and has a very common name.
        Both must be visible, because a high loan count for a title agent is a
        signing artifact rather than a portfolio."""
        html = render_to_string("elementix_search.html", _search_context())
        self.assertIn("attorney / title agent", html)
        self.assertIn("very common name", html)

    def test_search_form_offers_no_fair_lending_filter(self):
        html = render_to_string("elementix_search.html", _search_context())
        self.assertNotIn("hasHispanicName", html)
        self.assertNotIn("gender", html.lower().replace("gender-neutral", ""))

    def test_error_is_shown_when_present(self):
        html = render_to_string(
            "elementix_search.html",
            _search_context(error="Elementix returned HTTP 503.", people=[]),
        )
        self.assertIn("Elementix returned HTTP 503.", html)


class PersonTemplateTests(SimpleTestCase):
    def _context(self):
        detail = source._fixture_detail(PERSON_ID, "trial key rejected")
        detail["person_id"] = PERSON_ID
        detail["error"] = None
        return detail

    def test_renders_the_person_header_and_stats(self):
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("Marcus Delgado", html)
        # Current exposure -- the stat row shows this, not total_volume (the
        # old design's number, absent from the redesigned stat row).
        self.assertIn("$3,100,000", html)

    def test_provenance_chips_render_with_their_counts(self):
        """The signature count IS the confidence, so it must reach the page."""
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("Signature x218", html)
        self.assertIn("SOS Managing Member", html)
        self.assertIn("prov-signature", html)

    def test_a_weak_single_signature_link_is_still_shown_with_its_count(self):
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("Signature x1", html)
        self.assertIn("Research Possible Member", html)

    def test_loan_history_renders_with_lender_type_and_business_purpose(self):
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("Kiavi Funding LLC", html)
        self.assertIn("Private Money", html)
        self.assertIn(">biz<", html)
        self.assertIn("$410,000", html)

    def test_properties_and_distress_render(self):
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("2214 Sycamore School Rd", html)
        self.assertIn("Lis Pendens", html)

    def test_lender_graduation_block_renders(self):
        """Marcus Delgado took private money in 2017, an institutional loan
        (a debt fund) later in 2021 -- a real graduation, read off the
        label rather than a bare bool(firstBankDate)."""
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("Lender graduation", html)
        self.assertIn("Graduated to institutional debt", html)

    def test_no_template_comment_leaks_into_the_person_page(self):
        html = render_to_string("elementix_person.html", self._context())
        self.assertNotIn("{#", html)
        self.assertNotIn("#}", html)
        self.assertNotIn("undocumented on their marketing site", html)

    def test_property_consideration_renders(self):
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("$512,000", html)
        self.assertIn("DELGADO HOLDINGS LLC", html)

    def test_unlock_is_declared_absent(self):
        """The prototype must state plainly that it spends no credits."""
        html = render_to_string("elementix_person.html", self._context())
        self.assertIn("Contact unlock", html)
        self.assertIn("not wired up", html)
        self.assertIn('disabled', html)

    def test_entity_with_no_mechanism_is_visibly_different(self):
        detail = source._fixture_detail(
            "f1a2b3c4-0000-4000-8000-000000000002", None
        )
        detail["person_id"] = "x"
        detail["error"] = None
        html = render_to_string("elementix_person.html", detail)
        self.assertIn("No stated link", html)
        self.assertIn("prov-none", html)

    def test_create_record_button_is_disabled_on_a_fixture_sourced_page(self):
        """CRITICAL: the button must not merely be refused server-side. A
        live-looking button that silently no-ops on click is its own bad
        experience, sitting right under "Sample data... do not quote these
        numbers." """
        html = render_to_string("elementix_person.html", self._context())
        self.assertRegex(
            html,
            r'<button type="submit" class="btn btn-primary"\s*disabled>\s*'
            r'\+ Create client record',
        )
        self.assertIn("Sample data cannot be captured", html)

    def test_create_record_button_is_enabled_on_a_live_sourced_page(self):
        """The disabled state must be conditional, not permanent -- a real
        capture still has to work on live data."""
        detail = self._context()
        detail["source"] = "live"
        detail["notice"] = None
        html = render_to_string("elementix_person.html", detail)
        self.assertNotRegex(
            html,
            r'<button type="submit" class="btn btn-primary"\s*disabled>\s*'
            r'\+ Create client record',
        )
        self.assertNotIn("Sample data cannot be captured", html)

    def test_a_foreclosed_loan_does_not_render_as_satisfied(self):
        """IMPORTANT: is_open merges loanStatus and satisfactionDate into one
        bool; naming the closed branch "Satisfied" unconditionally made a
        foreclosed loan read as a clean payoff -- a false and flattering
        claim about a distressed borrower."""
        detail = self._context()
        detail["loans"] = [
            {
                "id": "m-9001",
                "amount": 240000,
                "date": "2024-01-01",
                "lender_name": "Some Bank",
                "lender_type": "Bank",
                "status": "foreclosed",
                "purpose": "purchase",
                "is_business_purpose": False,
                "addresses": ["1 Foreclosure Ln"],
                "satisfaction_date": None,
                "is_open": False,
                "ltv": None,
            }
        ]
        html = render_to_string("elementix_person.html", detail)
        # "Foreclosed —" -- the real status, with the missing date defaulted
        # to an em dash rather than to "None" or to the word "Satisfied".
        self.assertIn("Foreclosed —", html)
        self.assertNotIn("Satisfied", html)

    def test_a_status_only_closure_does_not_render_satisfied_none(self):
        """IMPORTANT: fixture loan m-1003 is loanStatus=satisfied with no
        satisfactionDate at all -- the literal "Satisfied None" bug."""
        detail = self._context()
        detail["loans"] = [
            {
                "id": "m-1003",
                "amount": 195000,
                "date": "2025-09-11",
                "lender_name": "Roc Capital",
                "lender_type": "Private Money",
                "status": "satisfied",
                "purpose": "purchase",
                "is_business_purpose": True,
                "addresses": ["1130 Hunter Ferrell Rd"],
                "satisfaction_date": None,
                "is_open": False,
                "ltv": None,
            }
        ]
        html = render_to_string("elementix_person.html", detail)
        self.assertIn("Satisfied", html)
        self.assertNotIn("Satisfied None", html)


class UrlWiringTests(SimpleTestCase):
    def test_search_and_detail_urls_reverse(self):
        from django.urls import reverse

        self.assertEqual(reverse("elementix_search"), "/elementix/")
        self.assertEqual(
            reverse("elementix_person", args=[PERSON_ID]),
            f"/elementix/person/{PERSON_ID}/",
        )


# settings.py sets SECURE_SSL_REDIRECT unconditionally, so without this every
# self.client.get() 301s before the view ever runs.
@override_settings(SECURE_SSL_REDIRECT=False)
class NameSearchViewTests(TestCase):
    # Same auth/OTP boilerplate as the other logged-in view tests in this
    # app (see test_elementix_prospect.py, test_prefi_endpoint.py): the
    # AuthRouter only exists outside of TESTING, but the "for_auth" alias is
    # still listed defensively, matching the rest of the suite.
    databases = ["default", "for_auth"]

    NAME_RESULT = {
        "people": [
            {
                "id": "288bc70d",
                "name": "GEORGE KARTOZIA",
                "state": "MD",
                "current_exposure": 2000125,
                "mortgage_count": 16,
                "ownership_count": 10,
                "deed_count": 5,
            }
        ],
        "hidden": 0,
        "source": "live",
        "notice": None,
    }

    def setUp(self):
        # auth_app.signals.log_user_login writes a NOT-NULL ip_address on
        # every user_logged_in signal. It binds DEBUG at import time (`from
        # sales_app.settings import DEBUG`), so override_settings can't
        # reach it; the test client's force_login() builds a request with no
        # REMOTE_ADDR, so the insert fails. Patch the module constant to
        # True -- exactly the signal's own "don't log while
        # developing/testing" intent. Pure test-client artifact: in
        # production DEBUG is False and real requests always carry an IP.
        self.debug_patch = mock.patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.staff = get_user_model().objects.create_user(
            username="rep", password="Str0ngPass!234"
        )

        # Investor Search is gated on can_access_investor_search
        # (EXSTNGIMPL-322 AC 1). Re-fetch after granting: permission lookups
        # are cached per user instance, so has_perm would otherwise keep
        # answering from the pre-grant cache.
        self.staff.user_permissions.add(
            Permission.objects.get(codename="can_access_investor_search")
        )
        self.staff = get_user_model().objects.get(pk=self.staff.pk)

        # Enforce2FAMiddleware redirects any authenticated user with no
        # confirmed OTP device to two_factor:setup, so every authenticated
        # HTTP test must attach a confirmed device and patch devices_for_user.
        self.client.force_login(self.staff)
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        self.otp_patch = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

    def test_a_name_query_calls_the_name_search(self):
        with mock.patch(
            "sales_app.views.elementix_source.search_by_name",
            return_value=self.NAME_RESULT,
        ) as by_name:
            with mock.patch(
                "sales_app.views.elementix_source.search_people"
            ) as by_filter:
                resp = self.client.get(reverse("elementix_search"), {"q": "George Kartozia"})
        by_name.assert_called_once_with("George Kartozia")
        by_filter.assert_not_called()
        self.assertContains(resp, "GEORGE KARTOZIA")

    def test_a_name_query_does_not_also_render_the_state_list_zero_state(self):
        """IMPORTANT: `submitted = bool(request.GET)` used to be True for a
        name query too, so a *successful* name search rendered its own match
        table and then, right below it, "Showing 0 investors" and "No
        investors matched... 3,226 counties" -- the state-filtered list's
        empty state, for a search that was never run."""
        with mock.patch(
            "sales_app.views.elementix_source.search_by_name",
            return_value=self.NAME_RESULT,
        ):
            resp = self.client.get(reverse("elementix_search"), {"q": "George Kartozia"})
        self.assertContains(resp, "GEORGE KARTOZIA")
        self.assertNotContains(resp, "Showing 0 investors")
        self.assertNotContains(resp, "No investors matched")
        self.assertNotContains(resp, "3,226 counties")

    def test_a_state_query_still_uses_the_people_filter(self):
        with mock.patch(
            "sales_app.views.elementix_source.search_people",
            return_value={"people": [], "source": "live", "notice": None},
        ) as by_filter:
            with mock.patch(
                "sales_app.views.elementix_source.segment_size", return_value=0
            ):
                self.client.get(reverse("elementix_search"), {"state": "MD"})
        by_filter.assert_called_once()

    def test_hidden_company_matches_are_reported_not_swallowed(self):
        """assertContains(resp, "3") used to pass for the wrong reason -- it
        matched unrelated template text ("3,226 counties"). Assert the actual
        rendered sentence instead."""
        result = dict(self.NAME_RESULT, hidden=3)
        with mock.patch(
            "sales_app.views.elementix_source.search_by_name", return_value=result
        ):
            resp = self.client.get(reverse("elementix_search"), {"q": "acme"})
        self.assertContains(resp, "3 company or address matches hidden")

    def test_zero_name_matches_says_so(self):
        empty = {"people": [], "hidden": 0, "source": "live", "notice": None}
        with mock.patch(
            "sales_app.views.elementix_source.search_by_name", return_value=empty
        ):
            resp = self.client.get(reverse("elementix_search"), {"q": "nobody"})
        self.assertContains(resp, "No person matched")

    def test_a_vendor_outage_during_name_search_is_shown_not_swallowed(self):
        with mock.patch(
            "sales_app.views.elementix_source.search_by_name",
            side_effect=ElementixError("Elementix returned HTTP 503."),
        ):
            resp = self.client.get(reverse("elementix_search"), {"q": "George"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "503")
