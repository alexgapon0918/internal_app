"""GV-02 (EXSTNGIMPL-481): org model, role scoping, NMLS officer, pilot seed.

visible_opportunities() is tested against a stand-in table with the four
fields GV-01's Opportunity will have (owner, broker_company, lender,
submitted_to_lender_at), because Opportunity does not exist yet.
"""

from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection, models
from django.test import TestCase
from django.utils import timezone

from sales_app.models import (
    AccountExecutive,
    AEAssignment,
    BrokerCompany,
    BrokerRep,
    Lender,
    PlatformRole,
)
from sales_app.org_scope import (
    IN_PROCESSING_STAGES,
    REDACTED_FIELD,
    visible_opportunities,
)


class OpportunityStub(models.Model):
    """Test-only table shaped like GV-01's Opportunity (plain ids suffice)."""

    owner_id = models.IntegerField(null=True)
    broker_company_id = models.IntegerField(null=True)
    lender_id = models.IntegerField(null=True)
    submitted_to_lender_at = models.DateTimeField(null=True)
    current_stage = models.CharField(max_length=40)
    label = models.CharField(max_length=40)

    class Meta:
        app_label = "sales_app"
        # Managed but absent from migrations: migrate never creates it, and
        # the test runner's create_unmanaged_tables (which builds every
        # managed=False sales_app table it sees) leaves it alone. The test
        # class creates and drops it inside its own transaction.
        db_table = "test_gv02_opportunity_stub"


def make_user(username, **extra):
    return get_user_model().objects.create_user(
        username=username, password="x", **extra
    )


class VisibleOpportunitiesTests(TestCase):
    @classmethod
    def setUpClass(cls):
        # Before super(): setUpTestData (run inside super) writes stub rows.
        # Created outside the class transaction, so tearDownClass drops it.
        if OpportunityStub._meta.db_table not in connection.introspection.table_names():
            with connection.schema_editor() as editor:
                editor.create_model(OpportunityStub)
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        with connection.schema_editor() as editor:
            editor.delete_model(OpportunityStub)

    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        cls.other = BrokerCompany.objects.create(name="Other Brokerage")
        cls.lender = Lender.objects.create(name="Lender A")
        cls.lender_b = Lender.objects.create(name="Lender B")

        cls.rep_user = make_user("rep1")
        cls.rep = BrokerRep.objects.create(
            user_id=cls.rep_user.pk, username="rep1", broker_company=cls.om
        )
        cls.rep2 = BrokerRep.objects.create(
            user_id=make_user("rep2").pk, username="rep2", broker_company=cls.om
        )
        cls.other_rep = BrokerRep.objects.create(
            user_id=make_user("rep3").pk, username="rep3", broker_company=cls.other
        )

        now = timezone.now()
        stubs = [
            ("mine", cls.rep, cls.om, cls.lender, None, "dashboard_opened"),
            ("mine-submitted", cls.rep, cls.om, cls.lender, now, "submitted_to_lender"),
            ("teammate", cls.rep2, cls.om, cls.lender_b, None, "clear_to_close"),
            ("teammate-ended", cls.rep2, cls.om, None, None, "ended"),
            ("other-company", cls.other_rep, cls.other, cls.lender, now, "closed"),
            (
                "no-lender",
                cls.other_rep,
                cls.other,
                None,
                None,
                "application_submitted",
            ),
        ]
        for label, rep, company, lender, submitted, stage in stubs:
            OpportunityStub.objects.create(
                label=label,
                owner_id=rep.pk,
                broker_company_id=company.pk,
                lender_id=lender.pk if lender else None,
                submitted_to_lender_at=submitted,
                current_stage=stage,
            )

    def scoped(self, user):
        return visible_opportunities(user, OpportunityStub.objects.all())

    def labels(self, result):
        return sorted(result.qs.values_list("label", flat=True))

    def with_role(self, username, role, **fields):
        user = make_user(username)
        PlatformRole.objects.create(
            user_id=user.pk, username=username, role=role, **fields
        )
        return user

    def test_admin_sees_every_row_unredacted(self):
        user = self.with_role("admin1", PlatformRole.ADMIN)
        result = self.scoped(user)
        self.assertEqual(len(self.labels(result)), 6)
        self.assertFalse(result.redact_borrower)

    def test_superuser_without_role_sees_nothing(self):
        """No role, no clients -- superusers included (Salvador, 2026-10-22)."""
        user = make_user("root", is_superuser=True, is_staff=True)
        self.assertEqual(self.labels(self.scoped(user)), [])

    def test_superuser_with_admin_role_sees_every_row(self):
        user = make_user("root-admin", is_superuser=True, is_staff=True)
        PlatformRole.objects.create(
            user_id=user.pk, username=user.username, role=PlatformRole.ADMIN
        )
        self.assertEqual(len(self.labels(self.scoped(user))), 6)

    def test_broker_owner_sees_own_company_only(self):
        user = self.with_role(
            "jason", PlatformRole.BROKER_OWNER, broker_company=self.om
        )
        self.assertEqual(
            self.labels(self.scoped(user)),
            ["mine", "mine-submitted", "teammate", "teammate-ended"],
        )

    def test_broker_owner_without_company_sees_nothing(self):
        user = self.with_role("owner-nocompany", PlatformRole.BROKER_OWNER)
        self.assertEqual(self.labels(self.scoped(user)), [])

    def test_ae_sees_assigned_companies_only(self):
        user = self.with_role("george", PlatformRole.AE)
        ae = AccountExecutive.objects.create(user_id=user.pk, username="george")
        AEAssignment.objects.create(account_executive=ae, broker_company=self.other)
        self.assertEqual(self.labels(self.scoped(user)), ["no-lender", "other-company"])

    def test_ae_without_assignments_sees_nothing(self):
        user = self.with_role("ae-unassigned", PlatformRole.AE)
        self.assertEqual(self.labels(self.scoped(user)), [])

    def test_rep_sees_own_rows_only(self):
        PlatformRole.objects.create(
            user_id=self.rep_user.pk, username="rep1", role=PlatformRole.REP
        )
        self.assertEqual(
            self.labels(self.scoped(self.rep_user)), ["mine", "mine-submitted"]
        )

    def test_rep_role_without_broker_rep_sees_nothing(self):
        user = self.with_role("rep-norecord", PlatformRole.REP)
        self.assertEqual(self.labels(self.scoped(user)), [])

    def test_inactive_rep_sees_nothing(self):
        PlatformRole.objects.create(
            user_id=self.rep_user.pk, username="rep1", role=PlatformRole.REP
        )
        BrokerRep.objects.filter(pk=self.rep.pk).update(active=False)
        self.assertEqual(self.labels(self.scoped(self.rep_user)), [])

    def test_processor_sees_own_company_in_processing_only(self):
        user = self.with_role(
            "processor1", PlatformRole.PROCESSOR, broker_company=self.om
        )
        result = self.scoped(user)
        # Not "mine" (dashboard_opened), not "teammate-ended", not the other company.
        self.assertEqual(self.labels(result), ["mine-submitted", "teammate"])
        self.assertFalse(result.redact_borrower)

    def test_processor_without_company_sees_nothing(self):
        user = self.with_role("processor-nocompany", PlatformRole.PROCESSOR)
        self.assertEqual(self.labels(self.scoped(user)), [])

    def test_in_processing_stages_match_gv01(self):
        self.assertEqual(
            IN_PROCESSING_STAGES,
            (
                "application_submitted",
                "submitted_to_lender",
                "conditionally_approved",
                "clear_to_close",
                "closed",
            ),
        )

    def test_unmapped_v3_roles_get_an_empty_result_not_an_error(self):
        # Telemarketers, LO assistants and capital-markets users get no
        # PlatformRole: "others none for now" (Salvador, 2026-10-21). A user
        # with no role at all is the same. Explicitly empty, never everything.
        for username in ("telemarketer", "lo-assistant", "capmarkets", "norole"):
            with self.subTest(username=username):
                result = self.scoped(make_user(username))
                self.assertEqual(self.labels(result), [])
                self.assertIsNone(result.role)
                self.assertFalse(result.redact_borrower)

    def test_anonymous_and_none_see_nothing(self):
        self.assertEqual(self.labels(self.scoped(AnonymousUser())), [])
        self.assertEqual(self.labels(self.scoped(None)), [])

    def test_lender_sees_own_rows_with_unsubmitted_ones_redacted(self):
        user = self.with_role("lender-a", PlatformRole.LENDER, lender=self.lender)
        result = self.scoped(user)
        self.assertTrue(result.redact_borrower)
        rows = dict(result.qs.values_list("label", REDACTED_FIELD))
        self.assertEqual(
            rows, {"mine": True, "mine-submitted": False, "other-company": False}
        )

    def test_lender_without_lender_sees_nothing(self):
        user = self.with_role("lender-none", PlatformRole.LENDER)
        self.assertEqual(self.labels(self.scoped(user)), [])


class PlatformRoleValidationTests(TestCase):
    def test_broker_owner_needs_company(self):
        role = PlatformRole(user_id=1, username="x", role=PlatformRole.BROKER_OWNER)
        with self.assertRaises(ValidationError):
            role.clean()

    def test_lender_needs_lender(self):
        role = PlatformRole(user_id=1, username="x", role=PlatformRole.LENDER)
        with self.assertRaises(ValidationError):
            role.clean()

    def test_processor_needs_company(self):
        role = PlatformRole(user_id=1, username="x", role=PlatformRole.PROCESSOR)
        with self.assertRaises(ValidationError):
            role.clean()

    def test_rep_needs_neither(self):
        PlatformRole(user_id=1, username="x", role=PlatformRole.REP).clean()


class SeedPilotOrgTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for username, first in [
            ("jason", "Jason"),
            ("george", "George"),
            ("salvador", "Salvador"),
            ("ana", "Ana"),
        ]:
            make_user(username, first_name=first, last_name="Test")

    def seed(self, **extra):
        out, err = StringIO(), StringIO()
        call_command(
            "seed_pilot_org",
            broker_owner="jason",
            ae="george",
            admin="salvador",
            reps="ana:2223334,ghost:999",
            stdout=out,
            stderr=err,
            **extra,
        )
        return out.getvalue(), err.getvalue()

    def test_seeds_the_pilot_and_skips_unknown_users(self):
        out, err = self.seed()
        self.assertIn("No user 'ghost'", err)
        company = BrokerCompany.objects.get()
        self.assertEqual(company.name, "OM Mortgage LLC")
        self.assertFalse(
            BrokerCompany.objects.filter(name__icontains="goodloan").exists()
        )
        self.assertEqual(Lender.objects.count(), 0)
        roles = dict(PlatformRole.objects.values_list("username", "role"))
        self.assertEqual(
            roles,
            {
                "jason": PlatformRole.BROKER_OWNER,
                "george": PlatformRole.AE,
                "salvador": PlatformRole.ADMIN,
                "ana": PlatformRole.REP,
            },
        )
        self.assertEqual(
            PlatformRole.objects.get(username="jason").broker_company, company
        )
        rep = BrokerRep.objects.get(username="ana")
        self.assertEqual((rep.nmls_id, rep.full_name), ("2223334", "Ana Test"))
        self.assertTrue(
            AEAssignment.objects.filter(
                account_executive__username="george", broker_company=company
            ).exists()
        )

    def test_running_twice_creates_nothing_new(self):
        self.seed()
        counts = (
            BrokerCompany.objects.count(),
            PlatformRole.objects.count(),
            BrokerRep.objects.count(),
            AEAssignment.objects.count(),
        )
        self.seed()
        self.assertEqual(
            counts,
            (
                BrokerCompany.objects.count(),
                PlatformRole.objects.count(),
                BrokerRep.objects.count(),
                AEAssignment.objects.count(),
            ),
        )

    def test_lender_is_created_only_when_named(self):
        self.seed(lender="Lender A")
        self.assertEqual(
            AccountExecutive.objects.get(username="george").lender.name, "Lender A"
        )
