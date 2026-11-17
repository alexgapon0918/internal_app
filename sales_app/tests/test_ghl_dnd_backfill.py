"""GHL DND catch-up: ghl_dnd_backfill (EXSTNGIMPL-265 item 1).

No network: GHL is a fake requests session that serves pages the way
GET /contacts/ does (contacts + meta.startAfterId / startAfter).

What these pin:
- dry run is the backfill default and writes nothing;
- --apply writes exactly the missing rows, and a second run writes none;
- a row removed here is NOT reinstated by the sweep;
- email-only DND and keyless contacts are counted, never written;
- the client flag follows the webhook's matching;
- the client only ever sends GET, and never prints the token.
"""

import io
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from sales_app.ghl import WRITE_SOURCES, dnd_sources
from sales_app.ghl_api import GhlApiError, GhlReadOnlyClient
from sales_app.models import DncBlacklist, Users

TOKEN = "pit-test-token-never-printed"


class _Response:
    def __init__(self, status, body, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}

    def json(self):
        return self._body


class FakeGhl:
    """GET /contacts/ over a fixed contact list, `limit` per page."""

    def __init__(self, contacts, *, fail_status=None):
        self.contacts = contacts
        self.fail_status = fail_status
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(("GET", url, dict(params or {}), dict(headers or {})))
        if self.fail_status:
            return _Response(self.fail_status, {"message": "nope"})
        limit = int(params["limit"])
        start = 0
        if "startAfterId" in params:
            ids = [c["id"] for c in self.contacts]
            start = ids.index(params["startAfterId"]) + 1
        page = self.contacts[start : start + limit]
        meta = {"total": len(self.contacts)}
        if page:
            meta["startAfterId"] = page[-1]["id"]
            meta["startAfter"] = 1700000000000 + start + len(page)
        return _Response(200, {"contacts": page, "meta": meta})

    def __getattr__(self, name):  # post/put/patch/delete must never be called
        raise AssertionError(f"GHL client called {name}()")


def _contact(cid, *, tags=(), dnd=False, dnd_settings=None, **fields):
    body = {
        "id": cid,
        "locationId": "loc-test",
        "firstName": fields.get("first", "Pat"),
        "lastName": fields.get("last", "Doe"),
        "phone": fields.get("phone", ""),
        "email": fields.get("email", ""),
        "postalCode": fields.get("zip", ""),
        "tags": list(tags),
        "dnd": dnd,
    }
    if dnd_settings is not None:
        body["dndSettings"] = dnd_settings
    return body


def _run(command, fake, *args):
    out = io.StringIO()
    with mock.patch("sales_app.ghl_api.requests.Session", return_value=fake):
        call_command(command, *args, page_size=2, stdout=out)
    return out.getvalue()


class DndSourcesTests(SimpleTestCase):
    def test_tag_global_and_channel_sources(self):
        body = _contact(
            "c1",
            tags=["Hot", " DND "],
            dnd=True,
            dnd_settings={
                "SMS": {"status": "active"},
                "Email": {"status": "inactive"},
                "Call": {"status": "permanent"},
            },
        )
        self.assertEqual(
            dnd_sources(body, dnd_tags=["dnd"]),
            {"tag", "dnd_all", "dnd_sms", "dnd_call"},
        )

    def test_tag_match_is_whole_not_substring(self):
        self.assertEqual(
            dnd_sources(_contact("c", tags=["dnd-pending"]), dnd_tags=["dnd"]), set()
        )

    def test_email_only_is_not_a_write_source(self):
        sources = dnd_sources(
            _contact("c", dnd_settings={"Email": {"status": "active"}}),
            dnd_tags=["dnd"],
        )
        self.assertEqual(sources, {"dnd_email"})
        self.assertFalse(sources & WRITE_SOURCES)


class GhlClientTests(SimpleTestCase):
    def test_refuses_without_token_or_location(self):
        with self.assertRaises(GhlApiError):
            GhlReadOnlyClient("", "loc")
        with self.assertRaises(GhlApiError):
            GhlReadOnlyClient(TOKEN, "")

    def test_pages_through_everything_with_get_only(self):
        fake = FakeGhl([_contact(f"c{i}") for i in range(5)])
        client = GhlReadOnlyClient(
            TOKEN, "loc-test", session=fake, sleep=lambda s: None
        )
        ids = [c["id"] for c in client.iter_contacts(page_size=2)]
        self.assertEqual(ids, ["c0", "c1", "c2", "c3", "c4"])
        self.assertTrue(all(call[0] == "GET" for call in fake.calls))
        self.assertTrue(all(call[2]["locationId"] == "loc-test" for call in fake.calls))
        self.assertEqual(fake.calls[0][3]["Version"], "2021-07-28")

    def test_error_never_carries_the_token(self):
        fake = FakeGhl([], fail_status=401)
        client = GhlReadOnlyClient(
            TOKEN, "loc-test", session=fake, sleep=lambda s: None
        )
        with self.assertRaises(GhlApiError) as ctx:
            list(client.iter_contacts())
        self.assertIn("401", str(ctx.exception))
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_retries_a_429_then_succeeds(self):
        fake = FakeGhl([_contact("c0")])
        real_get = fake.get
        responses = iter([_Response(429, {}, {"Retry-After": "0"})])

        def flaky(*a, **kw):
            try:
                return next(responses)
            except StopIteration:
                return real_get(*a, **kw)

        fake.get = flaky
        client = GhlReadOnlyClient(
            TOKEN, "loc-test", session=fake, sleep=lambda s: None
        )
        self.assertEqual([c["id"] for c in client.iter_contacts()], ["c0"])


@override_settings(
    GHL_API_TOKEN=TOKEN, GHL_LOCATION_ID="loc-test", GHL_DND_TAGS=["dnd"]
)
class BackfillCommandTests(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        self.client_row = Users.objects.create(
            first_name="Ann",
            last_name="Client",
            phone_number="+12025550101",
            email="ann@example.com",
            zip_code="19047",
            state="PA",
        )
        self.contacts = [
            _contact(
                "a", tags=["dnd"], first="Ann", last="Client", phone="(202) 555-0101"
            ),
            _contact("b", dnd=True, phone="2025550102"),
            _contact(
                "c", dnd_settings={"SMS": {"status": "active"}}, email="c@example.com"
            ),
            _contact(
                "d", dnd_settings={"Email": {"status": "active"}}, email="d@example.com"
            ),
            _contact("e", tags=["dnd"], first="", last=""),  # no usable key
            _contact("f", tags=["customer"], phone="2025550106"),  # not DND
            _contact("g", tags=["DND"], phone="2025550107"),  # will be "removed here"
            _contact("h", tags=["dnd"], phone="2025550108"),  # already active
            _contact("b2", tags=["dnd"], phone="+1 202 555 0102"),  # dup of b in GHL
        ]
        self.removed = DncBlacklist.objects.create(
            phone_normalized="2025550107",
            reason=DncBlacklist.Reason.SALES_CALL,
            added_by="rep",
            removed_at=timezone.now(),
            removed_by="mgr",
            removal_reason="wrong person",
        )
        DncBlacklist.objects.create(
            phone_normalized="2025550108",
            reason=DncBlacklist.Reason.SALES_CALL,
            added_by="rep",
        )

    def test_dry_run_is_the_default_and_writes_nothing(self):
        before = DncBlacklist.objects.count()
        out = _run("ghl_dnd_backfill", FakeGhl(self.contacts))
        self.assertEqual(DncBlacklist.objects.count(), before)
        self.client_row.refresh_from_db()
        self.assertFalse(self.client_row.do_not_call)
        self.assertIn("DRY RUN", out)
        self.assertIn("GHL contacts scanned: 9", out)
        self.assertIn("DND in GHL (any source): 8", out)
        self.assertIn("DNC rows would create: 3", out)  # a, b, c (b2 = b)
        self.assertIn("already on the DNC list: 2", out)  # h, b2
        self.assertIn("left removed): 1", out)
        self.assertIn(f"removed DNC row ids to review: {self.removed.id}", out)
        self.assertIn("(not written): 1", out)  # d, email only
        self.assertIn("cannot be matched, not written): 1", out)  # e
        self.assertIn("clients would flag do_not_call: 1", out)

    def test_output_has_no_phone_numbers_or_emails(self):
        out = _run("ghl_dnd_backfill", FakeGhl(self.contacts))
        for needle in ("555", "@example.com", "Ann", TOKEN):
            self.assertNotIn(needle, out)

    def test_apply_writes_the_missing_rows_once(self):
        _run("ghl_dnd_backfill", FakeGhl(self.contacts), "--apply")
        active = DncBlacklist.objects.active()
        self.assertTrue(active.filter(phone_normalized="2025550101").exists())
        self.assertTrue(active.filter(phone_normalized="2025550102").exists())
        self.assertTrue(active.filter(email="c@example.com").exists())
        self.assertFalse(DncBlacklist.objects.filter(email="d@example.com").exists())
        self.assertEqual(
            DncBlacklist.objects.filter(phone_normalized="2025550102").count(), 1
        )
        row = active.get(phone_normalized="2025550101")
        self.assertEqual(row.reason, DncBlacklist.Reason.GHL_TAG)
        self.assertEqual(row.added_by, "ghl-backfill")
        self.client_row.refresh_from_db()
        self.assertTrue(self.client_row.do_not_call)

        count = DncBlacklist.objects.count()
        out = _run("ghl_dnd_backfill", FakeGhl(self.contacts), "--apply")
        self.assertEqual(DncBlacklist.objects.count(), count)
        self.assertIn("DNC rows created: 0", out)

    def test_a_row_removed_here_stays_removed(self):
        _run("ghl_dnd_backfill", FakeGhl(self.contacts), "--apply")
        self.removed.refresh_from_db()
        self.assertIsNotNone(self.removed.removed_at)
        self.assertEqual(self.removed.removal_reason, "wrong person")

    def test_api_failure_is_a_command_error(self):
        with self.assertRaises(CommandError):
            _run("ghl_dnd_backfill", FakeGhl([], fail_status=401), "--apply")

    @override_settings(GHL_LOCATION_ID="")
    def test_refuses_without_location_and_names_the_setting(self):
        with self.assertRaises(CommandError) as ctx:
            _run("ghl_dnd_backfill", FakeGhl(self.contacts))
        self.assertIn("GHL_LOCATION_ID", str(ctx.exception))

    def test_location_id_flag_overrides_setting(self):
        fake = FakeGhl(self.contacts)
        _run("ghl_dnd_backfill", fake, "--location-id", "loc-flag")
        self.assertEqual(fake.calls[0][2]["locationId"], "loc-flag")
