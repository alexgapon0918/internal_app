"""The base-rate box on a client page reprices that client only.

Before this, the box wrote base_rates -- global -- so a rep repricing one file
repriced every client of that product, behind a warning they could click
past. And for a product with no base_rates row (heloc, until 0053) the box had
no form to bind, so Update hid the rate and offered nothing to edit.

Now:
  * the box writes ClientBaseRateOverride for that one client, logged to
    ClientFieldEdit, and "Use product rate" clears it;
  * the engine prices that client off the override -- still with LLPAs on
    top, and over the FHA overlay -- and every other client is untouched;
  * the product rates move to the Base Rates page, behind
    auth_app.can_manage_base_rates.

Gate tests use a plain user with no permissions, never a superuser: a
superuser bypasses permission checks, so a superuser test proves nothing about
the gate (see test_dnc_admin).
"""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import ProgrammingError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.client_types import LEVEL_CONVENTIONAL, LEVEL_HELOC
from sales_app.forms import FileBaseRateForm
from sales_app.loan_limits import conforming_loan_limit
from sales_app.models import (
    BaseRate,
    ClientBaseRateOverride,
    ClientFieldEdit,
    ConformingLoanLimit,
)
from sales_app.services import get_base_rate_override
from sales_app.tests.test_add_spouse_356 import make_fin, make_user
from sales_app.tests.test_fha_loan_amount import _FakeFhaRow
from sales_app.tests.test_home_equity_loan import _priced

PRODUCT_RATE = 0.0675
FILE_RATE = 0.0525


class EnginePricesOffTheFileRateTests(SimpleTestCase):
    """UserFinancialStatus takes the override by name, like quoted_rate, so
    the engine itself stays free of database reads."""

    def test_no_override_prices_off_the_product_rate(self):
        fs = _priced(level=LEVEL_CONVENTIONAL, base_rate=PRODUCT_RATE)
        self.assertEqual(fs.base_rate, PRODUCT_RATE)

    def test_the_override_replaces_the_product_rate(self):
        fs = _priced(
            level=LEVEL_CONVENTIONAL,
            base_rate=PRODUCT_RATE,
            base_rate_override=FILE_RATE,
        )
        self.assertEqual(fs.base_rate, FILE_RATE)
        self.assertEqual(fs.to_dict()["calculatedData"]["baseGoodloanRate"], FILE_RATE)

    def test_llpas_still_apply_on_top_of_the_override(self):
        """It is a base rate, not a final rate: the quoted rate moves with it
        by the same LLPA spread the product rate would have carried."""
        product = _priced(level=LEVEL_CONVENTIONAL, base_rate=PRODUCT_RATE)
        own = _priced(
            level=LEVEL_CONVENTIONAL,
            base_rate=PRODUCT_RATE,
            base_rate_override=FILE_RATE,
        )
        self.assertAlmostEqual(
            product.new_rate_goodloan - own.new_rate_goodloan,
            PRODUCT_RATE - FILE_RATE,
            places=6,
        )

    def test_the_override_wins_over_the_fha_overlay(self):
        row = _FakeFhaRow(new_offered_loan_amount=300_000.0, fha_limit=400_000.0)
        fs = _priced(
            level=LEVEL_CONVENTIONAL,
            fha_row=row,
            base_rate=PRODUCT_RATE,
            base_rate_override=FILE_RATE,
        )
        self.assertEqual(fs.base_rate, FILE_RATE)

    def test_a_heloc_file_prices_flat_at_its_own_rate(self):
        """The home-equity loan takes its base rate with no LLPAs, so the
        file's rate is the rate it is quoted."""
        fs = _priced(level=LEVEL_HELOC, base_rate=0.12, base_rate_override=0.10)
        self.assertAlmostEqual(fs.new_rate_goodloan, 0.10, places=6)


class FileBaseRateFormTests(SimpleTestCase):
    def test_a_rate_is_read_as_a_percent(self):
        form = FileBaseRateForm({"base_rate_percentage": "7.125"})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["base_rate_percentage"], Decimal("7.125"))

    def test_zero_is_refused(self):
        form = FileBaseRateForm({"base_rate_percentage": "0"})
        self.assertFalse(form.is_valid())


class OverrideLookupTests(TestCase):
    def test_no_row_is_none(self):
        self.assertIsNone(get_base_rate_override(990001))

    def test_a_row_is_its_fraction(self):
        ClientBaseRateOverride.objects.create(
            user_id=990002, base_rate=Decimal("0.05250"), set_by="rep"
        )
        self.assertEqual(get_base_rate_override(990002), FILE_RATE)

    def test_a_missing_table_costs_the_override_not_the_page(self):
        """Deploy never runs migrate, so this can ship before its table does.
        Every client page prices through this lookup."""
        with patch.object(
            ClientBaseRateOverride.objects,
            "filter",
            side_effect=ProgrammingError("no table"),
        ), self.assertLogs(level="ERROR"):
            self.assertIsNone(get_base_rate_override(990003))


# SECURE_SSL_REDIRECT is True in production settings; see test_add_spouse_356.
@override_settings(SECURE_SSL_REDIRECT=False)
class RatePageTestCase(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        # Same login scaffolding as test_add_spouse_356.AddSpouseBase.
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)
        self.rep = get_user_model().objects.create_user(
            username="raterep", password="pw12345!"
        )
        device = TOTPDevice.objects.create(
            user=self.rep, name="default", confirmed=True
        )
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)
        self.client.force_login(self.rep)

        BaseRate.objects.update_or_create(
            client_type="irrrl", defaults={"base_rate": Decimal("0.06750")}
        )
        self.client_file = make_user("Rate", "Client")
        make_fin(self.client_file, level=2)
        self.neighbour = make_user("Other", "Client")
        make_fin(self.neighbour, level=2)

    def post_rate(self, user, **data):
        return self.client.post(reverse("user_detail", args=[user.user_id]), data)


class ClientPageSetsTheFileRateTests(RatePageTestCase):
    def test_saving_sets_this_client_only(self):
        response = self.post_rate(self.client_file, base_rate_percentage="5.25")
        self.assertEqual(response.status_code, 302)

        row = ClientBaseRateOverride.objects.get(user_id=self.client_file.user_id)
        self.assertEqual(row.base_rate, Decimal("0.05250"))
        self.assertEqual(row.set_by, "raterep")
        self.assertFalse(
            ClientBaseRateOverride.objects.filter(
                user_id=self.neighbour.user_id
            ).exists()
        )

    def test_saving_does_not_touch_the_product_rate(self):
        """The bug: this used to write base_rates and reprice every client."""
        self.post_rate(self.client_file, base_rate_percentage="5.25")
        self.assertEqual(
            BaseRate.objects.get(client_type="irrrl").base_rate, Decimal("0.06750")
        )

    def test_the_change_is_logged(self):
        self.post_rate(self.client_file, base_rate_percentage="5.25")
        edit = ClientFieldEdit.objects.get(
            user_id=self.client_file.user_id, field_key="base_rate"
        )
        self.assertEqual(edit.old_value, "")
        self.assertEqual(edit.new_value, "5.25%")
        self.assertEqual(edit.edited_by, "raterep")
        self.assertEqual(edit.screen, "client_page")

    def test_use_product_rate_clears_it_and_logs_it(self):
        self.post_rate(self.client_file, base_rate_percentage="5.25")
        response = self.post_rate(self.client_file, action="clear_file_base_rate")
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            ClientBaseRateOverride.objects.filter(
                user_id=self.client_file.user_id
            ).exists()
        )
        last = ClientFieldEdit.objects.filter(
            user_id=self.client_file.user_id, field_key="base_rate"
        ).latest("id")
        self.assertEqual((last.old_value, last.new_value), ("5.25%", ""))

    def test_an_invalid_rate_saves_nothing(self):
        response = self.post_rate(self.client_file, base_rate_percentage="0")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            ClientBaseRateOverride.objects.filter(
                user_id=self.client_file.user_id
            ).exists()
        )

    def test_the_client_is_priced_at_their_rate_and_the_neighbour_is_not(self):
        from sales_app.views import get_user_financial_data

        self.post_rate(self.client_file, base_rate_percentage="5.25")
        mine = get_user_financial_data(self.client_file.user_id)["calculated_data"]
        theirs = get_user_financial_data(self.neighbour.user_id)["calculated_data"]
        self.assertAlmostEqual(mine["calculatedData"]["baseGoodloanRate"], FILE_RATE)
        self.assertAlmostEqual(
            theirs["calculatedData"]["baseGoodloanRate"], PRODUCT_RATE
        )

    def test_next_returns_to_a_page_on_this_site(self):
        target = reverse("dscr_dashboard_view", args=[self.client_file.user_id])
        response = self.post_rate(
            self.client_file, base_rate_percentage="5.25", next=target
        )
        self.assertRedirects(response, target, fetch_redirect_response=False)

    def test_next_never_leaves_the_site(self):
        response = self.post_rate(
            self.client_file, base_rate_percentage="5.25", next="https://evil.example/"
        )
        self.assertRedirects(
            response,
            reverse("user_detail", args=[self.client_file.user_id]),
            fetch_redirect_response=False,
        )

    def test_the_page_says_the_rate_is_this_files(self):
        self.post_rate(self.client_file, base_rate_percentage="5.25")
        response = self.client.get(
            reverse("user_detail", args=[self.client_file.user_id])
        )
        self.assertContains(response, 'id="fileBaseRateNote"')
        self.assertContains(response, 'id="clear-file-rate-btn"')
        self.assertContains(response, "this client only")

    def test_no_note_without_an_override(self):
        response = self.client.get(
            reverse("user_detail", args=[self.client_file.user_id])
        )
        self.assertNotContains(response, 'id="fileBaseRateNote"')
        self.assertNotContains(response, 'id="clear-file-rate-btn"')


class HelocFileCanEditItsRateTests(RatePageTestCase):
    """A product with no base_rates row had no form, so Update did nothing.
    The box no longer needs that row."""

    def setUp(self):
        super().setUp()
        BaseRate.objects.filter(client_type="heloc").delete()
        self.heloc_file = make_user("Heloc", "Client")
        make_fin(self.heloc_file, level=LEVEL_HELOC)

    def test_the_form_renders_without_a_heloc_row(self):
        response = self.client.get(
            reverse("user_detail", args=[self.heloc_file.user_id])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="rate-form"')
        self.assertContains(response, 'id="update-btn"')

    def test_the_rate_saves_without_a_heloc_row(self):
        response = self.post_rate(self.heloc_file, base_rate_percentage="11.5")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            ClientBaseRateOverride.objects.get(
                user_id=self.heloc_file.user_id
            ).base_rate,
            Decimal("0.11500"),
        )
        self.assertFalse(BaseRate.objects.filter(client_type="heloc").exists())


class BaseRatesPageTests(RatePageTestCase):
    def setUp(self):
        super().setUp()
        self.admin = get_user_model().objects.create_user(
            username="rateadmin", password="pw12345!"
        )
        self.admin.user_permissions.add(
            Permission.objects.get(codename="can_manage_base_rates")
        )

    def as_admin(self):
        self.client.force_login(self.admin)

    def test_a_user_without_the_permission_gets_403(self):
        self.assertEqual(self.client.get(reverse("base_rates")).status_code, 403)
        response = self.client.post(
            reverse("base_rates"), {"client_type": "irrrl", "base_rate_percentage": "9"}
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            BaseRate.objects.get(client_type="irrrl").base_rate, Decimal("0.06750")
        )

    def test_the_page_lists_every_product(self):
        self.as_admin()
        response = self.client.get(reverse("base_rates"))
        self.assertEqual(response.status_code, 200)
        for client_type, _label in BaseRate.LEVEL_CHOICES:
            self.assertContains(response, f'id="rate-{client_type}"')

    def test_saving_changes_the_product_rate(self):
        self.as_admin()
        response = self.client.post(
            reverse("base_rates"),
            {"client_type": "irrrl", "base_rate_percentage": "6.5"},
        )
        self.assertRedirects(
            response, reverse("base_rates"), fetch_redirect_response=False
        )
        self.assertEqual(
            BaseRate.objects.get(client_type="irrrl").base_rate, Decimal("0.06500")
        )

    def test_saving_creates_a_missing_product_row(self):
        BaseRate.objects.filter(client_type="heloc").delete()
        self.as_admin()
        self.client.post(
            reverse("base_rates"),
            {"client_type": "heloc", "base_rate_percentage": "12"},
        )
        self.assertEqual(
            BaseRate.objects.get(client_type="heloc").base_rate, Decimal("0.12000")
        )

    def test_an_unknown_product_writes_nothing(self):
        self.as_admin()
        before = BaseRate.objects.count()
        self.client.post(
            reverse("base_rates"),
            {"client_type": "nonsense", "base_rate_percentage": "5"},
        )
        self.assertEqual(BaseRate.objects.count(), before)

    # Conforming loan limits (sales_app/loan_limits.py) are edited here too.
    # The figures below are test values, not FHFA's.

    def test_the_page_lists_the_loan_limits(self):
        self.as_admin()
        response = self.client.get(reverse("base_rates"))
        self.assertContains(response, 'id="limit-2025-10-01"')
        self.assertContains(response, "$832,750")
        self.assertContains(response, "$1,249,125")

    def test_saving_a_new_year_prices_from_its_date(self):
        self.as_admin()
        response = self.client.post(
            reverse("base_rates"), {"effective": "2026-10-01", "baseline": "900000"}
        )
        self.assertRedirects(
            response, reverse("base_rates"), fetch_redirect_response=False
        )
        row = ConformingLoanLimit.objects.get(effective=date(2026, 10, 1))
        # A blank high-cost baseline is 150% of the national one.
        self.assertEqual((row.baseline, row.high_baseline), (900_000, 1_350_000))
        self.assertEqual(conforming_loan_limit(date(2026, 10, 1)), 900_000)

    def test_saving_an_existing_date_corrects_that_row(self):
        self.as_admin()
        self.client.post(
            reverse("base_rates"),
            {
                "effective": "2025-10-01",
                "baseline": "832000",
                "high_baseline": "1248000",
            },
        )
        row = ConformingLoanLimit.objects.get(effective=date(2025, 10, 1))
        self.assertEqual((row.baseline, row.high_baseline), (832_000, 1_248_000))
        self.assertEqual(ConformingLoanLimit.objects.count(), 2)

    def test_an_invalid_limit_writes_nothing_and_shows_the_error(self):
        self.as_admin()
        response = self.client.post(
            reverse("base_rates"), {"effective": "2026-02-30", "baseline": "900000"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid date.")
        self.assertEqual(ConformingLoanLimit.objects.count(), 2)

    def test_deleting_a_row(self):
        self.as_admin()
        self.client.post(
            reverse("base_rates"), {"effective": "2025-10-01", "delete": "1"}
        )
        self.assertFalse(
            ConformingLoanLimit.objects.filter(effective=date(2025, 10, 1)).exists()
        )

    def test_a_user_without_the_permission_cannot_change_a_limit(self):
        response = self.client.post(
            reverse("base_rates"), {"effective": "2025-10-01", "baseline": "1"}
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            ConformingLoanLimit.objects.get(effective=date(2025, 10, 1)).baseline,
            832_750,
        )

    def test_the_nav_link_shows_only_with_the_permission(self):
        self.assertNotContains(
            self.client.get(reverse("user_list")), reverse("base_rates")
        )
        self.as_admin()
        self.assertContains(
            self.client.get(reverse("user_list")), reverse("base_rates")
        )
