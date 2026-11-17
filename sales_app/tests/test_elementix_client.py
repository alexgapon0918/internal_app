"""Tests for the Elementix HTTP transport.

The properties worth locking are the ones that are dangerous to get wrong
rather than the ones that are easy to test:

* the two fair-lending filters can never reach the vendor
* an auth failure is never retried and never leaks the response body
* a 5xx is retried, a 4xx is not
* the confirmed {"data": [...], "nextPage": N} envelope is unwrapped

No network. requests.get is patched throughout.
"""

import unittest
from unittest import mock

from django.test import SimpleTestCase

from sales_app.utils.elementix import client
from sales_app.utils.elementix.errors import (
    ElementixAuthError,
    ElementixBlockedFilterError,
    ElementixError,
)


def setUpModule():
    # Every test here patches requests.get/post, so nothing leaves the
    # machine -- but _headers() still refuses to build a request without a
    # key. These tests used to pass only where the developer's .env carried a
    # real `elementix=` key, and failed on a clean checkout (and in CI, which
    # has none). Give the whole module a dummy key, as PostTransportTests
    # already did per test.
    patcher = mock.patch.object(client, "api_key", return_value="test-key")
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


def _response(status=200, body=None, raises_json=False):
    resp = mock.Mock()
    resp.status_code = status
    if raises_json:
        resp.json.side_effect = ValueError("Expecting value")
    else:
        resp.json.return_value = body if body is not None else {}
    resp.raise_for_status = mock.Mock()
    return resp


class BlockedFilterTests(SimpleTestCase):
    """Fair lending. These two parameters demonstrably work on their side, so
    the only thing standing between an engineer and ECOA/Reg B exposure is
    this guard."""

    def test_hispanic_name_filter_is_refused(self):
        with mock.patch("sales_app.utils.elementix.client.requests.get") as get:
            with self.assertRaises(ElementixBlockedFilterError):
                client.get("/people", {"hasHispanicName": True})
            get.assert_not_called()

    def test_gender_filter_is_refused(self):
        with mock.patch("sales_app.utils.elementix.client.requests.get") as get:
            with self.assertRaises(ElementixBlockedFilterError):
                client.get("/people", {"gender": "male"})
            get.assert_not_called()

    def test_refusal_happens_before_the_request_leaves(self):
        """Not just "it raises" -- it must raise without touching the network,
        so a blocked filter cannot be logged on the vendor's side either."""
        with mock.patch("sales_app.utils.elementix.client.requests.get") as get:
            with self.assertRaises(ElementixBlockedFilterError):
                client.get("/people", {"states": "TX", "gender": "female"})
            get.assert_not_called()

    def test_the_blocklist_itself_is_not_silently_emptied(self):
        self.assertEqual(set(client._BLOCKED_PARAMS), {"hasHispanicName", "gender"})

    def test_ordinary_filters_still_pass(self):
        with mock.patch(
            "sales_app.utils.elementix.client.requests.get",
            return_value=_response(200, {"data": []}),
        ) as get:
            client.get("/people", {"states": "TX", "minLoanCount": 5})
            self.assertEqual(get.call_count, 1)


class AuthFailureTests(SimpleTestCase):
    def test_401_raises_auth_error_and_is_not_retried(self):
        with mock.patch(
            "sales_app.utils.elementix.client.requests.get",
            return_value=_response(401, {"error": "Unauthorized"}),
        ) as get:
            with self.assertRaises(ElementixAuthError):
                client.get("/coverage")
            self.assertEqual(get.call_count, 1, "an auth failure must not retry")

    def test_403_is_also_an_auth_error(self):
        with mock.patch(
            "sales_app.utils.elementix.client.requests.get",
            return_value=_response(403, {}),
        ):
            with self.assertRaises(ElementixAuthError):
                client.get("/coverage")

    def test_auth_error_message_does_not_carry_the_response_body(self):
        """The vendor may echo the key back in an error body. It must never
        reach a log line or an exception string."""
        secret = "elx_live_supersecretkey"
        with mock.patch(
            "sales_app.utils.elementix.client.requests.get",
            return_value=_response(401, {"echo": secret}),
        ):
            with self.assertRaises(ElementixAuthError) as ctx:
                client.get("/coverage")
            self.assertNotIn(secret, str(ctx.exception))


class RetryTests(SimpleTestCase):
    def test_5xx_is_retried_then_raises(self):
        with mock.patch(
            "sales_app.utils.elementix.client.requests.get",
            return_value=_response(500, {}),
        ) as get:
            with mock.patch("sales_app.utils.elementix.client.time.sleep"):
                with self.assertRaises(ElementixError):
                    client.get("/people")
            self.assertEqual(get.call_count, client._MAX_RETRIES)

    def test_5xx_then_success_returns_the_body(self):
        with mock.patch(
            "sales_app.utils.elementix.client.requests.get",
            side_effect=[_response(500, {}), _response(200, {"data": [{"id": "x"}]})],
        ):
            with mock.patch("sales_app.utils.elementix.client.time.sleep"):
                body = client.get("/people")
        self.assertEqual(body, {"data": [{"id": "x"}]})

    def test_non_json_body_is_an_error_not_a_crash(self):
        """Their SPA serves an HTML shell on unknown /api paths, which is how
        a wrong path presents. It must read as an error, not a JSON traceback."""
        with mock.patch(
            "sales_app.utils.elementix.client.requests.get",
            return_value=_response(200, raises_json=True),
        ):
            with self.assertRaises(ElementixError):
                client.get("/nope")


class EnvelopeTests(SimpleTestCase):
    """The one shape confirmed against a live 200 on 2026-08-14."""

    def test_get_rows_unwraps_data_and_next_page(self):
        with mock.patch(
            "sales_app.utils.elementix.client.requests.get",
            return_value=_response(
                200, {"data": [{"id": "a"}, {"id": "b"}], "nextPage": 2}
            ),
        ):
            rows, next_page = client.get_rows("/coverage")
        self.assertEqual(len(rows), 2)
        self.assertEqual(next_page, 2)

    def test_missing_data_key_yields_empty_rows(self):
        with mock.patch(
            "sales_app.utils.elementix.client.requests.get",
            return_value=_response(200, {"nextPage": None}),
        ):
            rows, next_page = client.get_rows("/coverage")
        self.assertEqual(rows, [])
        self.assertIsNone(next_page)

    def test_request_counter_increments(self):
        before = client.request_count()
        with mock.patch(
            "sales_app.utils.elementix.client.requests.get",
            return_value=_response(200, {"data": []}),
        ):
            client.get("/coverage")
        self.assertEqual(client.request_count(), before + 1)


class NoUnlockTests(SimpleTestCase):
    def test_the_client_exposes_no_credit_spending_function(self):
        """Unlocking a contact is the only metered action on the platform.
        Adding it must be a deliberate act, not an import away."""
        for name in dir(client):
            self.assertNotIn(
                "unlock", name.lower(), f"{name} looks like a credit-spending call"
            )


class PostTransportTests(SimpleTestCase):
    """POST exists for one reason: names do not belong in query strings."""

    def test_post_sends_body_as_json_and_returns_parsed(self):
        with mock.patch(
            "sales_app.utils.elementix.client.requests.post",
            return_value=_response(200, {"results": [{"id": "x"}]}),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="k"):
                out = client.post("/search", {"query": "George Kartozia"})
        self.assertEqual(out, {"results": [{"id": "x"}]})
        self.assertEqual(post.call_args.kwargs["json"], {"query": "George Kartozia"})
        self.assertNotIn(
            "params", post.call_args.kwargs, "a name must never reach the query string"
        )

    def test_post_counts_against_the_request_budget(self):
        before = client.request_count()
        with mock.patch(
            "sales_app.utils.elementix.client.requests.post",
            return_value=_response(200, {"results": []}),
        ):
            with mock.patch.object(client, "api_key", return_value="k"):
                client.post("/search", {"query": "a"})
        self.assertEqual(client.request_count(), before + 1)

    def test_post_raises_auth_error_on_401_and_never_retries(self):
        with mock.patch(
            "sales_app.utils.elementix.client.requests.post",
            return_value=_response(401, {}),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="k"):
                with self.assertRaises(ElementixAuthError):
                    client.post("/search", {"query": "a"})
        self.assertEqual(post.call_count, 1)

    def test_post_4xx_is_an_elementix_error_not_a_requests_error(self):
        with mock.patch(
            "sales_app.utils.elementix.client.requests.post",
            return_value=_response(400, {"error": "malformed query"}),
        ) as post:
            with mock.patch.object(client, "api_key", return_value="k"):
                with self.assertRaises(ElementixError):
                    client.post("/search", {"query": "a"})
        self.assertEqual(post.call_count, 1, "a 4xx must not retry")

    def test_post_body_cannot_carry_a_blocked_fair_lending_filter(self):
        with mock.patch("sales_app.utils.elementix.client.requests.post") as post:
            with self.assertRaises(ElementixBlockedFilterError) as ctx:
                client.post("/search", {"query": "a", "hasHispanicName": True})
        post.assert_not_called()
        self.assertIn("(body)", str(ctx.exception))

    def test_post_body_cannot_carry_gender_either(self):
        with mock.patch("sales_app.utils.elementix.client.requests.post") as post:
            with self.assertRaises(ElementixBlockedFilterError):
                client.post("/search", {"query": "a", "gender": "male"})
        post.assert_not_called()

    def test_post_body_cannot_hide_a_blocked_filter_one_level_down(self):
        """A JSON body can nest a filter object where a query string cannot --
        the guard must walk into it, not just check the top level."""
        with mock.patch("sales_app.utils.elementix.client.requests.post") as post:
            with self.assertRaises(ElementixBlockedFilterError):
                client.post("/search", {"query": "a", "filters": {"gender": "male"}})
        post.assert_not_called()
