"""Tests for household linking: the models, the constraint, and the command.

TestCase (not SimpleTestCase) -- these need the database. Run this module by
name; never run the full suite, which hangs in test_database.
"""

from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from sales_app.models import FinancialStatus, Household, HouseholdMember, Users


class TestHouseholdModels(TestCase):
    def test_a_household_holds_two_members(self):
        household = Household.objects.create()
        HouseholdMember.objects.create(
            household=household,
            user_id=100,
            role="primary",
            link_source="auto_address_spouse_name",
        )
        HouseholdMember.objects.create(
            household=household,
            user_id=200,
            role="spouse",
            link_source="auto_address_spouse_name",
        )
        self.assertEqual(household.members.count(), 2)

    def test_a_user_cannot_be_in_two_active_households(self):
        first = Household.objects.create()
        second = Household.objects.create()
        HouseholdMember.objects.create(
            household=first,
            user_id=100,
            role="primary",
            link_source="auto_address_spouse_name",
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                HouseholdMember.objects.create(
                    household=second,
                    user_id=100,
                    role="primary",
                    link_source="auto_address_spouse_name",
                )

    def test_an_unlinked_member_frees_the_user_to_relink(self):
        first = Household.objects.create()
        second = Household.objects.create()
        HouseholdMember.objects.create(
            household=first,
            user_id=100,
            role="primary",
            link_source="auto_address_spouse_name",
            unlinked_at=timezone.now(),
            unlinked_by="rep@example.com",
        )
        # Must not raise: the partial unique constraint only covers active rows.
        HouseholdMember.objects.create(
            household=second,
            user_id=100,
            role="primary",
            link_source="manual",
        )
        self.assertEqual(HouseholdMember.objects.filter(user_id=100).count(), 2)


def make_client(user_id, first, last, address, zip_code, spouse_first):
    """Seed one client file.

    Users and FinancialStatus are managed=False, so Django's test runner does
    NOT create their tables. This works only because keepdb=True runs against
    isa_test_db, where both tables already exist. If these tests fail with
    'relation "users" does not exist', the test database is missing its
    unmanaged tables -- see the local-test-database notes, not this plan.

    created_at, new_term_with_goodloan, and level are set explicitly: all
    three are NOT NULL at the DB level with no default (confirmed via
    `\d financial_status` against isa_test_db), so omitting any of them
    raises IntegrityError on insert. See test_database.py and
    test_soft_pull_update.py for the same pattern.

    home_market_value and purchase_price are also set. user_detail's
    get_user_financial_data() builds a positional data[] list from model
    __dict__ order and reads data[15] as calculate_ltv()'s home_price --
    which lands on purchase_price, not home_market_value, a known
    pre-existing misalignment (see internal-sales-app-latent-bugs). Leaving
    both at their NULL/0 default divides by zero in calculate_ltv() and
    500s user_detail, so both are populated here purely to keep this
    fixture realistic -- production clients always have these set.
    """
    Users.objects.create(
        user_id=user_id,
        first_name=first,
        last_name=last,
        address=address,
        zip_code=zip_code,
        city="San Diego",
        state="CA",
        email=f"{first.lower()}@example.com",
        phone_number="6195550100",
    )
    FinancialStatus.objects.create(
        user_id=user_id,
        wife_husband_names=spouse_first,
        created_at=date.today(),
        new_term_with_goodloan=180,
        level=1,
        home_market_value=Decimal("300000.00"),
        purchase_price=Decimal("300000.00"),
    )


def _current_financial_status_id(user_id):
    """The financial_status row get_user_financial_data() resolves to.

    Mirrors `user.financialstatus_set.first()` (lowest financial_status_id,
    since FinancialStatus declares no Meta ordering) -- see
    _soft_pull_entries_for() in views.py. SoftPullEntry rows created without
    a matching user_fin_id are scoped OUT by that helper, exactly as
    soft_pull_view already scopes them.
    """
    return (
        FinancialStatus.objects.filter(user_id=user_id)
        .order_by("financial_status_id")
        .first()
        .financial_status_id
    )


class TestLinkHouseholds(TestCase):
    """Every assertion is scoped to the ids this test seeded.

    Household.objects.count() would be an assertion about the entire shared
    isa_test_db, not about this fixture -- link_households scans every row of
    the unmanaged users/financial_status tables, which TestCase rollback does
    not control since they are not part of Django's migrated schema in the
    same sense. Scoping by user_id keeps these tests correct even if someone
    seeds an unrelated realistic couple into the same database.
    """

    def test_a_mutually_confirmed_pair_is_linked(self):
        make_client(9001, "John", "Smith", "14 Union St", "92101", "Jane")
        make_client(9002, "Jane", "Smith", "14 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        self.assertEqual(
            set(
                HouseholdMember.objects.filter(
                    user_id__in=[9001, 9002], unlinked_at__isnull=True
                ).values_list("user_id", flat=True)
            ),
            {9001, 9002},
        )

    def test_a_single_direction_match_is_not_linked(self):
        make_client(9003, "John", "Smith", "20 Union St", "92101", "Jane")
        make_client(9004, "Jane", "Smith", "20 Union St", "92101", "")
        call_command("link_households", stdout=StringIO())
        self.assertFalse(
            HouseholdMember.objects.filter(user_id__in=[9003, 9004]).exists()
        )

    def test_an_address_with_three_occupants_is_skipped(self):
        make_client(9005, "John", "Smith", "30 Union St", "92101", "Jane")
        make_client(9006, "Jane", "Smith", "30 Union St", "92101", "John")
        make_client(9007, "Kid", "Smith", "30 Union St", "92101", "")
        out = StringIO()
        call_command("link_households", stdout=out)
        self.assertFalse(
            HouseholdMember.objects.filter(user_id__in=[9005, 9006, 9007]).exists()
        )
        self.assertIn("1 crowded", out.getvalue())

    def test_the_command_is_idempotent(self):
        make_client(9008, "John", "Smith", "40 Union St", "92101", "Jane")
        make_client(9009, "Jane", "Smith", "40 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        call_command("link_households", stdout=StringIO())
        self.assertEqual(
            HouseholdMember.objects.filter(user_id__in=[9008, 9009]).count(), 2
        )
        # One household, not two: both members share the same household_id.
        household_ids = set(
            HouseholdMember.objects.filter(user_id__in=[9008, 9009]).values_list(
                "household_id", flat=True
            )
        )
        self.assertEqual(len(household_ids), 1)

    def test_an_unlinked_pair_is_never_recreated(self):
        make_client(9010, "John", "Smith", "50 Union St", "92101", "Jane")
        make_client(9011, "Jane", "Smith", "50 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        HouseholdMember.objects.filter(user_id__in=[9010, 9011]).update(
            unlinked_at=timezone.now(), unlinked_by="rep@example.com"
        )
        call_command("link_households", stdout=StringIO())
        self.assertEqual(
            HouseholdMember.objects.filter(
                user_id__in=[9010, 9011], unlinked_at__isnull=True
            ).count(),
            0,
        )

    def test_dry_run_writes_nothing(self):
        make_client(9012, "John", "Smith", "60 Union St", "92101", "Jane")
        make_client(9013, "Jane", "Smith", "60 Union St", "92101", "John")
        out = StringIO()
        call_command("link_households", "--dry-run", stdout=out)
        self.assertEqual(
            HouseholdMember.objects.filter(user_id__in=[9012, 9013]).count(), 0
        )
        self.assertIn("1 households to link", out.getvalue())

    def test_matching_ignores_case_and_surrounding_whitespace(self):
        make_client(9014, "John", "Smith", " 70 UNION ST ", "92101", " jane ")
        make_client(9015, "Jane", "Smith", "70 union st", "92101", "JOHN")
        call_command("link_households", stdout=StringIO())
        self.assertEqual(
            HouseholdMember.objects.filter(
                user_id__in=[9014, 9015], unlinked_at__isnull=True
            ).count(),
            2,
        )

    def test_two_housemates_sharing_a_first_name_do_not_link(self):
        # A father and son named John at one address would otherwise
        # "mutually confirm": each file's spouse-name field trivially equals
        # the other's first name for the wrong reason.
        make_client(9016, "John", "Smith", "100 Union St", "92101", "John")
        make_client(9017, "John", "Smith", "100 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        self.assertFalse(
            HouseholdMember.objects.filter(user_id__in=[9016, 9017]).exists()
        )

    def test_a_self_named_spouse_field_does_not_confirm(self):
        # 1,710 production rows name the client themselves as their spouse.
        make_client(9018, "John", "Smith", "110 Union St", "92101", "John")
        make_client(9019, "Jane", "Smith", "110 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        self.assertFalse(
            HouseholdMember.objects.filter(user_id__in=[9018, 9019]).exists()
        )

    def test_blank_names_on_both_files_do_not_link(self):
        # Neither file names a spouse at all. "" == "" must not read as
        # mutual confirmation.
        make_client(9020, "", "Smith", "120 Union St", "92101", "")
        make_client(9021, "", "Smith", "120 Union St", "92101", "")
        call_command("link_households", stdout=StringIO())
        self.assertFalse(
            HouseholdMember.objects.filter(user_id__in=[9020, 9021]).exists()
        )

    def test_whitespace_only_address_is_never_a_match_key(self):
        # _norm() turns "   " into "", which must not become a shared bucket
        # key -- these two files carry zero real address evidence.
        make_client(9022, "John", "Smith", "   ", "92101", "Jane")
        make_client(9023, "Jane", "Smith", "   ", "92101", "John")
        call_command("link_households", stdout=StringIO())
        self.assertFalse(
            HouseholdMember.objects.filter(user_id__in=[9022, 9023]).exists()
        )

    def test_lower_user_id_is_assigned_the_primary_role(self):
        make_client(9024, "Jane", "Smith", "130 Union St", "92101", "John")
        make_client(9025, "John", "Smith", "130 Union St", "92101", "Jane")
        call_command("link_households", stdout=StringIO())
        self.assertEqual(
            HouseholdMember.objects.get(user_id=9024).role,
            HouseholdMember.Role.PRIMARY,
        )
        self.assertEqual(
            HouseholdMember.objects.get(user_id=9025).role,
            HouseholdMember.Role.SPOUSE,
        )

    def test_limit_truncates_to_the_requested_number_of_households(self):
        # Two independent qualifying pairs; --limit 1 must create only one
        # household, so an operator can run a small, inspectable first batch
        # against production rather than all ~15,584 at once.
        make_client(9026, "John", "Smith", "140 Union St", "92101", "Jane")
        make_client(9027, "Jane", "Smith", "140 Union St", "92101", "John")
        make_client(9028, "Bob", "Jones", "150 Union St", "92101", "Alice")
        make_client(9029, "Alice", "Jones", "150 Union St", "92101", "Bob")
        call_command("link_households", "--limit", "1", stdout=StringIO())
        linked = HouseholdMember.objects.filter(
            user_id__in=[9026, 9027, 9028, 9029], unlinked_at__isnull=True
        )
        self.assertEqual(linked.count(), 2)
        household_ids = set(linked.values_list("household_id", flat=True))
        self.assertEqual(len(household_ids), 1)

    def test_dry_run_sample_prints_match_evidence(self):
        make_client(9030, "John", "Smith", "160 Union St", "92101", "Jane")
        make_client(9031, "Jane", "Smith", "160 Union St", "92101", "John")
        out = StringIO()
        call_command("link_households", "--dry-run", "--sample", "1", stdout=out)
        output = out.getvalue()
        self.assertIn("9030", output)
        self.assertIn("9031", output)
        self.assertIn("160 Union St", output)
        self.assertIn("Jane", output)
        self.assertEqual(
            HouseholdMember.objects.filter(user_id__in=[9030, 9031]).count(), 0
        )


from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from auth_app.models import InternalUser
from sales_app.models import SoftPullEntry


# settings.SECURE_SSL_REDIRECT is True for production, so SecurityMiddleware
# 301s every request the test client makes over plain http://testserver --
# before the view runs, which turns every assertion in this class into a
# failure about a redirect rather than about the household page. The
# alternative settings module that switches this off reads DB_NAME from .env,
# which points at the production database; running the suite under it is not
# an option. Override the one setting instead.
@override_settings(SECURE_SSL_REDIRECT=False)
class TestHouseholdView(TestCase):
    # InternalUser lives on the "for_auth" database (routers/db_router.py),
    # so any TestCase that logs a rep in needs both databases -- see
    # test_prefi_endpoint.py's PrefiEndpointBase for the same pattern.
    databases = ["default", "for_auth"]

    def setUp(self):
        # Same two reasons PrefiEndpointBase patches these:
        # 1. auth_app.signals.log_user_login needs a non-null ip_address,
        #    which the test client's force_login request does not carry
        #    unless DEBUG is patched True (module-level constant, so
        #    override_settings can't reach it).
        # 2. Enforce2FAMiddleware redirects any authenticated user with no
        #    confirmed OTP device to two_factor:setup -- every authenticated
        #    request in this test needs a confirmed device plus the
        #    devices_for_user patch.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        self.rep = InternalUser.objects.create_user(
            username="rep@example.com", password="test-pass-12345"
        )
        self.client.force_login(self.rep)
        self.otp_device = TOTPDevice.objects.create(
            user=self.rep, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

        # Opening a profile pulls the title record from the paid vendor.
        pull_patch = patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

        make_client(9100, "John", "Smith", "80 Union St", "92101", "Jane")
        make_client(9101, "Jane", "Smith", "80 Union St", "92101", "John")
        call_command("link_households", stdout=StringIO())
        self.household = Household.objects.get()

    def test_the_page_renders_for_a_linked_household(self):
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "John")
        self.assertContains(response, "Jane")

    def test_a_joint_account_is_counted_once_in_the_totals(self):
        for user_id in (9100, 9101):
            SoftPullEntry.objects.create(
                user_id=user_id,
                user_fin_id=_current_financial_status_id(user_id),
                category="mortgage",
                lender="EXAMPLE MORTGAGE LLC",
                balance_amount=Decimal("402199.00"),
                payment_amount=Decimal("2019.00"),
                flag_for_including=True,
            )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        profile = response.context["profile"]
        self.assertEqual(profile["joint_count"], 1)
        self.assertEqual(profile["totals"]["balance"], Decimal("402199.00"))

    def test_an_unknown_household_404s(self):
        response = self.client.get(reverse("household_view", args=[999999]))
        self.assertEqual(response.status_code, 404)

    def test_unlink_marks_both_members_and_redirects(self):
        response = self.client.post(
            reverse("household_unlink", args=[self.household.id])
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            HouseholdMember.objects.filter(unlinked_at__isnull=True).count(), 0
        )

    def test_unlink_rejects_GET(self):
        response = self.client.get(
            reverse("household_unlink", args=[self.household.id])
        )
        self.assertEqual(response.status_code, 405)

    def test_the_page_flags_a_shared_contact(self):
        # 1,872 production couples share an email and 3,130 share a phone,
        # which makes per-person consent unattributable from the record alone.
        Users.objects.filter(user_id=9101).update(email="john@example.com")
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        self.assertTrue(response.context["shared_contact"])

    def test_client_detail_exposes_the_household_link(self):
        response = self.client.get(reverse("user_detail", args=[9100]))
        self.assertEqual(response.context["household_id"], self.household.id)

    def test_client_detail_has_no_household_when_unlinked(self):
        make_client(9200, "Solo", "Person", "90 Union St", "92101", "")
        response = self.client.get(reverse("user_detail", args=[9200]))
        self.assertIsNone(response.context["household_id"])

    def test_household_view_and_soft_pull_view_agree_on_one_members_rows(self):
        # 3,271 production clients carry more than one financial_status row.
        # household_view must resolve the SAME financial_status row (and
        # therefore the same entries) as the member's own soft-pull page --
        # not union every row the client ever accumulated across every
        # financial_status revision.
        primary_fin_id = _current_financial_status_id(9100)
        stale_fin = FinancialStatus.objects.create(
            user_id=9100,
            wife_husband_names="Jane",
            created_at=date.today(),
            new_term_with_goodloan=180,
            level=1,
        )
        # Orphaned entry hanging off the OTHER (stale) financial_status row.
        # Neither view may show it.
        SoftPullEntry.objects.create(
            user_id=9100,
            user_fin_id=stale_fin.financial_status_id,
            category="revolving",
            lender="Stale Card",
            balance_amount=Decimal("9999.00"),
            payment_amount=Decimal("500.00"),
            flag_for_including=True,
        )
        # The entry scoped to the financial_status row get_user_financial_data()
        # actually resolves to (financialstatus_set.first(), i.e. lowest pk).
        SoftPullEntry.objects.create(
            user_id=9100,
            user_fin_id=primary_fin_id,
            category="revolving",
            lender="Current Card",
            balance_amount=Decimal("1000.00"),
            payment_amount=Decimal("40.00"),
            flag_for_including=True,
        )

        soft_pull_response = self.client.get(reverse("soft_pull_view", args=[9100]))
        household_response = self.client.get(
            reverse("household_view", args=[self.household.id])
        )

        self.assertContains(soft_pull_response, "Current Card")
        self.assertNotContains(soft_pull_response, "Stale Card")
        self.assertContains(household_response, "Current Card")
        self.assertNotContains(household_response, "Stale Card")

    def test_a_half_populated_household_shows_only_the_populated_side(self):
        # 1 of 15,584 linkable households has data on both sides (2026-08-04),
        # so this is the primary visual, not an edge case.
        SoftPullEntry.objects.create(
            user_id=9100,
            user_fin_id=_current_financial_status_id(9100),
            category="revolving",
            lender="Solo Card",
            balance_amount=Decimal("500.00"),
            payment_amount=Decimal("25.00"),
            flag_for_including=True,
        )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        self.assertContains(response, "No soft-pull data")
        profile = response.context["profile"]
        self.assertEqual(profile["totals"]["balance"], Decimal("500.00"))
        self.assertEqual(profile["totals"]["payment"], Decimal("25.00"))

    def test_an_ordinary_row_does_not_print_the_owner_name(self):
        # A name on every row is noise: most rows belong to one spouse and the
        # reader already knows which two people the page is about. The label is
        # still computed, because joint rows below DO need it.
        SoftPullEntry.objects.create(
            user_id=9100,
            user_fin_id=_current_financial_status_id(9100),
            category="revolving",
            lender="DISCOVER CARD",
            balance_amount=Decimal("9981.00"),
            payment_amount=Decimal("200.00"),
            flag_for_including=True,
        )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        row = response.context["profile"]["rows"][0]
        self.assertEqual(row["owner_label"], "John")
        self.assertNotContains(response, "(John)")

    def test_a_joint_row_names_both_spouses(self):
        for user_id in (9100, 9101):
            SoftPullEntry.objects.create(
                user_id=user_id,
                user_fin_id=_current_financial_status_id(user_id),
                category="mortgage",
                lender="LOANCARE SERVICING C",
                balance_amount=Decimal("302302.00"),
                payment_amount=Decimal("2310.00"),
                flag_for_including=True,
            )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        row = response.context["profile"]["rows"][0]
        self.assertTrue(row["is_joint"])
        self.assertEqual(row["owner_label"], "John + Jane")
        # A collapsed row must stay auditable: the rep can see the merge and
        # which two files it came from. Both names render as source cells.
        self.assertContains(response, 'household-source-name">John</span>')
        self.assertContains(response, 'household-source-name">Jane</span>')

    def test_same_issuer_with_different_amounts_is_counted_twice(self):
        # The real Hayward case: an American Express on each spouse's report
        # with different balances and payments. Two people can each hold their
        # own card at one issuer, so these stay separate -- merging on the
        # issuer alone would delete real debt.
        SoftPullEntry.objects.create(
            user_id=9100,
            user_fin_id=_current_financial_status_id(9100),
            category="revolving",
            lender="AMERICAN EXPRESS",
            balance_amount=Decimal("20318.00"),
            payment_amount=Decimal("703.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=9101,
            user_fin_id=_current_financial_status_id(9101),
            category="revolving",
            lender="AMERICAN EXPRESS",
            balance_amount=Decimal("7376.00"),
            payment_amount=Decimal("267.00"),
            flag_for_including=True,
        )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        profile = response.context["profile"]
        self.assertEqual(profile["joint_count"], 0)
        self.assertEqual(len(profile["rows"]), 2)
        self.assertEqual(profile["totals"]["balance"], Decimal("27694.00"))
        self.assertContains(response, "$20,318")
        self.assertContains(response, "$7,376")

    def test_a_primary_only_row_is_labelled_borrower(self):
        SoftPullEntry.objects.create(
            user_id=9100,
            user_fin_id=_current_financial_status_id(9100),
            category="revolving",
            lender="DISCOVER CARD",
            balance_amount=Decimal("9981.00"),
            payment_amount=Decimal("200.00"),
            flag_for_including=True,
        )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        row = response.context["profile"]["rows"][0]
        self.assertEqual(row["owner_role"], "BORROWER")
        self.assertEqual(row["responsibility_flags"], [])

    def test_a_spouse_only_row_is_labelled_spouse(self):
        SoftPullEntry.objects.create(
            user_id=9101,
            user_fin_id=_current_financial_status_id(9101),
            category="revolving",
            lender="APPLE CARD - GS BANK",
            balance_amount=Decimal("6664.00"),
            payment_amount=Decimal("200.00"),
            flag_for_including=True,
        )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        row = response.context["profile"]["rows"][0]
        self.assertEqual(row["owner_role"], "CO-BORROWER")

    def test_a_merged_row_is_labelled_joint(self):
        for user_id in (9100, 9101):
            SoftPullEntry.objects.create(
                user_id=user_id,
                user_fin_id=_current_financial_status_id(user_id),
                category="mortgage",
                lender="LOANCARE SERVICING C",
                balance_amount=Decimal("302302.00"),
                payment_amount=Decimal("2310.00"),
                flag_for_including=True,
            )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        row = response.context["profile"]["rows"][0]
        self.assertTrue(row["is_joint"])
        self.assertEqual(row["owner_role"], "JOINT")

    def test_an_authorized_user_row_keeps_its_owner_chip(self):
        # Both facts matter: whose file it came from, and that Fannie may
        # permit excluding it. Neither may hide the other.
        SoftPullEntry.objects.create(
            user_id=9101,
            user_fin_id=_current_financial_status_id(9101),
            category="revolving",
            lender="APPLE CARD - GS BANK",
            balance_amount=Decimal("6664.00"),
            payment_amount=Decimal("200.00"),
            flag_for_including=True,
            account_responsibility="A",
        )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        row = response.context["profile"]["rows"][0]
        self.assertEqual(row["owner_role"], "CO-BORROWER")
        self.assertEqual(row["responsibility_flags"], ["AUTH USER"])

    def test_the_row_renders_its_owner_chip(self):
        SoftPullEntry.objects.create(
            user_id=9100,
            user_fin_id=_current_financial_status_id(9100),
            category="revolving",
            lender="DISCOVER CARD",
            balance_amount=Decimal("9981.00"),
            payment_amount=Decimal("200.00"),
            flag_for_including=True,
        )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        # Anchored to the chip's own class, not a bare string search. The
        # design doc records that changing the member card badge from PRIMARY
        # to BORROWER was offered and declined -- if anyone ever takes that
        # option, a bare assertContains would start passing with the row chip
        # deleted.
        self.assertContains(response, 'household-owner-badge">BORROWER')

    def test_the_row_renders_an_authorized_user_chip(self):
        SoftPullEntry.objects.create(
            user_id=9101,
            user_fin_id=_current_financial_status_id(9101),
            category="revolving",
            lender="APPLE CARD - GS BANK",
            balance_amount=Decimal("6664.00"),
            payment_amount=Decimal("200.00"),
            flag_for_including=True,
            account_responsibility="A",
        )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        self.assertContains(response, 'household-flag-badge">AUTH USER')

    def test_no_template_comment_markup_leaks_to_the_page(self):
        # {# ... #} is SINGLE-LINE only in Django. A multi-line one is not
        # recognised as a comment and renders verbatim to the rep -- which is
        # exactly what happened here, and no assertion in this module caught
        # it because the leaked text sits in a bare text node, not in any
        # element the other tests inspect. Use {% comment %} for multi-line.
        for user_id in (9100, 9101):
            SoftPullEntry.objects.create(
                user_id=user_id,
                user_fin_id=_current_financial_status_id(user_id),
                category="mortgage",
                lender="LOANCARE SERVICING C",
                balance_amount=Decimal("302302.00"),
                payment_amount=Decimal("2310.00"),
                flag_for_including=True,
            )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        self.assertNotContains(response, "{#")
        self.assertNotContains(response, "#}")
        self.assertNotContains(response, "{%")

    def test_a_joint_row_pairs_each_spouse_with_that_report_s_amount(self):
        # The disclosure used to be two sentences -- names on one line,
        # amounts on the next -- which made the rep pair the Nth name with the
        # Nth amount by counting. Each source now renders as one cell holding
        # both, so the pairing is structural and cannot silently transpose.
        for user_id in (9100, 9101):
            SoftPullEntry.objects.create(
                user_id=user_id,
                user_fin_id=_current_financial_status_id(user_id),
                category="mortgage",
                lender="LOANCARE SERVICING C",
                balance_amount=Decimal("302302.00"),
                payment_amount=Decimal("2310.00"),
                flag_for_including=True,
            )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        # Assert the whole CELL, not a name and an amount separately: the
        # merged Balance column already renders "$302,302" on its own, and
        # the owner_label already carries the names, so looser assertions pass
        # even with the per-source loop deleted. assertInHTML normalises
        # whitespace, so this survives reformatting of the template.
        self.assertInHTML(
            '<span class="household-source">'
            '<span class="household-source-name">John</span>'
            '<span class="household-source-amount">$302,302</span>'
            "</span>",
            response.content.decode(),
            count=1,
        )
        self.assertInHTML(
            '<span class="household-source">'
            '<span class="household-source-name">Jane</span>'
            '<span class="household-source-amount">$302,302</span>'
            "</span>",
            response.content.decode(),
            count=1,
        )

    def test_a_category_subtotal_counts_left_over_rows_but_not_omitted_ones(self):
        SoftPullEntry.objects.create(
            user_id=9100,
            user_fin_id=_current_financial_status_id(9100),
            category="revolving",
            lender="DISCOVER CARD",
            balance_amount=Decimal("9981.00"),
            payment_amount=Decimal("200.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=9101,
            user_fin_id=_current_financial_status_id(9101),
            category="revolving",
            lender="TARGET CARD",
            balance_amount=Decimal("4000.00"),
            payment_amount=Decimal("75.00"),
            flag_for_including=False,
        )
        SoftPullEntry.objects.create(
            user_id=9101,
            user_fin_id=_current_financial_status_id(9101),
            category="revolving",
            lender="STORE CARD",
            balance_amount=Decimal("700.00"),
            payment_amount=Decimal("25.00"),
            flag_for_including=False,
            omitted=True,
        )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        group = response.context["category_groups"][0]
        self.assertEqual(group["category"], "revolving")
        self.assertEqual(group["total_count"], 3)
        self.assertEqual(group["included_count"], 2)
        # The unticked card is left over and in the DTI (2026-10-21), so it is
        # in the subtotal; the omitted one is listed but counts nowhere.
        self.assertEqual(group["total_balance"], Decimal("13981.00"))
        self.assertEqual(group["total_payment"], Decimal("275.00"))
        self.assertContains(response, "In DTI")
        self.assertContains(response, "Omitted")

    def test_the_category_subtotals_sum_to_the_household_total(self):
        # The property that matters to a rep reading the page: the bands add
        # up to the blue bar. It holds because both are read from one
        # breakdown -- this test is what stops someone re-summing the groups
        # in the view and reintroducing a second definition of "counted".
        SoftPullEntry.objects.create(
            user_id=9100,
            user_fin_id=_current_financial_status_id(9100),
            category="mortgage",
            lender="LOANCARE SERVICING C",
            balance_amount=Decimal("302302.00"),
            payment_amount=Decimal("2310.00"),
            flag_for_including=True,
        )
        SoftPullEntry.objects.create(
            user_id=9101,
            user_fin_id=_current_financial_status_id(9101),
            category="revolving",
            lender="AMERICAN EXPRESS",
            balance_amount=Decimal("7376.00"),
            payment_amount=Decimal("267.00"),
            flag_for_including=True,
        )
        # A whole category with every row omitted contributes no bucket to
        # the breakdown at all, so its group falls back to zero rather than
        # raising a KeyError. (Unticked rows count since 2026-10-22.)
        SoftPullEntry.objects.create(
            user_id=9100,
            user_fin_id=_current_financial_status_id(9100),
            category="auto_loan",
            lender="CHRISTIAN COMMUNITY",
            balance_amount=Decimal("18989.00"),
            payment_amount=Decimal("389.00"),
            flag_for_including=False,
            omitted=True,
        )
        response = self.client.get(reverse("household_view", args=[self.household.id]))
        groups = response.context["category_groups"]
        totals = response.context["profile"]["totals"]
        self.assertEqual(len(groups), 3)
        self.assertEqual(sum(g["total_balance"] for g in groups), totals["balance"])
        self.assertEqual(sum(g["total_payment"] for g in groups), totals["payment"])
        auto = next(g for g in groups if g["category"] == "auto_loan")
        self.assertEqual(auto["total_balance"], Decimal("0"))
