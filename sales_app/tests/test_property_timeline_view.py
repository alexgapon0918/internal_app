"""The money behaviour: who pays the vendor, and when.

The whole point of this page is that it does NOT bill per page view the way
property_detail_view has been doing. These tests assert that directly -- a
cached row must produce ZERO vendor calls.

Patch target note: views.py imports fetch_and_store INSIDE the view function
to avoid a circular import (store.py imports views.py at module level), so
there is no sales_app.views.fetch_and_store attribute. Patch it at its source
module instead. remaining_for_live IS a module-level name in views, so that
one is patched on views.
"""

import json
import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import ApiCallLedger, FinancialStatus, PropertyRecord, Users
from sales_app.property_timeline import layout as L

FIXTURES = Path(__file__).parent / "fixtures"
HIT = json.loads((FIXTURES / "property_detail_hit.json").read_text(encoding="utf-8"))

AuthUser = get_user_model()
USER_ID = 770101

STORE = "sales_app.completeness.store.fetch_and_store"
BUDGET = "sales_app.views.remaining_for_live"


@override_settings(SECURE_SSL_REDIRECT=False)
class PropertyTimelineViewTests(TestCase):
    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        Users.objects.create(
            user_id=USER_ID,
            first_name="QUINN",
            last_name="SAMPLE",
            address="1 EXAMPLE ST",
            city="SAN DIEGO",
            state="CA",
            zip_code="92101",
            email="quinn@example.com",
            phone_number="6195550100",
        )
        FinancialStatus.objects.create(
            user_id=USER_ID,
            created_at=date.today(),
            level=1,
            new_term_with_goodloan=360,
            home_market_value=Decimal("700000"),
            purchase_price=Decimal("400000"),
            original_loan_amount=Decimal("429000"),
            mortgage_overall_balance=Decimal("400000"),
        )
        cls.staff = AuthUser.objects.create_user(
            username="rep", password="x", email="rep@example.com"
        )

    def setUp(self):
        # auth_app.signals.log_user_login needs a non-null ip_address, which
        # the test client's force_login request does not carry unless DEBUG
        # is patched True (module-level constant, so override_settings can't
        # reach it). Enforce2FAMiddleware also redirects any authenticated
        # user with no confirmed OTP device -- same two workarounds as
        # test_property_rent.py and test_household_linking.py.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.client = Client()
        self.client.force_login(self.staff)
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

    def _url(self):
        return reverse("property_timeline_view", args=[USER_ID])

    def _cache_a_row(self, outcome=PropertyRecord.Outcome.HIT, payload=HIT):
        return PropertyRecord.objects.create(
            user_id=USER_ID,
            address_used="1 EXAMPLE ST, SAN DIEGO CA 92101",
            outcome=outcome,
            payload=payload,
            name_confirmed=True,
            fetched_at=timezone.now(),
        )

    @patch(STORE)
    def test_a_cached_row_costs_nothing(self, fetch):
        self._cache_a_row()
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 200)
        fetch.assert_not_called()

    @patch(STORE)
    def test_no_row_fetches_exactly_once(self, fetch):
        fetch.side_effect = lambda user, caller: self._cache_a_row()
        self.client.get(self._url())
        self.assertEqual(fetch.call_count, 1)

    @patch(STORE)
    def test_a_stored_miss_is_not_re_fetched(self, fetch):
        self._cache_a_row(outcome=PropertyRecord.Outcome.NOT_FOUND, payload=None)
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 200)
        fetch.assert_not_called()

    @patch(STORE)
    @patch(BUDGET, return_value=0)
    def test_an_exhausted_allowance_spends_nothing(self, _budget, fetch):
        self.client.get(self._url())
        fetch.assert_not_called()

    @patch(STORE)
    @patch(BUDGET, return_value=0)
    def test_an_exhausted_allowance_still_renders_cached_data(self, _budget, fetch):
        self._cache_a_row()
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 200)
        fetch.assert_not_called()

    def test_the_page_shows_when_the_data_was_fetched(self):
        # Wording changed with the 09-18 design pass ("Public records as of"
        # -> the record stamp). What this pins is unchanged: a rep can always
        # see HOW OLD the records are before quoting them.
        self._cache_a_row()
        response = self.client.get(self._url())
        self.assertContains(response, "Captured")

    def test_the_page_renders_the_clients_timeline_events(self):
        # build_timeline() and reconcile() are unit-tested in isolation
        # elsewhere; this is the integration seam -- it proves the view
        # actually wires their output into the template rather than, say,
        # passing an empty timeline that happens to 200. "Rocket Mortgage
        # Llc" is a real lenderName in the HIT fixture's mortgageHistory,
        # under a document dated after this client's own purchase, so it
        # renders as one of their events, not a previous owner's. The
        # section heading changed with the 09-18 design pass; it is asserted
        # here only as proof the facts table rendered at all.
        self._cache_a_row()
        response = self.client.get(self._url())
        self.assertContains(response, "The two sources, fact by fact")
        self.assertContains(response, "Rocket Mortgage Llc")

    @patch(STORE)
    def test_refresh_spends_one_call_and_redirects(self, fetch):
        self._cache_a_row()
        response = self.client.post(
            reverse("property_timeline_refresh", args=[USER_ID])
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.kwargs["caller"], "rep_timeline")

    @patch(STORE)
    def test_refresh_rejects_a_get(self, fetch):
        response = self.client.get(reverse("property_timeline_refresh", args=[USER_ID]))
        self.assertEqual(response.status_code, 405)
        fetch.assert_not_called()

    @patch(STORE)
    @patch(BUDGET, return_value=0)
    def test_refresh_spends_nothing_when_the_allowance_is_gone(self, _budget, fetch):
        self._cache_a_row()
        self.client.post(reverse("property_timeline_refresh", args=[USER_ID]))
        fetch.assert_not_called()

    def test_an_unknown_client_404s(self):
        response = self.client.get(reverse("property_timeline_view", args=[999999]))
        self.assertEqual(response.status_code, 404)

    @patch(STORE)
    def test_a_client_with_no_address_is_never_fetched_for(self, fetch):
        Users.objects.create(
            user_id=770103,
            first_name="NO",
            last_name="ADDRESS",
            address="",
            city="",
            state="",
            zip_code="",
            email="noaddress@example.com",
            phone_number="6195550102",
        )
        response = self.client.get(reverse("property_timeline_view", args=[770103]))
        self.assertEqual(response.status_code, 200)
        fetch.assert_not_called()

    def _replace_row_with_a_hit(self):
        # Mirrors store_property_record()'s update_or_create -- user_id is
        # unique=True on PropertyRecord, so a bare .create() over an existing
        # row (e.g. the stale ERROR row a retry replaces) raises
        # IntegrityError instead of the overwrite production code performs.
        record, _created = PropertyRecord.objects.update_or_create(
            user_id=USER_ID,
            defaults=dict(
                address_used="1 EXAMPLE ST, SAN DIEGO CA 92101",
                outcome=PropertyRecord.Outcome.HIT,
                payload=HIT,
                name_confirmed=True,
                fetched_at=timezone.now(),
            ),
        )
        return record

    @patch(STORE)
    def test_an_error_row_is_retried_on_the_timeline_page_too(self, fetch):
        """A transient vendor blip must self-heal on the next page load.

        Before this fix, `record is not None` disabled every later fetch, so
        one failed call permanently pinned a client here -- same bug as
        property_detail_view, same fix (_needs_fetch), pinned on both views so
        they cannot drift back out of sync with each other.
        """
        self._cache_a_row(outcome=PropertyRecord.Outcome.ERROR, payload=None)
        fetch.side_effect = lambda user, caller: self._replace_row_with_a_hit()
        self.client.get(self._url())
        self.assertEqual(fetch.call_count, 1)


@override_settings(SECURE_SSL_REDIRECT=False)
class AnonymousAccessTests(TestCase):
    """Neither view has a login-enforcing safety net except its own decorator.

    Enforce2FAMiddleware only acts once user.is_authenticated is True, and
    there is no global login-required middleware in this project, so an
    unauthenticated request reaches these views unless @login_required stops
    it. That matters twice over: the page serves client PII (address,
    mortgage balances, deed and lien history) behind a sequential integer id,
    and the refresh endpoint spends a shared, budget-limited vendor call that
    CSRF alone does not gate (an anonymous client can GET any page for a
    valid token, then POST it).

    Deliberately does NOT call force_login -- that is the whole point.
    """

    databases = ["default", "for_auth"]

    ANON_USER_ID = 770301

    @classmethod
    def setUpTestData(cls):
        Users.objects.create(
            user_id=cls.ANON_USER_ID,
            first_name="ASHER",
            last_name="SAMPLE",
            address="3 EXAMPLE BLVD",
            city="SAN DIEGO",
            state="CA",
            zip_code="92101",
            email="asher@example.com",
            phone_number="6195550300",
        )

    @patch(STORE)
    def test_the_timeline_page_is_not_readable_anonymously(self, fetch):
        response = self.client.get(
            reverse("property_timeline_view", args=[self.ANON_USER_ID])
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(response.status_code, 200)

    @patch(STORE)
    def test_refresh_cannot_be_triggered_anonymously(self, fetch):
        response = self.client.post(
            reverse("property_timeline_refresh", args=[self.ANON_USER_ID])
        )
        fetch.assert_not_called()
        self.assertNotEqual(response.status_code, 200)


@override_settings(SECURE_SSL_REDIRECT=False)
class PropertyDetailCachingTests(TestCase):
    """The old Property Data page must stop paying on every open.

    Same shape as PropertyTimelineViewTests but a different client id and a
    different view, because these assertions are about property_detail_view.
    """

    databases = ["default", "for_auth"]

    DETAIL_USER_ID = 770202

    @classmethod
    def setUpTestData(cls):
        Users.objects.create(
            user_id=cls.DETAIL_USER_ID,
            first_name="DANA",
            last_name="SAMPLE",
            address="2 EXAMPLE AVE",
            city="SAN DIEGO",
            state="CA",
            zip_code="92101",
            email="dana@example.com",
            phone_number="6195550200",
        )
        FinancialStatus.objects.create(
            user_id=cls.DETAIL_USER_ID,
            created_at=date.today(),
            level=1,
            new_term_with_goodloan=360,
            home_market_value=Decimal("700000"),
            purchase_price=Decimal("400000"),
            original_loan_amount=Decimal("429000"),
            mortgage_overall_balance=Decimal("400000"),
        )
        cls.staff = AuthUser.objects.create_user(
            username="rep2", password="x", email="rep2@example.com"
        )

    def setUp(self):
        # auth_app.signals.log_user_login needs a non-null ip_address, which
        # the test client's force_login request does not carry unless DEBUG
        # is patched True (module-level constant, so override_settings can't
        # reach it). Enforce2FAMiddleware also redirects any authenticated
        # user with no confirmed OTP device -- same two workarounds as
        # test_property_rent.py and test_household_linking.py.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.client = Client()
        self.client.force_login(self.staff)
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

    def _url(self):
        return reverse("property_detail_view", args=[self.DETAIL_USER_ID])

    def _cache_a_row(self, outcome=PropertyRecord.Outcome.HIT, payload=HIT):
        return PropertyRecord.objects.create(
            user_id=self.DETAIL_USER_ID,
            address_used="2 EXAMPLE AVE, SAN DIEGO CA 92101",
            outcome=outcome,
            payload=payload,
            name_confirmed=True,
            fetched_at=timezone.now(),
        )

    @patch(STORE)
    def test_a_cached_row_is_served_without_calling_the_vendor(self, fetch):
        self._cache_a_row()
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 200)
        fetch.assert_not_called()

    @patch(STORE)
    def test_with_no_row_it_does_not_pull_and_says_so(self, fetch):
        """The pull moved to the profile; this page only reads what it stored."""
        response = self.client.get(self._url())
        fetch.assert_not_called()
        self.assertEqual(response.status_code, 404)
        self.assertContains(
            response, "No title record has been pulled", status_code=404
        )

    @patch(STORE)
    def test_a_stored_not_found_renders_404_without_re_fetching(self, fetch):
        self._cache_a_row(outcome=PropertyRecord.Outcome.NOT_FOUND, payload=None)
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 404)
        fetch.assert_not_called()

    @patch(STORE)
    def test_an_error_row_is_not_retried_here(self, fetch):
        """Retrying an ERROR row is the profile's job now (see below)."""
        self._cache_a_row(outcome=PropertyRecord.Outcome.ERROR, payload=None)
        self.client.get(self._url())
        fetch.assert_not_called()

    def _replace_row_with_a_hit(self):
        # Mirrors store_property_record()'s update_or_create -- user_id is
        # unique=True on PropertyRecord, so a bare .create() over an existing
        # row (e.g. the stale ERROR row a retry replaces) raises
        # IntegrityError instead of the overwrite production code performs.
        record, _created = PropertyRecord.objects.update_or_create(
            user_id=self.DETAIL_USER_ID,
            defaults=dict(
                address_used="2 EXAMPLE AVE, SAN DIEGO CA 92101",
                outcome=PropertyRecord.Outcome.HIT,
                payload=HIT,
                name_confirmed=True,
                fetched_at=timezone.now(),
            ),
        )
        return record

    @patch(STORE)
    def test_an_error_row_says_so_honestly(self, fetch):
        self._cache_a_row(outcome=PropertyRecord.Outcome.ERROR, payload=None)
        response = self.client.get(self._url())
        fetch.assert_not_called()
        self.assertEqual(response.status_code, 500)
        self.assertContains(response, "could not reach", status_code=500)
        # error.html has a static "...or contact support if the issue
        # persists" footer on every error page, so "contact support" alone
        # is present regardless of which message this branch chose. The
        # thing that must NOT appear is the generic missing-payload wording
        # this branch exists to replace -- nothing is "missing" here, the
        # vendor was simply unreachable.
        self.assertNotContains(
            response, "appear to be missing", status_code=500
        )

    @patch(STORE)
    def test_a_not_found_surfaces_the_vendors_own_message(self, fetch):
        not_found_payload = json.loads(
            (FIXTURES / "property_detail_not_found.json").read_text(encoding="utf-8")
        )
        self._cache_a_row(
            outcome=PropertyRecord.Outcome.NOT_FOUND, payload=not_found_payload
        )
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 404)
        fetch.assert_not_called()
        self.assertContains(
            response, not_found_payload["statusMessage"], status_code=404
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class ProfileTitlePullTests(TestCase):
    """Opening a client's profile is what pulls the title record."""

    databases = ["default", "for_auth"]

    PROFILE_USER_ID = 770303

    @classmethod
    def setUpTestData(cls):
        Users.objects.create(
            user_id=cls.PROFILE_USER_ID,
            first_name="ROBIN",
            last_name="SAMPLE",
            address="3 EXAMPLE CT",
            city="SAN DIEGO",
            state="CA",
            zip_code="92101",
            email="robin@example.com",
            phone_number="6195550300",
        )
        FinancialStatus.objects.create(
            user_id=cls.PROFILE_USER_ID,
            created_at=date.today(),
            level=1,
            new_term_with_goodloan=360,
            home_market_value=Decimal("700000"),
            purchase_price=Decimal("400000"),
            original_loan_amount=Decimal("429000"),
            mortgage_overall_balance=Decimal("400000"),
        )
        cls.staff = AuthUser.objects.create_user(
            username="rep3", password="x", email="rep3@example.com"
        )

    def setUp(self):
        # Same DEBUG and OTP workarounds as the classes above.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.client = Client()
        self.client.force_login(self.staff)
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

    def _url(self):
        return reverse("user_detail", args=[self.PROFILE_USER_ID])

    def _store_a_row(self, outcome=PropertyRecord.Outcome.HIT, payload=HIT):
        # update_or_create, as store_property_record() does: user_id is
        # unique, so a retry over an ERROR row must overwrite it.
        record, _created = PropertyRecord.objects.update_or_create(
            user_id=self.PROFILE_USER_ID,
            defaults=dict(
                address_used="3 EXAMPLE CT, SAN DIEGO CA 92101",
                outcome=outcome,
                payload=payload,
                name_confirmed=True,
                fetched_at=timezone.now(),
            ),
        )
        return record

    @patch(STORE)
    def test_opening_the_profile_pulls_once_and_stores(self, fetch):
        fetch.side_effect = lambda user, caller: self._store_a_row()
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(fetch.call_args.kwargs["caller"], "page_view")
        self.assertEqual(
            PropertyRecord.objects.filter(user_id=self.PROFILE_USER_ID).count(), 1
        )

    @patch(STORE)
    def test_a_stored_row_is_not_pulled_again(self, fetch):
        self._store_a_row()
        self.client.get(self._url())
        fetch.assert_not_called()

    @patch(STORE)
    def test_a_stored_miss_is_not_pulled_again(self, fetch):
        self._store_a_row(outcome=PropertyRecord.Outcome.NOT_FOUND, payload=None)
        self.client.get(self._url())
        fetch.assert_not_called()

    @patch(STORE)
    def test_an_error_row_is_retried_rather_than_stuck_forever(self, fetch):
        """A transient vendor failure must self-heal on the next open.

        `record is not None` alone would disable every later pull, pinning
        the client to an ERROR row with no rep-visible way to recover.
        """
        self._store_a_row(outcome=PropertyRecord.Outcome.ERROR, payload=None)
        fetch.side_effect = lambda user, caller: self._store_a_row()
        self.client.get(self._url())
        self.assertEqual(fetch.call_count, 1)

    @patch(STORE)
    @patch(BUDGET, return_value=0)
    def test_an_exhausted_allowance_spends_nothing(self, _budget, fetch):
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 200)
        fetch.assert_not_called()

    @patch(STORE)
    def test_a_client_with_no_address_is_never_pulled_for(self, fetch):
        Users.objects.filter(pk=self.PROFILE_USER_ID).update(address=None)
        self.client.get(self._url())
        fetch.assert_not_called()

    @patch(STORE, side_effect=RuntimeError("vendor down"))
    def test_a_failed_pull_still_renders_the_profile(self, fetch):
        response = self.client.get(self._url())
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(response.status_code, 200)

    @patch(STORE)
    def test_saving_the_base_rate_form_does_not_pull(self, fetch):
        self.client.post(self._url(), {})
        fetch.assert_not_called()


class DesignPassIntegrationTests(PropertyTimelineViewTests):
    """The 09-18 mock's sections are wired to real data, not hardcoded.

    Each of these is an integration seam: facts.py, layout.py and
    build_stats are unit-tested in isolation, so what is proved here is only
    that the view passes their output to the template and the template
    renders it.
    """

    def test_the_stat_tiles_render(self):
        self._cache_a_row()
        response = self.client.get(self._url())
        for tile in ("Home worth", "Equity", "Bought", "Refinances",
                     "Open liens", "Recorded events"):
            self.assertContains(response, tile)

    def test_the_rail_stretches_horizontally_but_never_scales_its_type(self):
        """Percentages across, pixels down, and NO viewBox.

        A viewBox scales everything inside it, including text, so a "12px"
        label was drawn at whatever container-width / viewBox-width came to
        -- a size nobody chose and one that never matched the HTML beside
        it. Percentage x keeps the rail fluid without that.
        """
        self._cache_a_row()
        response = self.client.get(self._url())
        self.assertContains(response, 'class="rail"')
        self.assertNotContains(response, "viewBox=")
        html = response.content.decode()
        self.assertIn('x1="0"', html)
        self.assertRegex(html, r'cx="[\d.]+%"')

    def test_no_label_is_forced_to_a_width_the_server_guessed(self):
        """textLength stretched or squeezed every label to a number measured
        against the wrong font. Its absence is the fix, so pin it."""
        self._cache_a_row()
        response = self.client.get(self._url())
        # The attribute, not the word -- the CSS comment above the labels
        # explains why it is gone and should stay explaining it.
        self.assertNotContains(response, "textLength=")

    def test_the_rail_labels_are_html_so_the_browser_lays_them_out(self):
        self._cache_a_row()
        response = self.client.get(self._url())
        self.assertContains(response, 'class="tl-label')
        self.assertContains(response, 'class="l-kind')

    def test_the_page_does_not_ask_for_tabular_figures(self):
        """Deliberately against design system §21.2, and pinned so it does
        not drift back.

        Object Sans has proportional figures only. A synthesised tabular set
        was built and shipped, and it is unreadable in this face: the only
        sane common advance is the `0` width, `1` is 419 against 733, and
        every `1` then floats in a pocket of air -- `$611,364` renders as
        `$61 1,364`. The money columns are right-aligned, so their right
        edges line up either way; the alignment bought almost nothing and
        cost every number containing a 1 or a 7.
        """
        self._cache_a_row()
        response = self.client.get(self._url())
        html = response.content.decode()
        # The guard rule in .pdf-capture sets it to `normal`, which is fine;
        # what must not appear is anything switching it ON.
        self.assertNotIn("font-variant-numeric: tabular-nums", html)
        self.assertNotIn('"tnum" 1', html)

    def test_the_page_asks_only_for_weights_object_sans_really_has(self):
        """A weight the family lacks is synthesised -- smeared outlines with
        invented metrics. styles.css declares 400/500/700/900."""
        self._cache_a_row()
        response = self.client.get(self._url())
        html = response.content.decode()
        weights = set(re.findall(r"font-weight:\s*(\d{3})", html))
        self.assertTrue(weights, "expected the page to set some weights")
        self.assertLessEqual(weights, {"400", "500", "700", "900"})

    def test_the_pdf_capture_releases_the_rail_from_its_fixed_minimum(self):
        """html2pdf lays its clone out at the PAGE's inner width -- 980px for
        letter landscape at a 10mm margin, which leaves the rail's card about
        910px. `min-width: 1160px` then holds the rail at 1160 inside it, and
        because the capture also sets `overflow: visible`, 215px of EVERY
        rail is painted outside the canvas, where it is not clipped or
        scaled but simply destroyed: the tail of the spine, the last year
        tick, the TODAY flag -- and, on a client whose last event lands late,
        a whole label sliced mid-word.

        The rail's horizontal axis is already percentages, so it needs no
        minimum. The one thing that did was the label LANE, still 150 fixed
        pixels: narrow the rail and the lanes keep their width while the gaps
        between their centres shrink, so they collide. Both move together,
        and the lane's share comes from layout.py so the CSS cannot drift
        from the packing it has to agree with.
        """
        self._cache_a_row()
        response = self.client.get(self._url())
        html = response.content.decode()
        self.assertRegex(html, r"\.pdf-capture\s+\.rail-stage\s*\{[^}]*min-width:\s*0")
        lane = response.context["layout"]["lane_pct"]
        self.assertRegex(
            html,
            r"\.pdf-capture\s+\.tl-label\s*\{[^}]*width:\s*%s%%" % re.escape(str(lane)),
        )

    def test_the_header_is_one_row_and_the_dateline_never_breaks(self):
        """The name and the stamp are two halves of one line, not two lines.

        Allowed to wrap, the stamp drops below the name -- and as the only
        item on that flex line it goes hard LEFT, while `text-align: right`
        still right-aligns its two lines inside it. It reads as a ragged
        indented block rather than a dateline. It needs a long name AND a
        long address, so it misses most of the book and lands on some: 6 of
        a 12-client sample on screen and 10 of 12 in the PDF, which is
        ~340px narrower.

        `nowrap` alone is not enough, because a flex item will not shrink
        below min-content -- the left block would demand the whole name and
        address on one line and overflow instead. So the left is allowed to
        shrink and the right is not: a name and an address have obvious
        places to break and a dateline does not. Shared, the squeeze broke
        it as "PUBLIC RECORD & / CREDIT FILE / CAPTURED 18 AUG / 2026".
        """
        self._cache_a_row()
        html = self.client.get(self._url()).content.decode()
        self.assertRegex(html, r"\.record-head\s*\{[^}]*flex-wrap:\s*nowrap")
        self.assertRegex(
            html, r"\.record-head\s*>\s*div:first-child\s*\{[^}]*min-width:\s*0")
        self.assertRegex(
            html, r"\.record-head\s*>\s*div:last-child\s*\{[^}]*flex:\s*none")
        self.assertRegex(html, r"\.stamp\s*\{[^}]*white-space:\s*nowrap")

    def test_the_lines_budgeted_for_one_row_cannot_take_two(self):
        """layout.py budgets one 17px row for the date, the kind and the
        amount, and two for the lender name -- without ever measuring the
        text, which is what makes the packing trustworthy. A line that wraps
        where the budget says it will not makes its block taller than the
        tier it was placed in and pushes it into the row beneath.

        Free at any lane width, because all three come from a closed
        vocabulary. It bites in the PDF, where the lane is the same SHARE of
        a rail about 21% narrower: "Bought the home" sets within a few pixels
        of the lane there and broke in half.
        """
        self._cache_a_row()
        html = self.client.get(self._url()).content.decode()
        self.assertRegex(
            html, r"\.l-date,\s*\.l-kind,\s*\.l-amt\s*\{[^}]*white-space:\s*nowrap")
        # The lender name is the exception and must stay the exception: it is
        # the only line budgeted for more than one row, and the only one the
        # browser is allowed to break.
        self.assertEqual(L.DETAIL_LINES, 2)
        self.assertRegex(html, r"\.l-det\s*\{[^}]*line-clamp:\s*2")

    def test_a_source_value_that_is_a_name_may_wrap_and_a_number_may_not(self):
        """`VILLAGE CAPITAL AND INVESTMENT` sets 284px wide; its column holds
        215px. The table is `table-layout: fixed`, so an over-long value does
        not widen the column -- and held to one line by `white-space: nowrap`
        it paints straight over the neighbouring source and the verdict
        beside it. Measured at 123px of overlap in a real PDF, on a client
        whose first page looked perfect.

        Only a NAME may wrap. Money and dates keep their single line, which
        is what `nowrap` was there for; `kind` already distinguishes them, so
        the template says which cell is which rather than the stylesheet
        guessing from the text.
        """
        self._cache_a_row()
        response = self.client.get(self._url())
        html = response.content.decode()
        kinds = {f["kind"] for f in response.context["facts"]["facts"]}
        self.assertIn("text", kinds, "expected a lender row to exercise this")
        for kind in kinds:
            self.assertIn("c-val c-val-%s" % kind, html)
        self.assertRegex(html, r"\.c-val\s*\{[^}]*white-space:\s*nowrap")
        self.assertRegex(html, r"\.c-val-text\s*\{[^}]*white-space:\s*normal")

    def test_the_verdict_column_renders_in_english(self):
        """No raw deed_wins / not_comparable reaches the page."""
        self._cache_a_row()
        response = self.client.get(self._url())
        self.assertContains(response, "Verdict")
        for jargon in ("deed_wins", "bureau_wins", "not_comparable", "unresolved"):
            self.assertNotContains(response, jargon)

    def test_an_unknown_era_is_ignored_rather_than_erroring(self):
        """A stale bookmark from before a refresh must not 500 the page."""
        self._cache_a_row()
        response = self.client.get(self._url() + "?era=nonsense")
        self.assertEqual(response.status_code, 200)

    def test_an_era_narrows_the_rail(self):
        self._cache_a_row()
        full = self.client.get(self._url())
        eras = full.context["layout"]["eras"]
        if not eras:
            self.skipTest("this fixture has no clustered era to select")
        narrowed = self.client.get(self._url() + "?era=" + eras[0]["key"])
        self.assertLessEqual(
            len(narrowed.context["layout"]["events"]),
            len(full.context["layout"]["events"]),
        )


@override_settings(SECURE_SSL_REDIRECT=False)
class PdfWasteCapTests(PropertyTimelineViewTests):
    """Which sections may be split across a PDF page, and which may not.

    The PDF is paginated by hand in the template, because html2pdf lays its
    own clone out at the page's inner width and nothing on the server knows
    that geometry. A section that would straddle a boundary is pushed whole
    to the next sheet -- which leaves blank paper, measured at more than half
    a sheet for 328 of the 1,101 clients who have a stored record.

    WASTE_CAP puts a ceiling on that: past it, a section that may safely
    split is left to flow instead. The classification is the dangerous part
    and is what these pin. Marking the event tree splittable would cut a
    time-proportional rail in half, which is the defect the manual pagination
    was written to remove in the first place.
    """

    def test_the_fact_table_may_flow_across_a_page(self):
        self._cache_a_row()
        response = self.client.get(self._url())
        html = response.content.decode()
        marker = 'class="block block-splittable"'
        self.assertIn(marker, html)
        # It introduces the fact table, not something else.
        after = html[html.index(marker):]
        self.assertLess(
            after.index("The two sources, fact by fact"),
            after.index("</section>"),
        )

    def test_the_event_tree_may_never_be_split(self):
        self._cache_a_row()
        html = self.client.get(self._url()).content.decode()
        tree = html[html.index("This property, as an event tree"):]
        # Walk back to the <section> that opens it and prove it is unmarked.
        opening = html[: html.index("This property, as an event tree")]
        section = opening[opening.rindex("<section") :]
        self.assertIn('class="block"', section)
        self.assertNotIn("block-splittable", section)
        # And the rail really is inside it.
        self.assertLess(tree.index('class="rail"'), tree.index("</section>"))

    def test_exactly_one_section_is_splittable(self):
        """Counted over real <section> tags, not over occurrences of the
        word -- the handler's own comments mention it too."""
        self._cache_a_row()
        html = self.client.get(self._url()).content.decode()
        sections = re.findall(r"<section[^>]*>", html)
        splittable = [s for s in sections if "block-splittable" in s]
        self.assertEqual(len(splittable), 1, sections)

    def test_the_cap_is_a_fraction_of_a_page_not_a_pixel_count(self):
        """A pixel constant would mean something different on every page
        size; the rule is expressed as a share of the sheet."""
        self._cache_a_row()
        html = self.client.get(self._url()).content.decode()
        match = re.search(r"const WASTE_CAP = ([\d.]+);", html)
        self.assertIsNotNone(match, "WASTE_CAP is gone")
        cap = float(match.group(1))
        self.assertGreater(cap, 0.0)
        self.assertLess(cap, 1.0)

    def test_the_cap_leaves_room_for_a_heading_before_any_split(self):
        """The cap only fires with a quarter-sheet still unused, which is the
        heading plus several rows. Below about a tenth it would start firing
        in gaps too small to hold the heading, and orphaned headings are what
        the push rule exists to prevent."""
        self._cache_a_row()
        html = self.client.get(self._url()).content.decode()
        cap = float(re.search(r"const WASTE_CAP = ([\d.]+);", html).group(1))
        self.assertGreaterEqual(cap, 0.15)

    def test_the_splittable_check_gates_on_the_class_not_on_the_markup(self):
        """Detecting 'has a table' would silently re-classify any section
        that later gains one."""
        self._cache_a_row()
        html = self.client.get(self._url()).content.decode()
        self.assertIn("classList.contains('block-splittable')", html)


@override_settings(SECURE_SSL_REDIRECT=False)
class PdfDensityTests(PropertyTimelineViewTests):
    """The paper sheet is denser than the screen, and only on paper.

    html2pdf lays its clone out at the page's inner width, 980px, where the
    six stat tiles wrap to two rows -- 147px of chrome against 70 for one
    row. That second row is most of what pushed the event tree onto a sheet
    of its own for 326 of the 1,101 clients with a stored record.

    On paper the tiles are set as one line of running text instead. Holding
    them to one row of tiles was measured and is worse: narrower tiles wrap
    their own contents, so the saving mostly evaporates.

    All of it is scoped to .pdf-capture. The screen keeps the grid, where it
    is scannable and there is no page to overflow -- so these tests pin BOTH
    halves, because a rule that leaked out of .pdf-capture would quietly
    restyle the page for every rep.
    """

    def _css(self):
        self._cache_a_row()
        return self.client.get(self._url()).content.decode()

    def test_the_tiles_are_a_line_of_text_on_paper(self):
        html = self._css()
        self.assertIn(".pdf-capture .stats { display: block !important; }", html)
        self.assertRegex(
            html, r"\.pdf-capture \.stat \{\s*\n?\s*display: inline !important;"
        )

    def test_the_tiles_keep_their_grid_on_screen(self):
        """`.stats` outside .pdf-capture must still be the flex grid."""
        html = self._css()
        screen = re.search(r"\n\s*\.stats \{([^}]*)\}", html)
        self.assertIsNotNone(screen, "the screen rule for .stats is gone")
        self.assertIn("flex", screen.group(1))

    def test_no_density_rule_escapes_the_pdf_scope(self):
        """Every rule in the density pass is prefixed. One that is not would
        restyle the live page for every rep, which is not what any of this is
        for."""
        html = self._css()
        start = html.index("A record sheet can be denser than a screen")
        end = html.index("</style>", start)
        block = html[start:end]
        selectors = re.findall(r"^\s{12}([.#][\w .>-]+)\s*\{", block, re.M)
        self.assertTrue(selectors, "expected to find the density rules")
        for sel in selectors:
            self.assertTrue(
                sel.strip().startswith(".pdf-capture"),
                f"{sel.strip()!r} is not scoped to the PDF capture",
            )

    def test_the_eyebrow_is_dropped_only_on_paper(self):
        html = self._css()
        self.assertIn(".pdf-capture .eyebrow { display: none !important; }", html)
        # Still rendered in the markup -- the screen shows it.
        self.assertIn('class="eyebrow"', html)

    def test_the_figures_themselves_are_unchanged(self):
        """Density is a layout decision. It must not drop or reword a
        figure -- the same six labels appear either way."""
        html = self._css()
        for tile in ("Home worth", "Equity", "Bought", "Refinances",
                     "Open liens", "Recorded events"):
            self.assertIn(tile, html)
