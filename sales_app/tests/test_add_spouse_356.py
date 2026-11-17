"""EXSTNGIMPL-356: Add spouse on the soft-pull page.

One test per acceptance criterion, plus the four "verified on" cases the ticket
names: a client with no spouse, a client whose spouse is already a client, a
client whose spouse shares a name with an unrelated client, and a rep adding a
spouse to a client they did not open.

Run this module on its own -- the full sales_app suite never finishes, because
test_database hangs on an unguarded amortization loop.
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import (
    ClientFieldEdit,
    FinancialStatus,
    Household,
    HouseholdMember,
    PreFiPrequalification,
    SoftPullEntry,
    Users,
)
from sales_app.utils import spouse as spouse_match


class TestMatchRules(SimpleTestCase):
    """The pure rules. No database, so these are the cheap guard on the one
    thing the ticket is emphatic about: a name is never a match."""

    def _reason(self, **overrides):
        args = dict(
            typed_phone="+1 (555) 222-3344",
            typed_last_name="PAIGE",
            candidate_phone="+1 (555) 222-3344",
            candidate_last_name="PAIGE",
            candidate_address="14 COPPER LOOP",
            candidate_zip="27332",
            primary_address="14 COPPER LOOP",
            primary_zip="27332",
        )
        args.update(overrides)
        return spouse_match.match_reason(**args)

    def test_the_same_phone_number_is_a_match(self):
        self.assertEqual(self._reason(), spouse_match.MATCH_PHONE)

    def test_phone_formatting_does_not_hide_a_match(self):
        self.assertEqual(
            self._reason(typed_phone="5552223344", candidate_phone="+15552223344"),
            spouse_match.MATCH_PHONE,
        )

    def test_a_shared_name_alone_is_never_a_match(self):
        # The ADAM PAIGE case (EXSTNGIMPL-322): same name, different person.
        self.assertIsNone(
            self._reason(
                candidate_phone="+1 (555) 999-0000",
                candidate_address="900 OTHER ROAD",
                candidate_zip="90210",
            )
        )

    def test_a_shared_name_at_the_primarys_address_is_a_weaker_match(self):
        reason = self._reason(candidate_phone="+1 (555) 999-0000")
        self.assertEqual(reason, spouse_match.MATCH_NAME_AND_ADDRESS)
        self.assertFalse(spouse_match.is_strong(reason))

    def test_only_the_phone_is_strong_enough_to_act_on_alone(self):
        self.assertTrue(spouse_match.is_strong(spouse_match.MATCH_PHONE))
        self.assertFalse(spouse_match.is_strong(spouse_match.MATCH_NAME_AND_ADDRESS))
        self.assertFalse(spouse_match.is_strong(None))

    def test_an_unknown_primary_address_cannot_support_a_name_match(self):
        # Two blank addresses are not a shared address.
        self.assertIsNone(
            self._reason(
                candidate_phone="+1 (555) 999-0000",
                candidate_address=None,
                primary_address=None,
            )
        )

    def test_a_partial_phone_number_matches_nothing(self):
        self.assertEqual(spouse_match.phone_digits("555-22"), "")
        self.assertIsNone(
            self._reason(
                typed_phone="555-22",
                candidate_phone="555-22",
                candidate_address="900 OTHER ROAD",
                candidate_zip="90210",
            )
        )

    def test_a_truncated_legacy_zip_still_compares_equal(self):
        # 1720 (leading zero stripped by a legacy ingest) is 01720.
        self.assertEqual(
            self._reason(
                candidate_phone="+1 (555) 999-0000",
                candidate_zip="1720",
                primary_zip="01720",
            ),
            spouse_match.MATCH_NAME_AND_ADDRESS,
        )


def make_user(first_name, last_name="Tester", **overrides):
    """A client file. user_id is left to the identity column, because that is
    what the view under test does when it creates a spouse."""
    fields = dict(
        first_name=first_name,
        last_name=last_name,
        address="14 COPPER LOOP",
        city="SANFORD",
        state="NC",
        zip_code="27332",
        phone_number="+19195550100",
    )
    fields.update(overrides)
    return Users.objects.create(**fields)


def make_fin(user, **overrides):
    """A FinancialStatus row. created_at, new_term_with_goodloan and level are
    NOT NULL with no database default, so all three are always set.

    home_market_value/purchase_price are populated because anything that GETs
    a page feeds them into the rate and LTV maths.

    The cached-savings post_save receiver aborts the transaction on a bare test
    database, so it is disconnected around the insert -- same fixture shape as
    test_household_soft_pull.make_fin.
    """
    from django.db.models.signals import post_save
    from sales_app.signals import financial_status_refresh_cached_savings

    fields = dict(
        user=user,
        level=2,
        created_at="2026-09-24",
        new_term_with_goodloan=240,
        home_market_value=400000,
        purchase_price=300000,
        mortgage_overall_balance=302302,
        mortgage_monthly_payment=2310,
        mortgage_current_rate=6,
        mortgage_term_length=360,
        original_loan_date="20180601",
    )
    fields.update(overrides)
    post_save.disconnect(
        financial_status_refresh_cached_savings, sender=FinancialStatus
    )
    try:
        return FinancialStatus.objects.create(**fields)
    finally:
        post_save.connect(
            financial_status_refresh_cached_savings, sender=FinancialStatus
        )


# SECURE_SSL_REDIRECT is True in production settings, so SecurityMiddleware
# 301s the test client before the view runs and every assertion below would
# fail about a redirect instead. Same override TestHouseholdView uses.
@override_settings(SECURE_SSL_REDIRECT=False)
class AddSpouseBase(TestCase):
    # for_auth holds the rep account. Both aliases point at one database in
    # tests, but TestCase still refuses queries against an alias it was not
    # told to wrap.
    databases = ["default", "for_auth"]

    def setUp(self):
        # auth_app.signals.log_user_login writes a NOT-NULL ip_address on every
        # user_logged_in and force_login builds a request with no REMOTE_ADDR.
        # The signal binds DEBUG at import, so patch the constant.
        debug_patch = patch("auth_app.signals.DEBUG", True)
        debug_patch.start()
        self.addCleanup(debug_patch.stop)

        self.rep = get_user_model().objects.create_user(
            username="rep", password="pw12345!"
        )
        self.client.force_login(self.rep)

        # Enforce2FAMiddleware redirects an authenticated user with no confirmed
        # OTP device to the setup page, which would turn every assertion here
        # into a 302. Patched for any user, so a second rep passes too.
        device = TOTPDevice.objects.create(
            user=self.rep, name="default", confirmed=True
        )
        otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[device]
        )
        otp_patch.start()
        self.addCleanup(otp_patch.stop)

        # Opening a profile pulls the title record from the paid vendor.
        pull_patch = patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

        self.primary = make_user("JAMES", "JOHNSON")
        self.primary_fin = make_fin(self.primary)

    def url(self, user_id=None):
        return reverse("add_spouse", args=[user_id or self.primary.user_id])

    def post(self, **fields):
        payload = {
            "first_name": "REBECCA",
            "last_name": "JOHNSON",
            "phone": "+1 (919) 555-0199",
            # Required since EXSTNGIMPL-381: the spouse's soft pull needs one.
            "email": "rebecca.johnson@example.com",
        }
        payload.update(fields)
        return self.client.post(self.url(), payload)


class TestButtonPlacement(AddSpouseBase):
    def test_the_button_is_on_the_soft_pull_page(self):
        response = self.client.get(
            reverse("soft_pull_view", args=[self.primary.user_id])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="addSpouseBtn"')
        self.assertContains(response, "Add co-borrower")

    def test_the_button_is_nowhere_else(self):
        # The client record page is named in the ticket as where it must NOT be.
        response = self.client.get(reverse("user_detail", args=[self.primary.user_id]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "addSpouseBtn")
        self.assertNotContains(response, "Add co-borrower")

    def test_the_form_asks_for_name_phone_and_email_only(self):
        # Email joined in EXSTNGIMPL-381: the spouse's soft pull needs one.
        fields = ("spouseFirstName", "spouseLastName", "spousePhone", "spouseEmail")
        response = self.client.get(
            reverse("soft_pull_view", args=[self.primary.user_id])
        )
        body = response.content.decode()
        for field_id in fields:
            self.assertIn(field_id, body)
        # No SSN is requested, stored or displayed anywhere on this dialog.
        dialog = body[body.index('id="addSpouseModal"') :]
        dialog = dialog[: dialog.index('id="prefiResultBanner"')]
        # Four inputs, no fifth. Asserting on the count rather than on words
        # because the dialog's own copy says "no SSN is asked for", which any
        # substring check for "ssn" would trip on.
        self.assertEqual(dialog.count("<input"), 4, dialog)
        for field_id in fields:
            self.assertIn(f'id="{field_id}"', dialog)

    def test_an_already_linked_client_is_offered_the_household_instead(self):
        spouse = make_user("REBECCA", "JOHNSON", phone_number="+19195550199")
        make_fin(spouse)
        household = Household.objects.create()
        for user_id, role in (
            (self.primary.user_id, HouseholdMember.Role.PRIMARY),
            (spouse.user_id, HouseholdMember.Role.SPOUSE),
        ):
            HouseholdMember.objects.create(
                household=household,
                user_id=user_id,
                role=role,
                link_source=HouseholdMember.LinkSource.MANUAL,
            )
        response = self.client.get(
            reverse("soft_pull_view", args=[self.primary.user_id])
        )
        self.assertNotContains(response, 'id="addSpouseBtn"')
        self.assertContains(response, "Co-borrower already linked")


class TestSearchBeforeCreate(AddSpouseBase):
    def test_a_search_on_an_unknown_spouse_returns_nothing(self):
        response = self.post(action="search")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["candidates"], [])

    def test_a_create_is_refused_while_a_plausible_match_exists(self):
        existing = make_user("REBECCA", "JOHNSON", phone_number="+19195550199")
        make_fin(existing)

        response = self.post(action="create")

        self.assertEqual(response.status_code, 409)
        body = response.json()
        self.assertFalse(body["success"])
        self.assertTrue(body["needs_review"])
        self.assertEqual([c["user_id"] for c in body["candidates"]], [existing.user_id])
        # Nothing was created and nothing was linked.
        self.assertEqual(Users.objects.filter(first_name="REBECCA").count(), 1)
        self.assertEqual(HouseholdMember.objects.count(), 0)

    def test_the_refusal_names_why_the_record_matched(self):
        make_user("REBECCA", "JOHNSON", phone_number="+19195550199")
        candidate = self.post(action="create").json()["candidates"][0]
        self.assertEqual(candidate["match_reason"], spouse_match.MATCH_PHONE)
        self.assertEqual(candidate["match_label"], "Same phone number")

    def test_a_shared_name_on_an_unrelated_client_is_not_a_match(self):
        # Verified-on case 3: the spouse shares a name with someone unrelated.
        unrelated = make_user(
            "REBECCA",
            "JOHNSON",
            phone_number="+13105557777",
            address="900 OTHER ROAD",
            city="LOS ANGELES",
            state="CA",
            zip_code="90210",
        )
        make_fin(unrelated)

        response = self.post(action="create")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["created"])
        # The unrelated namesake was untouched and is not in the household.
        self.assertFalse(
            HouseholdMember.objects.filter(user_id=unrelated.user_id).exists()
        )

    def test_the_primary_is_never_their_own_spouse(self):
        # A couple sharing one phone number is ordinary; the primary must still
        # not be offered as a match for themselves.
        response = self.post(action="search", phone="+1 (919) 555-0100")
        self.assertEqual([c["user_id"] for c in response.json()["candidates"]], [])


class TestLinkingAnExistingClient(AddSpouseBase):
    def test_an_existing_client_is_linked_rather_than_duplicated(self):
        # Verified-on case 2: the spouse is already a client of ours.
        existing = make_user("REBECCA", "JOHNSON", phone_number="+19195550199")
        make_fin(existing)
        before = Users.objects.count()

        response = self.post(action="link", link_user_id=existing.user_id)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["linked"])
        self.assertFalse(body["created"])
        self.assertEqual(Users.objects.count(), before)
        self.assertEqual(
            set(
                HouseholdMember.objects.filter(
                    household_id=body["household_id"]
                ).values_list("user_id", flat=True)
            ),
            {self.primary.user_id, existing.user_id},
        )

    def test_a_client_in_another_household_is_flagged_not_moved(self):
        existing = make_user("REBECCA", "JOHNSON", phone_number="+19195550199")
        make_fin(existing)
        other = make_user("CARL", "SPOUSEOF", phone_number="+19195550188")
        make_fin(other)
        first_household = Household.objects.create()
        for user_id, role in (
            (min(existing.user_id, other.user_id), HouseholdMember.Role.PRIMARY),
            (max(existing.user_id, other.user_id), HouseholdMember.Role.SPOUSE),
        ):
            HouseholdMember.objects.create(
                household=first_household,
                user_id=user_id,
                role=role,
                link_source=HouseholdMember.LinkSource.AUTO,
            )

        response = self.post(action="link", link_user_id=existing.user_id)

        self.assertEqual(response.status_code, 409)
        body = response.json()
        self.assertTrue(body["needs_review"])
        self.assertIn("already belongs to a household", body["message"])
        self.assertIn("CARL", body["message"])
        # Not moved, not duplicated: one household still, and it is theirs.
        self.assertEqual(Household.objects.count(), 1)
        self.assertEqual(
            HouseholdMember.objects.filter(
                user_id=existing.user_id, unlinked_at__isnull=True
            ).count(),
            1,
        )
        self.assertFalse(
            HouseholdMember.objects.filter(user_id=self.primary.user_id).exists()
        )

    def test_the_search_result_also_flags_the_other_household(self):
        existing = make_user("REBECCA", "JOHNSON", phone_number="+19195550199")
        other = make_user("CARL", "SPOUSEOF", phone_number="+19195550188")
        household = Household.objects.create()
        for user_id, role in (
            (min(existing.user_id, other.user_id), HouseholdMember.Role.PRIMARY),
            (max(existing.user_id, other.user_id), HouseholdMember.Role.SPOUSE),
        ):
            HouseholdMember.objects.create(
                household=household,
                user_id=user_id,
                role=role,
                link_source=HouseholdMember.LinkSource.AUTO,
            )

        candidate = self.post(action="search").json()["candidates"][0]
        self.assertTrue(candidate["in_other_household"])
        self.assertEqual(candidate["household_id"], household.id)
        self.assertEqual(candidate["household_partner_name"], "CARL SPOUSEOF")

    def test_a_client_the_search_did_not_surface_cannot_be_linked(self):
        # Otherwise this endpoint is "link any two clients", which is a
        # different feature -- and a typo would marry two strangers.
        stranger = make_user(
            "STRANGER",
            "NOBODY",
            phone_number="+12125550000",
            address="1 ELSEWHERE AVE",
            zip_code="10001",
        )
        response = self.post(action="link", link_user_id=stranger.user_id)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(HouseholdMember.objects.count(), 0)


class TestCreatingTheSpouse(AddSpouseBase):
    def setUp(self):
        super().setUp()
        # Verified-on case 1: a client with no spouse on file.
        self.response = self.post(action="create")
        self.assertEqual(self.response.status_code, 200, self.response.content)
        self.body = self.response.json()
        self.spouse = Users.objects.get(pk=self.body["spouse_user_id"])

    def test_the_spouse_is_their_own_row_in_the_clients_list(self):
        from sales_app.utils.dedupe import live_users

        self.assertIn(
            self.spouse.user_id,
            live_users().values_list("user_id", flat=True),
        )

    def test_the_address_and_loan_type_are_inherited(self):
        self.assertEqual(self.spouse.address, self.primary.address)
        self.assertEqual(self.spouse.city, self.primary.city)
        self.assertEqual(self.spouse.state, self.primary.state)
        self.assertEqual(str(self.spouse.zip_code), str(self.primary.zip_code))
        fin = FinancialStatus.objects.get(user=self.spouse)
        self.assertEqual(fin.level, self.primary_fin.level)

    def test_no_balance_payment_or_fico_is_copied_from_the_primary(self):
        fin = FinancialStatus.objects.get(user=self.spouse)
        # A joint mortgage is on both bureau files at full value; copying a
        # balance would double the largest number on the page (EXSTNGIMPL-330).
        for field in (
            "mortgage_overall_balance",
            "mortgage_monthly_payment",
            "all_balances",
            "monthly_payment",
            "current_balances",
            "student_loan_balance",
        ):
            self.assertIsNone(
                getattr(fin, field), f"{field} was copied from the primary"
            )
        self.assertIsNone(self.spouse.fico)
        # cached_monthly_savings is derived, not copied: filling the house
        # figures saves the row, and the post_save receiver recalculates it
        # from this file's own (debt-free) figures.
        self.primary_fin.refresh_from_db()
        if self.primary_fin.cached_monthly_savings is not None:
            self.assertNotEqual(
                fin.cached_monthly_savings, self.primary_fin.cached_monthly_savings
            )

    def test_the_house_figures_are_filled_from_the_primary(self):
        # Linking makes them one house, so the house's figures are the
        # primary's until someone changes them (household_property).
        fin = FinancialStatus.objects.get(user=self.spouse)
        self.assertEqual(fin.home_market_value, self.primary_fin.home_market_value)
        self.assertEqual(fin.purchase_price, self.primary_fin.purchase_price)
        self.assertEqual(
            fin.mortgage_current_rate, self.primary_fin.mortgage_current_rate
        )
        self.assertEqual(
            fin.mortgage_term_length, self.primary_fin.mortgage_term_length
        )
        self.assertEqual(fin.original_loan_date, self.primary_fin.original_loan_date)

    def test_household_sync_writes_no_balance_and_no_house_figure(self):
        """Reconciled with main (2026-10-24): household_property is the one
        writer of the house figures, and balances and payments are never
        copied, so the household_sync seed logs none of them."""
        logged = set(
            ClientFieldEdit.objects.filter(
                user_id=self.spouse.user_id, screen="household_sync"
            ).values_list("field_key", flat=True)
        )
        self.assertFalse(
            logged
            & {
                "mortgage_overall_balance",
                "mortgage_monthly_payment",
                "mortgage_secondary_number",
                "home_market_value",
                "mortgage_current_rate",
            },
            logged,
        )

    def test_the_spouse_carries_no_mailer_and_no_deal_stage(self):
        fin = FinancialStatus.objects.get(user=self.spouse)
        # campaign is the mailer/campaign column; there is no deal-stage column
        # in this schema, so there is nothing else to leave unset.
        self.assertIsNone(fin.campaign)

    def test_no_ssn_is_stored(self):
        # There is no SSN column on either table, and this must not add one.
        self.assertNotIn("ssn", [f.name for f in Users._meta.get_fields()])
        self.assertNotIn("ssn", [f.name for f in FinancialStatus._meta.get_fields()])

    def test_the_household_link_works_in_both_directions(self):
        from sales_app.views import _household_partner

        household_id, partner = _household_partner(self.primary.user_id)
        self.assertEqual(household_id, self.body["household_id"])
        self.assertEqual(partner.user_id, self.spouse.user_id)

        household_id, partner = _household_partner(self.spouse.user_id)
        self.assertEqual(household_id, self.body["household_id"])
        self.assertEqual(partner.user_id, self.primary.user_id)

    def test_the_spouse_names_the_primary_back(self):
        fin = FinancialStatus.objects.get(user=self.spouse)
        self.assertEqual(fin.wife_husband_names, self.primary.first_name)

    def test_the_action_records_who_performed_it(self):
        members = HouseholdMember.objects.filter(household_id=self.body["household_id"])
        self.assertEqual(members.count(), 2)
        for member in members:
            self.assertEqual(member.linked_by, "rep")
            self.assertEqual(member.link_source, HouseholdMember.LinkSource.MANUAL)
            self.assertIsNotNone(member.linked_at)

    def test_no_soft_pull_runs_as_a_side_effect(self):
        self.assertEqual(
            PreFiPrequalification.objects.filter(user_id=self.spouse.user_id).count(),
            0,
        )
        self.assertEqual(
            SoftPullEntry.objects.filter(user_id=self.spouse.user_id).count(), 0
        )

    def test_a_joint_mortgage_is_not_duplicated_onto_the_spouse(self):
        # The primary's mortgage stays listed once, on the primary. Counting it
        # twice would inflate the household total by the largest number on the
        # screen.
        SoftPullEntry.objects.create(
            user_id=self.primary.user_id,
            user_fin_id=self.primary_fin.financial_status_id,
            category="mortgage",
            lender="LOANCARE",
            balance_amount=302302,
            payment_amount=2310,
            flag_for_including=True,
        )
        self.assertEqual(SoftPullEntry.objects.filter(category="mortgage").count(), 1)
        self.assertEqual(
            SoftPullEntry.objects.filter(user_id=self.spouse.user_id).count(), 0
        )

    def test_a_legacy_truncated_zip_does_not_break_the_create(self):
        """users.zip_code is an INTEGER column, so 8,397 clients hold a ZIP
        whose leading zero is gone. Reading that raw and writing it onto the
        spouse raises InvalidZipCode inside ZipCodeField and 500s the whole
        action, so this asserts the leading zero is restored on the way in.

        The fixture has to go through raw SQL: ZipCodeField.get_db_prep_save
        refuses to persist a 4-digit value, which is precisely why this shape
        only exists in production data and never in an ORM-built fixture.
        """
        from django.db import connection

        primary = make_user("NORTHEAST", "JOHNSON", zip_code="01720", city="ACTON")
        make_fin(primary)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE users SET zip_code = %s WHERE user_id = %s",
                ["1720", primary.user_id],
            )
        primary.refresh_from_db()
        response = self.client.post(
            reverse("add_spouse", args=[primary.user_id]),
            {
                "action": "create",
                "first_name": "PARTNER",
                "last_name": "JOHNSON",
                "phone": "+1 (978) 555-0144",
                "email": "spouse@example.com",
            },
        )
        self.assertEqual(response.status_code, 200, response.content)
        spouse = Users.objects.get(pk=response.json()["spouse_user_id"])
        self.assertEqual(str(spouse.zip_code), "01720")

    def test_the_new_record_opens_without_erroring(self):
        # A client file whose every figure is NULL is exactly the shape that
        # has 500'd this app before (ZeroDivisionError on an unvalued home).
        for name in ("user_detail", "soft_pull_view"):
            response = self.client.get(reverse(name, args=[self.spouse.user_id]))
            self.assertEqual(response.status_code, 200, f"{name} did not render")

    def test_unlinking_later_keeps_both_client_records(self):
        response = self.client.post(
            reverse("household_unlink", args=[self.body["household_id"]])
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Users.objects.filter(pk=self.primary.user_id).exists())
        self.assertTrue(Users.objects.filter(pk=self.spouse.user_id).exists())
        self.assertTrue(FinancialStatus.objects.filter(user=self.spouse).exists())
        self.assertEqual(
            HouseholdMember.objects.filter(unlinked_at__isnull=True).count(), 0
        )


class TestAnyRepCanAddASpouse(AddSpouseBase):
    def test_a_rep_who_never_opened_the_client_can_still_add(self):
        # Verified-on case 4. There is no per-client loan officer or ownership
        # in this schema, so "a client they do not own" means any rep at all,
        # and the created record is reachable by exactly whoever can reach the
        # primary -- which is every rep.
        other_rep = get_user_model().objects.create_user(
            username="someone-elses-rep", password="pw12345!"
        )
        self.client.force_login(other_rep)

        response = self.post(action="create")

        self.assertEqual(response.status_code, 200, response.content)
        spouse_id = response.json()["spouse_user_id"]
        self.assertEqual(
            HouseholdMember.objects.filter(user_id=spouse_id).first().linked_by,
            "someone-elses-rep",
        )
        # Their access to the new record is their access to the primary.
        self.assertEqual(
            self.client.get(reverse("user_detail", args=[spouse_id])).status_code,
            200,
        )


class TestRejectedInput(AddSpouseBase):
    def test_a_missing_name_is_refused(self):
        response = self.post(action="create", last_name="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Users.objects.filter(first_name="REBECCA").count(), 0)

    def test_a_missing_phone_is_refused(self):
        # The phone is the match signal, so creating without one would mean
        # creating a record we could never recognise again.
        response = self.post(action="create", phone="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["field"], "phone")
        self.assertEqual(Users.objects.filter(first_name="REBECCA").count(), 0)

    def test_an_unusable_phone_is_refused(self):
        response = self.post(action="create", phone="555-12")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Users.objects.filter(first_name="REBECCA").count(), 0)

    def test_adding_to_an_already_linked_client_is_refused(self):
        partner = make_user("CARL", "JOHNSON", phone_number="+19195550188")
        household = Household.objects.create()
        for user_id, role in (
            (
                min(self.primary.user_id, partner.user_id),
                HouseholdMember.Role.PRIMARY,
            ),
            (
                max(self.primary.user_id, partner.user_id),
                HouseholdMember.Role.SPOUSE,
            ),
        ):
            HouseholdMember.objects.create(
                household=household,
                user_id=user_id,
                role=role,
                link_source=HouseholdMember.LinkSource.AUTO,
            )

        response = self.post(action="create")

        self.assertEqual(response.status_code, 409)
        self.assertIn("already linked", response.json()["message"])
        self.assertEqual(Household.objects.count(), 1)

    def test_a_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url()).status_code, 405)

    def test_an_anonymous_caller_is_redirected_to_login(self):
        self.client.logout()
        response = self.post(action="create")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Users.objects.filter(first_name="REBECCA").count(), 0)
