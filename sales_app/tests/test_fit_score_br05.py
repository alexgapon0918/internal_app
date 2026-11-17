"""BR-5 (EXSTNGIMPL-521): fit score, top-three reasons, building tier, export.

Fixture (FHA cash-out push in TX, as of 2026-10-01):
- Ava: TX only, 8 FHA + 8 VA cash-outs, all in TX (specialty 50%, geo 100%), DTC.
- Ben: TX and FL, 6 FHA cash-outs, 3 in TX and 3 in FL (specialty 100%, geo 50%).
- Cal: TX, 2 FHA cash-outs: building.
- Dee: GA only: not licensed in TX, so never ranked.
"""

import csv
import datetime
import io
import os
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase

from sales_app.models import (
    BrokerCompany,
    BrokerRep,
    Campaign,
    CampaignScore,
    ClosedLoan,
)
from sales_app.routing.profiles import recompute_profiles
from sales_app.routing.scoring import (
    DEFAULT_WEIGHTS,
    WeightError,
    normalize_weights,
    rank,
    score_campaign,
)

AS_OF = date(2026, 10, 1)


class FitScoreFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")

        def rep(n, name, states, channel="unclear"):
            return BrokerRep.objects.create(
                user_id=2000 + n,
                username=name.lower(),
                full_name=name,
                nmls_id=str(n),
                licensed_states=states,
                channel_type=channel,
                broker_company=cls.om,
            )

        cls.ava = rep(1, "Ava", ["TX"], "dtc")
        cls.ben = rep(2, "Ben", ["FL", "TX"], "relationship")
        cls.cal = rep(3, "Cal", ["TX"])
        cls.dee = rep(4, "Dee", ["GA"])

        def loans(r, product, n, state, start_days=20):
            for i in range(n):
                funded = AS_OF - timedelta(days=start_days + 15 * i)
                ClosedLoan.objects.create(
                    broker_company=cls.om,
                    broker_rep=r,
                    rep_nmls_id=r.nmls_id,
                    product=product,
                    amount=Decimal("300000"),
                    state=state,
                    county="Harris" if state == "TX" else "Orange",
                    submitted_on=funded - timedelta(days=30),
                    funded_on=funded,
                    outcome="funded",
                )

        loans(cls.ava, "fha_cash_out", 8, "TX")
        loans(cls.ava, "va_cash_out", 8, "TX")
        loans(cls.ben, "fha_cash_out", 3, "TX")
        loans(cls.ben, "fha_cash_out", 3, "FL", start_days=25)
        loans(cls.cal, "fha_cash_out", 2, "TX")
        loans(cls.dee, "fha_cash_out", 9, "GA")
        recompute_profiles(cls.om, as_of=AS_OF)
        cls.campaign = Campaign.objects.create(
            name="FHA cash-out TX",
            broker_company=cls.om,
            product="fha_cash_out",
            states=["TX"],
            start_date=datetime.date(2026, 11, 1),
            end_date=datetime.date(2027, 1, 31),
        )

    def names(self, ranking):
        return [r.name for r in ranking.ranked]


class RankingTests(FitScoreFixture):
    def test_unlicensed_lo_never_appears_in_the_ranked_list(self):
        ranking = rank(self.campaign)
        self.assertNotIn("Dee", self.names(ranking))
        self.assertEqual(
            ranking.excluded,
            [
                {
                    "rep_id": self.dee.pk,
                    "name": "Dee",
                    "nmls_id": "4",
                    "reason": "not licensed in TX",
                }
            ],
        )

    def test_building_lo_is_listed_after_ranked_los(self):
        # Even with all weight on a dimension Cal does well on.
        for weights in (None, {k: 0 for k in DEFAULT_WEIGHTS} | {"geography": 1}):
            ranking = rank(self.campaign, weights)
            self.assertEqual(self.names(ranking)[-1], "Cal")
            cal = ranking.ranked[-1]
            self.assertTrue(cal.building)
            self.assertIsNone(cal.rank)
            self.assertEqual([r.rank for r in ranking.ranked[:-1]], [1, 2])

    def test_ranking_is_deterministic(self):
        first = rank(self.campaign)
        score_campaign(self.campaign)
        second = rank(self.campaign)
        self.assertEqual(first, second)

    def test_moving_a_weight_reranks_without_recomputing_inputs(self):
        rank(self.campaign)  # scores stored once
        only = {k: 0 for k in DEFAULT_WEIGHTS}
        with patch("sales_app.routing.scoring.score_campaign") as rescore, patch(
            "sales_app.routing.scoring._facts"
        ) as refacts:
            by_specialty = rank(self.campaign, only | {"specialty": 1})
            by_geography = rank(self.campaign, only | {"geography": 1})
        rescore.assert_not_called()
        refacts.assert_not_called()
        self.assertEqual(self.names(by_specialty)[:2], ["Ben", "Ava"])
        self.assertEqual(self.names(by_geography)[:2], ["Ava", "Ben"])

    def test_every_row_has_three_reasons_from_its_own_numbers(self):
        ranking = rank(self.campaign)
        for row in ranking.ranked:
            self.assertEqual(len(row.reasons), 3, row)
        ava = next(r for r in ranking.ranked if r.name == "Ava")
        ben = next(r for r in ranking.ranked if r.name == "Ben")
        self.assertIn("8 FHA cash-outs in 12 months", ava.reasons)
        self.assertIn("100% of closings in TX", ava.reasons)
        self.assertIn("6 FHA cash-outs in 12 months", ben.reasons)
        geo = rank(self.campaign, {"geography": 100})
        ben = next(r for r in geo.ranked if r.name == "Ben")
        self.assertEqual(ben.reasons[0], "50% of closings in TX")

    def test_uninformative_reasons_only_fill_empty_slots(self):
        by_channel = rank(
            self.campaign, {k: 0 for k in DEFAULT_WEIGHTS} | {"channel_fit": 1}
        )
        self.assertEqual(by_channel.ranked[0].name, "Ava")
        self.assertEqual(
            by_channel.ranked[0].reasons[0],
            "Direct-to-consumer loan officer, refinance push",
        )
        for row in by_channel.ranked:  # zero-weight dimensions still fill the slots
            self.assertEqual(len(row.reasons), 3)
        # Cal's channel is unclear: never a reason while other dimensions remain.
        cal = rank(self.campaign).ranked[-1]
        self.assertEqual(len(cal.reasons), 3)
        self.assertNotIn("channel type not classified yet", cal.reasons)

    def test_campaign_weights_are_the_default(self):
        self.campaign.weights = {k: 0 for k in DEFAULT_WEIGHTS} | {"specialty": 1}
        self.campaign.save()
        self.assertEqual(self.names(rank(self.campaign))[0], "Ben")

    def test_scores_are_stored_per_lo(self):
        score_campaign(self.campaign)
        self.assertEqual(
            set(
                CampaignScore.objects.filter(campaign=self.campaign).values_list(
                    "broker_rep__full_name", flat=True
                )
            ),
            {"Ava", "Ben", "Cal"},
        )


class WeightTests(TestCase):
    def test_defaults(self):
        self.assertEqual(
            normalize_weights(),
            {
                "track_record": 30,
                "specialty": 15,
                "geography": 20,
                "execution": 15,
                "channel_fit": 10,
                "momentum": 10,
            },
        )

    def test_bad_weights_are_refused(self):
        for bad in (
            {"charm": 5},
            {"specialty": -1},
            {"specialty": "lots"},
            {k: 0 for k in DEFAULT_WEIGHTS},
        ):
            with self.assertRaises(WeightError):
                normalize_weights(bad)


class ExportTests(FitScoreFixture):
    def test_export_ranking_writes_ranked_building_and_excluded_rows(self):
        fd, path = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        self.addCleanup(os.remove, path)
        out = StringIO()
        call_command(
            "export_ranking", str(self.campaign.pk), "--output", path, stdout=out
        )
        with open(path, newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(
            [r["loan_officer"] for r in rows], ["Ava", "Ben", "Cal", "Dee"]
        )
        self.assertEqual(
            [r["status"] for r in rows], ["ranked", "ranked", "building", "excluded"]
        )
        self.assertEqual(rows[0]["rank"], "1")
        self.assertTrue(rows[0]["reason_1"])
        self.assertEqual(rows[3]["reason_1"], "not licensed in TX")
        self.assertIn("4 rows", out.getvalue())

    def test_export_to_stdout_with_weights(self):
        out = StringIO()
        call_command(
            "export_ranking",
            str(self.campaign.pk),
            "--weights",
            "specialty=1,track_record=0,geography=0,execution=0,channel_fit=0,momentum=0",
            stdout=out,
        )
        rows = list(csv.DictReader(io.StringIO(out.getvalue())))
        self.assertEqual(rows[0]["loan_officer"], "Ben")
