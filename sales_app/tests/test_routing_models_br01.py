"""BR-1 (EXSTNGIMPL-516): broker-routing data model and its role scoping.

The pilot's people: Jason (broker owner of OM), George (AE assigned to OM),
two OM loan officers and one loan officer at another company.
"""

import datetime
import importlib
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase

from sales_app.models import (
    AccountExecutive,
    AEAssignment,
    BrokerCompany,
    BrokerRep,
    Campaign,
    CampaignTarget,
    ClosedLoan,
    OutreachAction,
    PlatformRole,
)
from sales_app.org_scope import can_see_scores, visible_campaigns, visible_routing_rows

PII_WORDS = (
    "name",
    "ssn",
    "social",
    "birth",
    "dob",
    "street",
    "address",
    "phone",
    "email",
)


def make_user(username, **extra):
    return get_user_model().objects.create_user(
        username=username, password="x", **extra
    )


def loan(company, rep, **fields):
    data = {
        "broker_company": company,
        "broker_rep": rep,
        "rep_nmls_id": rep.nmls_id if rep else "999",
        "product": "fha_cash_out",
        "amount": Decimal("300000.00"),
        "state": "TX",
        "outcome": ClosedLoan.FUNDED,
    }
    data.update(fields)
    return ClosedLoan.objects.create(**data)


class ClosedLoanSchemaTests(TestCase):
    def test_closed_loan_has_no_borrower_pii_field(self):
        names = [f.name.lower() for f in ClosedLoan._meta.get_fields()]
        for name in names:
            for word in PII_WORDS:
                self.assertNotIn(word, name, f"{name} looks like borrower PII")

    def test_channel_label_defaults_to_unclear_on_rep_and_company(self):
        company = BrokerCompany.objects.create(name="OM Mortgage LLC")
        rep = BrokerRep.objects.create(
            user_id=make_user("lo1").pk, username="lo1", broker_company=company
        )
        for obj in (company, rep):
            self.assertEqual(obj.channel_type, "unclear")
            self.assertEqual(obj.channel_source, "")
            self.assertIsNone(obj.channel_confidence)

    def test_target_is_unique_per_campaign_and_rep(self):
        company = BrokerCompany.objects.create(name="OM Mortgage LLC")
        rep = BrokerRep.objects.create(
            user_id=make_user("lo1").pk, username="lo1", broker_company=company
        )
        campaign = Campaign.objects.create(
            name="FHA TX",
            broker_company=company,
            product="fha_cash_out",
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2027, 1, 31),
        )
        CampaignTarget.objects.create(campaign=campaign, broker_rep=rep)
        with self.assertRaises(IntegrityError), transaction.atomic():
            CampaignTarget.objects.create(campaign=campaign, broker_rep=rep)

    def test_ranking_unit_defaults_to_rep(self):
        campaign = Campaign(
            name="x",
            product="va_cash_out",
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2026, 12, 1),
        )
        self.assertEqual(campaign.ranking_unit, Campaign.RANK_REP)

    def test_migration_is_reversible(self):
        module = importlib.import_module(
            "sales_app.migrations.0072_routing_models_br01"
        )
        for op in module.Migration.operations:
            self.assertTrue(op.reversible, op)


class RoutingScopeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        cls.other = BrokerCompany.objects.create(name="Other Brokerage")

        cls.jason = make_user("jason")
        PlatformRole.objects.create(
            user_id=cls.jason.pk,
            username="jason",
            role=PlatformRole.BROKER_OWNER,
            broker_company=cls.om,
        )
        cls.george = make_user("george")
        PlatformRole.objects.create(
            user_id=cls.george.pk, username="george", role=PlatformRole.AE
        )
        ae = AccountExecutive.objects.create(user_id=cls.george.pk, username="george")
        AEAssignment.objects.create(account_executive=ae, broker_company=cls.om)
        cls.admin = make_user("salvador")
        PlatformRole.objects.create(
            user_id=cls.admin.pk, username="salvador", role=PlatformRole.ADMIN
        )

        def rep_for(username, company, nmls):
            user = make_user(username)
            PlatformRole.objects.create(
                user_id=user.pk, username=username, role=PlatformRole.REP
            )
            rep = BrokerRep.objects.create(
                user_id=user.pk,
                username=username,
                nmls_id=nmls,
                broker_company=company,
            )
            return user, rep

        cls.lo1_user, cls.lo1 = rep_for("lo1", cls.om, "111")
        cls.lo2_user, cls.lo2 = rep_for("lo2", cls.om, "222")
        cls.lo3_user, cls.lo3 = rep_for("lo3", cls.other, "333")
        cls.telemarketer = make_user("tm1")

        loan(cls.om, cls.lo1, source_loan_id="a")
        loan(cls.om, cls.lo2, source_loan_id="b")
        loan(cls.om, None, source_loan_id="unmatched")
        loan(cls.other, cls.lo3, source_loan_id="c")

        dates = {
            "start_date": datetime.date(2026, 11, 1),
            "end_date": datetime.date(2027, 1, 31),
        }
        cls.om_campaign = Campaign.objects.create(
            name="OM FHA", broker_company=cls.om, product="fha_cash_out", **dates
        )
        cls.other_campaign = Campaign.objects.create(
            name="Other VA", broker_company=cls.other, product="va_cash_out", **dates
        )
        CampaignTarget.objects.create(campaign=cls.om_campaign, broker_rep=cls.lo1)
        CampaignTarget.objects.create(
            campaign=cls.om_campaign, broker_rep=cls.lo2, group=CampaignTarget.HOLDOUT
        )
        OutreachAction.objects.create(
            campaign=cls.om_campaign,
            broker_rep=cls.lo1,
            action=OutreachAction.ASSIGN,
            actor_user_id=cls.george.pk,
            actor_username="george",
        )

    def loan_ids(self, user):
        return set(
            visible_routing_rows(user, ClosedLoan.objects.all()).values_list(
                "source_loan_id", flat=True
            )
        )

    def campaign_names(self, user):
        return set(
            visible_campaigns(user, Campaign.objects.all()).values_list(
                "name", flat=True
            )
        )

    def test_admin_sees_everything(self):
        self.assertEqual(self.loan_ids(self.admin), {"a", "b", "unmatched", "c"})
        self.assertEqual(self.campaign_names(self.admin), {"OM FHA", "Other VA"})

    def test_broker_owner_sees_all_of_om(self):
        self.assertEqual(self.loan_ids(self.jason), {"a", "b", "unmatched"})
        self.assertEqual(self.campaign_names(self.jason), {"OM FHA"})

    def test_ae_sees_om_through_assignment(self):
        self.assertEqual(self.loan_ids(self.george), {"a", "b", "unmatched"})
        self.assertEqual(self.campaign_names(self.george), {"OM FHA"})

    def test_ae_without_assignment_sees_nothing(self):
        user = make_user("ae2")
        PlatformRole.objects.create(
            user_id=user.pk, username="ae2", role=PlatformRole.AE
        )
        self.assertEqual(self.loan_ids(user), set())
        self.assertEqual(self.campaign_names(user), set())

    def test_rep_sees_own_loans_and_only_campaigns_they_are_targeted_in(self):
        self.assertEqual(self.loan_ids(self.lo1_user), {"a"})
        self.assertEqual(self.campaign_names(self.lo1_user), {"OM FHA"})
        # lo2 is in the holdout: not assigned, so the campaign stays hidden.
        self.assertEqual(self.loan_ids(self.lo2_user), {"b"})
        self.assertEqual(self.campaign_names(self.lo2_user), set())

    def test_user_without_role_sees_nothing(self):
        self.assertEqual(self.loan_ids(self.telemarketer), set())
        self.assertEqual(self.campaign_names(self.telemarketer), set())

    def test_actions_scope_like_campaigns(self):
        qs = OutreachAction.objects.all()
        self.assertEqual(
            visible_routing_rows(
                self.jason,
                qs,
                rep_field="broker_rep",
                company_field="campaign__broker_company",
            ).count(),
            1,
        )
        self.assertEqual(
            visible_routing_rows(
                self.lo3_user,
                qs,
                rep_field="broker_rep",
                company_field="campaign__broker_company",
            ).count(),
            0,
        )

    def test_only_managers_see_scores(self):
        self.assertTrue(can_see_scores(self.admin))
        self.assertTrue(can_see_scores(self.jason))
        self.assertTrue(can_see_scores(self.george))
        self.assertFalse(can_see_scores(self.lo1_user))
        self.assertFalse(can_see_scores(self.telemarketer))
        self.assertFalse(can_see_scores(None))
