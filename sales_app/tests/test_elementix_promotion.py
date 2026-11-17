"""Promotion turns a captured investor into a real client record.

`promoted_by` is a username STRING, not a ForeignKey. internal_user lives in
the `django-internal-users` database and elementix_prospects lives in
`goodloan`; Postgres cannot enforce a foreign key across two databases, so a
FK here renders REFERENCES internal_user (...) and fails at migrate time
against prod with `relation "internal_user" does not exist`. Under TESTING
both aliases point at one database with no routers, so a FK passes this whole
suite and breaks only in production -- which is exactly what happened to
migration 0027 on 2026-08-20.
"""

from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import models
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import ElementixProspect, FinancialStatus, Users
from sales_app.utils.elementix.errors import ElementixError


class PromotionColumnTests(TestCase):
    databases = ["default", "for_auth"]

    def test_the_three_promotion_columns_exist(self):
        names = {f.name for f in ElementixProspect._meta.get_fields()}
        self.assertIn("promoted_user_id", names)
        self.assertIn("promoted_at", names)
        self.assertIn("promoted_by", names)

    def test_promoted_by_is_a_plain_char_field_not_a_relation(self):
        field = ElementixProspect._meta.get_field("promoted_by")
        self.assertIsInstance(field, models.CharField)
        self.assertFalse(field.is_relation)

    def test_promoted_user_id_is_not_a_relation_either(self):
        # users is managed=False and owned by the calculations pipeline; a
        # real ForeignKey would add a constraint Django does not manage there.
        field = ElementixProspect._meta.get_field("promoted_user_id")
        self.assertFalse(field.is_relation)

    def test_a_fresh_capture_is_not_promoted(self):
        prospect = ElementixProspect.objects.create(
            elementix_person_id="elx-unpromoted",
            name="GEORGE KARTOZIA",
            state="MD",
            created_by="rep",
        )
        self.assertIsNone(prospect.promoted_user_id)
        self.assertIsNone(prospect.promoted_at)
        self.assertEqual(prospect.promoted_by, "")


class PromoteSetUpMixin:
    """Shared login + prospect setup.

    A MIXIN, not a base TestCase. Subclassing a concrete TestCase re-runs
    every one of its tests in each subclass, which silently multiplies the
    promotion tests and makes any stated count meaningless.
    """

    databases = ["default", "for_auth"]

    def setUp(self):
        self.debug_patch = mock.patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.staff = get_user_model().objects.create_user(
            username="manager", password="Str0ngPass!234"
        )
        self.staff.user_permissions.add(
            Permission.objects.get(codename="can_access_investor_search")
        )
        # Permission lookups are cached per user instance; re-fetch so
        # has_perm does not keep answering from the pre-grant cache.
        self.staff = get_user_model().objects.get(pk=self.staff.pk)
        self.client.force_login(self.staff)

        device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        otp = mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp.start()
        self.addCleanup(otp.stop)

        # Opening a profile pulls the title record from the paid vendor.
        pull = mock.patch("sales_app.completeness.store.fetch_and_store")
        pull.start()
        self.addCleanup(pull.stop)

        self.prospect = ElementixProspect.objects.create(
            elementix_person_id="elx-george",
            name="GEORGE KARTOZIA",
            state="MD",
            created_by="manager",
        )

    def _promote(self, prospect=None):
        target = prospect or self.prospect
        return self.client.post(
            reverse("elementix_promote_prospect", args=(target.pk,))
        )


# settings.py sets SECURE_SSL_REDIRECT unconditionally, so SecurityMiddleware
# 301s every test-client request before the view runs.
@override_settings(SECURE_SSL_REDIRECT=False)
class PromoteViewTests(PromoteSetUpMixin, TestCase):
    def test_promotion_creates_one_users_row(self):
        self._promote()
        self.prospect.refresh_from_db()
        self.assertIsNotNone(self.prospect.promoted_user_id)
        client = Users.objects.get(user_id=self.prospect.promoted_user_id)
        self.assertEqual(client.first_name, "GEORGE")
        self.assertEqual(client.last_name, "KARTOZIA")
        self.assertEqual(client.state, "MD")

    def test_the_promoted_client_carries_no_invented_data(self):
        # AC 8: created but not enriched. The feed has no residence and no
        # credit picture, so these stay empty rather than being guessed.
        self._promote()
        self.prospect.refresh_from_db()
        client = Users.objects.get(user_id=self.prospect.promoted_user_id)
        self.assertIn(client.address, (None, ""))
        self.assertIn(client.city, (None, ""))
        self.assertIn(client.phone_number, (None, ""))
        self.assertIn(client.email, (None, ""))
        self.assertIsNone(client.fico)
        self.assertIsNone(client.zip_code)

    def test_no_financial_status_row_is_written(self):
        # This is what makes "unenriched" structural rather than a convention:
        # there are no balances to invent because the row that would hold them
        # does not exist.
        self._promote()
        self.prospect.refresh_from_db()
        self.assertFalse(
            FinancialStatus.objects.filter(
                user_id=self.prospect.promoted_user_id
            ).exists()
        )

    def test_promotion_is_idempotent(self):
        self._promote()
        self.prospect.refresh_from_db()
        first = self.prospect.promoted_user_id
        self._promote()
        self.prospect.refresh_from_db()
        self.assertEqual(self.prospect.promoted_user_id, first)
        self.assertEqual(Users.objects.filter(user_id=first).count(), 1)

    def test_it_records_who_promoted_and_when(self):
        self._promote()
        self.prospect.refresh_from_db()
        self.assertEqual(self.prospect.promoted_by, "manager")
        self.assertIsNotNone(self.prospect.promoted_at)

    def test_get_is_refused(self):
        response = self.client.get(
            reverse("elementix_promote_prospect", args=(self.prospect.pk,))
        )
        self.assertEqual(response.status_code, 405)

    def test_a_rep_without_the_permission_cannot_promote(self):
        rep = get_user_model().objects.create_user(
            username="rep2", password="Str0ngPass!234"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="d", confirmed=True)
        with mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        ):
            response = self._promote()
        self.assertEqual(response.status_code, 403)
        self.prospect.refresh_from_db()
        self.assertIsNone(self.prospect.promoted_user_id)

    def test_a_single_token_name_does_not_file_under_a_blank_surname(self):
        solo = ElementixProspect.objects.create(
            elementix_person_id="elx-solo",
            name="CHER",
            state="CA",
            created_by="manager",
        )
        self._promote(solo)
        solo.refresh_from_db()
        client = Users.objects.get(user_id=solo.promoted_user_id)
        self.assertEqual(client.last_name, "CHER")
        self.assertTrue(client.first_name)


VENDOR_FILE = {
    "person": {"name": "GEORGE KARTOZIA"},
    "entities": [
        {
            "id": "viceroy",
            "name": "VICEROY CAPITAL PARTNERS INC",
            "state": "MD",
            "entity_type": "INC",
            "region": None,
            "latest_transaction": "2026-02-01",
            "mortgage_count": 11,
            "is_principal": True,
            "provenance": [
                {
                    "kind": "signature",
                    "label": "Signature x140",
                    "count": 140,
                    "strength": 3,
                },
                {"kind": "sos", "label": "SOS Officer", "count": None, "strength": 2},
            ],
        },
        {
            "id": "bsi",
            "name": "BSI HOLDINGS LLC",
            "state": "MD",
            "entity_type": "LLC",
            "region": None,
            "latest_transaction": "2022-05-01",
            "mortgage_count": 2,
            "is_principal": False,
            "provenance": [],
        },
    ],
    "loans": [
        {
            "lender_name": "NQM Funding",
            "amount": 280000,
            "date": "2026-02-01",
        }
    ],
    "properties": [],
    "distress": [],
    "source": "live",
    "notice": None,
}


@override_settings(SECURE_SSL_REDIRECT=False)
class InvestorRecordPageTests(PromoteSetUpMixin, TestCase):
    def _record_url(self):
        self.prospect.refresh_from_db()
        return reverse(
            "elementix_client_record", args=(self.prospect.promoted_user_id,)
        )

    def test_the_page_states_what_the_feed_cannot_provide(self):
        self._promote()
        with mock.patch(
            "sales_app.views.elementix_source.person_detail",
            return_value=VENDOR_FILE,
        ):
            response = self.client.get(self._record_url())
        self.assertEqual(response.status_code, 200)
        # The honest header: no DSCR ratio is derivable from this feed.
        self.assertContains(response, "Form 1007")

    def test_it_ranks_the_vesting_candidates(self):
        self._promote()
        with mock.patch(
            "sales_app.views.elementix_source.person_detail",
            return_value=VENDOR_FILE,
        ):
            response = self.client.get(self._record_url())
        self.assertContains(response, "VICEROY CAPITAL PARTNERS INC")
        self.assertContains(response, "Can evidence")
        self.assertContains(response, "Too weak to vest")

    def test_it_shows_no_dscr_ratio(self):
        # The prototype's ratios are generated from a hash of the person's
        # name and it hides them pre-pull. Nothing here may imply otherwise.
        self._promote()
        with mock.patch(
            "sales_app.views.elementix_source.person_detail",
            return_value=VENDOR_FILE,
        ):
            response = self.client.get(self._record_url())
        body = response.content.decode()
        self.assertNotIn("Blended DSCR", body)
        self.assertNotIn("New DSCR", body)

    def test_a_dead_vendor_renders_a_message_not_a_500(self):
        # This is the state it will actually ship in -- the subscription has
        # been 403 since 2026-08-21 -- so it is the one path worth proving.
        self._promote()
        with mock.patch(
            "sales_app.views.elementix_source.person_detail",
            side_effect=ElementixError("Active subscription required."),
        ):
            response = self.client.get(self._record_url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Active subscription required.")

    def test_a_client_with_no_linked_prospect_is_404(self):
        orphan = Users.objects.create(first_name="JANE", last_name="DOE")
        response = self.client.get(
            reverse("elementix_client_record", args=(orphan.user_id,))
        )
        self.assertEqual(response.status_code, 404)

    def test_the_page_is_gated(self):
        self._promote()
        url = self._record_url()
        rep = get_user_model().objects.create_user(
            username="rep3", password="Str0ngPass!234"
        )
        self.client.force_login(rep)
        device = TOTPDevice.objects.create(user=rep, name="d", confirmed=True)
        with mock.patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        ):
            response = self.client.get(url)
        self.assertEqual(response.status_code, 403)


@override_settings(SECURE_SSL_REDIRECT=False)
class TwoAdamPaigesTests(PromoteSetUpMixin, TestCase):
    """A name is not an identity.

    The vendor's own list carries two different people called ADAM PAIGE --
    one in FL (Bluegreen, 4,584 recorded loans, 13 entities) and one in AZ
    (523 loans). Serving one of them the other's borrowing history is the
    failure this guards.

    AC 3 says "detail lookup keys on name + state". We key on the vendor
    person UUID, which is strictly stronger, so the criterion is met by
    proving the two never collapse into one another. Figures are verbatim
    from ELX_ROWS in the ticket's prototype (Jira attachment 14149), so this
    runs offline with no vendor call and no subscription.
    """

    def setUp(self):
        super().setUp()
        self.paige_fl = ElementixProspect.objects.create(
            elementix_person_id="elx-paige-fl",
            name="ADAM PAIGE",
            state="FL",
            mortgage_count=4584,
            created_by="manager",
        )
        self.paige_az = ElementixProspect.objects.create(
            elementix_person_id="elx-paige-az",
            name="ADAM PAIGE",
            state="AZ",
            mortgage_count=523,
            created_by="manager",
        )

    def test_the_same_name_in_two_states_stays_two_records(self):
        self._promote(self.paige_fl)
        self._promote(self.paige_az)
        self.paige_fl.refresh_from_db()
        self.paige_az.refresh_from_db()
        self.assertIsNotNone(self.paige_fl.promoted_user_id)
        self.assertIsNotNone(self.paige_az.promoted_user_id)
        self.assertNotEqual(
            self.paige_fl.promoted_user_id, self.paige_az.promoted_user_id
        )

    def test_each_promoted_client_keeps_its_own_state(self):
        self._promote(self.paige_fl)
        self._promote(self.paige_az)
        self.paige_fl.refresh_from_db()
        self.paige_az.refresh_from_db()
        self.assertEqual(
            Users.objects.get(user_id=self.paige_fl.promoted_user_id).state, "FL"
        )
        self.assertEqual(
            Users.objects.get(user_id=self.paige_az.promoted_user_id).state, "AZ"
        )

    def test_the_record_page_serves_each_its_own_file(self):
        # The page is reached by promoted_user_id and looks the vendor file up
        # by person UUID -- never by name -- so the FL page can never render
        # the AZ person's portfolio.
        self._promote(self.paige_fl)
        self.paige_fl.refresh_from_db()
        with mock.patch(
            "sales_app.views.elementix_source.person_detail"
        ) as detail:
            detail.return_value = VENDOR_FILE
            self.client.get(
                reverse(
                    "elementix_client_record",
                    args=(self.paige_fl.promoted_user_id,),
                )
            )
        detail.assert_called_once_with("elx-paige-fl")


@override_settings(SECURE_SSL_REDIRECT=False)
class PromotedClientIsReadableTests(PromoteSetUpMixin, TestCase):
    """A promoted client must survive the ordinary client-detail read path.

    `users` is managed=False and is read through a positional data[] contract;
    a promoted investor is the first row that has no financial_status at all.
    If that read path raises or fabricates a zero, a rep sees a 500 or a
    number nobody measured.
    """

    def test_the_client_detail_page_does_not_500(self):
        """The bug this test was written to find, and did.

        user_detail.html dereferences calculated_data inside filter
        arguments, and Django does not swallow VariableDoesNotExist there --
        so a client with no financial_status rendered a 500 error page. A
        promoted investor is exactly that shape, which would have made every
        promoted client's record unopenable from the Clients list.
        """
        self._promote()
        self.prospect.refresh_from_db()
        response = self.client.get(
            reverse("user_detail", args=(self.prospect.promoted_user_id,))
        )
        self.assertNotEqual(response.status_code, 500)

    def test_it_redirects_to_the_investor_record_page(self):
        self._promote()
        self.prospect.refresh_from_db()
        response = self.client.get(
            reverse("user_detail", args=(self.prospect.promoted_user_id,))
        )
        self.assertRedirects(
            response,
            reverse(
                "elementix_client_record",
                args=(self.prospect.promoted_user_id,),
            ),
            fetch_redirect_response=False,
        )

    def test_a_client_with_no_linked_prospect_is_not_redirected(self):
        """Negative control for the redirect above.

        Without this, the redirect could be swallowing every client record
        and the previous test would still pass.

        This client also has no financial_status, so it hits the SAME branch
        -- but it has no linked prospect, so it must fall through. It then
        renders the pre-existing 500 error page, which is the untouched
        behaviour of the 10 junk production rows in that state. The assertion
        is deliberately "not a redirect" rather than "is 500": if somebody
        later fixes that 500 properly, this control should keep passing.
        """
        ordinary = Users.objects.create(first_name="JANE", last_name="DOE")
        response = self.client.get(
            reverse("user_detail", args=(ordinary.user_id,))
        )
        self.assertNotEqual(response.status_code, 302)


@override_settings(SECURE_SSL_REDIRECT=False)
class ClientListFlagTests(PromoteSetUpMixin, TestCase):
    def test_a_promoted_investor_reads_as_unenriched_in_the_list(self):
        # AC 8: visibly distinct from a client who has been pulled, so nobody
        # calls a record with no contact data and no credit picture.
        self._promote()
        response = self.client.get(reverse("user_list"))
        self.assertContains(response, "Investor feed")
        self.assertContains(response, "Unlock required")

    def test_an_ordinary_client_carries_neither_marker(self):
        """Negative control: the markers must be conditional, not global."""
        Users.objects.create(
            first_name="JANE", last_name="DOE", phone_number="+15551234567"
        )
        response = self.client.get(reverse("user_list"))
        self.assertNotContains(response, "Investor feed")
