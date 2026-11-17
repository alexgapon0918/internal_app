"""The back-fill: legacy rows -> entity graph, idempotent, dry run by default."""

from datetime import date
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from pipeline_core.backfill import apply_plan, build_plan, reported_slots
from pipeline_core.models import (
    Household,
    HouseholdMembership,
    Lien,
    Opportunity,
    Person,
    Product,
    Property,
    StageEvent,
    Tradeline,
)
from pipeline_core.services import derive_state
from pipeline_core.stages import Source, Stage
from pipeline_core.tests.helpers import make_client, make_rep
from sales_app.models import BrokerCompany

GRAPH = (
    Person,
    Household,
    HouseholdMembership,
    Property,
    Lien,
    Tradeline,
    Opportunity,
    StageEvent,
)


def graph_counts():
    return {m.__name__: m.objects.count() for m in GRAPH}


class BackfillTests(TestCase):
    databases = {"default", "for_auth"}

    def setUp(self):
        from sales_app.models import ClientOwner
        from sales_app.models import Household as LegacyHousehold
        from sales_app.models import HouseholdMember

        self.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        self.rep_user, self.rep = make_rep(self.om)

        # A linked couple: both files report the first mortgage; only the
        # wife's reports a credit line.
        self.husband = make_client(
            state="TX",
            level=1,
            mortgage_overall_balance=300000,
            mortgage_monthly_payment=2100,
            created_at=date(2026, 3, 1),
        )
        self.wife = make_client(
            state="TX",
            level=1,
            mortgage_overall_balance=298000,
            heloc_balance=20000,
            created_at=date(2026, 2, 1),
        )
        hh = LegacyHousehold.objects.create()
        HouseholdMember.objects.create(
            household=hh,
            user_id=self.husband.user_id,
            role="primary",
            link_source="manual",
        )
        HouseholdMember.objects.create(
            household=hh, user_id=self.wife.user_id, role="spouse", link_source="manual"
        )
        self.legacy_hh = hh
        # Unlinked from an old household: must not keep them there.
        old = LegacyHousehold.objects.create()
        self.loner = make_client(state="FL", level=3, second_mortgage_balance=15000)
        HouseholdMember.objects.create(
            household=old,
            user_id=self.loner.user_id,
            role="primary",
            link_source="manual",
            unlinked_at=date(2026, 5, 1),
        )
        # No financial_status at all.
        self.bare = make_client(state="", fs=False)
        # A member row pointing at a user that no longer exists.
        HouseholdMember.objects.create(
            household=old, user_id=999999999, role="spouse", link_source="manual"
        )

        ClientOwner.objects.create(
            user_id=self.husband.user_id,
            owner_rep_id=self.rep_user.pk,
            owner_username=self.rep_user.username,
            source="test",
        )
        ClientOwner.objects.create(
            user_id=self.loner.user_id,
            owner_rep_id=424242,
            owner_username="gone",
            source="test",
        )

    def test_the_plan_reads_only(self):
        plan = build_plan()
        self.assertEqual(set(graph_counts().values()), {0})
        c = plan.counts
        self.assertEqual(c["legacy_users"], 4)
        self.assertEqual(c["create_persons"], 4)
        self.assertEqual(c["create_households_legacy"], 1)
        self.assertEqual(c["create_households_single"], 2)
        self.assertEqual(c["create_opportunities"], 3)
        self.assertEqual(c["create_liens_first_mortgage"], 1)
        self.assertEqual(c["create_liens_credit_line"], 1)
        self.assertEqual(c["create_liens_second_mortgage"], 1)
        self.assertEqual(c["create_tradelines"], 4)
        self.assertEqual(c["legacy_household_members_missing_user"], 1)
        self.assertEqual(c["opportunities_owned"], 1)
        self.assertEqual(c["opportunities_unowned_rep_not_an_active_broker_rep"], 1)
        self.assertEqual(c["opportunities_unowned_no_client_owner"], 1)

    def test_apply_builds_the_graph(self):
        apply_plan(build_plan())
        counts = graph_counts()
        self.assertEqual(counts["Person"], 4)
        self.assertEqual(counts["Household"], 3)
        self.assertEqual(counts["Opportunity"], 3)
        self.assertEqual(counts["StageEvent"], 3)

        couple = Household.objects.get(legacy_household_id=self.legacy_hh.pk)
        roles = dict(couple.memberships.values_list("person__legacy_user_id", "role"))
        self.assertEqual(
            roles, {self.husband.user_id: "primary", self.wife.user_id: "spouse"}
        )

        prop = couple.properties.get(is_subject=True)
        self.assertEqual(
            (prop.state, prop.source_legacy_user_id), ("TX", self.husband.user_id)
        )

        first = prop.liens.get(legacy_slot=Lien.LegacySlot.FIRST_MORTGAGE)
        self.assertEqual(first.position, Lien.Position.FIRST)
        owners = set(first.tradelines.values_list("owner__legacy_user_id", flat=True))
        self.assertEqual(owners, {self.husband.user_id, self.wife.user_id})

        line = prop.liens.get(legacy_slot=Lien.LegacySlot.CREDIT_LINE)
        self.assertEqual(line.get_position_display(), "Second lien")
        self.assertEqual(
            list(line.tradelines.values_list("owner__legacy_user_id", flat=True)),
            [self.wife.user_id],
        )

        opp = couple.opportunities.get()
        self.assertEqual(opp.primary_person.legacy_user_id, self.husband.user_id)
        self.assertEqual(opp.owner, self.rep)
        self.assertEqual(opp.broker_company, self.om)
        self.assertEqual(opp.product, Product.VA_CASH_OUT)
        self.assertEqual(opp.current_stage, Stage.OPPORTUNITY_CREATED)
        self.assertEqual(opp.stage_entered_at.date(), date(2026, 2, 1))
        event = opp.stage_events.get()
        self.assertEqual(event.source, Source.BACKFILL)
        self.assertTrue(event.raw_ref.startswith("financial_status:"))
        self.assertEqual(derive_state([event]).stage, opp.current_stage)

    def test_every_client_lands_in_exactly_one_household_with_one_opportunity(self):
        from sales_app.models import Users

        apply_plan(build_plan())
        for uid in Users.objects.values_list("user_id", flat=True):
            with self.subTest(user_id=uid):
                membership = HouseholdMembership.objects.get(
                    person__legacy_user_id=uid, left_at__isnull=True
                )
                self.assertEqual(membership.household.opportunities.count(), 1)
        loner = Household.objects.get(
            memberships__person__legacy_user_id=self.loner.user_id
        )
        self.assertIsNone(loner.legacy_household_id)

    def test_rerunning_plans_nothing(self):
        apply_plan(build_plan())
        before = graph_counts()
        again = build_plan()
        self.assertEqual(again.households, [])
        self.assertEqual(again.counts["create_persons"], 0)
        apply_plan(again)
        self.assertEqual(graph_counts(), before)

    def test_a_new_client_and_a_new_member_are_picked_up_later(self):
        from sales_app.models import HouseholdMember

        apply_plan(build_plan())
        newcomer = make_client(state="TX", mortgage_overall_balance=300000)
        HouseholdMember.objects.create(
            household=self.legacy_hh,
            user_id=newcomer.user_id,
            role="spouse",
            link_source="manual",
        )
        late = make_client(state="GA")
        plan = build_plan()
        self.assertEqual(plan.counts["create_persons"], 2)
        self.assertEqual(plan.counts["create_opportunities"], 1)  # only `late`
        apply_plan(plan)
        couple = Household.objects.get(legacy_household_id=self.legacy_hh.pk)
        self.assertEqual(couple.memberships.count(), 3)
        first = couple.properties.get().liens.get(
            legacy_slot=Lien.LegacySlot.FIRST_MORTGAGE
        )
        self.assertEqual(first.tradelines.count(), 3)
        self.assertTrue(
            Opportunity.objects.filter(
                primary_person__legacy_user_id=late.user_id
            ).exists()
        )

    def test_a_link_made_after_the_backfill_is_reported_not_moved(self):
        from sales_app.models import Household as LegacyHousehold
        from sales_app.models import HouseholdMember

        apply_plan(build_plan())
        hh = LegacyHousehold.objects.create()
        HouseholdMember.objects.create(
            household=hh,
            user_id=self.loner.user_id,
            role="primary",
            link_source="manual",
        )
        plan = build_plan()
        self.assertEqual(plan.counts["anomaly_linked_since_backfill"], 1)
        self.assertEqual(plan.households, [])

    def test_default_broker_company_fills_unowned_files(self):
        apply_plan(build_plan(default_company_name="OM Mortgage LLC"))
        self.assertFalse(
            Opportunity.objects.filter(broker_company__isnull=True).exists()
        )

    def test_reported_slots(self):
        self.assertEqual(reported_slots({"mortgage_overall_balance": 0}), [])
        self.assertEqual(
            reported_slots({"mortgage_monthly_payment": 10, "heloc_payment": 5}),
            [Lien.LegacySlot.FIRST_MORTGAGE, Lien.LegacySlot.CREDIT_LINE],
        )


class BackfillCommandTests(TestCase):
    databases = {"default", "for_auth"}

    def test_dry_run_by_default(self):
        make_client(mortgage_overall_balance=100000)
        out = StringIO()
        call_command("backfill_pipeline_graph", stdout=out)
        self.assertIn("Dry run", out.getvalue())
        self.assertIn("create_persons", out.getvalue())
        self.assertEqual(set(graph_counts().values()), {0})

    def test_apply(self):
        make_client(mortgage_overall_balance=100000)
        out = StringIO()
        call_command("backfill_pipeline_graph", "--apply", stdout=out)
        self.assertIn("Applied. 1 opportunities created.", out.getvalue())
        self.assertEqual(Opportunity.objects.count(), 1)

    def test_output_names_no_client(self):
        client = make_client(mortgage_overall_balance=123456)
        out = StringIO()
        call_command("backfill_pipeline_graph", stdout=out)
        text = out.getvalue()
        for value in (client.last_name, client.email, "123456", "123,456"):
            self.assertNotIn(value, text)
