"""BR-11 (EXSTNGIMPL-527): fair-lending guard on campaign geography.

Uses the 20-county fixture in sales_app/tests/fixtures/acs_county_fixture.csv
(illustrative values, not ACS figures). In it Harris, Dallas, Bexar, Travis,
Tarrant and Fort Bend (TX) are majority-minority; Collin, Denton,
Williamson and Montgomery are not.
"""

import datetime
import inspect
import json
import os
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from sales_app.models import (
    BrokerCompany,
    BrokerRep,
    Campaign,
    CampaignScore,
    ClosedLoan,
    PlatformRole,
)
from sales_app.routing import scoring
from sales_app.routing.fair_lending import (
    RoutingBlocked,
    assert_routable,
    check_campaign,
    load_county_demographics,
    record_business_reason,
)
from sales_app.routing.profiles import recompute_profiles

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "acs_county_fixture.csv")
AS_OF = date(2026, 10, 1)
DEMOGRAPHIC_WORDS = (
    "white",
    "minority",
    "race",
    "racial",
    "ethnic",
    "hispanic",
    "population",
    "demograph",
    "census",
)


def make_user(username, role=None, company=None):
    user = get_user_model().objects.create_user(username=username, password="x")
    if role:
        PlatformRole.objects.create(
            user_id=user.pk, username=username, role=role, broker_company=company
        )
    return user


@override_settings(ROUTING_ACS_COUNTY_CSV=FIXTURE)
class GuardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        cls.other = BrokerCompany.objects.create(name="Other Brokerage")
        cls.rep = BrokerRep.objects.create(
            user_id=5001,
            username="lo1",
            nmls_id="1",
            licensed_states=["TX"],
            broker_company=cls.om,
        )
        for county, n in (("Harris", 4), ("Collin", 3), ("Montgomery", 2)):
            for i in range(n):
                ClosedLoan.objects.create(
                    broker_company=cls.om,
                    broker_rep=cls.rep,
                    rep_nmls_id="1",
                    product="fha_cash_out",
                    amount=Decimal("300000"),
                    state="TX",
                    county=county,
                    funded_on=AS_OF - timedelta(days=30 + i),
                    outcome="funded",
                )
        cls.jason = make_user("jason", PlatformRole.BROKER_OWNER, cls.om)
        cls.admin = make_user("salvador", PlatformRole.ADMIN)
        cls.george = make_user("george", PlatformRole.AE)
        cls.lo_user = make_user("lo_user", PlatformRole.REP)
        cls.other_owner = make_user("other_owner", PlatformRole.BROKER_OWNER, cls.other)

    def campaign(self, **fields):
        return Campaign.objects.create(
            name="FHA",
            broker_company=self.om,
            product="fha_cash_out",
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2027, 1, 31),
            **fields,
        )

    def test_reference_table_loads_with_vintage_and_source(self):
        ref = load_county_demographics()
        self.assertIn("TEST FIXTURE", ref["meta"]["vintage"])
        self.assertIn("source", ref["meta"])
        self.assertEqual(sum(len(c) for c in ref["counties"].values()), 20)
        self.assertEqual(
            ref["counties"]["TX"]["Harris"]["nh_white_share"], Decimal("0.2700")
        )

    def test_campaign_skipping_majority_minority_county_with_production_is_flagged(
        self,
    ):
        campaign = self.campaign(counties=["TX:Collin", "TX:Montgomery"])
        findings = check_campaign(campaign, as_of=AS_OF)
        self.assertTrue(campaign.fair_lending_flagged)
        self.assertEqual(
            [(f["state"], f["county"]) for f in findings], [("TX", "Harris")]
        )
        self.assertEqual(findings[0]["closings_24m"], 4)

    def test_whole_state_campaign_is_not_flagged(self):
        campaign = self.campaign(states=["TX"])
        self.assertEqual(check_campaign(campaign, as_of=AS_OF), [])
        self.assertFalse(campaign.fair_lending_flagged)
        assert_routable(campaign)

    def test_left_out_majority_minority_county_without_production_is_not_flagged(self):
        campaign = self.campaign(counties=["TX:Harris", "TX:Collin"])
        self.assertEqual(check_campaign(campaign, as_of=AS_OF), [])

    def test_routing_is_blocked_until_a_reason_is_logged(self):
        campaign = self.campaign(counties=["TX:Collin"])
        check_campaign(campaign, as_of=AS_OF)
        with self.assertRaises(RoutingBlocked):
            assert_routable(campaign)
        with self.assertRaises(ValueError):
            record_business_reason(campaign, self.jason, "   ")
        for user in (self.george, self.lo_user, self.other_owner):
            with self.assertRaises(PermissionError):
                record_business_reason(campaign, user, "Collin pilot only")
        record_business_reason(
            campaign, self.jason, "Branch opening in Collin; Harris next month"
        )
        campaign.refresh_from_db()
        self.assertEqual(campaign.fair_lending_approved_by_username, "jason")
        self.assertIsNotNone(campaign.fair_lending_approved_at)
        assert_routable(campaign)

    def test_admin_can_sign_off(self):
        campaign = self.campaign(counties=["TX:Collin"])
        check_campaign(campaign, as_of=AS_OF)
        record_business_reason(campaign, self.admin, "Counsel-approved test")
        assert_routable(campaign)

    def test_superuser_without_an_admin_role_cannot_sign_off(self):
        """The PlatformRole decides, not is_superuser (Salvador, 2026-10-23)."""
        root = get_user_model().objects.create_superuser(
            username="root", password="x", email="root@example.com"
        )
        campaign = self.campaign(counties=["TX:Collin"])
        check_campaign(campaign, as_of=AS_OF)
        with self.assertRaises(PermissionError):
            record_business_reason(campaign, root, "No role")
        PlatformRole.objects.create(
            user_id=root.pk, username="root", role=PlatformRole.ADMIN
        )
        record_business_reason(campaign, root, "Admin role")
        assert_routable(campaign)

    def test_changed_targeting_clears_an_earlier_sign_off(self):
        campaign = self.campaign(counties=["TX:Collin", "TX:Harris", "TX:Montgomery"])
        self.assertEqual(check_campaign(campaign, as_of=AS_OF), [])
        campaign.counties = ["TX:Collin"]
        check_campaign(campaign, as_of=AS_OF)
        record_business_reason(campaign, self.jason, "Reason one")
        # A new county list with the same finding (Harris left out) keeps the sign-off.
        campaign.counties = ["TX:Montgomery"]
        check_campaign(campaign, as_of=AS_OF)
        self.assertEqual(campaign.fair_lending_reason, "Reason one")
        ClosedLoan.objects.create(
            broker_company=self.om,
            broker_rep=self.rep,
            rep_nmls_id="1",
            product="fha_cash_out",
            amount=Decimal("1"),
            state="TX",
            county="Dallas",
            funded_on=AS_OF - timedelta(days=5),
            outcome="funded",
        )
        check_campaign(campaign, as_of=AS_OF)  # Dallas now also left out: new findings
        self.assertEqual(campaign.fair_lending_reason, "")
        with self.assertRaises(RoutingBlocked):
            assert_routable(campaign)

    @override_settings(ROUTING_ACS_COUNTY_CSV="/nonexistent/acs.csv")
    def test_without_reference_data_county_campaigns_need_sign_off(self):
        campaign = self.campaign(counties=["TX:Collin"])
        findings = check_campaign(campaign, as_of=AS_OF)
        self.assertIn("reference data not loaded", findings[0]["issue"])
        with self.assertRaises(RoutingBlocked):
            assert_routable(campaign)
        state_wide = self.campaign(states=["TX"])
        self.assertEqual(check_campaign(state_wide, as_of=AS_OF), [])


class DemographicsNeverReachScoringTests(TestCase):
    """Fails if protected-class or proxy data ever feeds the fit score."""

    def test_scoring_does_not_import_or_name_demographic_data(self):
        source = inspect.getsource(scoring).lower()
        self.assertNotIn("fair_lending", source)
        for word in ("nh_white", "minority", "census", "acs_county", "demograph"):
            self.assertNotIn(word, source.replace("no demographic", ""), word)

    def test_scoring_never_loads_the_reference_table_and_stores_no_demographic_field(
        self,
    ):
        om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        rep = BrokerRep.objects.create(
            user_id=5100,
            username="lo",
            nmls_id="9",
            licensed_states=["TX"],
            broker_company=om,
        )
        for i in range(6):
            ClosedLoan.objects.create(
                broker_company=om,
                broker_rep=rep,
                rep_nmls_id="9",
                product="fha_cash_out",
                amount=Decimal("300000"),
                state="TX",
                county="Harris",
                submitted_on=AS_OF - timedelta(days=60 + 10 * i),
                funded_on=AS_OF - timedelta(days=30 + 10 * i),
                outcome="funded",
            )
        recompute_profiles(om, as_of=AS_OF)
        campaign = Campaign.objects.create(
            name="x",
            broker_company=om,
            product="fha_cash_out",
            counties=["TX:Harris"],
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2027, 1, 31),
        )
        with patch(
            "sales_app.routing.fair_lending.load_county_demographics",
            side_effect=AssertionError("scoring read demographic data"),
        ):
            scoring.score_campaign(campaign)
            ranking = scoring.rank(campaign)
        stored = CampaignScore.objects.get(campaign=campaign)
        keys = " ".join(list(stored.facts) + list(stored.dimensions)).lower()
        for word in DEMOGRAPHIC_WORDS:
            self.assertNotIn(word, keys, word)
        for name in [f.name for f in ClosedLoan._meta.get_fields()] + [
            f.name for f in BrokerRep._meta.get_fields()
        ]:
            for word in DEMOGRAPHIC_WORDS:
                self.assertNotIn(word, name.lower(), name)
        self.assertEqual(len(ranking.ranked), 1)


class BuildCsvTests(TestCase):
    def test_builds_reference_csv_from_census_json(self):
        data = [
            ["NAME", "B03002_001E", "B03002_003E", "state", "county"],
            ["Harris County, Texas", "4800000", "1296000", "48", "201"],
            ["Orleans Parish, Louisiana", "380000", "114000", "22", "071"],
            ["Nowhere County, Atlantis", "10", "5", "99", "001"],
        ]
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "acs.json")
        with open(src, "w") as fh:
            json.dump(data, fh)
        out = StringIO()
        call_command(
            "build_acs_county_csv",
            src,
            "--vintage",
            "2099",
            "--source-url",
            "https://api.census.gov/data/2099/acs/acs5?get=NAME,B03002_001E,B03002_003E&for=county:*",
            "--output-dir",
            tmp,
            stdout=out,
        )
        self.assertIn("Wrote 2 counties", out.getvalue())
        ref = load_county_demographics(
            os.path.join(tmp, "acs_county_demographics_2099.csv")
        )
        self.assertEqual(ref["meta"]["vintage"], "ACS 5-year 2099")
        self.assertEqual(
            ref["counties"]["TX"]["Harris"]["nh_white_share"], Decimal("0.2700")
        )
        self.assertEqual(ref["counties"]["LA"]["Orleans"]["population"], 380000)

    def test_refuses_a_source_url_with_a_key(self):
        with self.assertRaises(CommandError):
            call_command(
                "build_acs_county_csv",
                "x.json",
                "--vintage",
                "2023",
                "--source-url",
                "https://api.census.gov/data/2023/acs/acs5?key=SECRET",
            )
