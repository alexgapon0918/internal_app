"""GV-11 on real Opportunity rows: sales_app.org_scope decides, we follow.

org_scope.visible_opportunities() was written against a five-field contract
(owner, broker_company, lender, submitted_to_lender_at, current_stage) before
Opportunity existed. These tests hold Opportunity to that contract for every
role, and check that households and clients derived from it never name a
borrower a lender may not see yet.
"""

from django.contrib.auth.models import AnonymousUser
from django.test import TestCase
from django.utils import timezone

from pipeline_core.models import Opportunity
from pipeline_core.services import record_stage_event
from pipeline_core.stages import Stage, los_source
from pipeline_core.tests.helpers import (
    make_ae,
    make_opportunity,
    make_rep,
    make_role,
    make_user,
)
from pipeline_core.visibility import (
    nameable_opportunities,
    scoped_opportunities,
    visible_client_ids,
    visible_clients,
    visible_households,
)
from sales_app.models import (
    BrokerCompany,
    Campaign,
    ClosedLoan,
    Lender,
    OutreachAction,
    PlatformRole,
)
from sales_app.org_scope import (
    IN_PROCESSING_STAGES,
    can_see_scores,
    visible_campaigns,
    visible_opportunities,
    visible_routing_rows,
)


class OrgScopeContractTests(TestCase):
    databases = {"default", "for_auth"}

    @classmethod
    def setUpTestData(cls):
        cls.lender = Lender.objects.create(name="GoodLoan")
        cls.lender2 = Lender.objects.create(name="Other Lender")
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        cls.other = BrokerCompany.objects.create(name="Other Broker")

        cls.rep1_user, cls.rep1 = make_rep(cls.om)
        cls.rep2_user, cls.rep2 = make_rep(cls.om)
        cls.rep3_user, cls.rep3 = make_rep(cls.other)
        cls.owner_user = make_role(PlatformRole.BROKER_OWNER, broker_company=cls.om)
        cls.processor_user = make_role(PlatformRole.PROCESSOR, broker_company=cls.om)
        cls.ae_user = make_ae(cls.lender, cls.om)
        cls.lender_user = make_role(PlatformRole.LENDER, lender=cls.lender)
        cls.lender2_user = make_role(PlatformRole.LENDER, lender=cls.lender2)
        cls.admin_user = make_role(PlatformRole.ADMIN)
        cls.no_role_user = make_user()

        # o1: rep1 at OM. o2: rep2 at OM, submitted to GoodLoan. o3: rep3 at
        # the other broker, GoodLoan's file but not yet submitted. o4: OM,
        # unowned.
        cls.o1 = make_opportunity(owner=cls.rep1)
        cls.o2 = make_opportunity(owner=cls.rep2, lender=cls.lender)
        record_stage_event(
            opportunity=cls.o2,
            stage=Stage.SUBMITTED_TO_LENDER,
            source=los_source(cls.lender),
            occurred_at=timezone.now(),
            event_id="o2-submitted",
        )
        cls.o3 = make_opportunity(owner=cls.rep3, lender=cls.lender)
        cls.o4 = make_opportunity(broker_company=cls.om)
        cls.all = {cls.o1, cls.o2, cls.o3, cls.o4}

    def visible(self, user):
        return set(visible_opportunities(user, Opportunity.objects.all()).qs)

    def test_owner_sets_the_broker_company(self):
        self.assertEqual(self.o1.broker_company, self.om)
        self.assertEqual(self.o3.broker_company, self.other)

    def test_rep_sees_own_files(self):
        self.assertEqual(self.visible(self.rep1_user), {self.o1})
        self.assertEqual(self.visible(self.rep3_user), {self.o3})

    def test_broker_owner_and_ae_see_the_company(self):
        om_files = {self.o1, self.o2, self.o4}
        self.assertEqual(self.visible(self.owner_user), om_files)
        self.assertEqual(self.visible(self.ae_user), om_files)

    def test_processor_sees_files_in_processing(self):
        self.assertIn(Stage.SUBMITTED_TO_LENDER, IN_PROCESSING_STAGES)
        self.assertEqual(self.visible(self.processor_user), {self.o2})

    def test_lender_rows_before_submission_are_redacted(self):
        scoped = visible_opportunities(self.lender_user, Opportunity.objects.all())
        self.assertTrue(scoped.redact_borrower)
        redacted = dict(scoped.qs.values_list("pk", "borrower_redacted"))
        self.assertEqual(redacted, {self.o2.pk: False, self.o3.pk: True})
        self.assertEqual(self.visible(self.lender2_user), set())

    def test_lender_gets_no_names_before_submission(self):
        self.assertEqual(set(nameable_opportunities(self.lender_user)), {self.o2})
        ids = set(visible_client_ids(self.lender_user))
        self.assertEqual(ids, {self.o2.primary_person.legacy_user_id})
        self.assertEqual(
            set(visible_clients(self.lender_user).values_list("user_id", flat=True)),
            ids,
        )

    def test_admin_sees_all(self):
        self.assertEqual(self.visible(self.admin_user), self.all)

    def test_no_role_sees_nothing(self):
        for user in (self.no_role_user, AnonymousUser(), None):
            with self.subTest(user=str(user)):
                self.assertEqual(self.visible(user), set())
                self.assertFalse(visible_households(user).exists())
                self.assertEqual(list(visible_client_ids(user)), [])

    def test_no_role_login_sees_no_clients_superuser_included(self):
        """No role, no clients (Salvador, 2026-10-22): a login with no
        PlatformRole gets an empty queryset from every pipeline_core scoped
        entry point, whatever its Django flags."""
        logins = {
            "plain": make_user(),
            "staff": make_user(is_staff=True),
            "superuser": make_user(is_superuser=True, is_staff=True),
        }
        self._routing_rows()
        admin = make_role(PlatformRole.ADMIN)
        for model in (ClosedLoan, OutreachAction):
            self.assertTrue(visible_routing_rows(admin, model.objects.all()).exists())
        self.assertTrue(visible_campaigns(admin, Campaign.objects.all()).exists())
        for name, user in logins.items():
            with self.subTest(login=name):
                self.assertFalse(Opportunity.objects.visible_to(user).qs.exists())
                self.assertFalse(scoped_opportunities(user).qs.exists())
                self.assertFalse(nameable_opportunities(user).exists())
                self.assertFalse(visible_households(user).exists())
                self.assertEqual(list(visible_client_ids(user)), [])
                self.assertFalse(visible_clients(user).exists())
                # The broker-routing side reads the same role (org_scope).
                self.assertFalse(can_see_scores(user))
                for model in (ClosedLoan, OutreachAction):
                    self.assertFalse(
                        visible_routing_rows(user, model.objects.all()).exists()
                    )
                self.assertFalse(
                    visible_campaigns(user, Campaign.objects.all()).exists()
                )

    def _routing_rows(self):
        """One row in each broker-routing table, so an empty result means
        scoping hid it, not that there was nothing to see."""
        from datetime import date

        def first_choice(model, field):
            return model._meta.get_field(field).choices[0][0]

        ClosedLoan.objects.create(
            broker_company=self.om,
            broker_rep=self.rep1,
            source_loan_id="T-1",
            product="va_cash_out",
            amount=1,
            state="FL",
            outcome=first_choice(ClosedLoan, "outcome"),
        )
        campaign = Campaign.objects.create(
            name="T",
            broker_company=self.om,
            product="va_cash_out",
            start_date=date(2026, 10, 1),
            end_date=date(2026, 12, 31),
        )
        OutreachAction.objects.create(
            campaign=campaign,
            broker_rep=self.rep1,
            broker_company=self.om,
            action=first_choice(OutreachAction, "action"),
            actor_user_id=0,
            actor_username="t",
        )

    def test_a_superusers_role_decides_not_the_flag(self):
        admin = make_role(PlatformRole.ADMIN)
        admin.is_superuser = True
        self.assertEqual(set(scoped_opportunities(admin).qs), self.all)
        rep_user, rep = make_rep(self.om)
        rep_user.is_superuser = True
        own = make_opportunity(owner=rep)
        self.assertEqual(set(scoped_opportunities(rep_user).qs), {own})

    def test_households_and_clients_follow_opportunities(self):
        for user in (self.rep1_user, self.owner_user, self.ae_user, self.admin_user):
            with self.subTest(user=user.username):
                opps = self.visible(user)
                self.assertEqual(
                    set(visible_households(user)), {o.household for o in opps}
                )
                self.assertEqual(
                    set(visible_client_ids(user)),
                    {o.primary_person.legacy_user_id for o in opps},
                )

    def test_queryset_shortcut(self):
        scoped = Opportunity.objects.filter(pk__in=[self.o1.pk, self.o3.pk]).visible_to(
            self.owner_user
        )
        self.assertEqual(set(scoped.qs), {self.o1})
