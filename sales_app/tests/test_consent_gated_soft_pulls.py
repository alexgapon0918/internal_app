"""Consent-gated automatic soft pulls and the household-keyed pull lock
(Salvador, 2026-10-26).

- ClientConsentBasis: Portfolio, Opted-in lead (version + date) or none.
- request_automatic_soft_pull pulls only for Portfolio / Opted-in; anyone else
  gets a rep task and no pull.
- _soft_pull_lock is keyed to the household, so concurrent requests for either
  spouse admit one pull, whichever endpoint they come through.
"""

import datetime
import json
import os
import threading
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sales_app.auto_soft_pull import request_automatic_soft_pull
from sales_app.models import (
    ClientConsentBasis,
    ClientOwner,
    FinancialStatus,
    HouseholdMember,
    PreFiPrequalification,
    SoftPullConsentTask,
    SoftPullEntry,
    Users,
)
from sales_app.tests.test_household_soft_pull import (
    MAPPED_ROW,
    PREFI_RESPONSE,
    link,
    make_fin,
)
from sales_app.utils.prefi.errors import PreFiError
from sales_app.views import _soft_pull_lock

PULL_SECRET = "pull-secret-for-tests"
CONSENT_IP = "198.51.100.7"


def make_lead(user_id, first_name="Dana"):
    return Users.objects.create(
        user_id=user_id,
        first_name=first_name,
        last_name="Tester",
        email=f"{user_id}@example.com",
        phone_number="2025550147",
        address="14 COPPER LOOP",
        zip_code=27332,
    )


def mark(user_id, basis, **extra):
    return ClientConsentBasis.objects.create(user_id=user_id, basis=basis, **extra)


class ConsentBasisTests(TestCase):
    def test_a_client_with_no_row_has_no_basis(self):
        basis = ClientConsentBasis.for_user(424242)
        self.assertEqual(basis.basis, ClientConsentBasis.Basis.NONE)
        self.assertFalse(basis.allows_automatic_pull)

    def test_a_new_row_defaults_to_none(self):
        self.assertEqual(
            ClientConsentBasis.objects.create(user_id=1).basis,
            ClientConsentBasis.Basis.NONE,
        )

    def test_portfolio_and_opted_in_allow_an_automatic_pull(self):
        self.assertTrue(mark(1, "portfolio").allows_automatic_pull)
        self.assertTrue(
            mark(
                2, "opted_in", consent_version="optin-v1", consent_date=timezone.now()
            ).allows_automatic_pull
        )

    def test_opted_in_without_version_and_date_is_refused_by_the_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            mark(1, "opted_in", consent_version="optin-v1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            mark(2, "opted_in", consent_date=timezone.now())

    def test_opted_in_without_version_and_date_fails_validation(self):
        with self.assertRaises(ValidationError):
            ClientConsentBasis(user_id=1, basis="opted_in").full_clean()


@patch.dict(os.environ, {"AUTO_SOFT_PULL_CONSENT_IP": CONSENT_IP})
@patch("sales_app.utils.prefi.mapping.to_soft_pull_rows", return_value=[MAPPED_ROW])
@patch("sales_app.views.prefi_client.prequalify", return_value=PREFI_RESPONSE)
class AutomaticSoftPullGateTests(TestCase):
    def setUp(self):
        make_lead(7001)
        make_fin(7001)

    def test_no_basis_opens_a_rep_task_and_pulls_nothing(self, prequalify, _rows):
        ClientOwner.objects.create(
            user_id=7001, owner_rep_id=9, owner_username="lo.smith", source="test"
        )
        self.assertEqual(
            request_automatic_soft_pull(7001, reason="lien_reconciliation"), "task"
        )
        prequalify.assert_not_called()
        self.assertFalse(PreFiPrequalification.objects.exists())
        task = SoftPullConsentTask.objects.get(user_id=7001)
        self.assertEqual(task.reason, "lien_reconciliation")
        self.assertEqual(task.owner_username, "lo.smith")

    def test_a_second_trigger_does_not_open_a_second_task(self, prequalify, _rows):
        request_automatic_soft_pull(7001, reason="lien_reconciliation")
        request_automatic_soft_pull(7001, reason="confidence_score")
        self.assertEqual(SoftPullConsentTask.objects.filter(user_id=7001).count(), 1)
        prequalify.assert_not_called()

    def test_an_explicit_none_row_is_the_same_as_no_row(self, prequalify, _rows):
        mark(7001, "none")
        self.assertEqual(request_automatic_soft_pull(7001, reason="x"), "task")
        prequalify.assert_not_called()

    def test_portfolio_pulls_and_files_the_basis(self, prequalify, _rows):
        mark(7001, "portfolio")
        self.assertEqual(
            request_automatic_soft_pull(7001, reason="lien_reconciliation"), "pulled"
        )
        prequalify.assert_called_once()
        self.assertEqual(prequalify.call_args.kwargs["consent_ip"], CONSENT_IP)
        record = PreFiPrequalification.objects.get(user_id=7001)
        self.assertEqual(record.disclaimer_version, "portfolio")
        self.assertEqual(record.requested_by, "auto:lien_reconciliation")
        self.assertTrue(SoftPullEntry.objects.filter(user_id=7001).exists())
        self.assertFalse(SoftPullConsentTask.objects.exists())

    def test_opted_in_pulls_under_the_signed_version_and_date(self, prequalify, _rows):
        signed = timezone.make_aware(datetime.datetime(2026, 9, 1, 10, 0))
        mark(7001, "opted_in", consent_version="optin-v1", consent_date=signed)
        self.assertEqual(request_automatic_soft_pull(7001, reason="x"), "pulled")
        record = PreFiPrequalification.objects.get(user_id=7001)
        self.assertEqual(record.disclaimer_version, "optin-v1")
        self.assertEqual(record.consent_date, signed)
        self.assertEqual(
            prequalify.call_args.kwargs["consent_date"],
            timezone.localtime(signed).isoformat(timespec="seconds"),
        )

    def test_without_a_configured_consent_ip_nothing_is_pulled(self, prequalify, _rows):
        mark(7001, "portfolio")
        with patch.dict(os.environ, {"AUTO_SOFT_PULL_CONSENT_IP": ""}):
            self.assertEqual(
                request_automatic_soft_pull(7001, reason="x"), "not_configured"
            )
        prequalify.assert_not_called()

    def test_the_household_cooldown_applies_to_automatic_pulls(self, prequalify, _rows):
        make_lead(7002, "Sam")
        link(7001, 7002)
        mark(7001, "portfolio")
        # The spouse was pulled an hour ago: the joint accounts are fresh.
        PreFiPrequalification.objects.create(
            user_id=7002,
            requested_by="rep",
            consent_ip="203.0.113.1",
            consent_date=timezone.now(),
            disclaimer_version="v4",
            status="Success",
        )
        self.assertEqual(request_automatic_soft_pull(7001, reason="x"), "cooldown")
        prequalify.assert_not_called()


# See TestPrefiAutosave: SECURE_SSL_REDIRECT would 301 the test client.
@override_settings(SECURE_SSL_REDIRECT=False)
@patch.dict(
    os.environ,
    {"CLIENT_SOFT_PULL_SECRET": PULL_SECRET, "AUTO_SOFT_PULL_CONSENT_IP": CONSENT_IP},
)
class SpouseRequestsAreAdmittedOnceTests(TransactionTestCase):
    """Real concurrency: each request runs on its own database connection, so
    the advisory lock is contended exactly as it is between two web workers.

    TransactionTestCase because the second connection must see the first's
    rows. users and financial_status are managed=False and are not flushed
    between tests, so they are deleted by hand.
    """

    A, B = 7101, 7102

    def setUp(self):
        make_lead(self.A, "Alex")
        make_lead(self.B, "Blair")
        self.household = link(self.A, self.B)

    def tearDown(self):
        Users.objects.filter(user_id__in=[self.A, self.B]).delete()
        FinancialStatus.objects.filter(user_id__in=[self.A, self.B]).delete()

    def refresh(self, user_id):
        return self.client.post(
            reverse("client_soft_pull_refresh", args=[user_id]),
            data=json.dumps({"consent": True, "consent_ip": "203.0.113.9"}),
            content_type="application/json",
            HTTP_X_GOODLOAN_SERVICE_TOKEN=PULL_SECRET,
        )

    def test_two_spouses_refreshing_at_once_produce_one_admission(self):
        in_vendor, release = threading.Event(), threading.Event()

        def slow_vendor(**_kwargs):
            in_vendor.set()
            release.wait(10)
            # A vendor failure ends the request right after the audit row,
            # which is all this test needs; persistence is tested elsewhere.
            raise PreFiError("declined")

        responses = {}

        def spouse_a():
            try:
                responses["a"] = self.refresh(self.A)
            finally:
                connection.close()

        with patch(
            "sales_app.views.prefi_client.prequalify", side_effect=slow_vendor
        ) as vendor:
            first = threading.Thread(target=spouse_a)
            first.start()
            self.assertTrue(in_vendor.wait(10), "spouse A never reached the vendor")
            # Spouse A's pull is in flight and holds the household lock.
            responses["b"] = self.refresh(self.B)
            release.set()
            first.join(10)

        self.assertEqual(responses["b"].status_code, 409)
        self.assertEqual(responses["b"].json(), {"status": "in_progress"})
        self.assertEqual(responses["a"].status_code, 422)
        self.assertEqual(vendor.call_count, 1)
        self.assertEqual(
            list(PreFiPrequalification.objects.values_list("user_id", flat=True)),
            [self.A],
        )

    def test_every_pull_path_waits_on_the_same_household_lock(self):
        held, done = threading.Event(), threading.Event()

        def hold_lock_for_spouse_a():
            try:
                with _soft_pull_lock(self.A) as acquired:
                    self.assertTrue(acquired)
                    held.set()
                    done.wait(10)
            finally:
                connection.close()

        holder = threading.Thread(target=hold_lock_for_spouse_a)
        holder.start()
        try:
            self.assertTrue(held.wait(10))
            mark(self.B, "portfolio")
            with patch("sales_app.views.prefi_client.prequalify") as vendor:
                self.assertEqual(self.refresh(self.B).status_code, 409)
                self.assertEqual(
                    request_automatic_soft_pull(self.B, reason="x"), "in_progress"
                )
            vendor.assert_not_called()
        finally:
            done.set()
            holder.join(10)

    def test_a_client_in_no_household_locks_only_themself(self):
        HouseholdMember.objects.filter(household=self.household).update(
            unlinked_at=timezone.now()
        )
        held, done = threading.Event(), threading.Event()

        def hold_lock_for_a():
            try:
                with _soft_pull_lock(self.A):
                    held.set()
                    done.wait(10)
            finally:
                connection.close()

        holder = threading.Thread(target=hold_lock_for_a)
        holder.start()
        try:
            self.assertTrue(held.wait(10))
            with _soft_pull_lock(self.B) as acquired:
                self.assertTrue(acquired)
        finally:
            done.set()
            holder.join(10)
