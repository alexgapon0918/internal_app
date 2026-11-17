"""Tests for the DataMoon Enrichment API transport.

Verified against the live vendor on 2026-09-28, so these are facts rather than
guesses:

* POST https://app.datamoon.com/api/v2/GetDataByPhone
* the key travels in the JSON BODY as "api_key", NOT in a header
* a bad key returns 403 {"error":"Invalid API key."}
* a missing field returns 422
* a miss is 200 with {"data":{"identities":[]}}

What is NOT known is what any of it costs -- the vendor publishes no price, no
quota and no credits endpoint. Hence the cap and the ledger row on every call,
hit or miss.

TestCase, not SimpleTestCase: ApiCallLedger is managed=True so its table
exists. requests.post is patched throughout; no test here touches the vendor.
"""

from unittest import mock

from django.test import TestCase
from django.utils import timezone

from sales_app.models import ApiCallLedger
from sales_app.utils.datamoon import budget, client
from sales_app.utils.datamoon.errors import (
    DataMoonAuthError,
    DataMoonError,
    DataMoonQuotaError,
)

HIT = {"success": True, "customId": None, "data": {"identities": [{"firstName": "Dawn"}]}}
MISS = {"success": True, "customId": None, "data": {"identities": []}}


def _response(status=200, body=None):
    resp = mock.Mock()
    resp.status_code = status
    resp.json.return_value = HIT if body is None else body
    resp.text = "" if body is None else str(body)
    return resp


class TransportTests(TestCase):
    def test_the_key_is_sent_in_the_body_not_a_header(self):
        """The 09-24 investigation lost days to an X-API-Key header on the
        wrong host. This is the shape the vendor confirmed in writing."""
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="test-key"):
                client.get_data_by_phone("6199174651")

        url, = post.call_args.args
        self.assertEqual(url, "https://app.datamoon.com/api/v2/GetDataByPhone")
        self.assertEqual(post.call_args.kwargs["json"]["api_key"], "test-key")
        headers = post.call_args.kwargs.get("headers") or {}
        self.assertNotIn("X-API-Key", headers)

    def test_email_lookups_use_the_other_endpoint(self):
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="test-key"):
                client.get_data_by_email("someone@example.com")
        self.assertTrue(post.call_args.args[0].endswith("/GetDataByEmail"))

    def test_a_request_always_carries_a_timeout(self):
        """Without one a slow vendor hangs a rep's client page indefinitely."""
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="test-key"):
                client.get_data_by_phone("6199174651")
        self.assertIsNotNone(post.call_args.kwargs.get("timeout"))


class AuthFailureTests(TestCase):
    def test_a_403_raises_and_is_never_retried(self):
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(403, {"error": "Invalid API key."}),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="bad-key"):
                with self.assertRaises(DataMoonAuthError):
                    client.get_data_by_phone("6199174651")
            self.assertEqual(post.call_count, 1)

    def test_the_auth_error_never_carries_the_key_or_the_body(self):
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(403, {"error": "Invalid API key."}),
        ):
            with mock.patch.object(client, "api_key", return_value="sup3r-s3cret"):
                with self.assertRaises(DataMoonAuthError) as caught:
                    client.get_data_by_phone("6199174651")
        self.assertNotIn("sup3r-s3cret", str(caught.exception))
        self.assertNotIn("Invalid API key", str(caught.exception))

    def test_a_missing_key_fails_before_any_request(self):
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post"
        ) as post:
            with mock.patch.object(client, "api_key", return_value=None):
                with self.assertRaises(DataMoonAuthError):
                    client.get_data_by_phone("6199174651")
            post.assert_not_called()


class ValidationFailureTests(TestCase):
    def test_a_422_is_not_retried(self):
        body = {"success": False, "error(s)": {"phone": ["The phone field is required."]}}
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(422, body),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="test-key"):
                with self.assertRaises(DataMoonError):
                    client.get_data_by_phone("")
            self.assertEqual(post.call_count, 1)


class RetryTests(TestCase):
    def test_a_5xx_is_retried_then_gives_up(self):
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(503, {}),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="test-key"):
                with mock.patch("sales_app.utils.datamoon.client.time.sleep"):
                    with self.assertRaises(DataMoonError):
                        client.get_data_by_phone("6199174651")
            self.assertEqual(post.call_count, client._MAX_RETRIES)

    def test_a_5xx_that_recovers_returns_the_body(self):
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            side_effect=[_response(503, {}), _response(200, HIT)],
        ):
            with mock.patch.object(client, "api_key", return_value="test-key"):
                with mock.patch("sales_app.utils.datamoon.client.time.sleep"):
                    body = client.get_data_by_phone("6199174651")
        self.assertEqual(body["data"]["identities"][0]["firstName"], "Dawn")

    def test_a_retried_call_only_writes_one_ledger_row(self):
        """The ledger counts calls against our cap. Counting retries as
        separate spend would burn the cap on a flaky vendor."""
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            side_effect=[_response(503, {}), _response(200, HIT)],
        ):
            with mock.patch.object(client, "api_key", return_value="test-key"):
                with mock.patch("sales_app.utils.datamoon.client.time.sleep"):
                    client.get_data_by_phone("6199174651")
        self.assertEqual(ApiCallLedger.objects.count(), 1)


class LedgerTests(TestCase):
    """Per-call cost is unknown, so every call leaves a row. Without this we
    cannot answer 'are we billed for a miss?' empirically, and a backfill has
    no number to be checked against."""

    def test_a_hit_is_recorded(self):
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(200, HIT),
        ):
            with mock.patch.object(client, "api_key", return_value="test-key"):
                client.get_data_by_phone("6199174651", user_id=371740)
        row = ApiCallLedger.objects.get()
        self.assertEqual(row.endpoint, "GetDataByPhone")
        self.assertEqual(row.user_id, 371740)
        self.assertEqual(row.outcome, "hit")

    def test_a_miss_is_recorded_too(self):
        """1 of 6 real clients missed. If a miss is billed and we only logged
        hits, the ledger would understate spend by that share."""
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(200, MISS),
        ):
            with mock.patch.object(client, "api_key", return_value="test-key"):
                client.get_data_by_phone("8289892664", user_id=371738)
        self.assertEqual(ApiCallLedger.objects.get().outcome, "not_found")

    def test_an_auth_failure_is_recorded_as_an_error(self):
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(403, {"error": "Invalid API key."}),
        ):
            with mock.patch.object(client, "api_key", return_value="bad"):
                with self.assertRaises(DataMoonAuthError):
                    client.get_data_by_phone("6199174651", user_id=1)
        self.assertEqual(ApiCallLedger.objects.get().outcome, "error")


class QuotaTests(TestCase):
    """The cap is ours, not the vendor's -- they publish none. 220,196 clients
    have a usable phone, so an unguarded loop is an unbounded invoice."""

    def _fill_ledger(self, n, endpoint="GetDataByPhone"):
        now = timezone.now()
        ApiCallLedger.objects.bulk_create(
            ApiCallLedger(
                called_at=now,
                endpoint=endpoint,
                caller=ApiCallLedger.Caller.OTHER,
                outcome="hit",
            )
            for _ in range(n)
        )

    def test_the_call_is_refused_once_the_cap_is_reached(self):
        self._fill_ledger(budget.DAILY_CALL_CAP)
        with mock.patch("sales_app.utils.datamoon.client.requests.post") as post:
            with mock.patch.object(client, "api_key", return_value="test-key"):
                with self.assertRaises(DataMoonQuotaError):
                    client.get_data_by_phone("6199174651")
            post.assert_not_called()

    def test_refusal_raises_rather_than_returning_empty(self):
        """A silent skip would make a truncated backfill look complete, and a
        rep would read 'no data found' for a client who simply was not called."""
        self._fill_ledger(budget.DAILY_CALL_CAP)
        with mock.patch("sales_app.utils.datamoon.client.requests.post"):
            with mock.patch.object(client, "api_key", return_value="test-key"):
                with self.assertRaises(DataMoonQuotaError):
                    client.get_data_by_email("someone@example.com")

    def test_one_call_below_the_cap_still_goes_through(self):
        self._fill_ledger(budget.DAILY_CALL_CAP - 1)
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(200, HIT),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="test-key"):
                client.get_data_by_phone("6199174651")
            self.assertEqual(post.call_count, 1)

    def test_another_vendors_spend_does_not_consume_our_cap(self):
        self._fill_ledger(budget.DAILY_CALL_CAP, endpoint="PropertyDetail")
        with mock.patch(
            "sales_app.utils.datamoon.client.requests.post",
            return_value=_response(200, HIT),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="test-key"):
                client.get_data_by_phone("6199174651")
            self.assertEqual(post.call_count, 1)
