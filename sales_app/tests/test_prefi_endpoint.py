"""Tests for the Pre-Fi consent record and (later) the endpoint.

Unlike test_prefi_client / test_prefi_mapping, this module DOES need a
database: it writes a consent row. Before running it, confirm
DB_HOST_FOR_TEST=localhost -- this repo's TEST_RUNNER forces keepdb=True and
the checked-in .env points DB_HOST at the production RDS.
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.models import (
    FinancialStatus,
    PreFiPrequalification,
    SoftPullEntry,
    Users,
)
from sales_app.utils.prefi.errors import PreFiError

FIXTURE = Path(__file__).parent / "fixtures" / "prefi_sample_response.json"
User = get_user_model()


class TestPreFiPrequalificationModel(TestCase):
    databases = ["default", "for_auth"]

    def test_stores_consent_and_transaction(self):
        rec = PreFiPrequalification.objects.create(
            user_id=42,
            requested_by="rep@example.com",
            consent_ip="172.56.0.42",
            consent_date="2026-07-20T09:50:38-07:00",
            disclaimer_version="v1",
            prequalification_id=1111111111,
            credit_freeze=False,
            fico_score=800,
            status="Success",
        )
        self.assertEqual(rec.prequalification_id, 1111111111)
        self.assertEqual(rec.consent_ip, "172.56.0.42")
        self.assertIsNotNone(rec.created_at)


# settings.SECURE_SSL_REDIRECT is True for production, so SecurityMiddleware
# 301s every test-client request before the view runs. Subclasses inherit
# _overridden_settings, so decorating the base covers all of them. Same fix as
# TestHouseholdView in test_household_linking.py.
@override_settings(SECURE_SSL_REDIRECT=False)
class PrefiEndpointBase(TestCase):
    """Shared login/OTP/lead setup. Subclass for setUp reuse WITHOUT
    inheriting another class's test methods (which would re-run them)."""

    databases = ["default", "for_auth"]

    def setUp(self):
        # auth_app.signals.log_user_login writes a NOT-NULL ip_address on every
        # user_logged_in. It binds DEBUG at import (`from sales_app.settings
        # import DEBUG`), so override_settings can't reach it; the test client's
        # force_login builds a request with no REMOTE_ADDR, so the insert fails.
        # Patch the module constant to True -- exactly the signal's own "don't
        # log while developing/testing" intent. Pure test-client artifact: in
        # production DEBUG is False and real requests always carry an IP.
        self.debug_patch = patch("auth_app.signals.DEBUG", True)
        self.debug_patch.start()
        self.addCleanup(self.debug_patch.stop)

        # Enforce2FAMiddleware redirects any authenticated user with no
        # confirmed OTP device to two_factor:setup, so every authenticated HTTP
        # test must attach a confirmed device and patch devices_for_user.
        self.staff = User.objects.create_user(
            username="rep", password="TestPass123!@#", email="rep@example.com"
        )
        self.client.force_login(self.staff)
        self.otp_device = TOTPDevice.objects.create(
            user=self.staff, name="default", confirmed=True
        )
        self.otp_patch = patch(
            "sales_app.middleware.devices_for_user", return_value=[self.otp_device]
        )
        self.otp_patch.start()
        self.addCleanup(self.otp_patch.stop)

        # Opening the soft-pull page pulls the title record from the paid vendor.
        pull_patch = patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)

        self.user = Users.objects.create(
            first_name="John",
            last_name="Smith",
            email="john.smith@example.com",
            phone_number="1234567890",
        )
        self.url = reverse("prefi_prequalify", args=[self.user.user_id])
        self.body = {"consent": True, "disclaimer_version": "v2"}


class TestPreFiEndpoint(PrefiEndpointBase):
    def test_requires_login(self):
        self.client.logout()
        resp = self.client.post(
            self.url, data=json.dumps(self.body), content_type="application/json"
        )
        self.assertIn(resp.status_code, (302, 403))

    def test_rejects_missing_consent(self):
        resp = self.client.post(
            self.url,
            data=json.dumps({"consent": False, "disclaimer_version": "v1"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("consent", resp.json()["error"].lower())

    @patch("sales_app.views.prefi_client.prequalify")
    def test_returns_rows_and_writes_no_soft_pull_entries(self, mock_prequalify):
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())

        resp = self.client.post(
            self.url, data=json.dumps(self.body), content_type="application/json"
        )

        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(len(payload["rows"]), 1)
        self.assertTrue(payload["rows"][0]["client_token"].startswith("prefi_"))
        self.assertEqual(payload["summary"]["fico"], 800)
        self.assertFalse(payload["summary"]["credit_freeze"])
        # the endpoint must never persist soft-pull rows
        self.assertEqual(SoftPullEntry.objects.count(), 0)

    @patch("sales_app.views.prefi_client.prequalify")
    def test_numeric_zip_code_does_not_crash(self, mock_prequalify):
        """A lead whose ZIP is stored numerically (int, as some prod rows are)
        must not blow up the endpoint -- lead fields are coerced to strings
        before .strip(). Regression for AttributeError: 'int' has no 'strip'."""
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())
        lead = self.user
        lead.zip_code = 19047  # int, not a string
        lead.address = "18 OXFORD DR"
        lead.city = "LANGHORNE"
        lead.state = "PA"
        with patch("sales_app.views.Users.objects.get", return_value=lead):
            resp = self.client.post(
                self.url, data=json.dumps(self.body), content_type="application/json"
            )
        self.assertEqual(resp.status_code, 200)
        # the vendor received a coerced string ZIP, not an int
        self.assertEqual(mock_prequalify.call_args.kwargs["zip_code"], "19047")

    @patch("sales_app.views.prefi_client.prequalify")
    def test_truncated_leading_zero_zip_is_padded_for_vendor(self, mock_prequalify):
        """EXSTNGIMPL-323: numeric/truncated Northeast ZIPs must reach PreFi padded."""
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())
        lead = self.user
        lead.zip_code = 1720  # was "01720" before spreadsheet coercion
        lead.address = "1 MAIN ST"
        lead.city = "ACTON"
        lead.state = "MA"
        with patch("sales_app.views.Users.objects.get", return_value=lead):
            resp = self.client.post(
                self.url, data=json.dumps(self.body), content_type="application/json"
            )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mock_prequalify.call_args.kwargs["zip_code"], "01720")

    @patch("sales_app.views.prefi_client.prequalify")
    def test_records_consent_with_ip_and_actor(self, mock_prequalify):
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())

        self.client.post(
            self.url,
            data=json.dumps(self.body),
            content_type="application/json",
            REMOTE_ADDR="203.0.113.9",
        )

        rec = PreFiPrequalification.objects.get(user_id=self.user.user_id)
        self.assertEqual(rec.consent_ip, "203.0.113.9")
        self.assertEqual(rec.requested_by, "rep")
        self.assertEqual(rec.prequalification_id, 1111111111)
        self.assertEqual(rec.fico_score, 800)
        self.assertEqual(rec.status, "Success")
        self.assertEqual(rec.disclaimer_version, "v2")

    @patch("sales_app.views.prefi_client.prequalify")
    def test_sends_consent_ip_to_the_vendor(self, mock_prequalify):
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())

        self.client.post(
            self.url,
            data=json.dumps(self.body),
            content_type="application/json",
            REMOTE_ADDR="203.0.113.9",
        )

        self.assertEqual(mock_prequalify.call_args[1]["consent_ip"], "203.0.113.9")

    @patch("sales_app.views.prefi_client.prequalify")
    def test_vendor_failure_returns_422_and_is_still_recorded(self, mock_prequalify):
        mock_prequalify.side_effect = PreFiError("No credit file found")

        resp = self.client.post(
            self.url, data=json.dumps(self.body), content_type="application/json"
        )

        self.assertEqual(resp.status_code, 422)
        self.assertIn("No credit file found", resp.json()["error"])
        # a failed pull is still an inquiry -- the consent record must exist
        rec = PreFiPrequalification.objects.get(user_id=self.user.user_id)
        self.assertEqual(rec.status, "Failure")

    def test_missing_contact_details_short_circuits_before_the_vendor(self):
        bare = Users.objects.create(first_name="No", last_name="Contact")
        url = reverse("prefi_prequalify", args=[bare.user_id])
        resp = self.client.post(
            url, data=json.dumps(self.body), content_type="application/json"
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("email", resp.json()["error"].lower())


VIABILITY = Path(__file__).parent / "fixtures" / "prefi_viability_sample.txt"


class TestSoftPullSaveIdempotency(PrefiEndpointBase):
    """Re-running a Pre-Fi pull must refresh rows, not duplicate them.

    Reuses the base login/OTP/lead setUp. Hits the existing
    save_soft_pull_entry path -- the same one a rep uses after reviewing the
    returned rows.
    """

    def _post_entries(self, new_entries):
        url = reverse("save_soft_pull_entry", args=[self.user.user_id])
        return self.client.post(
            url,
            data=json.dumps({"new_entries": new_entries}),
            content_type="application/json",
        )

    def test_new_entry_persists_tradeline_metadata(self):
        SoftPullEntry.objects.filter(user_id=self.user.user_id).delete()
        self._post_entries(
            [
                {
                    "category": "revolving",
                    "subcategory": "credit_card",
                    "account_name": "EXAMPLE CARD",
                    "balance_amount": 100,
                    "payment_amount": 10,
                    "credit_limit": 500,
                    "account_responsibility": "I",
                    "account_mask": "X9968",
                    "source": "prefi",
                    "client_token": "prefi_abc123",
                    "flag_for_including": True,
                }
            ]
        )
        entry = SoftPullEntry.objects.get(user_id=self.user.user_id)
        self.assertEqual(entry.subcategory, "credit_card")
        self.assertEqual(entry.account_mask, "X9968")
        self.assertEqual(entry.source, "prefi")
        self.assertEqual(entry.client_token, "prefi_abc123")

    def test_repulling_the_same_token_updates_instead_of_duplicating(self):
        SoftPullEntry.objects.filter(user_id=self.user.user_id).delete()
        row = {
            "category": "revolving",
            "subcategory": "credit_card",
            "account_name": "EXAMPLE CARD",
            "balance_amount": 100,
            "payment_amount": 10,
            "client_token": "prefi_abc123",
            "flag_for_including": True,
        }
        self._post_entries([row])
        self._post_entries([{**row, "balance_amount": 250}])

        entries = SoftPullEntry.objects.filter(user_id=self.user.user_id)
        self.assertEqual(entries.count(), 1)
        self.assertEqual(entries.first().balance_amount, 250)

    def test_rows_without_a_token_still_create(self):
        """Manual rep entry has no token and must keep working."""
        SoftPullEntry.objects.filter(user_id=self.user.user_id).delete()
        manual = {
            "category": "revolving",
            "account_name": "TYPED BY REP",
            "balance_amount": 50,
            "payment_amount": 5,
        }
        self._post_entries([manual])
        self._post_entries([manual])
        self.assertEqual(
            SoftPullEntry.objects.filter(user_id=self.user.user_id).count(), 2
        )


class TestPrefiEndpointTradelines(PrefiEndpointBase):
    """The prequalify endpoint returns tradeline rows and records fico_range."""

    @patch("sales_app.views.prefi_client.prequalify")
    def test_tradelines_reach_the_response(self, mock_prequalify):
        viability = VIABILITY.read_text(encoding="utf-8")
        mock_prequalify.return_value = {
            "Status": "Success",
            "Offers": [{"Score": "680-700"}],
        }
        with patch("sales_app.utils.prefi.report._pdf_text", return_value=viability):
            resp = self.client.post(
                self.url,
                data=json.dumps(self.body),
                content_type="application/json",
            )
        rows = resp.json()["rows"]
        self.assertIn("auto_loan", [r["category"] for r in rows])
        self.assertIn("credit_card", [r["subcategory"] for r in rows])

    @patch("sales_app.views.prefi_client.prequalify")
    def test_fico_range_is_recorded_verbatim(self, mock_prequalify):
        mock_prequalify.return_value = {
            "Status": "Success",
            "Offers": [{"Score": "680-700"}],
        }
        self.client.post(
            self.url,
            data=json.dumps(self.body),
            content_type="application/json",
        )
        record = PreFiPrequalification.objects.filter(user_id=self.user.user_id).latest(
            "id"
        )
        self.assertEqual(record.fico_range, "680-700")
        self.assertEqual(record.fico_score, 680)

    @patch("sales_app.views.prefi_client.prequalify")
    def test_unparseable_pdf_does_not_fail_the_pull(self, mock_prequalify):
        """Extraction failure is soft -- the pull still succeeds."""
        mock_prequalify.return_value = {
            "Status": "Success",
            "ViabilityReportPDF": "!!!",
        }
        resp = self.client.post(
            self.url,
            data=json.dumps(self.body),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)

    @patch("sales_app.views.prefi_client.prequalify")
    def test_rows_expose_every_key_the_ui_persists(self, mock_prequalify):
        """The UI stashes these as data-attrs and sends them back on save.
        If the endpoint stops emitting one, the UI silently drops it."""
        viability = VIABILITY.read_text(encoding="utf-8")
        mock_prequalify.return_value = {
            "Status": "Success",
            "Offers": [{"Score": "680-700"}],
        }
        with patch("sales_app.utils.prefi.report._pdf_text", return_value=viability):
            resp = self.client.post(
                self.url,
                data=json.dumps(self.body),
                content_type="application/json",
            )
        row = resp.json()["rows"][0]
        for key in (
            "account_name",
            "balance_amount",
            "payment_amount",
            "category",
            "subcategory",
            "credit_limit",
            "account_responsibility",
            "account_mask",
            "source",
            "flag_for_including",
            "client_token",
        ):
            self.assertIn(key, row, key)


class TestSoftPullPageExposesPrefiAttrs(PrefiEndpointBase):
    """A persisted Pre-Fi row must re-render its client_token (and the rest of
    its metadata) as data-attributes so that a *second* Pre-Fi pull on a freshly
    reloaded page recognizes the account and refreshes it instead of inserting a
    duplicate editable row. The dedup keys on `.entry-row[data-client-token]`.
    """

    def _post_entries(self, new_entries):
        url = reverse("save_soft_pull_entry", args=[self.user.user_id])
        return self.client.post(
            url,
            data=json.dumps({"new_entries": new_entries}),
            content_type="application/json",
        )

    def test_persisted_prefi_row_rerenders_client_token(self):
        self._post_entries(
            [
                {
                    "category": "revolving",
                    "subcategory": "credit_card",
                    "account_name": "EXAMPLE CARD",
                    "balance_amount": 100,
                    "payment_amount": 10,
                    "credit_limit": 500,
                    "account_responsibility": "I",
                    "account_mask": "X9968",
                    "source": "prefi",
                    "client_token": "prefi_abc123",
                    "flag_for_including": True,
                },
                # A manual rep row has no token and must NOT gain one.
                {
                    "category": "revolving",
                    "account_name": "TYPED BY REP",
                    "balance_amount": 50,
                    "payment_amount": 5,
                },
            ]
        )

        resp = self.client.get(reverse("soft_pull_view", args=[self.user.user_id]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()

        # The Pre-Fi row carries its full metadata so the DOM after reload
        # matches a freshly-inserted-then-saved row.
        self.assertIn('data-client-token="prefi_abc123"', html)
        self.assertIn('data-subcategory="credit_card"', html)
        self.assertIn('data-account-mask="X9968"', html)
        self.assertIn('data-source="prefi"', html)
        # Exactly one row (the Pre-Fi one) exposes a token; the manual row must
        # not, or it would pollute the re-pull dedup set.
        self.assertEqual(html.count("data-client-token="), 1)


class TestPropertyEntriesArePersisted(PrefiEndpointBase):
    """EXSTNGIMPL-313: the property grouping is kept, additively.

    docs/superpowers/specs/2026-09-01-dscr-property-entry-design.md
    """

    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_soft_pull_records_the_clients_properties(self, mock_prequalify):
        from sales_app.models import PropertyEntry

        mock_prequalify.return_value = json.loads(FIXTURE.read_text())

        resp = self.client.post(
            self.url, data=json.dumps(self.body), content_type="application/json"
        )

        self.assertEqual(resp.status_code, 200)
        row = PropertyEntry.objects.get(user_id=self.user.user_id)
        self.assertEqual(row.estimated_value, 444000)
        self.assertEqual(row.owner_names, "John Smith / Jane Smith")

    @patch("sales_app.views.prefi_client.prequalify")
    def test_the_clients_own_home_is_flagged_primary(self, mock_prequalify):
        """The lead's address lives in FOUR columns; the vendor sends one string.

        `users.address` is the street alone -- city, state and ZIP are separate
        columns -- while `Properties[].Address` carries all four across two
        lines. Comparing the street against the whole thing can never match, so
        is_primary was false for every property of every client in production
        (4 rows, 0 primary, two of them exact matches on the client's home).

        Asserted at the endpoint deliberately: the defect was the ARGUMENT the
        view passed, so a unit test on persist_property_entries -- which is
        handed a correct one-line address by hand -- passes either way.
        """
        from sales_app.models import PropertyEntry

        self.user.address = "14 Union St"
        self.user.city = "San Diego"
        self.user.state = "CA"
        self.user.zip_code = "92101"
        self.user.save()
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())

        resp = self.client.post(
            self.url, data=json.dumps(self.body), content_type="application/json"
        )

        self.assertEqual(resp.status_code, 200)
        row = PropertyEntry.objects.get(user_id=self.user.user_id)
        self.assertTrue(row.is_primary)

    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_property_that_is_not_the_clients_home_is_not_flagged(
        self, mock_prequalify
    ):
        """The other half of the pair: composing the address must not make
        everything match. A lead living somewhere else gets no primary flag."""
        from sales_app.models import PropertyEntry

        self.user.address = "99 Nowhere Rd"
        self.user.city = "Austin"
        self.user.state = "TX"
        self.user.zip_code = "78757"
        self.user.save()
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())

        resp = self.client.post(
            self.url, data=json.dumps(self.body), content_type="application/json"
        )

        self.assertEqual(resp.status_code, 200)
        row = PropertyEntry.objects.get(user_id=self.user.user_id)
        self.assertFalse(row.is_primary)

    @patch("sales_app.views.prefi_client.prequalify")
    def test_soft_pull_rows_are_unaffected_by_the_new_store(self, mock_prequalify):
        """The additive invariant, checked at the endpoint rather than the unit."""
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())

        resp = self.client.post(
            self.url, data=json.dumps(self.body), content_type="application/json"
        )

        payload = resp.json()
        self.assertEqual(len(payload["rows"]), 1)
        self.assertEqual(payload["summary"]["fico"], 800)
        self.assertEqual(SoftPullEntry.objects.count(), 0)

    @patch("sales_app.views.persist_property_entries")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_failed_property_write_does_not_cost_us_the_soft_pull(
        self, mock_prequalify, mock_persist
    ):
        """The inquiry is already billed and the consent row already written.

        No secondary write may turn a successful pull into an error page --
        the same reasoning the adverse-credit write is wrapped for.
        """
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())
        mock_persist.side_effect = RuntimeError("property write blew up")

        resp = self.client.post(
            self.url, data=json.dumps(self.body), content_type="application/json"
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["rows"]), 1)


class TestModeledSnapshotOnPull(PrefiEndpointBase):
    """Each successful pull keeps the client's modeled figures as they stood
    just before it, so the soft-pull harness gets exact modeled-vs-credit
    pairs instead of guessing from old DB snapshots."""

    def setUp(self):
        super().setUp()
        Users.objects.filter(pk=self.user.user_id).update(fico=640)
        FinancialStatus.objects.create(
            user_id=self.user.user_id,
            created_at=date(2026, 1, 22),
            new_term_with_goodloan=180,
            all_balances=Decimal("1.00"),
        )
        self.newest = FinancialStatus.objects.create(
            user_id=self.user.user_id,
            created_at=date(2026, 3, 10),
            new_term_with_goodloan=180,
            all_balances=Decimal("45210.50"),
            mortgage_current_rate=Decimal("6.125"),
        )

    @patch("sales_app.views.prefi_client.prequalify")
    def test_snapshot_holds_the_pre_pull_values(self, mock_prequalify):
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())

        resp = self.client.post(
            self.url, data=json.dumps(self.body), content_type="application/json"
        )

        self.assertEqual(resp.status_code, 200)
        snap = PreFiPrequalification.objects.get(
            user_id=self.user.user_id
        ).modeled_snapshot
        # The newest row (the one the profile renders), not the oldest.
        self.assertEqual(snap["financial_status_id"], self.newest.financial_status_id)
        self.assertEqual(snap["created_at"], "2026-03-10")
        self.assertEqual(Decimal(snap["all_balances"]), Decimal("45210.50"))
        # The client's FICO before the pull; the fixture's score is 800.
        self.assertEqual(snap["fico"], 640)
        self.assertFalse(snap["prior_soft_pull"])

    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_second_pull_is_flagged_as_prior_soft_pull(self, mock_prequalify):
        """The first pull's figures can be on the profile by the second pull,
        so the second pair is not a pure model-vs-credit comparison."""
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())

        for _ in range(2):
            self.client.post(
                self.url, data=json.dumps(self.body), content_type="application/json"
            )

        first, second = PreFiPrequalification.objects.filter(
            user_id=self.user.user_id
        ).order_by("id")
        self.assertFalse(first.modeled_snapshot["prior_soft_pull"])
        self.assertTrue(second.modeled_snapshot["prior_soft_pull"])

    @patch("sales_app.views._modeled_snapshot")
    @patch("sales_app.views.prefi_client.prequalify")
    def test_a_failed_capture_does_not_cost_us_the_soft_pull(
        self, mock_prequalify, mock_snapshot
    ):
        mock_prequalify.return_value = json.loads(FIXTURE.read_text())
        mock_snapshot.side_effect = RuntimeError("snapshot blew up")

        resp = self.client.post(
            self.url, data=json.dumps(self.body), content_type="application/json"
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.json()["rows"]), 1)
        rec = PreFiPrequalification.objects.get(user_id=self.user.user_id)
        self.assertEqual(rec.status, "Success")
        self.assertIsNone(rec.modeled_snapshot)
