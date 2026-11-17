"""Consent ledger (WEB-03 / LAM-06): append-only tables, lead intake, and the
consent record on client-triggered soft pulls."""

import json
import os
from unittest.mock import patch

from django.db import DatabaseError, connection, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sales_app.consent_texts import ensure_seeded_consent_texts
from sales_app.models import (
    AppendOnlyError,
    ConsentKind,
    LeadConsentRecord,
    LeadConsentText,
    PreFiPrequalification,
    Users,
)
from sales_app.utils.prefi.errors import PreFiError
from sales_app.views import PREFI_DISCLAIMER_VERSION_CLIENT_UNRECORDED

MARKETING_PLACEHOLDER = "lead-mkt-v2-draft"
CREDIT_PULL_PLACEHOLDER = "lead-pull-v2-draft"
DASHBOARD_PLACEHOLDER = "dashpull-PLACEHOLDER"

LEAD_SECRET = "lead-secret-for-tests"
PULL_SECRET = "pull-secret-for-tests"


class SeededTextsTestCase(TestCase):
    """Re-seeds the 0058 texts per class. A TransactionTestCase anywhere in the
    suite flushes them, and the CI database is kept between runs, so a test
    that only trusts the migration passes once and then fails on every later
    run."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        ensure_seeded_consent_texts()


def text(version):
    return LeadConsentText.objects.get(pk=version)


def make_text(version, kind, template, approved=False):
    t = LeadConsentText.objects.create(
        version=version,
        kind=kind,
        template=template,
        sha256=LeadConsentText.hash_template(template),
    )
    if approved:
        t.approve("counsel@example.test")
    return t


def browser_record(t, checked=True, **extra):
    return {
        "text_version": t.version,
        "text_hash": t.sha256,
        "checked": checked,
        "timestamp": "2026-10-20T15:04:05.000Z",
        **extra,
    }


class PlaceholderTextsTests(SeededTextsTestCase):
    def test_seeded_unapproved_with_matching_hashes(self):
        for version, kind in (
            (MARKETING_PLACEHOLDER, ConsentKind.MARKETING_CONTACT),
            (CREDIT_PULL_PLACEHOLDER, ConsentKind.CREDIT_PULL),
            (DASHBOARD_PLACEHOLDER, ConsentKind.SOFT_PULL_AUTHORIZATION),
        ):
            t = text(version)
            self.assertEqual(t.kind, kind)
            self.assertFalse(t.approved)
            self.assertIn("PLACEHOLDER", t.notes)
            self.assertEqual(t.sha256, LeadConsentText.hash_template(t.template))

    def test_dashboard_hash_matches_the_lambda(self):
        # lambdas softPullRefresh CONSENT_TEXTS["dashpull-PLACEHOLDER"]
        self.assertEqual(
            text(DASHBOARD_PLACEHOLDER).sha256,
            "ea1716e68ae1cb9f9fb4fc903fd876ad56f7f1b9a4151d9ac67e6131544e4d10",
        )


class AppendOnlyTests(SeededTextsTestCase):
    def setUp(self):
        self.t = make_text("test-v1", ConsentKind.MARKETING_CONTACT, "Words {BUTTON}.")
        self.r = LeadConsentRecord.objects.create(
            text=self.t,
            kind=self.t.kind,
            text_hash=self.t.sha256,
            checked=True,
            client_timestamp=timezone.now(),
            source="lander",
            phone_e164="+12025550147",
        )

    def test_text_hash_must_match(self):
        with self.assertRaises(ValueError):
            LeadConsentText.objects.create(
                version="bad", kind="marketing_contact", template="x", sha256="0" * 64
            )

    def test_orm_refuses_updates_and_deletes(self):
        self.r.checked = False
        with self.assertRaises(AppendOnlyError):
            self.r.save()
        with self.assertRaises(AppendOnlyError):
            self.r.delete()
        with self.assertRaises(AppendOnlyError):
            LeadConsentRecord.objects.filter(pk=self.r.pk).update(checked=False)
        with self.assertRaises(AppendOnlyError):
            LeadConsentRecord.objects.all().delete()
        self.t.template = "Other words {BUTTON}."
        with self.assertRaises(AppendOnlyError):
            self.t.save()
        with self.assertRaises(AppendOnlyError):
            self.t.delete()

    def _raw(self, sql, params=()):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(sql, params)

    def test_database_refuses_raw_update_and_delete_of_records(self):
        with self.assertRaises(DatabaseError):
            self._raw(
                "UPDATE lead_consent_records SET checked = false WHERE id = %s",
                [self.r.pk],
            )
        with self.assertRaises(DatabaseError):
            self._raw("DELETE FROM lead_consent_records WHERE id = %s", [self.r.pk])
        self.assertTrue(LeadConsentRecord.objects.get(pk=self.r.pk).checked)

    def test_database_refuses_raw_text_edits_and_deletes(self):
        with self.assertRaises(DatabaseError):
            self._raw(
                "UPDATE lead_consent_texts SET template = 'x' WHERE version = %s",
                [self.t.pk],
            )
        with self.assertRaises(DatabaseError):
            self._raw("DELETE FROM lead_consent_texts WHERE version = %s", [self.t.pk])

    def test_approval_is_the_one_permitted_change_and_is_one_way(self):
        self.t.approve("counsel@example.test")
        self.t.refresh_from_db()
        self.assertTrue(self.t.approved)
        self.assertEqual(self.t.approved_by, "counsel@example.test")
        self.assertIsNotNone(self.t.approved_at)
        with self.assertRaises(DatabaseError):
            self._raw(
                "UPDATE lead_consent_texts SET approved = false WHERE version = %s",
                [self.t.pk],
            )


@override_settings(SECURE_SSL_REDIRECT=False)
@patch.dict(os.environ, {"LEAD_CONSENT_SECRET": LEAD_SECRET})
class LeadConsentIntakeTests(SeededTextsTestCase):
    url = "/consent/lead/"

    def post(self, body, token=LEAD_SECRET):
        headers = {"HTTP_X_GOODLOAN_SERVICE_TOKEN": token} if token else {}
        return self.client.post(
            self.url, data=json.dumps(body), content_type="application/json", **headers
        )

    def lander_body(self, **overrides):
        body = {
            "source": "lander",
            "phone_e164": "+12025550147",
            "email": "jordan@example.com",
            "ip": "203.0.113.7",
            "user_agent": "Mozilla/5.0 test",
            "request_id": "req-1",
            "consent": {
                "marketing_contact": browser_record(
                    text(MARKETING_PLACEHOLDER),
                    checked=False,
                    page_url="https://www.goodloan.ai/go",
                    button_label="Get my free dashboard",
                ),
                "credit_pull": browser_record(
                    text(CREDIT_PULL_PLACEHOLDER),
                    page_url="https://www.goodloan.ai/go",
                    button_label="Get my free dashboard",
                ),
            },
        }
        body.update(overrides)
        return body

    def test_url_name(self):
        self.assertEqual(reverse("lead_consent_intake"), self.url)

    def test_refuses_without_the_service_token(self):
        self.assertEqual(self.post(self.lander_body(), token=None).status_code, 403)
        self.assertEqual(self.post(self.lander_body(), token="wrong").status_code, 403)
        self.assertEqual(LeadConsentRecord.objects.count(), 0)

    def test_refuses_when_the_secret_is_not_configured(self):
        with patch.dict(os.environ, {"LEAD_CONSENT_SECRET": ""}):
            self.assertEqual(self.post(self.lander_body()).status_code, 403)

    def test_stores_one_row_per_consent_including_refusals(self):
        response = self.post(self.lander_body())
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(len(response.json()["stored"]), 2)

        marketing = LeadConsentRecord.objects.get(kind="marketing_contact")
        self.assertFalse(marketing.checked)
        self.assertEqual(marketing.text_id, MARKETING_PLACEHOLDER)
        self.assertEqual(marketing.source, "lander")
        self.assertEqual(marketing.phone_e164, "+12025550147")
        self.assertEqual(marketing.ip_address, "203.0.113.7")
        self.assertEqual(marketing.user_agent, "Mozilla/5.0 test")
        self.assertEqual(marketing.button_label, "Get my free dashboard")
        self.assertEqual(marketing.page_url, "https://www.goodloan.ai/go")
        self.assertEqual(marketing.request_id, "req-1")
        self.assertEqual(
            marketing.client_timestamp.isoformat(), "2026-10-20T15:04:05+00:00"
        )
        self.assertTrue(LeadConsentRecord.objects.get(kind="credit_pull").checked)

    def test_signup_form_sends_marketing_only_and_ipv6_is_fine(self):
        body = self.lander_body(source="signup", ip="2001:db8::1")
        del body["consent"]["credit_pull"]
        self.assertEqual(self.post(body).status_code, 201)
        self.assertEqual(LeadConsentRecord.objects.get().ip_address, "2001:db8::1")

    def test_one_bad_record_stores_nothing(self):
        body = self.lander_body()
        body["consent"]["credit_pull"]["text_hash"] = "f" * 64
        self.assertEqual(self.post(body).status_code, 400)
        self.assertEqual(LeadConsentRecord.objects.count(), 0)

    def test_refuses_bad_input(self):
        cases = {
            "unknown version": lambda b: b["consent"]["marketing_contact"].update(
                text_version="nope"
            ),
            "wrong kind": lambda b: b["consent"].update(
                marketing_contact=browser_record(text(CREDIT_PULL_PLACEHOLDER))
            ),
            "no marketing": lambda b: b["consent"].pop("marketing_contact"),
            "unknown kind": lambda b: b["consent"].update(other={}),
            "bad phone": lambda b: b.update(phone_e164="202-555-0147"),
            "bad source": lambda b: b.update(source="dashboard"),
            "no ip": lambda b: b.update(ip=""),
            "bad ip": lambda b: b.update(ip="not-an-ip"),
            "naive timestamp": lambda b: b["consent"]["marketing_contact"].update(
                timestamp="2026-10-20T15:04:05"
            ),
            "checked not bool": lambda b: b["consent"]["marketing_contact"].update(
                checked="yes"
            ),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                body = self.lander_body()
                mutate(body)
                self.assertEqual(self.post(body).status_code, 400)
        self.assertEqual(LeadConsentRecord.objects.count(), 0)


@override_settings(SECURE_SSL_REDIRECT=False)
@patch.dict(os.environ, {"CLIENT_SOFT_PULL_SECRET": PULL_SECRET})
class ClientSoftPullConsentTests(SeededTextsTestCase):
    """LAM-06 on the portal side. The vendor call is mocked to fail, so each
    request stops right after the prefi audit row is written -- enough to see
    what the row records, without the persistence path."""

    def setUp(self):
        self.user = Users.objects.create(
            user_id=880001,
            first_name="Jordan",
            last_name="Rivera",
            email="jordan@example.com",
            phone_number="2025550147",
            address="1 Main St",
            zip_code=78701,
        )
        self.url = reverse("client_soft_pull_refresh", args=[self.user.user_id])
        self.approved = make_text(
            "dashpull-test-v1",
            ConsentKind.SOFT_PULL_AUTHORIZATION,
            "Approved test authorization.",
            approved=True,
        )

    def post(self, body):
        return self.client.post(
            self.url,
            data=json.dumps(body),
            content_type="application/json",
            HTTP_X_GOODLOAN_SERVICE_TOKEN=PULL_SECRET,
        )

    def lambda_body(self, t, **record_overrides):
        record = {
            "source": "dashboard",
            "text_version": t.version,
            "text_hash": t.sha256,
            "checked": True,
            "client_timestamp": "2026-10-20T15:04:05.000Z",
            "received_at": "2026-10-20T15:04:06+00:00",
            "ip": "2001:db8::42",
            "user_agent": "Mozilla/5.0 dashboard",
            **record_overrides,
        }
        return {
            "consent": True,
            "disclaimer_version": t.version,
            "consent_ip": record["ip"],
            "consent_record": record,
        }

    @override_settings(REQUIRE_CONSENT_RECORD=True)
    @patch("sales_app.views.prefi_client.prequalify")
    def test_required_record_missing_is_400_and_nothing_billed(self, prequalify):
        response = self.post({"consent": True, "consent_ip": "203.0.113.7"})
        self.assertEqual(response.status_code, 400)
        prequalify.assert_not_called()
        self.assertFalse(PreFiPrequalification.objects.exists())

    @patch("sales_app.views.prefi_client.prequalify", side_effect=PreFiError("x"))
    def test_flag_off_without_record_runs_and_no_longer_claims_signup_v1(
        self, prequalify
    ):
        response = self.post({"consent": True, "consent_ip": "203.0.113.7"})
        self.assertEqual(response.status_code, 422)
        prequalify.assert_called_once()
        row = PreFiPrequalification.objects.get(user_id=self.user.user_id)
        self.assertEqual(
            row.disclaimer_version, PREFI_DISCLAIMER_VERSION_CLIENT_UNRECORDED
        )
        self.assertNotEqual(row.disclaimer_version, "signup-v1")
        self.assertIsNone(row.consent_record)

    @override_settings(REQUIRE_CONSENT_RECORD=True)
    @patch("sales_app.views.prefi_client.prequalify", side_effect=PreFiError("x"))
    def test_valid_record_is_stored_and_linked_with_an_ipv6_address(self, prequalify):
        response = self.post(self.lambda_body(self.approved))
        self.assertEqual(response.status_code, 422)
        record = LeadConsentRecord.objects.get()
        self.assertEqual(record.kind, ConsentKind.SOFT_PULL_AUTHORIZATION)
        self.assertEqual(record.source, "dashboard")
        self.assertEqual(record.user_id, self.user.user_id)
        self.assertEqual(record.ip_address, "2001:db8::42")
        self.assertEqual(record.user_agent, "Mozilla/5.0 dashboard")
        self.assertTrue(record.checked)

        row = PreFiPrequalification.objects.get(user_id=self.user.user_id)
        self.assertEqual(row.disclaimer_version, "dashpull-test-v1")
        self.assertEqual(row.consent_record_id, record.pk)
        self.assertEqual(row.consent_ip, "2001:db8::42")
        self.assertEqual(prequalify.call_args.kwargs["consent_ip"], "2001:db8::42")

    @patch("sales_app.views.prefi_client.prequalify")
    def test_invalid_records_are_refused_even_with_the_flag_off(self, prequalify):
        placeholder = text(DASHBOARD_PLACEHOLDER)
        cases = {
            "unapproved placeholder": self.lambda_body(placeholder),
            "hash mismatch": self.lambda_body(self.approved, text_hash="a" * 64),
            "not ticked": self.lambda_body(self.approved, checked=False),
            "unknown version": self.lambda_body(self.approved, text_version="nope"),
            "lead text, not a pull text": self.lambda_body(
                text(CREDIT_PULL_PLACEHOLDER)
            ),
            "no timestamp": self.lambda_body(self.approved, client_timestamp=None),
        }
        for name, body in cases.items():
            with self.subTest(name):
                self.assertEqual(self.post(body).status_code, 400)
        prequalify.assert_not_called()
        self.assertFalse(LeadConsentRecord.objects.exists())
        self.assertFalse(PreFiPrequalification.objects.exists())

    @override_settings(REQUIRE_CONSENT_RECORD=True, ALLOW_UNAPPROVED_CONSENT_TEXT=True)
    @patch("sales_app.views.prefi_client.prequalify", side_effect=PreFiError("x"))
    def test_test_environments_can_allow_the_placeholder(self, prequalify):
        response = self.post(self.lambda_body(text(DASHBOARD_PLACEHOLDER)))
        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            PreFiPrequalification.objects.get().disclaimer_version,
            DASHBOARD_PLACEHOLDER,
        )
