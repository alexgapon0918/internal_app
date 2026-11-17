"""GV-01 / GV-03: the stage is derived from an append-only event log."""

from datetime import datetime, timedelta

from django.db import IntegrityError, connection, transaction
from django.db.utils import DatabaseError
from django.test import TestCase
from django.utils import timezone

from pipeline_core.models import AppendOnlyError, Opportunity, Product, StageEvent
from pipeline_core.services import (
    days_in_stage,
    derive_state,
    open_opportunity,
    record_stage_event,
    stage_timestamps,
)
from pipeline_core.stages import (
    LOS_STATUS_TO_STAGE,
    RANK,
    STAGE_ORDER,
    EndedReason,
    Source,
    Stage,
    is_valid_source,
    los_source,
)
from pipeline_core.tests.helpers import make_opportunity


def at(days):
    return datetime(2026, 10, 1, 12, tzinfo=timezone.get_fixed_timezone(0)) + timedelta(
        days=days
    )


class StageOrderTests(TestCase):
    def test_order_follows_the_prd(self):
        self.assertEqual(
            [s.value for s in STAGE_ORDER],
            [
                "opportunity_created",
                "dashboard_opened",
                "cam_opened",
                "pre_approved",
                "under_contract",
                "application_submitted",
                "submitted_to_lender",
                "conditionally_approved",
                "clear_to_close",
                "closed",
                "ended",
            ],
        )

    def test_every_los_status_maps_to_a_lender_stage(self):
        for status, (stage, reason) in LOS_STATUS_TO_STAGE.items():
            with self.subTest(status=status):
                self.assertGreaterEqual(RANK[stage], RANK[Stage.SUBMITTED_TO_LENDER])
                self.assertEqual(bool(reason), stage == Stage.ENDED)

    def test_sources(self):
        self.assertTrue(is_valid_source("dashboard_log"))
        self.assertTrue(is_valid_source(los_source("goodloan")))
        self.assertFalse(is_valid_source("los:"))
        self.assertFalse(is_valid_source("somewhere"))
        self.assertEqual(los_source("Good Loan"), "los:good-loan")
        with self.assertRaises(ValueError):
            los_source("!!!")


class RecordStageEventTests(TestCase):
    databases = {"default", "for_auth"}

    def setUp(self):
        self.opp = make_opportunity(at=at(0))

    def record(self, stage, days, event_id=None, source=Source.DASHBOARD_LOG, **kw):
        return record_stage_event(
            opportunity=self.opp,
            stage=stage,
            source=source,
            occurred_at=at(days),
            event_id=event_id,
            **kw,
        )

    def test_open_writes_the_created_event(self):
        events = list(self.opp.stage_events.all())
        self.assertEqual([e.stage for e in events], [Stage.OPPORTUNITY_CREATED])
        self.assertEqual(self.opp.current_stage, Stage.OPPORTUNITY_CREATED)
        self.assertEqual(self.opp.stage_entered_at, at(0))

    def test_advances_to_a_later_stage(self):
        result = self.record(Stage.DASHBOARD_OPENED, 2, "dash-1")
        self.assertTrue(result.created and result.moved)
        self.opp.refresh_from_db()
        self.assertEqual(self.opp.current_stage, Stage.DASHBOARD_OPENED)
        self.assertEqual(self.opp.stage_entered_at, at(2))

    def test_replaying_an_event_id_writes_one_row(self):
        self.record(Stage.DASHBOARD_OPENED, 2, "dash-1")
        again = self.record(Stage.DASHBOARD_OPENED, 2, "dash-1")
        self.assertFalse(again.created)
        self.assertEqual(StageEvent.objects.filter(event_id="dash-1").count(), 1)

    def test_an_event_id_cannot_be_reused_on_another_opportunity(self):
        self.record(Stage.DASHBOARD_OPENED, 2, "dash-1")
        other = make_opportunity()
        with self.assertRaises(ValueError):
            record_stage_event(
                opportunity=other,
                stage=Stage.DASHBOARD_OPENED,
                source=Source.DASHBOARD_LOG,
                occurred_at=at(3),
                event_id="dash-1",
            )

    def test_a_late_earlier_stage_never_moves_the_stage_back(self):
        self.record(Stage.CAM_OPENED, 5, "cam-1", source=Source.CAM)
        late = self.record(Stage.DASHBOARD_OPENED, 3, "dash-late")
        self.assertTrue(late.created)
        self.assertFalse(late.moved)
        self.opp.refresh_from_db()
        self.assertEqual(self.opp.current_stage, Stage.CAM_OPENED)
        self.assertEqual(self.opp.stage_entered_at, at(5))
        self.assertEqual(self.opp.stage_events.count(), 3)

    def test_a_late_event_for_the_current_stage_moves_entry_earlier(self):
        self.record(Stage.CAM_OPENED, 5, "cam-1", source=Source.CAM)
        self.record(Stage.CAM_OPENED, 4, "cam-0", source=Source.CAM)
        self.opp.refresh_from_db()
        self.assertEqual(self.opp.stage_entered_at, at(4))

    def test_ended_is_final_and_keeps_its_reason(self):
        gl = los_source("goodloan")
        self.record(Stage.SUBMITTED_TO_LENDER, 3, "s", source=gl)
        self.record(Stage.ENDED, 6, "e", source=gl, reason=EndedReason.WITHDRAWN)
        self.record(Stage.CLEAR_TO_CLOSE, 7, "ctc", source=gl)
        self.opp.refresh_from_db()
        self.assertEqual(self.opp.current_stage, Stage.ENDED)
        self.assertEqual(self.opp.closed_reason, EndedReason.WITHDRAWN)

    def test_between_two_final_stages_the_later_one_wins(self):
        gl = los_source("goodloan")
        self.record(Stage.CLOSED, 9, "closed", source=gl)
        self.record(
            Stage.ENDED, 6, "ended-earlier", source=gl, reason=EndedReason.SUSPENDED
        )
        self.opp.refresh_from_db()
        self.assertEqual(self.opp.current_stage, Stage.CLOSED)
        self.assertEqual(self.opp.closed_reason, "")

    def test_submitted_to_lender_at_is_the_first_proof_of_submission(self):
        gl = los_source("goodloan")
        self.record(Stage.CONDITIONALLY_APPROVED, 8, "ca", source=gl)
        self.record(Stage.SUBMITTED_TO_LENDER, 6, "s", source=gl)
        self.opp.refresh_from_db()
        self.assertEqual(self.opp.submitted_to_lender_at, at(6))

    def test_an_ended_file_that_never_left_goodloan_is_not_submitted(self):
        self.record(
            Stage.ENDED,
            2,
            "e",
            source=Source.MANUAL_ADMIN,
            reason=EndedReason.WITHDRAWN,
        )
        self.opp.refresh_from_db()
        self.assertIsNone(self.opp.submitted_to_lender_at)

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.record(Stage.ENDED, 2, "no-reason")
        with self.assertRaises(ValueError):
            self.record(Stage.DASHBOARD_OPENED, 2, "reason", reason=EndedReason.DENIED)
        with self.assertRaises(ValueError):
            self.record(Stage.DASHBOARD_OPENED, 2, "bad-source", source="email")
        with self.assertRaises(ValueError):
            self.record("lunch", 2, "bad-stage")
        with self.assertRaises(ValueError):
            record_stage_event(
                opportunity=self.opp,
                stage=Stage.DASHBOARD_OPENED,
                source=Source.DASHBOARD_LOG,
                occurred_at=datetime(2026, 10, 2),
            )
        self.assertEqual(self.opp.stage_events.count(), 1)

    def test_purchase_only_stages(self):
        fha = make_opportunity(product=Product.FHA_CASH_OUT)
        with self.assertRaises(ValueError):
            record_stage_event(
                opportunity=fha,
                stage=Stage.PRE_APPROVED,
                source=Source.MANUAL_ADMIN,
                occurred_at=at(1),
            )
        purchase = make_opportunity(product=Product.PURCHASE)
        record_stage_event(
            opportunity=purchase,
            stage=Stage.PRE_APPROVED,
            source=Source.MANUAL_ADMIN,
            occurred_at=at(1),
        )
        purchase.refresh_from_db()
        self.assertEqual(purchase.current_stage, Stage.PRE_APPROVED)

    def test_days_in_stage_come_from_the_events_alone(self):
        self.record(Stage.DASHBOARD_OPENED, 2, "d")
        self.record(Stage.CAM_OPENED, 5, "c", source=Source.CAM)
        events = list(StageEvent.objects.filter(opportunity=self.opp))
        state = derive_state(events)
        self.opp.refresh_from_db()
        self.assertEqual(
            (state.stage, state.entered_at),
            (self.opp.current_stage, self.opp.stage_entered_at),
        )
        stamps = stage_timestamps(events)
        self.assertEqual(
            (stamps[Stage.CAM_OPENED] - stamps[Stage.DASHBOARD_OPENED]).days, 3
        )
        self.assertEqual(days_in_stage(self.opp, now=at(9)), 4)


class AppendOnlyTests(TestCase):
    databases = {"default", "for_auth"}

    def setUp(self):
        self.opp = make_opportunity()
        self.event = self.opp.stage_events.get()

    def test_the_orm_refuses_changes(self):
        with self.assertRaises(AppendOnlyError):
            StageEvent.objects.filter(pk=self.event.pk).update(stage=Stage.CLOSED)
        with self.assertRaises(AppendOnlyError):
            StageEvent.objects.filter(pk=self.event.pk).delete()
        with self.assertRaises(AppendOnlyError):
            self.event.save()
        with self.assertRaises(AppendOnlyError):
            self.event.delete()

    def test_the_database_refuses_raw_sql(self):
        for sql in (
            "UPDATE pipeline_stage_events SET stage = 'closed' WHERE id = %s",
            "DELETE FROM pipeline_stage_events WHERE id = %s",
        ):
            with self.subTest(sql=sql.split()[0]):
                with self.assertRaises(DatabaseError), transaction.atomic():
                    with connection.cursor() as cursor:
                        cursor.execute(sql, [self.event.pk])
        self.assertEqual(
            StageEvent.objects.get(pk=self.event.pk).stage, Stage.OPPORTUNITY_CREATED
        )

    def test_an_opportunity_with_events_cannot_be_deleted(self):
        from django.db.models import ProtectedError

        with self.assertRaises(ProtectedError):
            self.opp.delete()


class OpportunityConstraintTests(TestCase):
    databases = {"default", "for_auth"}

    def test_one_open_opportunity_per_household(self):
        opp = make_opportunity()
        with self.assertRaises(IntegrityError), transaction.atomic():
            open_opportunity(
                household=opp.household,
                primary_person=opp.primary_person,
                source=Source.SALES_APP,
                event_id="second-open",
            )

    def test_a_household_can_open_a_new_deal_once_the_last_one_is_final(self):
        opp = make_opportunity()
        record_stage_event(
            opportunity=opp,
            stage=Stage.ENDED,
            reason=EndedReason.WITHDRAWN,
            source=Source.MANUAL_ADMIN,
            occurred_at=timezone.now(),
        )
        second = open_opportunity(
            household=opp.household,
            primary_person=opp.primary_person,
            source=Source.SALES_APP,
            event_id="second-deal",
        )
        self.assertEqual(Opportunity.objects.filter(household=opp.household).count(), 2)
        self.assertEqual(second.current_stage, Stage.OPPORTUNITY_CREATED)

    def test_stage_fields_are_not_editable_in_forms(self):
        for name in (
            "current_stage",
            "stage_entered_at",
            "submitted_to_lender_at",
            "closed_reason",
        ):
            self.assertFalse(Opportunity._meta.get_field(name).editable, name)
