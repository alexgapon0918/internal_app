"""Broker-routing JSON API for V3 (EXSTNGIMPL-523 BR-7, 525 BR-9, 526 BR-10).

People: Jason (OM broker owner), George (AE assigned to OM), Salvador
(admin), two OM loan officers (Ava, Ben) with user accounts, a third (Cal)
with thin history, and Ina at another company. Every call carries the
service token and the acting user, as V3's server sends them.
"""

import json
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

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
    RankFeedback,
    RoutingWeightChange,
)
from sales_app.routing.profiles import recompute_profiles
from sales_app.routing.scoreboard import pace, scoreboard

TOKEN = "routing-test-token"
TODAY = date.today()


def make_user(username, role=None, company=None):
    user = get_user_model().objects.create_user(username=username, password="x")
    if role:
        PlatformRole.objects.create(
            user_id=user.pk, username=username, role=role, broker_company=company
        )
    return user


@override_settings(SECURE_SSL_REDIRECT=False, ROUTING_ENGINE_SECRET=TOKEN)
class ApiFixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        cls.other = BrokerCompany.objects.create(name="Other Brokerage")
        cls.jason = make_user("jason", PlatformRole.BROKER_OWNER, cls.om)
        cls.george = make_user("george", PlatformRole.AE)
        ae = AccountExecutive.objects.create(user_id=cls.george.pk, username="george")
        AEAssignment.objects.create(account_executive=ae, broker_company=cls.om)
        cls.lonely_ae = make_user("ae2", PlatformRole.AE)
        cls.admin = make_user("salvador", PlatformRole.ADMIN)

        def rep(username, name, states, company, n_loans):
            user = make_user(username, PlatformRole.REP)
            r = BrokerRep.objects.create(
                user_id=user.pk,
                username=username,
                full_name=name,
                nmls_id=str(user.pk + 7000),
                licensed_states=states,
                broker_company=company,
            )
            for i in range(n_loans):
                funded = TODAY - timedelta(days=20 + 30 * i)
                ClosedLoan.objects.create(
                    broker_company=company,
                    broker_rep=r,
                    rep_nmls_id=r.nmls_id,
                    product="fha_cash_out",
                    amount=Decimal("300000"),
                    state="TX",
                    county="Harris",
                    submitted_on=funded - timedelta(days=30),
                    funded_on=funded,
                    outcome="funded",
                )
            return user, r

        cls.ava_user, cls.ava = rep("ava", "Ava Lopez", ["TX"], cls.om, 9)
        cls.ben_user, cls.ben = rep("ben", "Ben Park", ["TX"], cls.om, 6)
        cls.cal_user, cls.cal = rep("cal", "Cal Reed", ["TX"], cls.om, 1)
        cls.ina_user, cls.ina = rep("ina", "Ina Moss", ["TX"], cls.other, 7)
        recompute_profiles(cls.om)
        recompute_profiles(cls.other)
        cls.telemarketer = make_user("tm1")

    def call(self, method, name, user, body=None, token=TOKEN, query="", **kwargs):
        url = reverse(name, kwargs=kwargs) + query
        headers = {"HTTP_X_GOODLOAN_ACTING_USER": user.username if user else ""}
        if token is not None:
            headers["HTTP_X_GOODLOAN_SERVICE_TOKEN"] = token
        fn = getattr(self.client, method)
        if body is not None:
            return fn(
                url, data=json.dumps(body), content_type="application/json", **headers
            )
        return fn(url, **headers)

    def new_campaign(self, user=None, **fields):
        body = {
            "name": "FHA cash-out TX",
            "product": "fha_cash_out",
            "states": ["TX"],
            "start_date": TODAY.isoformat(),
            "end_date": (TODAY + timedelta(days=89)).isoformat(),
            "goal_volume": "3000000",
        }
        body.update(fields)
        response = self.call("post", "routing_campaigns", user or self.george, body)
        self.assertEqual(response.status_code, 201, response.content)
        return Campaign.objects.get(pk=response.json()["id"])


class AuthTests(ApiFixture):
    def test_token_is_required(self):
        for token in (None, "wrong"):
            r = self.call("get", "routing_campaigns", self.admin, token=token)
            self.assertEqual(r.status_code, 403)

    @override_settings(ROUTING_ENGINE_SECRET="")
    def test_blank_secret_refuses_every_call(self):
        self.assertEqual(
            self.call("get", "routing_campaigns", self.admin, token="").status_code, 403
        )
        self.assertEqual(
            self.call("get", "routing_campaigns", self.admin).status_code, 403
        )

    def test_unknown_acting_user_is_refused(self):
        r = self.call("get", "routing_campaigns", None)
        self.assertEqual(r.status_code, 403)

    def test_wrong_method_and_bad_json(self):
        self.assertEqual(
            self.call("delete", "routing_campaigns", self.admin).status_code, 405
        )
        r = self.client.post(
            reverse("routing_campaigns"),
            data="{not json",
            content_type="application/json",
            HTTP_X_GOODLOAN_SERVICE_TOKEN=TOKEN,
            HTTP_X_GOODLOAN_ACTING_USER="george",
        )
        self.assertEqual(r.status_code, 400)


class CampaignScopeTests(ApiFixture):
    """Role scoping is enforced server-side (LO, broker owner, AE, admin)."""

    def setUp(self):
        self.campaign = self.new_campaign()
        self.other_campaign = Campaign.objects.create(
            name="Other VA",
            broker_company=self.other,
            product="va_cash_out",
            start_date=TODAY,
            end_date=TODAY + timedelta(days=30),
        )

    def names(self, user):
        r = self.call("get", "routing_campaigns", user)
        self.assertEqual(r.status_code, 200)
        return {c["name"] for c in r.json()["results"]}

    def test_who_sees_which_campaign(self):
        self.assertEqual(self.names(self.admin), {"FHA cash-out TX", "Other VA"})
        self.assertEqual(self.names(self.jason), {"FHA cash-out TX"})
        self.assertEqual(self.names(self.george), {"FHA cash-out TX"})
        self.assertEqual(self.names(self.lonely_ae), set())
        self.assertEqual(self.names(self.ava_user), set())  # not assigned yet
        self.assertEqual(self.names(self.telemarketer), set())

    def test_ranking_is_for_managers_only(self):
        for user in (self.admin, self.jason, self.george):
            r = self.call(
                "get", "routing_campaign_ranking", user, campaign_id=self.campaign.pk
            )
            self.assertEqual(r.status_code, 200, user)
        self.assertEqual(
            self.call(
                "get",
                "routing_campaign_ranking",
                self.lonely_ae,
                campaign_id=self.campaign.pk,
            ).status_code,
            404,
        )
        self.call(
            "post",
            "routing_campaign_assign",
            self.george,
            {"rep_ids": [self.ava.pk]},
            campaign_id=self.campaign.pk,
        )
        r = self.call(
            "get",
            "routing_campaign_ranking",
            self.ava_user,
            campaign_id=self.campaign.pk,
        )
        self.assertEqual(r.status_code, 403)
        detail = self.call(
            "get",
            "routing_campaign_detail",
            self.ava_user,
            campaign_id=self.campaign.pk,
        ).json()
        for hidden in ("weights", "fair_lending", "goal_volume", "assigned_count"):
            self.assertNotIn(hidden, detail)

    def test_create_validates_and_refuses_loan_officers(self):
        r = self.call("post", "routing_campaigns", self.ava_user, {"name": "x"})
        self.assertEqual(r.status_code, 403)
        bad = {
            "name": "x",
            "product": "jumbo",
            "start_date": "2026-11-01",
            "end_date": "2026-12-01",
        }
        self.assertEqual(
            self.call("post", "routing_campaigns", self.george, bad).status_code, 400
        )
        bad.update(product="fha_cash_out", states=["ZZ"])
        self.assertEqual(
            self.call("post", "routing_campaigns", self.george, bad).status_code, 400
        )
        bad.update(states=["TX"], end_date="2026-10-01")
        self.assertEqual(
            self.call("post", "routing_campaigns", self.george, bad).status_code, 400
        )
        bad.update(end_date="2026-12-01", broker_company_id=self.other.pk)
        self.assertEqual(
            self.call("post", "routing_campaigns", self.george, bad).status_code, 403
        )

    def test_superuser_flag_grants_nothing_when_creating(self):
        """The PlatformRole decides, not is_superuser (Salvador, 2026-10-23)."""
        body = {
            "name": "x",
            "product": "fha_cash_out",
            "states": ["TX"],
            "start_date": "2026-11-01",
            "end_date": "2026-12-01",
            "broker_company_id": self.other.pk,
        }
        self.george.is_superuser = True
        self.george.save(update_fields=["is_superuser"])
        r = self.call("post", "routing_campaigns", self.george, body)
        self.assertEqual(r.status_code, 403)
        root = get_user_model().objects.create_superuser(
            username="root", password="x", email="root@example.com"
        )
        self.assertEqual(
            self.call("post", "routing_campaigns", root, body).status_code, 403
        )
        PlatformRole.objects.create(
            user_id=root.pk, username="root", role=PlatformRole.ADMIN
        )
        self.assertEqual(
            self.call("post", "routing_campaigns", root, body).status_code, 201
        )

    def test_created_campaign_is_scored_and_checked(self):
        self.assertEqual(self.campaign.broker_company, self.om)
        self.assertEqual(self.campaign.created_by_username, "george")
        self.assertEqual(self.campaign.scores.count(), 3)
        self.assertFalse(self.campaign.fair_lending_flagged)


class RankingTests(ApiFixture):
    def test_ranked_rows_and_live_weights(self):
        campaign = self.new_campaign()
        r = self.call(
            "get", "routing_campaign_ranking", self.george, campaign_id=campaign.pk
        ).json()
        names = [row["name"] for row in r["rows"]]
        self.assertEqual(names, ["Ava Lopez", "Ben Park", "Cal Reed"])
        self.assertTrue(r["rows"][2]["building"])
        self.assertEqual(len(r["rows"][0]["reasons"]), 3)
        self.assertNotIn("Ina Moss", names)
        weights = json.dumps(
            {
                "track_record": 0,
                "specialty": 0,
                "geography": 0,
                "execution": 0,
                "channel_fit": 0,
                "momentum": 1,
            }
        )
        r2 = self.call(
            "get",
            "routing_campaign_ranking",
            self.george,
            query=f"?weights={weights}",
            campaign_id=campaign.pk,
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["weights"]["momentum"], 1)
        bad = self.call(
            "get",
            "routing_campaign_ranking",
            self.george,
            query='?weights={"x":1}',
            campaign_id=campaign.pk,
        )
        self.assertEqual(bad.status_code, 400)

    def test_patch_weights_and_status(self):
        campaign = self.new_campaign()
        r = self.call(
            "patch",
            "routing_campaign_detail",
            self.jason,
            {"weights": {"specialty": 40}},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.json()["weights"]["specialty"], 40)
        r = self.call(
            "patch",
            "routing_campaign_detail",
            self.jason,
            {"status": "active"},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.json()["measurement_mode"], "baseline")
        self.assertEqual(
            self.call(
                "patch",
                "routing_campaign_detail",
                self.ava_user,
                {"status": "closed"},
                campaign_id=campaign.pk,
            ).status_code,
            404,
        )


class ProfileTests(ApiFixture):
    def test_profile_visibility(self):
        own = self.call("get", "routing_rep_profile", self.ava_user, rep_id=self.ava.pk)
        self.assertEqual(own.status_code, 200)
        self.assertEqual(
            own.json()["profiles"]["fha_cash_out"]["metrics"]["units_12m"], 9
        )
        self.assertEqual(
            self.call(
                "get", "routing_rep_profile", self.ava_user, rep_id=self.ben.pk
            ).status_code,
            404,
        )
        self.assertEqual(
            self.call(
                "get", "routing_rep_profile", self.jason, rep_id=self.ben.pk
            ).status_code,
            200,
        )
        self.assertEqual(
            self.call(
                "get", "routing_rep_profile", self.george, rep_id=self.ina.pk
            ).status_code,
            404,
        )
        self.assertEqual(
            self.call(
                "get", "routing_rep_profile", self.admin, rep_id=self.ina.pk
            ).status_code,
            200,
        )

    def test_channel_override_by_manager_only(self):
        r = self.call(
            "post",
            "routing_rep_channel",
            self.jason,
            {"channel_type": "dtc", "note": "Leads team"},
            rep_id=self.ava.pk,
        )
        self.assertEqual(r.json()["channel_source"], "override")
        self.assertEqual(
            self.call(
                "post",
                "routing_rep_channel",
                self.ava_user,
                {"channel_type": "dtc"},
                rep_id=self.ava.pk,
            ).status_code,
            403,
        )
        self.assertEqual(
            self.call(
                "post",
                "routing_rep_channel",
                self.jason,
                {"channel_type": "psychic"},
                rep_id=self.ava.pk,
            ).status_code,
            400,
        )


class RoutingActionTests(ApiFixture):
    def test_assign_selection_in_one_call_and_log_it(self):
        campaign = self.new_campaign()
        r = self.call(
            "post",
            "routing_campaign_assign",
            self.george,
            {"rep_ids": [self.ava.pk, self.ben.pk]},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(
            sorted(r.json()["assigned"]), sorted([self.ava.pk, self.ben.pk])
        )
        campaign.refresh_from_db()
        self.assertEqual(campaign.status, "active")
        self.assertEqual(campaign.measurement_mode, "baseline")
        log = self.call(
            "get", "routing_campaign_actions", self.jason, campaign_id=campaign.pk
        ).json()["results"]
        self.assertEqual(
            {(a["action"], a["rep_name"], a["actor"]) for a in log},
            {("assign", "Ava Lopez", "george"), ("assign", "Ben Park", "george")},
        )
        self.assertTrue(all(a["at"] for a in log))
        # The LO now sees the routed campaign in their queue, without scores.
        mine = self.call("get", "routing_my_assignments", self.ava_user).json()[
            "results"
        ]
        self.assertEqual([c["name"] for c in mine], ["FHA cash-out TX"])
        self.assertEqual(mine[0]["assigned_by"], "george")
        self.assertNotIn("weights", mine[0])
        self.assertEqual(
            self.call("get", "routing_my_assignments", self.cal_user).json()["results"],
            [],
        )

    def test_top_n_skips_building_los(self):
        campaign = self.new_campaign()
        r = self.call(
            "post",
            "routing_campaign_assign",
            self.george,
            {"top_n": 5},
            campaign_id=campaign.pk,
        )
        self.assertEqual(
            sorted(r.json()["assigned"]), sorted([self.ava.pk, self.ben.pk])
        )

    def test_ineligible_and_holdout_los_cannot_be_assigned(self):
        campaign = self.new_campaign()
        r = self.call(
            "post",
            "routing_campaign_assign",
            self.george,
            {"rep_ids": [self.ina.pk]},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.status_code, 400)
        campaign.measurement_mode = "holdout"
        campaign.save()
        CampaignTarget.objects.create(
            campaign=campaign, broker_rep=self.ben, group=CampaignTarget.HOLDOUT
        )
        r = self.call(
            "post",
            "routing_campaign_assign",
            self.george,
            {"rep_ids": [self.ben.pk]},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("Held out", r.json()["error"])

    def test_loan_officer_cannot_route(self):
        campaign = self.new_campaign()
        CampaignTarget.objects.create(campaign=campaign, broker_rep=self.ava)
        r = self.call(
            "post",
            "routing_campaign_assign",
            self.ava_user,
            {"rep_ids": [self.ava.pk]},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.status_code, 403)

    def test_flagged_campaign_is_blocked_until_signed_off(self):
        campaign = self.new_campaign(states=[], counties=["TX:Collin"])
        campaign.refresh_from_db()
        self.assertTrue(campaign.fair_lending_flagged)  # no reference data in tests
        r = self.call(
            "post",
            "routing_campaign_assign",
            self.george,
            {"top_n": 1},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.status_code, 409)
        self.assertTrue(r.json()["fair_lending"])
        self.assertEqual(
            self.call(
                "post",
                "routing_campaign_sign_off",
                self.george,
                {"reason": "x"},
                campaign_id=campaign.pk,
            ).status_code,
            403,
        )
        r = self.call(
            "post",
            "routing_campaign_sign_off",
            self.jason,
            {"reason": "Collin pilot"},
            campaign_id=campaign.pk,
        )
        self.assertTrue(r.json()["fair_lending"]["routable"])
        self.assertEqual(r.json()["fair_lending"]["approved_by"], "jason")

    def test_export_and_drafts_send_no_email_and_are_logged(self):
        campaign = self.new_campaign(
            min_amount="200000", max_amount="600000", min_fico=620
        )
        self.call(
            "post",
            "routing_campaign_assign",
            self.george,
            {"rep_ids": [self.ava.pk]},
            campaign_id=campaign.pk,
        )
        export = self.call(
            "post", "routing_campaign_export", self.george, {}, campaign_id=campaign.pk
        ).json()
        self.assertEqual(export["count"], 1)
        self.assertIn("Ava Lopez", export["csv"])
        self.assertTrue(export["csv"].startswith("loan_officer,nmls_id"))
        drafts = self.call(
            "post", "routing_campaign_drafts", self.george, {}, campaign_id=campaign.pk
        ).json()["drafts"]
        self.assertEqual(len(drafts), 1)
        self.assertTrue(drafts[0]["body"].startswith("Hi Ava,"))
        self.assertIn("FHA cash-out", drafts[0]["subject"])
        self.assertIn("Rate-sheet note", drafts[0]["body"])
        self.assertEqual(mail.outbox, [])
        actions = set(
            OutreachAction.objects.filter(campaign=campaign).values_list(
                "action", flat=True
            )
        )
        self.assertEqual(actions, {"assign", "export", "draft"})


class FeedbackApiTests(ApiFixture):
    def test_mark_needs_a_reason_and_override_is_logged(self):
        campaign = self.new_campaign()
        r = self.call(
            "post",
            "routing_campaign_feedback",
            self.george,
            {"rep_id": self.ava.pk},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.status_code, 400)
        r = self.call(
            "post",
            "routing_campaign_feedback",
            self.george,
            {"rep_id": self.ava.pk, "reason": "weaker", "text": "busy"},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.status_code, 201)
        r = self.call(
            "post",
            "routing_campaign_feedback",
            self.jason,
            {"rep_id": self.ben.pk, "reason": "stronger", "kind": "override"},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.json()["kind"], "override")
        self.assertTrue(
            OutreachAction.objects.filter(
                action="override", broker_rep=self.ben
            ).exists()
        )
        self.assertEqual(RankFeedback.objects.count(), 2)
        r = self.call(
            "post",
            "routing_campaign_feedback",
            self.ava_user,
            {"rep_id": self.ava.pk, "reason": "weaker"},
            campaign_id=campaign.pk,
        )
        self.assertEqual(r.status_code, 404)

    def test_weight_review_and_apply_are_admin_only(self):
        q = "?start=2026-01-01&end=2026-12-31"
        self.assertEqual(
            self.call("get", "routing_weight_review", self.jason, query=q).status_code,
            403,
        )
        self.assertEqual(
            self.call("get", "routing_weight_review", self.admin, query=q).status_code,
            200,
        )
        self.assertEqual(
            self.call(
                "get", "routing_weight_review", self.admin, query="?start=x"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.call(
                "post", "routing_weights", self.george, {"weights": {"momentum": 5}}
            ).status_code,
            403,
        )
        r = self.call(
            "post",
            "routing_weights",
            self.admin,
            {"weights": {"momentum": 5}, "note": "Q4"},
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(
            RoutingWeightChange.objects.get().applied_by_username, "salvador"
        )


class ScoreboardTests(ApiFixture):
    """BR-10's figures: totals = sum of rows; pace against a hand count."""

    def test_pace_matches_hand_calculation(self):
        # 90-day campaign, day 45: expected half the goal.
        self.assertEqual(
            pace(Decimal("1000000"), Decimal("600000"), 45, 90)["status"], "ahead"
        )  # 1.20
        self.assertEqual(
            pace(Decimal("1000000"), Decimal("500000"), 45, 90)["status"], "on_track"
        )  # 1.00
        self.assertEqual(
            pace(Decimal("1000000"), Decimal("440000"), 45, 90)["status"], "behind"
        )  # 0.88
        p = pace(Decimal("1000000"), Decimal("540000"), 45, 90)
        self.assertEqual(
            (p["expected"], p["pct_of_goal"], p["status"]),
            ("500000.00", "54.0", "on_track"),
        )
        self.assertEqual(pace(Decimal("10"), 0, 0, 90)["status"], "not_started")
        self.assertIsNone(pace(None, 5, 10, 90))

    def test_totals_match_per_lo_rows_and_los_cannot_open_it(self):
        start = TODAY - timedelta(days=44)
        campaign = Campaign.objects.create(
            name="Live",
            broker_company=self.om,
            product="fha_cash_out",
            states=["TX"],
            start_date=start,
            end_date=start + timedelta(days=89),
            goal_volume=Decimal("1000000"),
        )
        for rep in (self.ava, self.ben):
            CampaignTarget.objects.create(campaign=campaign, broker_rep=rep)
        ClosedLoan.objects.create(
            broker_company=self.om,
            broker_rep=self.ben,
            rep_nmls_id=self.ben.nmls_id,
            product="fha_cash_out",
            amount=Decimal("250000"),
            state="TX",
            submitted_on=start + timedelta(days=1),
            locked_on=start + timedelta(days=3),
            outcome="in_process",
        )
        board = scoreboard(campaign)
        rows = board["per_lo"]
        for key in ("submissions", "locks", "fundings"):
            self.assertEqual(board["total"][key], sum(r[key] for r in rows), key)
        self.assertEqual(
            Decimal(board["total"]["funded_volume"]),
            sum(Decimal(r["funded_volume"]) for r in rows),
        )
        # Ava's fundings 20 and ~50 days ago fall in the window (started 44 days ago): 1 (day -20).
        ava = next(r for r in rows if r["name"] == "Ava Lopez")
        self.assertEqual(ava["fundings"], 1)
        self.assertEqual(board["days_elapsed"], 45)
        self.assertEqual(board["days_left"], 45)
        self.assertEqual(board["goal_kind"], "volume")
        self.assertIn("Baseline", board["comparison_method"])
        api = self.call(
            "get", "routing_campaign_scoreboard", self.george, campaign_id=campaign.pk
        )
        self.assertEqual(api.status_code, 200)
        self.assertEqual(api.json()["total"], board["total"])
        lo = self.call(
            "get", "routing_campaign_scoreboard", self.ava_user, campaign_id=campaign.pk
        )
        self.assertEqual(lo.status_code, 403)
