"""BR-12 (EXSTNGIMPL-528): "rank wrong" marks, weight review, admin-applied weights.

Fixture: an FHA cash-out TX campaign that ran 2026-06-01 to 2026-08-31.
Six OM LOs had 12, 10, 8, 6, 5 and 5 FHA cash-outs in the year before it
and funded 6, 5, 4, 3, 1 and 0 during it, so track record tracks fundings.
"""

from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from sales_app.models import (
    BrokerCompany,
    BrokerRep,
    Campaign,
    CampaignTarget,
    ClosedLoan,
    PlatformRole,
    RankFeedback,
    RoutingWeightChange,
)
from sales_app.routing.feedback import (
    apply_weights,
    attributed_dimension,
    record_mark,
    weight_review,
)
from sales_app.routing.profiles import recompute_profiles
from sales_app.routing.scoring import DEFAULT_WEIGHTS, normalize_weights, rank

START, END = date(2026, 6, 1), date(2026, 8, 31)


def make_user(username, role=None, company=None):
    user = get_user_model().objects.create_user(username=username, password="x")
    if role:
        PlatformRole.objects.create(
            user_id=user.pk, username=username, role=role, broker_company=company
        )
    return user


class FeedbackFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        cls.reps = []
        for i, (history, during) in enumerate(
            zip((12, 10, 8, 6, 5, 5), (6, 5, 4, 3, 1, 0))
        ):
            rep = BrokerRep.objects.create(
                user_id=6000 + i,
                username=f"lo{i}",
                full_name=f"LO {i}",
                nmls_id=str(600 + i),
                licensed_states=["TX"],
                broker_company=cls.om,
            )
            cls.reps.append(rep)
            for n in range(history):
                cls.fund(rep, START - timedelta(days=20 + 25 * n))
            for n in range(during):
                cls.fund(rep, START + timedelta(days=5 + 12 * n))
        recompute_profiles(cls.om, as_of=START)
        cls.campaign = Campaign.objects.create(
            name="FHA TX summer",
            broker_company=cls.om,
            product="fha_cash_out",
            states=["TX"],
            start_date=START,
            end_date=END,
        )
        for rep in cls.reps:
            CampaignTarget.objects.create(campaign=cls.campaign, broker_rep=rep)
        cls.jason = make_user("jason", PlatformRole.BROKER_OWNER, cls.om)
        cls.george = make_user("george", PlatformRole.AE)
        cls.admin = make_user("salvador", PlatformRole.ADMIN)
        cls.lo_user = make_user("lo_user", PlatformRole.REP)

    @classmethod
    def fund(cls, rep, when):
        ClosedLoan.objects.create(
            broker_company=cls.om,
            broker_rep=rep,
            rep_nmls_id=rep.nmls_id,
            product="fha_cash_out",
            amount=Decimal("300000"),
            state="TX",
            county="Harris",
            submitted_on=when - timedelta(days=30),
            funded_on=when,
            outcome="funded",
        )


class MarkTests(FeedbackFixture):
    def test_a_mark_requires_a_reason(self):
        for reason in ("", None, "vibes"):
            with self.assertRaises(ValueError):
                record_mark(self.campaign, self.reps[0].pk, self.jason, reason)
        with self.assertRaises(ValueError):
            record_mark(self.campaign, self.reps[0].pk, self.jason, "other", "  ")
        self.assertFalse(RankFeedback.objects.exists())

    def test_loan_officers_cannot_mark(self):
        with self.assertRaises(PermissionError):
            record_mark(self.campaign, self.reps[0].pk, self.lo_user, "weaker")

    def test_mark_snapshots_the_row(self):
        mark = record_mark(
            self.campaign, self.reps[0].pk, self.george, "weaker", "Slow lately"
        )
        self.assertEqual(mark.rank_at_mark, 1)
        self.assertIsNotNone(mark.fit_score_at_mark)
        self.assertIn("track_record", mark.dimensions_at_mark)
        self.assertEqual(mark.weights_at_mark, normalize_weights(None))
        self.assertEqual((mark.actor_username, mark.kind), ("george", "rank_wrong"))

    def test_overrides_are_captured_the_same_way(self):
        mark = record_mark(
            self.campaign,
            self.reps[5].pk,
            self.jason,
            "stronger",
            "Moving LO 5 up",
            kind=RankFeedback.OVERRIDE,
        )
        self.assertEqual(mark.kind, "override")

    def test_attribution_rules(self):
        capacity = RankFeedback(reason="capacity")
        licensing = RankFeedback(reason="licensing")
        weaker = RankFeedback(
            reason="weaker",
            dimensions_at_mark={
                "track_record": 90,
                "specialty": 100,
                "geography": None,
            },
            weights_at_mark={"track_record": 30, "specialty": 15, "geography": 20},
        )
        stronger = RankFeedback(
            reason="stronger",
            dimensions_at_mark={"track_record": 20, "specialty": 100},
            weights_at_mark={"track_record": 30, "specialty": 15},
        )
        self.assertEqual(attributed_dimension(capacity), "momentum")
        self.assertEqual(attributed_dimension(licensing), "geography")
        self.assertEqual(attributed_dimension(weaker), "track_record")
        self.assertEqual(attributed_dimension(stronger), "track_record")
        self.assertIsNone(attributed_dimension(RankFeedback(reason="other")))


class ReviewTests(FeedbackFixture):
    def test_report_runs_on_fixture_data_with_evidence_for_each_suggestion(self):
        for _ in range(3):
            record_mark(self.campaign, self.reps[5].pk, self.jason, "stronger", "")
        report = weight_review(date(2026, 4, 1), date(2026, 6, 30))
        self.assertEqual(report["campaigns"], 1)
        self.assertEqual(report["marks"], 3)
        self.assertEqual(sum(d["los"] for d in report["deciles"].values()), 6)
        self.assertEqual(sum(d["fundings"] for d in report["deciles"].values()), 19)
        self.assertEqual(report["deciles"][1]["fundings"], 6)  # rank 1 funded most
        self.assertTrue(report["suggestions"])
        for s in report["suggestions"]:
            self.assertTrue(s["evidence"], s)
            self.assertEqual(s["suggested"], s["current"] + s["change"])
        track = next(
            s for s in report["suggestions"] if s["dimension"] == "track_record"
        )
        self.assertGreater(track["change"], 0)
        self.assertIn("correlation", track["evidence"])
        self.assertTrue(
            any("ranked too low" in s["evidence"] for s in report["suggestions"])
        )

    def test_the_report_changes_no_weight(self):
        weight_review(date(2026, 4, 1), date(2026, 6, 30))
        self.assertFalse(RoutingWeightChange.objects.exists())
        self.assertEqual(normalize_weights(None), DEFAULT_WEIGHTS)

    def test_command_prints_the_report(self):
        out = StringIO()
        call_command(
            "weight_review", "--start", "2026-04-01", "--end", "2026-06-30", stdout=out
        )
        self.assertIn('"suggestions"', out.getvalue())


class ApplyWeightsTests(FeedbackFixture):
    def test_a_superuser_needs_an_admin_role_to_apply_weights(self):
        """The PlatformRole decides, not is_superuser (Salvador, 2026-10-23)."""
        root = get_user_model().objects.create_superuser(
            username="root", password="x", email="root@example.com"
        )
        new = dict(DEFAULT_WEIGHTS, track_record=35, momentum=5)
        with self.assertRaises(PermissionError):
            apply_weights(root, new)
        PlatformRole.objects.create(
            user_id=root.pk, username="root", role=PlatformRole.ADMIN
        )
        self.assertEqual(apply_weights(root, new).applied_by_username, "root")

    def test_only_an_admin_applies_weights_and_it_is_logged(self):
        new = dict(DEFAULT_WEIGHTS, track_record=35, momentum=5)
        for user in (self.jason, self.george, self.lo_user):
            with self.assertRaises(PermissionError):
                apply_weights(user, new)
        change = apply_weights(self.admin, new, note="Q3 review")
        self.assertEqual(change.applied_by_username, "salvador")
        self.assertIsNotNone(change.applied_at)
        self.assertEqual(change.old_weights, DEFAULT_WEIGHTS)
        self.assertEqual(change.new_weights["track_record"], 35)
        # New campaigns now start from the applied weights.
        self.assertEqual(normalize_weights(None)["track_record"], 35)
        self.assertEqual(rank(self.campaign).weights["momentum"], 5)
