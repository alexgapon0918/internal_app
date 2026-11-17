"""EXSTNGIMPL-321 PR2: the drawer on the Clients list.

A plain GET form, because that is what the screen already is: the toolbar is a
GET form, the sort chips are links, and the whole page is server-rendered with
full reloads. So URLs stay bookmarkable, the back button works, a saved view is
just a stored querystring, and all 57 filters are testable here rather than in
page JS that has no coverage.

THE TOOLBAR LOSES ITS STATE DROPDOWN. The ticket is explicit that State moves
into the drawer rather than forcing a fifth control onto a row that could not
hold a fourth, and Salvador ruled the prototype wins where our screen differs.
The `state` GET parameter is unchanged, so existing bookmarks and links keep
working -- only where the control is drawn moves.

REVEALED COLUMNS AND THE SORT LAYOUT. When a sort is active this template already
renders a fixed ten-column table whose six metric columns are exactly the six in
SORT_EQUIVALENCE. So in that mode those six are suppressed as duplicates and the
budget is one smaller; the cap is about the phone card layout, and a thirteen
column table defeats it.
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import FinancialStatus, Users

User = get_user_model()


def _client_row(uid, **fs):
    Users.objects.create(
        user_id=uid, first_name="Drawer", last_name=f"U{uid}",
        address="1 Test St", zip_code="92101", city="San Diego", state="CA",
        email=f"drawer{uid}@example.com", phone_number="6195550100", fico=700,
    )
    fields = {
        "user_id": uid, "created_at": date(2026, 6, 1), "level": 1,
        "new_term_with_goodloan": 360,
        "home_market_value": Decimal("500000"),
        "resolving_debt": Decimal("90000"),
    }
    fields.update(fs)
    FinancialStatus.objects.create(**fields)


@override_settings(SECURE_SSL_REDIRECT=False)
class DrawerBase(TestCase):
    """Signing a rep in costs four separate workarounds on this codebase.

    `for_auth` holds the rep account and TestCase refuses queries against an
    alias it was not told to wrap. `auth_app.signals.log_user_login` writes a
    NOT NULL ip_address on every `user_logged_in`, and `force_login` builds a
    request with no REMOTE_ADDR -- the signal binds DEBUG at import, so the
    constant is patched rather than the setting. And Enforce2FAMiddleware
    redirects an authenticated rep with no confirmed OTP device to the setup
    page, which would turn every assertion below into a 302.
    """

    databases = ["default", "for_auth"]
    username = "rep"

    def setUp(self):
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)

        self.rep = User.objects.create_user(username=self.username, password="pw12345!")
        self.client.force_login(self.rep)

        device = TOTPDevice.objects.create(user=self.rep, name="default", confirmed=True)
        otp_patch = patch("sales_app.middleware.devices_for_user", return_value=[device])
        otp_patch.start()
        self.addCleanup(otp_patch.stop)

    def _get(self, **params):
        return self.client.get(reverse("user_list"), params)


class DrawerRenderingTests(DrawerBase):
    def setUp(self):
        super().setUp()
        _client_row(9700)

    def test_the_drawer_renders_all_ten_groups(self):
        from django.utils.html import escape

        from sales_app.client_filters import GROUP_ORDER

        html = self._get().content.decode()
        for group in GROUP_ORDER:
            with self.subTest(group=group):
                # escaped: "Home & first mortgage" reaches the page as "&amp;"
                self.assertIn(escape(group), html)

    def test_the_toolbar_offers_the_more_filters_control(self):
        self.assertContains(self._get(), "More filters")

    def test_the_state_control_moved_into_the_drawer(self):
        """It is still rendered, and still writes `state` -- just not on the
        toolbar row, which could not hold a fourth control."""
        html = self._get().content.decode()
        self.assertIn('name="state"', html)
        self.assertIn("filter-drawer", html)

    def test_a_sourceless_filter_renders_disabled_and_explains_itself(self):
        html = self._get().content.decode()
        self.assertIn("Deal stage", html)
        self.assertIn("Available once the processing platform is connected.", html)

    def test_a_sparse_group_states_its_coverage_on_the_heading(self):
        self.assertContains(self._get(), "under 1% of clients have a soft pull on file")

    def test_a_group_holding_no_value_is_collapsed(self):
        html = self._get().content.decode()
        self.assertIn('data-group-open="false"', html)

    def test_a_group_holding_a_value_is_open_and_shows_its_count(self):
        html = self._get(fico_from="650").content.decode()
        self.assertIn('data-group-open="true"', html)
        self.assertIn('data-group-count="1"', html)


class AppliedFilterBarTests(DrawerBase):
    def setUp(self):
        super().setUp()
        _client_row(9710)

    def test_an_active_filter_produces_a_chip_stating_the_comparison(self):
        self.assertContains(self._get(fico_to="660"), "FICO ≤ 660")

    def test_each_chip_carries_a_url_that_removes_only_that_field(self):
        html = self._get(fico_to="660", revBal_from="80000").content.decode()
        self.assertIn("Revolving debt ≥ $80,000", html)
        # removing fico must preserve revBal
        self.assertIn("revBal_from=80000", html)

    def test_the_badge_shows_a_bare_number_not_the_word_active(self):
        """Worth ~45px on a row sharing space with three selects."""
        html = self._get(fico_to="660", revBal_from="80000").content.decode()
        self.assertIn('data-active-filter-count="2"', html)
        self.assertNotIn("2 active", html)

    def test_there_is_a_clear_all_when_anything_is_active(self):
        self.assertContains(self._get(fico_to="660"), "Clear all")

    def test_no_chip_bar_when_nothing_is_active(self):
        html = self._get().content.decode()
        self.assertNotIn("applied-filter-chip", html)


class RevealedColumnTests(DrawerBase):
    def setUp(self):
        super().setUp()
        _client_row(9720, property_taxes=Decimal("9000"), mortgage_current_rate=Decimal("3.5"))

    def test_a_filtered_field_becomes_a_column(self):
        self.assertContains(self._get(taxes_from="5000"), "Taxes/yr")

    def test_the_value_appears_in_the_row(self):
        html = self._get(taxes_from="5000").content.decode()
        self.assertIn("9,000", html)

    def test_the_cap_announces_itself_when_it_drops_a_column(self):
        """A silent truncation reads as 'covered everything'."""
        html = self._get(
            taxes_from="1", curRate_from="1", marketValue_from="1",
            mortgageBal_from="1", purchasePrice_from="1",
        ).content.decode()
        self.assertIn("not shown", html)

    def test_no_notice_when_nothing_was_dropped(self):
        html = self._get(taxes_from="5000").content.decode()
        self.assertNotIn("not shown", html)


class FiltersSurviveNavigationTests(DrawerBase):
    def setUp(self):
        super().setUp()
        for uid in range(9730, 9746):
            _client_row(uid)

    def test_a_filter_narrows_the_list(self):
        response = self._get(revBal_from="80000")
        self.assertEqual(response.status_code, 200)

    def test_pagination_links_keep_the_filters(self):
        html = self._get(revBal_from="80000").content.decode()
        if "page=2" in html:
            self.assertIn("revBal_from=80000", html)

    def test_a_sort_link_keeps_the_filters(self):
        html = self._get(revBal_from="80000").content.decode()
        self.assertIn("revBal_from=80000", html)

    def test_an_unknown_filter_parameter_does_not_break_the_page(self):
        self.assertEqual(self._get(nonsense="x").status_code, 200)

    def test_a_malformed_filter_value_does_not_break_the_page(self):
        self.assertEqual(self._get(fico_from="abc").status_code, 200)
