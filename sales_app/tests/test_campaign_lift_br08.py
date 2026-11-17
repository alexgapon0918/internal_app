"""BR-8 (EXSTNGIMPL-524): baseline vs holdout measurement and the lift report.

Hand-calculated fixture: an FHA cash-out TX campaign from 2026-11-01 to
2027-01-29 (90 days), reported as of its end date.
- Ava: prior 90 days 3 x $300k; during 6 x $250k (plus one FL and one VA
  funding that don't count). Per 30 days: 1.00 -> 2.00 units (+1.00,
  +100.0%), $300,000.00 -> $500,000.00 (+$200,000.00, +66.7%).
- Ben: prior none; during 3 x $200k: 1.00 unit, $200,000.00 per 30 days;
  no % lift (nothing before).
- Total: 3 -> 9 units and $900k -> $2.1M: per 30 days 1.00 -> 3.00 units
  (+2.00, +200.0%), $300,000.00 -> $700,000.00 (+$400,000.00, +133.3%).
"""

import datetime
from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase

from sales_app.models import (
    BrokerCompany,
    BrokerRep,
    Campaign,
    CampaignTarget,
    ClosedLoan,
)
from sales_app.routing.lift import (
    draw_holdout,
    holdout_sample,
    lift_report,
    measurement_mode,
)

START, END = date(2026, 11, 1), date(2027, 1, 29)


class LiftFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        cls.n = 0

    @classmethod
    def rep(cls, name, states=("TX",)):
        cls.n += 1
        return BrokerRep.objects.create(
            user_id=4000 + cls.n,
            username=name.lower(),
            full_name=name,
            nmls_id=str(cls.n),
            licensed_states=list(states),
            broker_company=cls.om,
        )

    def fund(self, rep, when, amount, state="TX", product="fha_cash_out"):
        ClosedLoan.objects.create(
            broker_company=self.om,
            broker_rep=rep,
            rep_nmls_id=rep.nmls_id,
            product=product,
            amount=Decimal(amount),
            state=state,
            funded_on=when,
            outcome="funded",
        )

    def campaign(self, **fields):
        return Campaign.objects.create(
            name="FHA TX",
            broker_company=self.om,
            product="fha_cash_out",
            states=["TX"],
            start_date=START,
            end_date=END,
            **fields,
        )


class ModeTests(LiftFixture):
    def test_mode_switches_at_ten_eligible(self):
        self.assertEqual(measurement_mode(9), "baseline")
        self.assertEqual(measurement_mode(10), "holdout")

    def test_nine_eligible_los_use_baseline_and_hold_nobody_out(self):
        for i in range(9):
            self.rep(f"LO{i}")
        self.rep("Florida only", states=("FL",))  # not eligible: doesn't count
        campaign = self.campaign()
        self.assertEqual(draw_holdout(campaign), [])
        campaign.refresh_from_db()
        self.assertEqual(campaign.measurement_mode, "baseline")
        self.assertIsNone(campaign.holdout_seed)

    def test_ten_eligible_los_hold_out_twenty_percent_reproducibly(self):
        reps = [self.rep(f"LO{i}") for i in range(10)]
        campaign = self.campaign()
        held = draw_holdout(campaign)
        campaign.refresh_from_db()
        self.assertEqual(campaign.measurement_mode, "holdout")
        self.assertEqual(len(held), 2)
        self.assertEqual(
            set(held),
            set(
                CampaignTarget.objects.filter(
                    campaign=campaign, group=CampaignTarget.HOLDOUT
                ).values_list("broker_rep_id", flat=True)
            ),
        )
        # Reproducible from the stored seed alone.
        self.assertEqual(
            holdout_sample([r.pk for r in reps], campaign.holdout_seed), held
        )
        # A second call keeps the first draw.
        self.assertEqual(draw_holdout(campaign, seed=12345), held)

    def test_same_seed_same_draw(self):
        ids = list(range(1, 21))
        self.assertEqual(holdout_sample(ids, 7), holdout_sample(list(reversed(ids)), 7))
        self.assertEqual(len(holdout_sample(ids, 7)), 4)


class BaselineReportTests(LiftFixture):
    def test_lift_matches_hand_calculation(self):
        ava, ben = self.rep("Ava", ("FL", "TX")), self.rep("Ben")
        for i in range(3):
            self.fund(ava, START - timedelta(days=10 + 20 * i), "300000")
        for i in range(6):
            self.fund(ava, START + timedelta(days=5 + 10 * i), "250000")
        self.fund(ava, START + timedelta(days=3), "999000", state="FL")
        self.fund(ava, START + timedelta(days=4), "999000", product="va_cash_out")
        self.fund(
            ava, START - timedelta(days=120), "999000"
        )  # before the 90-day window
        for i in range(3):
            self.fund(ben, START + timedelta(days=7 + 10 * i), "200000")
        campaign = self.campaign(measurement_mode="baseline")
        for rep in (ava, ben):
            CampaignTarget.objects.create(campaign=campaign, broker_rep=rep)

        report = lift_report(campaign, as_of=END)
        self.assertEqual(report["mode"], "baseline")
        self.assertIn("prior 90 days", report["method"])
        self.assertEqual(report["window"]["days"], 90)
        rows = {r["rep_id"]: r for r in report["per_lo"]}
        a = rows[ava.pk]
        self.assertEqual(a["during"], {"units": "2.00", "volume": "500000.00"})
        self.assertEqual(a["compare"], {"units": "1.00", "volume": "300000.00"})
        self.assertEqual(
            a["lift"],
            {
                "units": "1.00",
                "units_pct": "100.0",
                "volume": "200000.00",
                "volume_pct": "66.7",
            },
        )
        b = rows[ben.pk]
        self.assertEqual(b["during"], {"units": "1.00", "volume": "200000.00"})
        self.assertIsNone(b["lift"]["units_pct"])
        total = report["total"]
        self.assertEqual(total["during"], {"units": "3.00", "volume": "700000.00"})
        self.assertEqual(total["compare"], {"units": "1.00", "volume": "300000.00"})
        self.assertEqual(
            total["lift"],
            {
                "units": "2.00",
                "units_pct": "200.0",
                "volume": "400000.00",
                "volume_pct": "133.3",
            },
        )


class HoldoutReportTests(LiftFixture):
    def test_targeted_vs_holdout_per_lo(self):
        t1, t2, h1, h2 = (self.rep(n) for n in ("T1", "T2", "H1", "H2"))
        for i in range(3):
            self.fund(t1, START + timedelta(days=i), "300000")
        self.fund(t2, START + timedelta(days=1), "300000")
        self.fund(h1, START + timedelta(days=2), "300000")
        campaign = self.campaign(measurement_mode="holdout", holdout_seed=42)
        for rep in (t1, t2):
            CampaignTarget.objects.create(campaign=campaign, broker_rep=rep)
        for rep in (h1, h2):
            CampaignTarget.objects.create(
                campaign=campaign, broker_rep=rep, group=CampaignTarget.HOLDOUT
            )
        report = lift_report(campaign, as_of=END)
        self.assertEqual(report["mode"], "holdout")
        self.assertIn("seed 42", report["method"])
        # Targeted: 4 units / 2 LOs = 2 per LO over 90 days = 0.67 per 30.
        # Holdout: 1 unit / 2 LOs = 0.5 per LO = 0.17 per 30.
        self.assertEqual(report["total"]["during"]["units"], "0.67")
        self.assertEqual(report["total"]["compare"]["units"], "0.17")
        self.assertEqual(report["total"]["lift"]["units"], "0.50")
        self.assertEqual(report["total"]["during"]["volume"], "200000.00")
        self.assertEqual(report["total"]["compare"]["volume"], "50000.00")

    def test_report_mid_campaign_uses_days_so_far(self):
        ava = self.rep("Ava")
        self.fund(ava, START + timedelta(days=2), "300000")
        campaign = self.campaign(measurement_mode="baseline")
        CampaignTarget.objects.create(campaign=campaign, broker_rep=ava)
        report = lift_report(campaign, as_of=START + timedelta(days=29))
        self.assertEqual(report["window"]["days"], 30)
        self.assertEqual(report["total"]["during"]["units"], "1.00")


class CampaignDefaultsTests(TestCase):
    def test_new_campaign_has_no_mode_until_drawn(self):
        campaign = Campaign(
            name="x",
            product="va_cash_out",
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2026, 12, 1),
        )
        self.assertEqual(campaign.measurement_mode, "")
        self.assertIsNone(campaign.holdout_seed)
