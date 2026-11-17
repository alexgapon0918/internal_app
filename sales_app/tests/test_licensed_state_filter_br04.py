"""BR-4 (EXSTNGIMPL-519): licensed-state hard filter on every ranking."""

import datetime

from django.test import TestCase

from sales_app.models import BrokerCompany, BrokerRep, Campaign
from sales_app.routing.licensing import (
    campaign_candidates,
    split_companies_by_license,
    split_reps_by_license,
    target_states,
)


class LicensingFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        cls.other = BrokerCompany.objects.create(name="Other Brokerage")

        def rep(n, states, company=None, active=True):
            return BrokerRep.objects.create(
                user_id=1000 + n,
                username=f"lo{n}",
                full_name=f"LO {n}",
                nmls_id=str(n),
                licensed_states=states,
                broker_company=company or cls.om,
                active=active,
            )

        cls.both = rep(1, ["FL", "TX"])
        cls.tx_only = rep(2, ["TX"])
        cls.ga_only = rep(3, ["GA"])
        cls.gone = rep(4, ["FL", "TX"], active=False)
        cls.elsewhere = rep(5, ["FL", "TX"], company=cls.other)

    def campaign(self, **fields):
        fields.setdefault("broker_company", self.om)
        return Campaign.objects.create(
            name="FHA push",
            product="fha_cash_out",
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2027, 1, 31),
            **fields,
        )

    def test_target_states_include_county_states(self):
        campaign = self.campaign(states=["tx"], counties=["FL:Orange", "TX:Harris"])
        self.assertEqual(target_states(campaign), ["FL", "TX"])

    def test_unlicensed_lo_never_reaches_the_eligible_list(self):
        eligible, excluded = campaign_candidates(self.campaign(states=["TX", "FL"]))
        self.assertEqual(eligible, [self.both])
        reasons = {e.unit: e.reason for e in excluded}
        self.assertEqual(reasons[self.tx_only], "not licensed in FL")
        self.assertEqual(reasons[self.ga_only], "not licensed in FL, TX")
        self.assertEqual(reasons[self.gone], "inactive")
        self.assertNotIn(
            self.elsewhere, reasons
        )  # another company's LO isn't a candidate

    def test_excluded_entry_carries_the_missing_states(self):
        _eligible, excluded = split_reps_by_license([self.tx_only], ["FL", "TX"])
        self.assertEqual(excluded[0].missing_states, ("FL",))

    def test_campaign_without_geography_keeps_every_active_lo(self):
        eligible, excluded = campaign_candidates(self.campaign())
        self.assertEqual(set(eligible), {self.both, self.tx_only, self.ga_only})
        self.assertEqual([e.unit for e in excluded], [self.gone])

    def test_company_ranking_excludes_unverified_companies(self):
        eligible, excluded = split_companies_by_license([self.om, self.other], ["TX"])
        self.assertEqual(eligible, [])
        self.assertEqual(
            {e.reason for e in excluded}, {"licensing not verified (NMLS)"}
        )

    def test_company_campaign_uses_the_company_path(self):
        campaign = self.campaign(
            ranking_unit=Campaign.RANK_BROKER_COMPANY,
            broker_company=None,
            states=["TX"],
        )
        eligible, excluded = campaign_candidates(campaign)
        self.assertEqual(eligible, [])
        self.assertEqual({e.unit for e in excluded}, {self.om, self.other})
