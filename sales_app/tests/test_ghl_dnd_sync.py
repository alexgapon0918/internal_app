"""GHL DND tag -> internal DNC blacklist sync (EXSTNGIMPL-265 item 1).

Salvador asked for one-way sync: a contact tagged DND in GHL lands on our
blacklist. Zaur extended it -- the person is also suppressed on our side, via a
reversible `do_not_call` flag rather than the hard delete the portal does,
because an external webhook must not be able to destroy client records.

Two things these tests have to pin that nothing else can:

1. **Both GHL payload shapes.** We cannot know yet whether Salvador configures a
   workflow webhook (snake_case keys, tags as a comma string) or a
   marketplace-app webhook (camelCase keys, tags as a list). The receiver has to
   accept either, so both are tested explicitly.

2. **The secret actually refuses.** This endpoint can suppress client records
   while unauthenticated, so "wrong secret" must write NOTHING, and the test
   asserts row counts rather than just the status code. Proved non-vacuous by
   deleting the secret check and watching these fail.

There is no login scaffolding here on purpose: Enforce2FAMiddleware only acts on
authenticated users, so an anonymous POST reaches the view. That is the whole
point of a webhook and it is worth a test that would notice if it changed.
"""

import json
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django_otp.plugins.otp_totp.models import TOTPDevice

from auth_app.models import UserFavoriteClient
from sales_app.models import DncBlacklist, FinancialStatus, Users

AuthUser = get_user_model()

SECRET = "test-secret-do-not-use-in-prod"

# A GHL *workflow* webhook: snake_case, tags as a comma-separated string.
WORKFLOW_PAYLOAD = {
    "contact_id": "ghl-contact-001",
    "first_name": "John",
    "last_name": "Rodier",
    "email": "John.Rodier@Example.com",
    "phone": "+17328014045",
    "address1": "1 TEST LN",
    "city": "WALL TOWNSHIP",
    "state": "NJ",
    "postal_code": "07762",
    "tags": "hot-lead, DND, refi-2026",
    "location": {"id": "loc-abc123", "name": "GoodLoan"},
}

# A GHL *marketplace-app* webhook: camelCase, tags as a list.
APP_PAYLOAD = {
    "type": "ContactTagUpdate",
    "id": "ghl-contact-002",
    "locationId": "loc-abc123",
    "firstName": "Mary",
    "lastName": "O'Neill",
    "email": "mary@example.com",
    "phone": "(407) 592-7660",
    "postalCode": "32757",
    "tags": ["dnd", "nurture"],
}


@override_settings(
    SECURE_SSL_REDIRECT=False,
    GHL_DND_WEBHOOK_SECRET=SECRET,
    GHL_DND_TAGS=["dnd"],
)
class GhlDndWebhookTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.client = Client()
        self.url = reverse("ghl_dnd_webhook")

    def post(self, payload, secret=SECRET, raw=None):
        headers = {}
        if secret is not None:
            headers["HTTP_X_GOODLOAN_WEBHOOK_SECRET"] = secret
        body = raw if raw is not None else json.dumps(payload)
        return self.client.post(
            self.url, data=body, content_type="application/json", **headers
        )

    def make_client_record(self, **overrides):
        fields = {
            "user_id": 701001,
            "first_name": "John",
            "last_name": "Rodier",
            "address": "1 TEST LN",
            "zip_code": "07762",
            "city": "WALL TOWNSHIP",
            "state": "NJ",
            "email": "John.Rodier@Example.com",
            "phone_number": "+17328014045",
        }
        fields.update(overrides)
        return Users.objects.create(**fields)

    # ------------------------------------------------------------------ happy

    def test_workflow_payload_blacklists_and_flags_the_client(self):
        record = self.make_client_record()

        response = self.post(WORKFLOW_PAYLOAD)

        self.assertEqual(response.status_code, 200)
        row = DncBlacklist.objects.get()
        self.assertEqual(row.phone_normalized, "7328014045")
        self.assertEqual(row.email, "john.rodier@example.com")
        self.assertEqual(row.reason, DncBlacklist.Reason.GHL_TAG)
        self.assertIsNone(row.removed_at)

        record.refresh_from_db()
        self.assertTrue(record.do_not_call)

    def test_app_payload_shape_is_accepted_too(self):
        """camelCase keys and a list of tags, not a comma string."""
        response = self.post(APP_PAYLOAD)

        self.assertEqual(response.status_code, 200)
        row = DncBlacklist.objects.get()
        self.assertEqual(row.first_name, "Mary")
        self.assertEqual(row.phone_normalized, "4075927660")

    def test_contact_who_is_not_a_client_is_still_blacklisted(self):
        """The ticket's cold-request case: nobody to flag, still suppress."""
        response = self.post(APP_PAYLOAD)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(DncBlacklist.objects.count(), 1)
        # Scoped to do_not_call, NOT a global Users count: `users` is
        # managed=False and isa_test_db is shared and keepdb, so it carries 14
        # leftover fixture rows from other modules. A global count assertion
        # here passes or fails depending on what ran before it.
        self.assertEqual(Users.objects.filter(do_not_call=True).count(), 0)

    def test_duplicate_delivery_makes_one_row(self):
        self.make_client_record()

        self.post(WORKFLOW_PAYLOAD)
        self.post(WORKFLOW_PAYLOAD)

        self.assertEqual(DncBlacklist.objects.count(), 1)

    # --------------------------------------------------------- client matching

    def test_client_matched_by_email_when_phone_is_absent(self):
        record = self.make_client_record(phone_number="")
        payload = dict(WORKFLOW_PAYLOAD, phone="")

        self.post(payload)

        record.refresh_from_db()
        self.assertTrue(record.do_not_call)

    def test_client_matched_by_name_and_zip_when_phone_and_email_absent(self):
        record = self.make_client_record(phone_number="", email="")
        payload = dict(WORKFLOW_PAYLOAD, phone="", email="")

        self.post(payload)

        record.refresh_from_db()
        self.assertTrue(record.do_not_call)

    def test_a_different_person_is_not_flagged(self):
        """Negative control: the match must not take a bystander."""
        other = self.make_client_record(
            user_id=701002,
            first_name="Scott",
            last_name="Barrington",
            email="scott@example.com",
            phone_number="+15550001111",
            zip_code="43215",
        )

        self.post(WORKFLOW_PAYLOAD)

        other.refresh_from_db()
        self.assertFalse(other.do_not_call)

    # ------------------------------------------------------------------- tags

    def test_payload_without_a_dnd_tag_writes_nothing(self):
        """A normal tag update. 200 so GHL stops retrying an event that
        will never qualify."""
        payload = dict(WORKFLOW_PAYLOAD, tags="hot-lead, refi-2026")

        response = self.post(payload)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(DncBlacklist.objects.count(), 0)

    def test_tag_match_is_exact_not_substring(self):
        """`dnd-pending` is not `dnd`. A substring match would suppress
        people nobody asked to suppress."""
        payload = dict(WORKFLOW_PAYLOAD, tags="dnd-pending, do-not-dnd")

        response = self.post(payload)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(DncBlacklist.objects.count(), 0)

    def test_tag_match_ignores_case_and_surrounding_space(self):
        payload = dict(WORKFLOW_PAYLOAD, tags="  DnD  ")

        self.post(payload)

        self.assertEqual(DncBlacklist.objects.count(), 1)

    # ------------------------------------------------------------------- auth

    def test_wrong_secret_is_refused_and_writes_nothing(self):
        record = self.make_client_record()

        response = self.post(WORKFLOW_PAYLOAD, secret="wrong")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(DncBlacklist.objects.count(), 0)
        record.refresh_from_db()
        self.assertFalse(record.do_not_call)

    def test_missing_secret_header_is_refused(self):
        response = self.post(WORKFLOW_PAYLOAD, secret=None)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(DncBlacklist.objects.count(), 0)

    @override_settings(GHL_DND_WEBHOOK_SECRET="")
    def test_unconfigured_secret_fails_closed(self):
        """A deploy that forgets the env var must break, not silently accept
        unauthenticated requests that can suppress clients."""
        response = self.post(WORKFLOW_PAYLOAD, secret="")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(DncBlacklist.objects.count(), 0)

    # ------------------------------------------------------------- bad input

    def test_get_is_not_allowed(self):
        response = self.client.get(
            self.url, HTTP_X_GOODLOAN_WEBHOOK_SECRET=SECRET
        )

        self.assertEqual(response.status_code, 405)

    def test_body_that_is_not_json_is_rejected(self):
        response = self.post(None, raw="not json at all")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(DncBlacklist.objects.count(), 0)


@override_settings(
    SECURE_SSL_REDIRECT=True,
    GHL_DND_WEBHOOK_SECRET=SECRET,
    GHL_DND_TAGS=["dnd"],
)
class GhlWebhookNeedsHttpsTests(TestCase):
    """Production runs SECURE_SSL_REDIRECT = True, so the URL Salvador pastes
    into GHL MUST be https://.

    Every other test here overrides that to False, which is what lets them
    exercise the view at all -- and would hide this entirely. An http:// URL
    gets a 301 from SecurityMiddleware before the view is reached, and a
    redirected POST does not carry its body, so the sync would appear
    configured and silently never fire. Worth pinning, because the failure is
    invisible from our side.
    """

    databases = ["default", "for_auth"]

    def test_plain_http_never_reaches_the_view(self):
        response = Client().post(
            reverse("ghl_dnd_webhook"),
            data=json.dumps(WORKFLOW_PAYLOAD),
            content_type="application/json",
            HTTP_X_GOODLOAN_WEBHOOK_SECRET=SECRET,
        )

        self.assertEqual(response.status_code, 301)
        self.assertEqual(DncBlacklist.objects.count(), 0)

    def test_https_is_processed_normally(self):
        response = Client().post(
            reverse("ghl_dnd_webhook"),
            data=json.dumps(WORKFLOW_PAYLOAD),
            content_type="application/json",
            secure=True,
            HTTP_X_GOODLOAN_WEBHOOK_SECRET=SECRET,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(DncBlacklist.objects.count(), 1)


@override_settings(SECURE_SSL_REDIRECT=False)
class DoNotCallMarkingTests(TestCase):
    """A suppressed client has to be VISIBLY suppressed to a rep.

    Zaur's decision was mark-loudly, not hide: a client that silently vanishes
    from the list is an unauditable suppression and gets reported as missing
    data. So the assertions here are about what a rep actually sees.

    Every test has an unflagged client as a negative control in the same
    response. Asserting only that the badge appears would pass just as well if
    the template printed it on every row.

    The login/2FA scaffolding is lifted from test_dnc_capture.py, which
    documents why each piece is needed.
    """

    databases = ["default", "for_auth"]

    @classmethod
    def setUpTestData(cls):
        cls.rep = AuthUser.objects.create_user(
            username="dndmarkingrep",
            password="TestPass123!@#",
            email="dndmarkingrep@example.com",
        )

    def setUp(self):
        self.client = Client()
        # Opening a profile pulls the title record from the paid vendor.
        pull_patch = patch("sales_app.completeness.store.fetch_and_store")
        pull_patch.start()
        self.addCleanup(pull_patch.stop)
        self.flagged = self._make_client(
            702001, "Dennis", "Donotcall", "+15550100001", do_not_call=True
        )
        self.normal = self._make_client(
            702002, "Nora", "Normalclient", "+15550100002"
        )

    def _make_client(self, user_id, first, last, phone, **extra):
        record = Users.objects.create(
            user_id=user_id,
            first_name=first,
            last_name=last,
            address=f"{user_id} TEST WAY",
            zip_code="07762",
            city="WALL TOWNSHIP",
            state="NJ",
            email=f"{first.lower()}@example.com",
            phone_number=phone,
            **extra,
        )
        # user_detail reads calculatedData off the financial status and 500s
        # without one.
        FinancialStatus.objects.create(
            user_id=user_id,
            created_at=date.today(),
            new_term_with_goodloan=180,
            level=1,
            home_market_value=Decimal("300000.00"),
            purchase_price=Decimal("300000.00"),
        )
        return record

    def _badge_count(self, response):
        return response.content.decode("utf-8", "replace").count("DO NOT CALL")

    def _get_as_rep(self, url):
        with patch("auth_app.signals.DEBUG", True):
            device = TOTPDevice.objects.create(
                user=self.rep, name="default", confirmed=True
            )
            self.client.force_login(self.rep)
        with patch("sales_app.middleware.devices_for_user", return_value=[device]):
            return self.client.get(url)

    def test_client_detail_warns_on_a_flagged_client(self):
        response = self._get_as_rep(
            reverse("user_detail", args=[self.flagged.user_id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "DO NOT CALL")

    def test_client_detail_is_unchanged_for_a_normal_client(self):
        """Negative control: the banner must not print for everybody."""
        response = self._get_as_rep(
            reverse("user_detail", args=[self.normal.user_id])
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "DO NOT CALL")

    def test_clients_list_badges_exactly_the_flagged_client(self):
        """Both clients are in ONE response, so the count is the control: a
        template that printed the badge unconditionally would read 2.

        No `?q=` search here on purpose -- user_list's fuzzy search calls
        SIMILARITY(), and the pg_trgm extension is not installed in the local
        test database.

        `?favorites=true` is what makes this deterministic, and it is not
        decoration. The plain listing is `Paginator(live_users(), 12)` over a
        queryset with NO `order_by` -- `Users.Meta` declares no `ordering` --
        so which twelve rows come back is whatever Postgres feels like
        returning. `users` is also `managed = False`, so rows committed by
        TransactionTestCase/LiveServerTestCase siblings survive into this
        test's database. Together those two facts mean the unfiltered list
        passed here in isolation and dropped both fixtures off page one during
        the full suite. The favourites path filters on an explicit
        `user_id__in` set that this test owns, so the response holds exactly
        these two rows however polluted the table is.
        """
        for client_id in (self.flagged.user_id, self.normal.user_id):
            UserFavoriteClient.objects.create(user=self.rep, client_id=client_id)

        response = self._get_as_rep(reverse("user_list") + "?favorites=true")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Donotcall")
        self.assertContains(response, "Normalclient")
        self.assertEqual(self._badge_count(response), 1)

    def test_no_template_comment_leaks_into_the_rendered_page(self):
        """Django's `tag_re` is not DOTALL, so a MULTI-LINE `{# #}` is not a
        comment -- it renders to the page verbatim.

        This bit this very change: the first version of the badge carried a
        five-line `{# #}` note that printed into the clients list and into the
        client record. The whole suite stayed green, because nothing asserted
        on it. So this asserts on it.
        """
        rendered = [
            render_to_string("user_table_row.html", {"user": self.flagged}),
            render_to_string("user_table_row_sort.html", {"user": self.flagged}),
        ]
        detail = self._get_as_rep(
            reverse("user_detail", args=[self.flagged.user_id])
        )
        rendered.append(detail.content.decode("utf-8", "replace"))

        for output in rendered:
            self.assertNotIn("{#", output)
            self.assertNotIn("EXSTNGIMPL-265", output)

    def test_both_row_partials_badge_a_flagged_client(self):
        """There are TWO row partials and the list picks between them on
        `?sort=`. A badge in only one means the mark vanishes the moment a rep
        clicks a column header.

        Rendered directly rather than through the view: every real sort key
        also FILTERS (on fico, on calculated savings), so driving the sorted
        branch end-to-end would need fixtures that say nothing about the badge.
        """
        for template in ("user_table_row.html", "user_table_row_sort.html"):
            with self.subTest(template=template):
                flagged = render_to_string(template, {"user": self.flagged})
                normal = render_to_string(template, {"user": self.normal})

                self.assertIn("DO NOT CALL", flagged)
                self.assertNotIn("DO NOT CALL", normal)


class GhlPayloadParsingTests(TestCase):
    """`sales_app.ghl` knows GHL's payload shapes and nothing about our
    database, so it is tested without one."""

    databases = []

    def test_workflow_shape_is_parsed(self):
        from sales_app.ghl import parse_dnd_webhook

        contact = parse_dnd_webhook(WORKFLOW_PAYLOAD, dnd_tags=["dnd"])

        self.assertIsNotNone(contact)
        self.assertEqual(contact.first_name, "John")
        self.assertEqual(contact.last_name, "Rodier")
        self.assertEqual(contact.phone, "+17328014045")
        self.assertEqual(contact.email, "John.Rodier@Example.com")
        self.assertEqual(contact.postal_code,"07762")
        self.assertEqual(contact.location_id, "loc-abc123")
        self.assertEqual(contact.contact_id, "ghl-contact-001")

    def test_app_shape_is_parsed(self):
        from sales_app.ghl import parse_dnd_webhook

        contact = parse_dnd_webhook(APP_PAYLOAD, dnd_tags=["dnd"])

        self.assertIsNotNone(contact)
        self.assertEqual(contact.first_name, "Mary")
        self.assertEqual(contact.postal_code,"32757")
        self.assertEqual(contact.location_id, "loc-abc123")
        self.assertEqual(contact.contact_id, "ghl-contact-002")

    def test_no_dnd_tag_returns_none(self):
        from sales_app.ghl import parse_dnd_webhook

        payload = dict(WORKFLOW_PAYLOAD, tags="hot-lead")

        self.assertIsNone(parse_dnd_webhook(payload, dnd_tags=["dnd"]))

    def test_missing_tags_key_returns_none_rather_than_raising(self):
        from sales_app.ghl import parse_dnd_webhook

        payload = {k: v for k, v in WORKFLOW_PAYLOAD.items() if k != "tags"}

        self.assertIsNone(parse_dnd_webhook(payload, dnd_tags=["dnd"]))

    def test_configured_tag_name_is_honoured(self):
        """Salvador may rename the tag; the matcher is configurable."""
        from sales_app.ghl import parse_dnd_webhook

        payload = dict(WORKFLOW_PAYLOAD, tags="do-not-contact")

        self.assertIsNone(parse_dnd_webhook(payload, dnd_tags=["dnd"]))
        self.assertIsNotNone(
            parse_dnd_webhook(payload, dnd_tags=["do-not-contact"])
        )
