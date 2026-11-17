"""God View through the internal API: GV-08 pipeline, GV-09 timeline, GV-10
stall flags, GV-11 role scope. Made-up people only."""

from datetime import date, timedelta

from django.utils import timezone

from auth_app.models import UserAccessLog
from internal_api import openapi
from pipeline_core.models import Opportunity, Product, StageStallLimit
from pipeline_core.services import record_stage_event
from pipeline_core.stages import Source, Stage, los_source
from pipeline_core.stall import business_days_between
from pipeline_core.tests.helpers import make_opportunity
from sales_app.models import (
    AccountExecutive,
    AEAssignment,
    BrokerCompany,
    BrokerRep,
    Lender,
    PlatformRole,
)

from .helpers import InternalApiTestCase, make_rep
from .test_contract import validate

PIPELINE = "/internal/pipeline/"


def _days_ago(days):
    return timezone.now() - timedelta(days=days)


class GodViewTests(InternalApiTestCase):
    def setUp(self):
        super().setUp()
        self.lender = Lender.objects.create(name="GoodLoan")
        self.om = BrokerCompany.objects.create(name="OM Mortgage LLC")
        self.other = BrokerCompany.objects.create(name="Other Broker")
        self.lo1, self.rep1 = self.officer("om.lo1", self.om)
        self.lo2, self.rep2 = self.officer("om.lo2", self.om)
        self.lo3, self.rep3 = self.officer("other.lo", self.other)
        self.jason = self.role(
            "jason", PlatformRole.BROKER_OWNER, broker_company=self.om
        )
        self.salvador = self.role("salvador", PlatformRole.ADMIN)
        self.lender_user = self.role(
            "lender.ops", PlatformRole.LENDER, lender=self.lender
        )
        self.george = self.role("george", PlatformRole.AE)
        ae = AccountExecutive.objects.create(
            user_id=self.george.pk, username="george", lender=self.lender
        )
        AEAssignment.objects.create(account_executive=ae, broker_company=self.om)
        self.nobody = make_rep("no.role")

        # lo1: one fresh, one stalled in Dashboard opened, one submitted.
        self.fresh = self.opp(self.rep1, days=1, product=Product.VA_CASH_OUT)
        self.stalled = self.opp(self.rep1, days=10, product=Product.FHA_CASH_OUT)
        self.event(self.stalled, Stage.DASHBOARD_OPENED, 4, Source.DASHBOARD_LOG)
        self.submitted = self.opp(self.rep1, days=20, lender=self.lender)
        self.event(
            self.submitted, Stage.SUBMITTED_TO_LENDER, 2, los_source(self.lender)
        )
        # lo2: pre-submission with the lender set (a lender may count, not list it).
        self.pre = self.opp(self.rep2, days=5, lender=self.lender)
        # Other broker, and a closed file.
        self.elsewhere = self.opp(self.rep3, days=2)
        self.closed = self.opp(self.rep2, days=40, lender=self.lender)
        self.event(self.closed, Stage.CLOSED, 30, los_source(self.lender))

    # -- builders ------------------------------------------------------------
    def role(self, username, role, **fields):
        user = make_rep(username)
        PlatformRole.objects.create(
            user_id=user.pk, username=username, role=role, **fields
        )
        return user

    def officer(self, username, company):
        user = self.role(username, PlatformRole.REP)
        rep = BrokerRep.objects.create(
            user_id=user.pk,
            username=username,
            full_name=username.upper(),
            nmls_id=f"T{user.pk}",
            broker_company=company,
            licensed_states=["FL"],
        )
        return user, rep

    def opp(self, rep, days, lender=None, product=None):
        return make_opportunity(
            owner=rep, lender=lender, product=product, at=_days_ago(days)
        )

    def event(self, opp, stage, days, source, **extra):
        record_stage_event(
            opportunity=opp,
            stage=stage,
            source=source,
            occurred_at=_days_ago(days),
            **extra,
        )

    def rep_headers(self, rep=None, token=None):
        # One sign-in per user: a TOTP code cannot be used twice.
        tokens = self.__dict__.setdefault("_tokens", {})
        if rep.pk not in tokens:
            tokens[rep.pk] = self.sign_in(rep)
        return {"HTTP_AUTHORIZATION": f"Bearer {tokens[rep.pk]}"}

    def pipeline(self, user, query=""):
        return self.get(f"{PIPELINE}{query}", self.rep_headers(user))

    def ids(self, body):
        return {
            card["opportunityId"]
            for column in body["columns"] + [body["ended"]]
            for card in column["cards"]
        }

    def column(self, body, stage):
        return next(c for c in body["columns"] + [body["ended"]] if c["stage"] == stage)

    # -- GV-11 ----------------------------------------------------------------
    def test_each_role_sees_its_scope(self):
        every = {str(o.public_id) for o in Opportunity.objects.all()}
        om = every - {str(self.elsewhere.public_id)}
        cases = {
            self.salvador: every,
            self.jason: om,
            self.george: om,
            self.lo1: {
                str(o.public_id) for o in (self.fresh, self.stalled, self.submitted)
            },
            self.lo3: {str(self.elsewhere.public_id)},
            # Submitted files only; the pre-submission one is counted below.
            self.lender_user: {
                str(self.submitted.public_id),
                str(self.closed.public_id),
            },
        }
        for user, want in cases.items():
            body = self.pipeline(user).json()
            self.assertEqual(self.ids(body), want, user.username)
            self.assertEqual(
                validate(body, {"$ref": "#/components/schemas/Pipeline"}), []
            )

    def test_no_role_sees_nothing_superuser_included(self):
        boss = make_rep("boss", is_superuser=True, is_staff=True)
        for user in (self.nobody, boss):
            body = self.pipeline(user).json()
            self.assertIsNone(body["role"])
            self.assertEqual(body["total"], 0)
            self.assertEqual(self.ids(body), set())
            response = self.get(
                f"/internal/opportunities/{self.fresh.public_id}/timeline/",
                self.rep_headers(user),
            )
            self.assertEqual(response.status_code, 404)

    def test_a_lender_counts_but_never_names_a_file_before_submission(self):
        body = self.pipeline(self.lender_user).json()
        created = self.column(body, Stage.OPPORTUNITY_CREATED)
        self.assertEqual((created["count"], created["redactedCount"]), (1, 1))
        self.assertEqual(created["cards"], [])
        self.assertTrue(body["redactsBorrowers"])
        hidden = self.get(
            f"/internal/opportunities/{self.pre.public_id}/timeline/",
            self.rep_headers(self.lender_user),
        )
        self.assertEqual(hidden.status_code, 404)

    def test_counts_match_a_direct_query_of_current_stage(self):
        body = self.pipeline(self.jason).json()
        scoped = Opportunity.objects.filter(broker_company=self.om)
        for column in body["columns"] + [body["ended"]]:
            self.assertEqual(
                column["count"],
                scoped.filter(current_stage=column["stage"]).count(),
                column["stage"],
            )
        self.assertEqual(body["total"], scoped.count())

    def test_the_service_token_cannot_read_god_view(self):
        response = self.get(PIPELINE, self.service_headers())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "rep_required")

    def test_every_read_is_audit_logged(self):
        self.pipeline(self.jason, "?stalled=1")
        self.get(
            f"/internal/opportunities/{self.fresh.public_id}/timeline/",
            self.rep_headers(self.jason),
        )
        paths = list(
            UserAccessLog.objects.filter(
                user=self.jason, event=UserAccessLog.GOD_VIEW
            ).values_list("path", flat=True)
        )
        self.assertEqual(len(paths), 2)
        self.assertIn("/internal/pipeline/?stalled=1", paths)

    # -- GV-08 ----------------------------------------------------------------
    def test_cards_are_longest_in_stage_first(self):
        older = self.opp(self.rep1, days=9)
        body = self.pipeline(self.lo1).json()
        created = self.column(body, Stage.OPPORTUNITY_CREATED)["cards"]
        self.assertEqual(
            [c["opportunityId"] for c in created],
            [str(older.public_id), str(self.fresh.public_id)],
        )

    def test_filters(self):
        def ids(query):
            return self.ids(self.pipeline(self.salvador, query).json())

        self.assertEqual(
            ids(f"?broker={self.other.pk}"), {str(self.elsewhere.public_id)}
        )
        self.assertEqual(
            ids(f"?rep={self.rep2.pk}"),
            {str(self.pre.public_id), str(self.closed.public_id)},
        )
        self.assertEqual(ids("?product=va_cash_out"), {str(self.fresh.public_id)})
        since = (timezone.localdate() - timedelta(days=3)).isoformat()
        self.assertEqual(
            ids(f"?createdFrom={since}"),
            {str(self.fresh.public_id), str(self.elsewhere.public_id)},
        )
        # 4 days in Dashboard opened and 5 in Opportunity created; both limits are 3.
        self.assertEqual(
            ids("?stalled=1"), {str(self.stalled.public_id), str(self.pre.public_id)}
        )
        only = self.pipeline(self.salvador, "?stage=closed").json()
        self.assertEqual(self.ids(only), {str(self.closed.public_id)})
        # A filtered-out column still reports its count.
        self.assertEqual(self.column(only, Stage.OPPORTUNITY_CREATED)["count"], 3)
        for bad in (
            "?broker=x",
            "?product=heloc",
            "?createdTo=10/01/2026",
            "?stage=nope",
        ):
            self.assertEqual(self.pipeline(self.salvador, bad).status_code, 400, bad)

    def test_filter_options_stay_in_scope(self):
        options = self.pipeline(self.lo3).json()["options"]
        self.assertEqual(
            options["brokers"], [{"id": self.other.pk, "name": "Other Broker"}]
        )
        self.assertEqual(options["reps"], [{"id": self.rep3.pk, "name": "OTHER.LO"}])

    # -- GV-10 ----------------------------------------------------------------
    def test_stall_flags(self):
        body = self.pipeline(self.lo1).json()
        dash = self.column(body, Stage.DASHBOARD_OPENED)
        card = dash["cards"][0]
        self.assertEqual(card["daysInStage"], 4)
        self.assertEqual(
            card["stall"],
            {"limitDays": 3, "businessDays": False, "confirmed": True, "stalled": True},
        )
        self.assertEqual(dash["stalledCount"], 1)
        fresh = self.column(body, Stage.OPPORTUNITY_CREATED)["cards"][0]
        self.assertFalse(fresh["stall"]["stalled"])
        closed = self.column(self.pipeline(self.salvador).json(), Stage.CLOSED)
        self.assertIsNone(closed["cards"][0]["stall"])

    def test_an_admin_limit_applies_on_the_next_load(self):
        StageStallLimit.objects.create(stage=Stage.DASHBOARD_OPENED, days=7)
        card = self.column(self.pipeline(self.lo1).json(), Stage.DASHBOARD_OPENED)[
            "cards"
        ][0]
        self.assertEqual(
            (card["stall"]["limitDays"], card["stall"]["stalled"]), (7, False)
        )
        # A lender's own row beats the every-lender row.
        self.stalled.lender = self.lender
        self.stalled.save(update_fields=["lender"])
        StageStallLimit.objects.create(
            stage=Stage.DASHBOARD_OPENED, lender=self.lender, days=2
        )
        card = self.column(self.pipeline(self.lo1).json(), Stage.DASHBOARD_OPENED)[
            "cards"
        ][0]
        self.assertEqual(
            (card["stall"]["limitDays"], card["stall"]["stalled"]), (2, True)
        )

    def test_business_days(self):
        friday = date(2026, 10, 23)
        self.assertEqual(business_days_between(friday, friday + timedelta(days=3)), 1)
        self.assertEqual(business_days_between(friday, friday + timedelta(days=7)), 5)
        self.assertEqual(business_days_between(friday, friday + timedelta(days=1)), 0)
        self.assertEqual(business_days_between(friday, friday), 0)

    # -- GV-09 ----------------------------------------------------------------
    def test_timeline_is_the_stage_event_log_newest_first(self):
        for days, n in ((3, 1), (2, 2)):
            self.event(
                self.stalled,
                Stage.DASHBOARD_OPENED,
                days,
                Source.DASHBOARD_LOG,
                event_id=f"dashboard_log:{n}",
            )
        self.event(self.stalled, Stage.CAM_OPENED, 1, Source.CAM)
        response = self.get(
            f"/internal/opportunities/{self.stalled.public_id}/timeline/",
            self.rep_headers(self.lo1),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(validate(body, {"$ref": "#/components/schemas/Timeline"}), [])
        rows = list(self.stalled.stage_events.order_by("-occurred_at", "-id"))
        self.assertEqual(
            [(e["stage"], e["source"]) for e in body["events"]],
            [(r.stage, r.source) for r in rows],
        )
        self.assertEqual(body["events"][0]["sourceLabel"], "CAM")
        self.assertEqual(body["dashboardOpens"]["count"], 3)
        self.assertLess(body["dashboardOpens"]["first"], body["dashboardOpens"]["last"])
        self.assertEqual(body["opportunity"]["stage"], Stage.CAM_OPENED)

    def test_a_lender_source_is_labelled(self):
        body = self.get(
            f"/internal/opportunities/{self.submitted.public_id}/timeline/",
            self.rep_headers(self.salvador),
        ).json()
        self.assertEqual(body["events"][0]["sourceLabel"], "Lender LOS (goodloan)")

    def test_a_rep_cannot_open_another_reps_prospect(self):
        response = self.get(
            f"/internal/opportunities/{self.pre.public_id}/timeline/",
            self.rep_headers(self.lo1),
        )
        self.assertEqual(response.status_code, 404)

    def test_the_schema_documents_both_paths(self):
        paths = openapi.document()["paths"]
        self.assertIn(PIPELINE, paths)
        self.assertIn("/internal/opportunities/{opportunity_id}/timeline/", paths)
