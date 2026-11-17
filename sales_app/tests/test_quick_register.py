"""Quick Register (Epic 1): seven fields -> client, title, rep-attested soft pull.

Covers form validation, the QUICK_REGISTER_ATTESTED_CONSENT gate (off: no
Pre-Fi call; on + incomplete attestation: 400; on + complete: Pre-Fi runs
against an append-only rep_attested consent record and never with the rep's
IP), dedup, the owner field, rep attribution in api_call_ledger, partial
vendor failure, the default level, ZIP -> city/state and the result shown on
the profile.

No test calls a vendor: RealEstateAPI is patched at
completeness.store.fetch_property_detail_api or at views.requests.post (to
exercise the real ledger writes), Pre-Fi at views.prefi_client.prequalify.
"""

import copy
import datetime
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.storage import InMemoryStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, connection, transaction
from django.http import QueryDict
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from sales_app import quick_register as qr
from sales_app.client_types import LEVEL_FHA, LEVEL_VA_CASHOUT
from sales_app.consent_texts import (
    REP_ATTESTATION_APPROVED_BY,
    ensure_seeded_consent_texts,
)
from sales_app.ledger_attribution import (
    RepAttributionMiddleware,
    attributed_to,
    current_rep,
)
from sales_app.models import (
    ApiCallLedger,
    AppendOnlyError,
    ClientOwner,
    ConsentKind,
    ConsentMethod,
    ConsentSource,
    FinancialStatus,
    LeadConsentRecord,
    LeadConsentText,
    PreFiPrequalification,
    PropertyRecord,
    SoftPullEntry,
    Users,
)
from sales_app.tests.test_user_edit_row_selection import SignedInRepTestCase
from sales_app.utils.prefi.errors import PreFiError

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


HIT = _load("property_detail_hit.json")  # owners QUINN A SAMPLE; a VA first lien
NOT_FOUND = _load("property_detail_not_found.json")
PREFI = _load("prefi_sample_response.json")

STORE_FETCH = "sales_app.completeness.store.fetch_property_detail_api"
PREQUALIFY = "sales_app.views.prefi_client.prequalify"
IN_MEMORY = dict(
    QUICK_REGISTER_EVIDENCE_STORAGE="django.core.files.storage.InMemoryStorage",
    QUICK_REGISTER_EVIDENCE_STORAGE_OPTIONS={},
)
# The setting defaults to on (counsel cleared it); tests name it anyway so a
# changed default can't silently flip what they exercise. The approved
# rep-attest-v1 text is used as is: no ALLOW_UNAPPROVED_CONSENT_TEXT.
ATTESTED_ON = dict(QUICK_REGISTER_ATTESTED_CONSENT=True, **IN_MEMORY)
ATTESTED_OFF = dict(QUICK_REGISTER_ATTESTED_CONSENT=False, **IN_MEMORY)
# Rep's browser behind the load balancer and nginx: a forged first hop, the
# address the balancer saw, then the balancer itself.
FORWARDED = "203.0.113.9, 198.51.100.4, 10.0.0.5"
REP_IP = "198.51.100.4"


def _recently(hours=2):
    """A moment a couple of hours ago, Eastern, as the form posts it."""
    return timezone.localtime(timezone.now() - datetime.timedelta(hours=hours)).replace(
        second=0, microsecond=0
    )


def _form(**extra):
    data = {
        "first_name": "Quinn",
        "last_name": "Sample",
        "address": "1 EXAMPLE ST",
        "zip": "92101",
        "phone": "619-555-0122",
        "email": "quinn.register@example.com",
    }
    data.update(extra)
    return data


def _attestation(when=None, **extra):
    when = when or _recently()
    data = {
        "authorization_method": "recorded_call",
        "evidence_url": "https://recordings.example.com/call/123",
        "attest": "1",
        "authorized_date": when.date().isoformat(),
        "authorized_time": when.strftime("%H:%M"),
    }
    data.update(extra)
    return data


def _qd(data):
    q = QueryDict(mutable=True)
    q.update(data)
    return q


class _Response:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return copy.deepcopy(self._payload)


def _fake_vendor(detail=HIT, autocomplete=None):
    """requests.post stand-in routing on the RealEstateAPI URL."""

    def post(url, *args, **kwargs):
        if url.endswith("/PropertyDetail"):
            return _Response(detail)
        if url.endswith("/AutoComplete"):
            return _Response(autocomplete or {"statusCode": 200, "data": []})
        raise AssertionError(f"unexpected vendor call {url}")

    return post


# --------------------------------------------------------------------------- #
# Form validation (no database, no vendor)
# --------------------------------------------------------------------------- #
class FormValidationTests(SimpleTestCase):
    def test_all_six_fields_are_required(self):
        cleaned, errors = qr.clean(_qd({}), {}, attested_enabled=False)
        self.assertIsNone(cleaned)
        self.assertEqual(
            set(errors), {"first_name", "last_name", "address", "zip", "phone", "email"}
        )

    def test_a_complete_form_is_clean_and_normalised(self):
        cleaned, errors = qr.clean(_qd(_form()), {}, attested_enabled=False)
        self.assertEqual(errors, {})
        self.assertEqual(cleaned.phone, "+16195550122")
        self.assertEqual(cleaned.zip5, "92101")
        self.assertFalse(cleaned.attested)

    def test_bad_zip_phone_and_email(self):
        _c, errors = qr.clean(
            _qd(_form(zip="9210", phone="555-0122", email="not-an-email")),
            {},
            attested_enabled=False,
        )
        self.assertIn("ZIP code must be exactly 5 digits.", errors["zip"])
        self.assertEqual(errors["phone"], "Phone number must be exactly 10 digits.")
        self.assertEqual(errors["email"], "Enter a valid email address.")

    def test_two_names_in_one_field_are_refused(self):
        _c, errors = qr.clean(
            _qd(_form(first_name="John/Jane")), {}, attested_enabled=False
        )
        self.assertIn("two names in one field", errors["first_name"])

    def test_an_accent_is_not_an_error(self):
        _c, errors = qr.clean(_qd(_form(first_name="José")), {}, attested_enabled=False)
        self.assertEqual(errors, {})

    def test_with_the_setting_off_attestation_fields_are_ignored(self):
        cleaned, errors = qr.clean(
            _qd(_form(**_attestation(attest="nope"))), {}, attested_enabled=False
        )
        self.assertEqual(errors, {})
        self.assertFalse(cleaned.attestation_started)
        self.assertFalse(cleaned.attested)

    def test_no_attestation_at_all_is_not_an_error(self):
        cleaned, errors = qr.clean(_qd(_form()), {}, attested_enabled=True)
        self.assertEqual(errors, {})
        self.assertFalse(cleaned.attested)

    def test_a_partial_attestation_names_each_missing_piece(self):
        _c, errors = qr.clean(
            _qd(_form(authorization_method="signed_form")), {}, attested_enabled=True
        )
        self.assertEqual(set(errors), {"evidence", "attest", "authorized_at"})

    def test_only_the_value_1_is_a_tick(self):
        _c, errors = qr.clean(
            _qd(_form(**_attestation(attest="on"))), {}, attested_enabled=True
        )
        self.assertIn("attest", errors)

    def test_an_unknown_method_is_refused(self):
        _c, errors = qr.clean(
            _qd(_form(**_attestation(authorization_method="verbal"))),
            {},
            attested_enabled=True,
        )
        self.assertIn("authorization_method", errors)

    def test_the_link_must_be_https(self):
        _c, errors = qr.clean(
            _qd(_form(**_attestation(evidence_url="http://example.com/x"))),
            {},
            attested_enabled=True,
        )
        self.assertEqual(
            errors["evidence"], "The link must be a full https:// address."
        )

    def test_a_file_alone_is_evidence_and_its_type_is_checked(self):
        good = SimpleUploadedFile(
            "form.pdf", b"%PDF-1.4 signed", content_type="application/pdf"
        )
        cleaned, errors = qr.clean(
            _qd(_form(**_attestation(evidence_url=""))),
            {"evidence_file": good},
            attested_enabled=True,
        )
        self.assertEqual(errors, {})
        self.assertTrue(cleaned.attested)

        bad = SimpleUploadedFile(
            "form.exe", b"MZ", content_type="application/octet-stream"
        )
        _c, errors = qr.clean(
            _qd(_form(**_attestation(evidence_url=""))),
            {"evidence_file": bad},
            attested_enabled=True,
        )
        self.assertIn("evidence", errors)

    # -- When the borrower authorized ------------------------------------- #
    NOW = timezone.make_aware(datetime.datetime(2026, 10, 20, 15, 0))

    def _when(self, **fields):
        form = _form(**_attestation(when=self.NOW - datetime.timedelta(hours=1)))
        form.update(fields)
        return qr.clean(_qd(form), {}, attested_enabled=True, now=self.NOW)

    def test_the_authorization_date_is_required(self):
        _c, errors = self._when(authorized_date="", authorized_time="")
        self.assertEqual(
            errors["authorized_at"], "Enter the date the borrower authorized the pull."
        )

    def test_a_recorded_call_needs_the_time_of_the_call(self):
        _c, errors = self._when(authorized_time="")
        self.assertEqual(
            errors["authorized_at"], "Enter the time of the recorded call."
        )

    def test_a_signed_form_needs_only_the_date(self):
        cleaned, errors = self._when(
            authorization_method="signed_form",
            authorized_date="2026-10-18",
            authorized_time="",
        )
        self.assertEqual(errors, {})
        self.assertEqual(
            cleaned.authorized_at,
            timezone.make_aware(datetime.datetime(2026, 10, 18, 0, 0)),
        )

    def test_the_call_time_is_kept_eastern(self):
        cleaned, errors = self._when(
            authorized_date="2026-10-20", authorized_time="09:30"
        )
        self.assertEqual(errors, {})
        self.assertEqual(
            cleaned.authorized_at,
            timezone.make_aware(datetime.datetime(2026, 10, 20, 9, 30)),
        )
        self.assertEqual(str(cleaned.authorized_at.tzinfo), "America/New_York")

    def test_the_future_is_refused(self):
        for date, time in (("2026-10-21", "09:00"), ("2026-10-20", "16:00")):
            with self.subTest(date=date, time=time):
                _c, errors = self._when(authorized_date=date, authorized_time=time)
                self.assertEqual(
                    errors["authorized_at"], "The authorization can't be in the future."
                )

    def test_older_than_30_days_is_refused_30_days_is_fine(self):
        _c, errors = self._when(authorized_date="2026-09-19", authorized_time="10:00")
        self.assertIn("more than 30 days ago", errors["authorized_at"])
        self.assertIn("Get a fresh authorization", errors["authorized_at"])
        cleaned, errors = self._when(
            authorized_date="2026-09-20", authorized_time="10:00"
        )
        self.assertEqual(errors, {})
        self.assertTrue(cleaned.attested)

    def test_a_malformed_date_is_refused(self):
        _c, errors = self._when(authorized_date="10/18/2026")
        self.assertIn("YYYY-MM-DD", errors["authorized_at"])

    def test_a_complete_attestation_is_attested(self):
        cleaned, errors = qr.clean(
            _qd(_form(**_attestation())), {}, attested_enabled=True
        )
        self.assertEqual(errors, {})
        self.assertTrue(cleaned.attested)
        self.assertEqual(cleaned.authorization_method, "recorded_call")


class AutocompleteParsingTests(SimpleTestCase):
    def test_row_fields_win_and_the_zip_must_match(self):
        payload = {
            "data": [
                {
                    "searchType": "A",
                    "address": "1 X St, Other, NV, 89101",
                    "zip": "89101",
                    "city": "Other",
                    "state": "NV",
                },
                {"searchType": "A", "address": "1 Example St, San Diego, CA, 92101"},
            ]
        }
        self.assertEqual(
            qr.city_state_from_autocomplete(payload, "92101"), ("SAN DIEGO", "CA")
        )

    def test_nothing_usable_is_none(self):
        self.assertIsNone(qr.city_state_from_autocomplete(None, "92101"))
        self.assertIsNone(qr.city_state_from_autocomplete({"data": {}}, "92101"))


# --------------------------------------------------------------------------- #
# The view
# --------------------------------------------------------------------------- #
class QuickRegisterViewTestCase(SignedInRepTestCase):
    def setUp(self):
        # Every vendor call is faked; the key only has to exist, since
        # _fetch_autocomplete reads it with no default. CI has no .env (ISA-03).
        env = patch.dict(os.environ, {"REAL_ESTATE_API_KEY": "test-key"})
        env.start()
        self.addCleanup(env.stop)
        self.sign_in()
        ensure_seeded_consent_texts()
        self.rep = get_user_model().objects.get(username="rep")
        self.url = reverse("quick_register")
        # A neighbour at the same ZIP: the city/state source for 92101.
        Users.objects.create(
            first_name="Nora",
            last_name="Neighbour",
            address="9 OTHER ST",
            city="San Diego",
            state="CA",
            zip_code="92101",
            email="nora.neighbour@example.com",
            phone_number="+16195550999",
        )

    def created(self, email="quinn.register@example.com"):
        return Users.objects.get(email=email)


class PageTests(QuickRegisterViewTestCase):
    def test_requires_login(self):
        self.client.logout()
        self.assertIn(self.client.get(self.url).status_code, (302, 403))

    @override_settings(QUICK_REGISTER_ATTESTED_CONSENT=False)
    def test_with_the_setting_off_there_is_no_attestation_section(self):
        body = self.client.get(self.url).content.decode()
        self.assertIn("Quick Register", body)
        self.assertNotIn('name="attest"', body)
        self.assertIn("turned off in this environment", body)

    def test_the_setting_defaults_on_after_counsel_cleared_it(self):
        from django.conf import settings

        self.assertTrue(settings.QUICK_REGISTER_ATTESTED_CONSENT)
        self.assertTrue(qr.attested_consent_enabled())

    def test_the_attestation_renders_the_approved_ledger_text(self):
        body = self.client.get(self.url).content.decode()
        text = LeadConsentText.objects.get(pk=qr.ATTESTATION_TEXT_VERSION)
        self.assertEqual(text.version, "rep-attest-v1")
        self.assertTrue(text.approved)
        self.assertEqual(text.approved_by, REP_ATTESTATION_APPROVED_BY)
        self.assertNotIn("PLACEHOLDER", text.template)
        self.assertIn(f'data-attestation-version="{text.version}"', body)
        self.assertIn(f'data-attestation-hash="{text.sha256}"', body)
        self.assertIn(text.template, body.replace("&#x27;", "'"))
        self.assertIn('name="attest" value="1"', body)
        self.assertNotIn('name="attest" value="1" checked', body)
        self.assertIn('name="authorized_date"', body)
        self.assertNotIn("not approved in this environment", body)

    def test_the_draft_stays_unapproved_beside_it(self):
        draft = LeadConsentText.objects.get(pk="rep-attest-v1-draft")
        self.assertFalse(draft.approved)

    def test_reachable_from_the_clients_list(self):
        body = self.client.get(reverse("user_list")).content.decode()
        self.assertIn(self.url, body)

    def test_zip_lookup_uses_our_clients_and_no_vendor(self):
        with patch("sales_app.views.requests.post") as post:
            resp = self.client.get(
                reverse("quick_register_zip_lookup"), {"zip": "92101"}
            )
            miss = self.client.get(
                reverse("quick_register_zip_lookup"), {"zip": "10001"}
            )
        post.assert_not_called()
        self.assertEqual(
            resp.json(), {"found": True, "city": "SAN DIEGO", "state": "CA"}
        )
        self.assertEqual(miss.json(), {"found": False})


class AttestationGateTests(QuickRegisterViewTestCase):
    @override_settings(**ATTESTED_OFF)
    @patch(PREQUALIFY)
    def test_setting_off_makes_no_prefi_call_even_with_a_full_attestation(
        self, prequalify
    ):
        with patch(STORE_FETCH, return_value=HIT) as fetch:
            resp = self.client.post(self.url, _form(**_attestation()))
        user = self.created()
        prequalify.assert_not_called()
        fetch.assert_called_once()  # RealEstateAPI still runs
        self.assertFalse(
            LeadConsentRecord.objects.filter(user_id=user.user_id).exists()
        )
        self.assertFalse(
            PreFiPrequalification.objects.filter(user_id=user.user_id).exists()
        )
        self.assertRedirects(
            resp,
            reverse("user_detail", args=[user.user_id]) + "#quickRegisterResult",
            fetch_redirect_response=False,
        )
        steps = {
            s["name"]: s
            for s in self.client.session[qr.SESSION_KEY][str(user.user_id)]["steps"]
        }
        self.assertEqual(steps["Soft pull (Pre-Fi)"]["status"], "skipped")

    @override_settings(**ATTESTED_ON)
    @patch(PREQUALIFY)
    def test_on_with_an_incomplete_attestation_is_a_400_and_creates_nothing(
        self, prequalify
    ):
        with patch(STORE_FETCH) as fetch:
            resp = self.client.post(
                self.url, _form(authorization_method="signed_form", attest="1")
            )
        self.assertIn(
            "Enter the date the borrower authorized the pull.", resp.content.decode()
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn("Upload the signed form or recording", resp.content.decode())
        prequalify.assert_not_called()
        fetch.assert_not_called()
        self.assertFalse(
            Users.objects.filter(email="quinn.register@example.com").exists()
        )
        self.assertFalse(LeadConsentRecord.objects.exists())

    @override_settings(**ATTESTED_ON)
    @patch(PREQUALIFY)
    def test_on_with_unapproved_wording_is_a_400(self, prequalify):
        # The draft is still in the ledger, unapproved; pointing at it is
        # refused, so only counsel-approved wording authorizes a pull.
        with patch(STORE_FETCH) as fetch, patch.object(
            qr, "ATTESTATION_TEXT_VERSION", "rep-attest-v1-draft"
        ):
            resp = self.client.post(self.url, _form(**_attestation()))
        self.assertEqual(resp.status_code, 400)
        self.assertIn("not counsel-approved", resp.content.decode())
        prequalify.assert_not_called()
        fetch.assert_not_called()
        self.assertFalse(
            Users.objects.filter(email="quinn.register@example.com").exists()
        )

    @override_settings(**ATTESTED_ON)
    @patch(PREQUALIFY)
    def test_on_without_any_attestation_creates_the_client_without_a_pull(
        self, prequalify
    ):
        with patch(STORE_FETCH, return_value=HIT):
            resp = self.client.post(self.url, _form())
        self.assertEqual(resp.status_code, 302)
        prequalify.assert_not_called()
        self.assertFalse(LeadConsentRecord.objects.exists())

    @override_settings(**ATTESTED_ON)
    @patch(PREQUALIFY)
    def test_on_and_complete_runs_prefi_against_the_consent_record(self, prequalify):
        prequalify.return_value = copy.deepcopy(PREFI)
        authorized = _recently(hours=3)
        with patch(STORE_FETCH, return_value=HIT):
            self.client.post(
                self.url,
                _form(**_attestation(when=authorized)),
                REMOTE_ADDR="127.0.0.1",
                HTTP_X_FORWARDED_FOR=FORWARDED,
            )
        user = self.created()

        prequalify.assert_called_once()
        kwargs = prequalify.call_args.kwargs
        # The rep's IP as the load balancer saw it -- not the forged first hop,
        # not nginx's REMOTE_ADDR, not the balancer.
        self.assertEqual(kwargs["consent_ip"], REP_IP)
        # ConsentDate is when the BORROWER authorized, not the attestation.
        self.assertEqual(
            kwargs["consent_date"], authorized.isoformat(timespec="seconds")
        )

        record = LeadConsentRecord.objects.get(user_id=user.user_id)
        text = LeadConsentText.objects.get(pk=qr.ATTESTATION_TEXT_VERSION)
        self.assertEqual(record.kind, ConsentKind.REP_ATTESTATION)
        self.assertEqual(record.source, ConsentSource.QUICK_REGISTER)
        self.assertEqual(record.consent_method, ConsentMethod.REP_ATTESTED)
        self.assertEqual(record.authorization_method, "recorded_call")
        self.assertEqual(record.evidence_url, "https://recordings.example.com/call/123")
        # The consumer's IP column stays empty; the rep's IP is labelled as such.
        self.assertIsNone(record.ip_address)
        self.assertEqual(record.attesting_rep_ip, REP_IP)
        self.assertEqual(record.borrower_authorized_at, authorized)
        self.assertGreater(record.client_timestamp, authorized)  # the attestation
        self.assertEqual(record.text_id, "rep-attest-v1")
        self.assertTrue(text.approved)
        self.assertEqual(record.text_hash, text.sha256)
        self.assertEqual(record.text_hash, LeadConsentText.hash_template(text.template))
        self.assertTrue(record.checked)
        self.assertEqual(record.rep_user_id, self.rep.pk)
        self.assertEqual(record.rep_username, "rep")
        self.assertEqual(record.phone_e164, "+16195550122")

        pull = PreFiPrequalification.objects.get(user_id=user.user_id)
        self.assertEqual(pull.consent_record_id, record.pk)
        self.assertEqual(pull.consent_ip, REP_IP)
        self.assertEqual(pull.consent_date, authorized)
        self.assertEqual(pull.disclaimer_version, text.version)
        self.assertEqual(pull.requested_by, "rep")
        self.assertEqual(pull.status, "Success")

        # Tradelines and FICO saved.
        self.assertTrue(SoftPullEntry.objects.filter(user_id=user.user_id).exists())
        user.refresh_from_db()
        self.assertEqual(user.fico, 800)

    @override_settings(**ATTESTED_ON)
    @patch(PREQUALIFY)
    def test_the_consent_record_is_append_only(self, prequalify):
        prequalify.return_value = copy.deepcopy(PREFI)
        with patch(STORE_FETCH, return_value=NOT_FOUND):
            self.client.post(self.url, _form(**_attestation()))
        record = LeadConsentRecord.objects.get(user_id=self.created().user_id)

        record.evidence_url = "https://elsewhere.example.com"
        with self.assertRaises(AppendOnlyError):
            record.save()
        with self.assertRaises(AppendOnlyError):
            record.delete()
        with self.assertRaises(AppendOnlyError):
            LeadConsentRecord.objects.filter(pk=record.pk).update(evidence_url="x")
        # And in Postgres, where the ORM can't help.
        with self.assertRaises(DatabaseError):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE lead_consent_records SET evidence_url = 'x' WHERE id = %s",
                    [record.pk],
                )
        record.refresh_from_db()
        self.assertEqual(record.evidence_url, "https://recordings.example.com/call/123")

    @override_settings(**ATTESTED_ON)
    @patch(PREQUALIFY)
    def test_an_uploaded_file_is_stored_privately_and_hashed(self, prequalify):
        prequalify.return_value = copy.deepcopy(PREFI)
        storage = InMemoryStorage()
        content = b"%PDF-1.4 the signed authorization"
        upload = SimpleUploadedFile(
            "Signed Form (1).pdf", content, content_type="application/pdf"
        )
        with patch(STORE_FETCH, return_value=NOT_FOUND), patch(
            "sales_app.quick_register.evidence_storage", return_value=storage
        ):
            self.client.post(
                self.url,
                {
                    **_form(),
                    **_attestation(evidence_url="", authorization_method="signed_form"),
                    "evidence_file": upload,
                },
            )
        user = self.created()
        record = LeadConsentRecord.objects.get(user_id=user.user_id)
        self.assertEqual(
            record.evidence_file_sha256, hashlib.sha256(content).hexdigest()
        )
        self.assertEqual(record.evidence_file_name, "Signed Form (1).pdf")
        self.assertTrue(record.evidence_file_key.startswith(f"{user.user_id}/"))
        self.assertTrue(record.evidence_file_key.endswith("-Signed-Form-1.pdf"))
        with storage.open(record.evidence_file_key) as fh:
            self.assertEqual(fh.read(), content)
        prequalify.assert_called_once()


class DedupTests(QuickRegisterViewTestCase):
    @patch(PREQUALIFY)
    def _refused(self, form, prequalify):
        with patch(STORE_FETCH) as fetch, patch(
            "sales_app.views.requests.post"
        ) as post:
            resp = self.client.post(self.url, form)
        self.assertEqual(resp.status_code, 400)
        fetch.assert_not_called()
        post.assert_not_called()
        prequalify.assert_not_called()
        return resp.content.decode()

    def test_an_existing_email_is_refused(self):
        before = Users.objects.count()
        body = self._refused(_form(email="NORA.neighbour@example.com"))
        self.assertIn("A client with this email already exists", body)
        self.assertEqual(Users.objects.count(), before)

    def test_an_existing_phone_is_refused(self):
        body = self._refused(_form(phone="(619) 555-0999"))
        self.assertIn("A client with this phone number already exists", body)

    def test_same_name_address_and_zip_is_refused(self):
        before = Users.objects.count()
        body = self._refused(
            _form(first_name="Nora", last_name="Neighbour", address="9 OTHER ST")
        )
        self.assertIn("already exists", body)
        self.assertEqual(Users.objects.count(), before)

    def test_a_double_submit_creates_one_client(self):
        with patch(STORE_FETCH, return_value=NOT_FOUND):
            first = self.client.post(self.url, _form())
            second = self.client.post(self.url, _form())
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 400)
        self.assertEqual(
            Users.objects.filter(email="quinn.register@example.com").count(), 1
        )


class OwnerTests(QuickRegisterViewTestCase):
    def test_the_creating_rep_owns_the_client(self):
        with patch(STORE_FETCH, return_value=NOT_FOUND):
            self.client.post(self.url, _form())
        owner = ClientOwner.objects.get(user_id=self.created().user_id)
        self.assertEqual(owner.owner_rep_id, self.rep.pk)
        self.assertEqual(owner.owner_username, "rep")
        self.assertEqual(owner.source, "quick_register")

    def test_the_full_add_client_form_sets_the_owner_too(self):
        with patch(STORE_FETCH, return_value=NOT_FOUND):
            resp = self.client.post(
                reverse("save_new_client"),
                {
                    "first_name": "Ada",
                    "last_name": "Added",
                    "address": "5 FORM ST",
                    "city": "SAN DIEGO",
                    "state": "CA",
                    "zip": "92101",
                    "email": "ada.added@example.com",
                    "phone": "6195550133",
                    "created_date": "10/20/2026",
                    "new_term_with_goodloan": "360",
                },
            )
        self.assertTrue(resp.json()["success"], resp.json())
        owner = ClientOwner.objects.get(user_id=resp.json()["user_id"])
        self.assertEqual(
            (owner.owner_rep_id, owner.source), (self.rep.pk, "add_client")
        )

    def test_an_imported_client_has_no_owner(self):
        nora = Users.objects.get(email="nora.neighbour@example.com")
        self.assertFalse(ClientOwner.objects.filter(user_id=nora.user_id).exists())

    def test_deleting_the_client_removes_the_owner_row(self):
        from django.contrib.auth.models import Permission

        self.rep.user_permissions.add(
            Permission.objects.get(codename="can_delete_client")
        )
        with patch(STORE_FETCH, return_value=NOT_FOUND):
            self.client.post(self.url, _form())
        user_id = self.created().user_id
        self.client.post(reverse("delete_client", args=[user_id]))
        self.assertFalse(Users.objects.filter(pk=user_id).exists())
        self.assertFalse(ClientOwner.objects.filter(user_id=user_id).exists())


class LedgerAttributionTests(QuickRegisterViewTestCase):
    @override_settings(**ATTESTED_ON)
    @patch(PREQUALIFY)
    def test_every_vendor_call_is_attributed_to_the_rep(self, prequalify):
        prequalify.return_value = copy.deepcopy(PREFI)
        autocomplete = {
            "statusCode": 200,
            "data": [
                {"searchType": "A", "address": "1 Example St, Lakeside, CA, 92040"}
            ],
        }
        with patch(
            "sales_app.views.requests.post", side_effect=_fake_vendor(HIT, autocomplete)
        ):
            # 92040 is not a ZIP any client has: AutoComplete is the fallback.
            self.client.post(self.url, _form(zip="92040", **_attestation()))
        user = self.created()
        self.assertEqual((user.city, user.state), ("LAKESIDE", "CA"))

        rows = ApiCallLedger.objects.order_by("id")
        endpoints = [r.endpoint for r in rows]
        self.assertEqual(
            endpoints, ["AutoComplete", "PropertyDetail", "PreFiPrequalify"]
        )
        for row in rows:
            self.assertEqual(row.rep_user_id, self.rep.pk, row.endpoint)
            self.assertEqual(row.rep_username, "rep")
            self.assertEqual(row.caller, ApiCallLedger.Caller.QUICK_REGISTER)
        self.assertIsNone(rows[0].user_id)  # before the client existed
        self.assertEqual(rows[1].user_id, user.user_id)
        self.assertEqual(rows[2].outcome, "hit")

    def test_a_call_outside_any_rep_context_stays_null(self):
        from sales_app.views import _record_api_call

        _record_api_call(None, outcome="hit", caller=ApiCallLedger.Caller.BACKFILL)
        row = ApiCallLedger.objects.get()
        self.assertIsNone(row.rep_user_id)
        self.assertIsNone(row.rep_username)

    def test_attributed_to_and_the_middleware(self):
        self.assertEqual(current_rep(), (None, None))
        with attributed_to(self.rep):
            self.assertEqual(current_rep(), (self.rep.pk, "rep"))
        self.assertEqual(current_rep(), (None, None))

        request = RequestFactory().get("/")
        request.user = self.rep
        seen = {}

        def view(req):
            seen["rep"] = current_rep()
            return MagicMock()

        RepAttributionMiddleware(view)(request)
        self.assertEqual(seen["rep"], (self.rep.pk, "rep"))
        self.assertEqual(current_rep(), (None, None))

    def test_a_profile_page_view_title_pull_is_attributed(self):
        nora = Users.objects.get(email="nora.neighbour@example.com")
        with patch(
            "sales_app.views.requests.post", side_effect=_fake_vendor(NOT_FOUND)
        ):
            self.client.get(reverse("user_detail", args=[nora.user_id]))
        row = ApiCallLedger.objects.get(endpoint="PropertyDetail")
        self.assertEqual(row.caller, ApiCallLedger.Caller.PAGE_VIEW)
        self.assertEqual(row.rep_user_id, self.rep.pk)


class PartialFailureTests(QuickRegisterViewTestCase):
    def _steps(self, user):
        result = self.client.session[qr.SESSION_KEY][str(user.user_id)]
        return {s["name"]: s for s in result["steps"]}

    @override_settings(**ATTESTED_ON)
    @patch(PREQUALIFY)
    def test_a_title_failure_still_creates_and_still_pulls(self, prequalify):
        prequalify.return_value = copy.deepcopy(PREFI)
        with patch(STORE_FETCH, side_effect=RuntimeError("vendor down")):
            resp = self.client.post(self.url, _form(**_attestation()))
        self.assertEqual(resp.status_code, 302)
        user = self.created()
        prequalify.assert_called_once()
        steps = self._steps(user)
        self.assertEqual(steps["Title record (RealEstateAPI)"]["status"], "failed")
        self.assertEqual(steps["Soft pull (Pre-Fi)"]["status"], "ok")

    @override_settings(**ATTESTED_ON)
    @patch(PREQUALIFY, side_effect=PreFiError("No credit file found"))
    def test_a_prefi_failure_still_creates_records_the_attempt_and_fills_from_title(
        self, _p
    ):
        with patch(STORE_FETCH, return_value=HIT):
            resp = self.client.post(self.url, _form(**_attestation()))
        self.assertEqual(resp.status_code, 302)
        user = self.created()
        pull = PreFiPrequalification.objects.get(user_id=user.user_id)
        self.assertEqual(pull.status, "Failure")
        self.assertIsNotNone(pull.consent_record_id)
        self.assertTrue(PropertyRecord.objects.filter(user_id=user.user_id).exists())
        steps = self._steps(user)
        self.assertEqual(steps["Soft pull (Pre-Fi)"]["status"], "failed")
        self.assertIn("No credit file found", steps["Soft pull (Pre-Fi)"]["detail"])
        self.assertEqual(steps["Filled from title"]["status"], "ok")
        error_row = ApiCallLedger.objects.get(endpoint="PreFiPrequalify")
        self.assertEqual(error_row.outcome, "error")

    @override_settings(**ATTESTED_ON)
    @patch(PREQUALIFY)
    def test_evidence_that_cannot_be_stored_means_no_pull(self, prequalify):
        upload = SimpleUploadedFile("form.pdf", b"%PDF", content_type="application/pdf")
        with patch(STORE_FETCH, return_value=NOT_FOUND), patch(
            "sales_app.quick_register.store_evidence", side_effect=OSError("s3 down")
        ):
            resp = self.client.post(
                self.url,
                {**_form(), **_attestation(evidence_url=""), "evidence_file": upload},
            )
        self.assertEqual(resp.status_code, 302)
        user = self.created()
        prequalify.assert_not_called()
        self.assertFalse(
            LeadConsentRecord.objects.filter(user_id=user.user_id).exists()
        )
        self.assertEqual(self._steps(user)["Soft pull (Pre-Fi)"]["status"], "failed")

    def test_an_unknown_zip_with_no_autocomplete_answer_is_a_400(self):
        with patch("sales_app.views.requests.post", side_effect=_fake_vendor()):
            resp = self.client.post(self.url, _form(zip="10001"))
        self.assertEqual(resp.status_code, 400)
        self.assertIn("could not find the city and state", resp.content.decode())
        self.assertFalse(
            Users.objects.filter(email="quinn.register@example.com").exists()
        )
        # The lookup itself was ledgered and attributed.
        self.assertEqual(ApiCallLedger.objects.get().rep_user_id, self.rep.pk)

    def test_typed_city_and_state_skip_the_lookup(self):
        with patch(
            "sales_app.views.requests.post", side_effect=_fake_vendor(NOT_FOUND)
        ) as post:
            self.client.post(self.url, _form(zip="10001", city="New York", state="NY"))
        user = self.created()
        self.assertEqual((user.city, user.state), ("New York", "NY"))
        self.assertEqual(
            [c.args[0].rsplit("/", 1)[-1] for c in post.call_args_list],
            ["PropertyDetail"],
        )


class FillLevelAndResultTests(QuickRegisterViewTestCase):
    def test_city_and_state_come_from_our_clients(self):
        with patch(STORE_FETCH, return_value=NOT_FOUND):
            self.client.post(self.url, _form())
        user = self.created()
        self.assertEqual((user.city, user.state), ("SAN DIEGO", "CA"))

    def test_no_va_evidence_defaults_to_fha_cash_out(self):
        with patch(STORE_FETCH, return_value=NOT_FOUND):
            self.client.post(self.url, _form())
        fs = FinancialStatus.objects.get(user_id=self.created().user_id)
        self.assertEqual(fs.level, LEVEL_FHA)

    def test_a_va_lien_on_title_defaults_to_va_cash_out_and_blanks_are_filled(self):
        with patch(STORE_FETCH, return_value=HIT):
            self.client.post(self.url, _form())
        fs = FinancialStatus.objects.get(user_id=self.created().user_id)
        self.assertEqual(fs.level, LEVEL_VA_CASHOUT)
        self.assertIsNotNone(fs.property_taxes)  # filled from the title

    def test_the_profile_shows_the_result_once_with_blockers(self):
        with patch(STORE_FETCH, return_value=NOT_FOUND):
            resp = self.client.post(self.url, _form())
        user = self.created()
        with patch(STORE_FETCH) as fetch_again:
            page = self.client.get(reverse("user_detail", args=[user.user_id]))
            again = self.client.get(reverse("user_detail", args=[user.user_id]))
        fetch_again.assert_not_called()  # the register already paid for the record
        body = page.content.decode()
        self.assertIn('id="quickRegisterResult"', body)
        self.assertIn("Still missing before a quote", body)
        self.assertIn("No FICO score yet", body)
        self.assertNotIn('id="quickRegisterResult"', again.content.decode())
        self.assertTrue(resp.url.endswith("#quickRegisterResult"))


class ClientIpTests(SimpleTestCase):
    """views._prefi_client_ip: the IP sent to Pre-Fi as ConsentIP."""

    def ip(self, forwarded=None, remote="127.0.0.1"):
        from sales_app.views import _prefi_client_ip

        meta = {"REMOTE_ADDR": remote}
        if forwarded is not None:
            meta["HTTP_X_FORWARDED_FOR"] = forwarded
        return _prefi_client_ip(RequestFactory().get("/", **meta))

    def test_the_entry_our_balancer_wrote_wins_over_a_forged_first_hop(self):
        self.assertEqual(self.ip(FORWARDED), REP_IP)

    def test_without_a_forgery(self):
        self.assertEqual(self.ip("198.51.100.4, 10.0.0.5"), REP_IP)

    def test_fewer_entries_than_proxies_uses_the_leftmost(self):
        self.assertEqual(self.ip("198.51.100.4"), REP_IP)

    def test_no_header_is_remote_addr(self):
        self.assertEqual(self.ip(None, remote="192.0.2.10"), "192.0.2.10")

    def test_garbage_falls_back_to_remote_addr(self):
        self.assertEqual(
            self.ip("not-an-ip, 10.0.0.5", remote="192.0.2.10"), "192.0.2.10"
        )

    def test_ipv6(self):
        self.assertEqual(self.ip("2001:db8::1, 10.0.0.5"), "2001:db8::1")

    @override_settings(TRUSTED_PROXY_HOPS=1)
    def test_hops_are_configurable(self):
        self.assertEqual(self.ip(FORWARDED), "10.0.0.5")
