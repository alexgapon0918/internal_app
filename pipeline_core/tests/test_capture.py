"""GV-04 / GV-05 / GV-06: stage events from dashboard opens, CAM opens and
successful MISMO sends."""

import json
import os
import re
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from pipeline_core import capture
from pipeline_core.models import Person, StageEvent
from pipeline_core.services import record_stage_event
from pipeline_core.stages import EndedReason, Source, Stage
from pipeline_core.tests.helpers import make_client, make_opportunity

# The Lambda's table (lambdas/getgoodloanaiuser/migrations/
# 001_dashboard_access_log.sql), which no Django migration creates.
DASHBOARD_ACCESS_LOG_DDL = """
CREATE TABLE IF NOT EXISTS dashboard_access_log (
    id           BIGSERIAL PRIMARY KEY,
    user_id      INTEGER,
    username     VARCHAR(255) NOT NULL,
    staff_phone  VARCHAR(16),
    ip_address   VARCHAR(45),
    ip_subnet    VARCHAR(50),
    outcome      VARCHAR(32) NOT NULL DEFAULT 'ok',
    accessed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

SECRETS = {"STAGE_EVENT_SECRET": "stage-test-secret", "CAM_LINK_SECRET": "cam-test"}
STAGE_HEADERS = {"X-GoodLoan-Stage-Token": SECRETS["STAGE_EVENT_SECRET"]}


def log_open(user_id, staff_phone=None, outcome="ok", at=None):
    """Insert a dashboard_access_log row as the Lambda does; returns its id."""
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO dashboard_access_log "
            "(user_id, username, staff_phone, outcome, accessed_at) "
            "VALUES (%s, 'test-user', %s, %s, %s) RETURNING id",
            [user_id, staff_phone, outcome, at or timezone.now()],
        )
        return cur.fetchone()[0]


def post(client, url, body, headers=None):
    return client.post(
        url, data=json.dumps(body), content_type="application/json", headers=headers
    )


@override_settings(SECURE_SSL_REDIRECT=False)
class CaptureTestCase(TestCase):
    databases = {"default", "for_auth"}

    @classmethod
    def setUpTestData(cls):
        with connection.cursor() as cur:
            cur.execute(DASHBOARD_ACCESS_LOG_DDL)

    def setUp(self):
        secrets = mock.patch.dict(os.environ, SECRETS)
        secrets.start()
        self.addCleanup(secrets.stop)
        self.opp = make_opportunity(at=timezone.now() - timedelta(days=2))
        self.user_id = self.opp.primary_person.legacy_user_id

    def events(self, stage):
        return StageEvent.objects.filter(opportunity=self.opp, stage=stage)

    def stage(self):
        self.opp.refresh_from_db()
        return self.opp.current_stage


class DashboardOpenedTests(CaptureTestCase):
    def test_staff_preview_never_advances(self):
        result = capture.dashboard_opened(log_open(self.user_id, "+12025550101"))
        self.assertEqual(result.outcome, capture.NOT_BORROWER_OPEN)
        self.assertEqual(self.stage(), Stage.OPPORTUNITY_CREATED)

    def test_failed_outcome_never_advances(self):
        row = log_open(self.user_id, outcome="incomplete_data")
        self.assertEqual(
            capture.dashboard_opened(row).outcome, capture.NOT_BORROWER_OPEN
        )
        self.assertFalse(self.events(Stage.DASHBOARD_OPENED).exists())

    def test_first_open_advances_a_replay_writes_nothing_a_second_open_counts(self):
        first = log_open(self.user_id)
        self.assertTrue(capture.dashboard_opened(first).created)
        self.assertEqual(self.stage(), Stage.DASHBOARD_OPENED)
        self.assertEqual(
            capture.dashboard_opened(first).outcome, capture.ALREADY_RECORDED
        )
        self.assertEqual(self.events(Stage.DASHBOARD_OPENED).count(), 1)

        capture.dashboard_opened(log_open(self.user_id))
        opens = self.events(Stage.DASHBOARD_OPENED)
        self.assertEqual(opens.count(), 2)
        event = opens.first()
        self.assertEqual(event.event_id, f"dashboard_log:{first}")
        self.assertEqual(event.raw_ref, f"dashboard_access_log:{first}")
        self.assertEqual(event.source, Source.DASHBOARD_LOG)

    def test_no_opportunity_is_skipped_and_writes_nothing(self):
        lone = make_client()
        Person.objects.create(legacy_user_id=lone.user_id)
        before = StageEvent.objects.count()
        result = capture.dashboard_opened(log_open(lone.user_id))
        self.assertEqual(result.outcome, capture.NO_OPEN_OPPORTUNITY)
        self.assertEqual(StageEvent.objects.count(), before)

    def test_open_before_the_opportunity_existed_is_skipped(self):
        row = log_open(self.user_id, at=self.opp.created_at - timedelta(days=1))
        self.assertEqual(
            capture.dashboard_opened(row).outcome, capture.NO_OPEN_OPPORTUNITY
        )

    def test_closed_opportunity_is_skipped(self):
        record_stage_event(
            opportunity=self.opp,
            stage=Stage.ENDED,
            reason=EndedReason.WITHDRAWN,
            source=Source.MANUAL_ADMIN,
            occurred_at=timezone.now(),
        )
        result = capture.dashboard_opened(log_open(self.user_id))
        self.assertEqual(result.outcome, capture.NO_OPEN_OPPORTUNITY)

    def test_endpoint(self):
        url = "/pipeline/events/dashboard-opened/"
        row = log_open(self.user_id)
        self.assertEqual(
            post(self.client, url, {"dashboardAccessLogId": row}).status_code, 403
        )
        wrong = {"X-GoodLoan-Stage-Token": "nope"}
        self.assertEqual(
            post(self.client, url, {"dashboardAccessLogId": row}, wrong).status_code,
            403,
        )
        with mock.patch.dict(os.environ, {"STAGE_EVENT_SECRET": ""}):
            response = post(
                self.client,
                url,
                {"dashboardAccessLogId": row},
                {"X-GoodLoan-Stage-Token": ""},
            )
            self.assertEqual(response.status_code, 403)
        self.assertEqual(
            post(
                self.client, url, {"dashboardAccessLogId": "1"}, STAGE_HEADERS
            ).status_code,
            400,
        )
        self.assertEqual(
            post(
                self.client, url, {"dashboardAccessLogId": row + 999}, STAGE_HEADERS
            ).status_code,
            404,
        )

        response = post(self.client, url, {"dashboardAccessLogId": row}, STAGE_HEADERS)
        self.assertEqual(
            (response.status_code, response.json()["created"]), (200, True)
        )
        response = post(self.client, url, {"dashboardAccessLogId": row}, STAGE_HEADERS)
        self.assertEqual(
            (response.status_code, response.json()["created"]), (200, False)
        )


class IngestDashboardOpensTests(CaptureTestCase):
    def run_command(self, *args):
        out = StringIO()
        call_command("ingest_dashboard_opens", *args, stdout=out)
        return dict(
            (m.group(1), int(m.group(2).replace(",", "")))
            for m in re.finditer(r"^\s+(\S.*?)\s{2,}([\d,]+)$", out.getvalue(), re.M)
        )

    def test_backfill_records_one_event_per_borrower_open(self):
        other = make_opportunity(at=timezone.now() - timedelta(days=2))
        borrower_rows = [
            log_open(self.user_id),
            log_open(self.user_id),
            log_open(other.primary_person.legacy_user_id),
        ]
        log_open(self.user_id, "+12025550101")
        log_open(self.user_id, outcome="error")

        dry = self.run_command("--dry-run")
        self.assertEqual(dry["recorded"], 3)
        self.assertEqual(
            StageEvent.objects.filter(source=Source.DASHBOARD_LOG).count(), 0
        )

        counts = self.run_command()
        self.assertEqual(counts["seen"], 5)
        self.assertEqual(counts["borrower opens"], len(borrower_rows))
        self.assertEqual(counts["recorded"], len(borrower_rows))
        self.assertEqual(counts["staff/failed skipped"], 2)
        self.assertEqual(
            StageEvent.objects.filter(source=Source.DASHBOARD_LOG).count(),
            len(borrower_rows),
        )

        # Nothing new above the high-water mark; --all rescans and writes nothing.
        self.assertEqual(self.run_command()["recorded"], 0)
        rescan = self.run_command("--all")
        self.assertEqual((rescan["recorded"], rescan["already recorded"]), (0, 3))


class CamOpenedTests(CaptureTestCase):
    url = "/pipeline/events/cam-opened/"

    def test_token_holds_no_pii(self):
        token = capture.make_cam_link_token(self.opp)
        self.assertRegex(token, r"^[0-9a-f-]{36}\.[0-9a-f]{64}$")
        self.assertTrue(token.startswith(str(self.opp.public_id)))
        from sales_app.models import Users

        client = Users.objects.get(user_id=self.user_id)
        for value in (client.first_name, client.last_name, client.email, "test-user"):
            self.assertNotIn(value.lower(), token.lower())

    def test_bad_or_forged_token_is_403(self):
        good = capture.make_cam_link_token(self.opp)
        public_id, signature = good.split(".")
        other = make_opportunity()
        for token in (
            "nonsense",
            f"{public_id}.{'0' * 64}",
            f"{other.public_id}.{signature}",
        ):
            with self.subTest(token=token):
                self.assertEqual(
                    post(self.client, self.url, {"token": token}).status_code, 403
                )
        self.assertEqual(post(self.client, self.url, {}).status_code, 400)
        with mock.patch.dict(os.environ, {"CAM_LINK_SECRET": ""}):
            self.assertEqual(
                post(self.client, self.url, {"token": good}).status_code, 403
            )
            with self.assertRaises(ValueError):
                capture.make_cam_link_token(self.opp)
        self.assertFalse(self.events(Stage.CAM_OPENED).exists())

    def test_reload_makes_one_event(self):
        token = capture.make_cam_link_token(self.opp)
        first = post(self.client, self.url, {"token": token}).json()
        reload = post(self.client, self.url, {"token": token}).json()
        self.assertEqual(
            first,
            {
                "created": True,
                "outcome": "recorded",
                "goodloanFileId": str(self.opp.public_id),
            },
        )
        self.assertFalse(reload["created"])
        self.assertEqual(self.events(Stage.CAM_OPENED).count(), 1)
        self.assertEqual(self.stage(), Stage.CAM_OPENED)
        self.assertEqual(self.events(Stage.CAM_OPENED).get().source, Source.CAM)


class ApplicationSubmittedTests(CaptureTestCase):
    url = "/pipeline/events/application-submitted/"

    def body(self, **overrides):
        return {
            "goodloanFileId": str(self.opp.public_id),
            "ariveReference": "ARV-1001",
            "occurredAt": "2026-10-23T15:00:00Z",
            **overrides,
        }

    def test_without_an_arive_reference_is_refused(self):
        for reference in ("", None, "Jane Doe", "jane@example.com"):
            with self.subTest(reference=reference):
                response = post(
                    self.client,
                    self.url,
                    self.body(ariveReference=reference),
                    STAGE_HEADERS,
                )
                self.assertEqual(response.status_code, 400)
        self.assertEqual(self.stage(), Stage.OPPORTUNITY_CREATED)

    def test_bad_requests(self):
        self.assertEqual(post(self.client, self.url, self.body()).status_code, 403)
        for overrides in (
            {"goodloanFileId": "x"},
            {"occurredAt": "yesterday"},
            {"occurredAt": "2026-10-23T15:00:00"},
        ):
            with self.subTest(**overrides):
                self.assertEqual(
                    post(
                        self.client, self.url, self.body(**overrides), STAGE_HEADERS
                    ).status_code,
                    400,
                )
        unknown = self.body(goodloanFileId="00000000-0000-4000-8000-000000000000")
        self.assertEqual(
            post(self.client, self.url, unknown, STAGE_HEADERS).status_code, 404
        )

    def test_replay_is_idempotent(self):
        first = post(self.client, self.url, self.body(), STAGE_HEADERS).json()
        replay = post(
            self.client, self.url, self.body(ariveReference="ARV-1002"), STAGE_HEADERS
        ).json()
        self.assertEqual((first["created"], replay["created"]), (True, False))
        event = self.events(Stage.APPLICATION_SUBMITTED).get()
        self.assertEqual(
            (event.event_id, event.raw_ref, event.source),
            (
                f"application_submitted:{self.opp.public_id}",
                "arive:ARV-1001",
                Source.MISMO_SEND,
            ),
        )
        self.assertEqual(self.stage(), Stage.APPLICATION_SUBMITTED)
