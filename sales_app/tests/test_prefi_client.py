"""Tests for the Pre-Fi pre-qualification API client.

SimpleTestCase (not TestCase) on purpose: this module mocks `requests`
entirely and touches no models, so it needs no database. SimpleTestCase
refuses DB access, which keeps `manage.py test` from ever standing up a
database in a checkout whose .env points at production.
"""

import json
from pathlib import Path
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from sales_app.utils.prefi.client import prequalify
from sales_app.utils.prefi.errors import PreFiAuthError, PreFiError

FIXTURE = Path(__file__).parent / "fixtures" / "prefi_sample_response.json"


def _payload():
    return {
        "first_name": "John",
        "last_name": "Smith",
        "email": "john.smith@example.com",
        "phone": "1234567890",
        "consent_ip": "172.56.0.42",
        "consent_date": "2026-07-20T09:50:38-0700",
    }


class TestPreFiClient(SimpleTestCase):
    def _mock_response(self, status_code=200, body=None):
        resp = Mock()
        resp.status_code = status_code
        resp.json.return_value = (
            body if body is not None else json.loads(FIXTURE.read_text())
        )
        resp.raise_for_status = Mock()
        return resp

    @patch("sales_app.utils.prefi.client.config")
    @patch("sales_app.utils.prefi.client.requests.post")
    def test_sends_bearer_token_and_required_fields(self, mock_post, mock_config):
        mock_config.side_effect = lambda key, **kw: {
            "PREFI_API_URL": "https://api.pre-fi.com/api/v2",
            "PREFI_API_TOKEN": "test-token",
        }[key]
        mock_post.return_value = self._mock_response()

        prequalify(**_payload())

        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], "https://api.pre-fi.com/api/v2/pre-qualification")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-token")
        sent = kwargs["json"]
        self.assertEqual(sent["FirstName"], "John")
        self.assertEqual(sent["ConsentIP"], "172.56.0.42")
        self.assertEqual(sent["ConsentDate"], "2026-07-20T09:50:38-0700")
        self.assertNotIn("Address", sent)  # optional fields omitted when absent

    @patch("sales_app.utils.prefi.client.config")
    @patch("sales_app.utils.prefi.client.requests.post")
    def test_401_raises_auth_error_without_retry(self, mock_post, mock_config):
        mock_config.side_effect = lambda key, **kw: "x"
        mock_post.return_value = self._mock_response(status_code=401, body={})

        with self.assertRaises(PreFiAuthError):
            prequalify(**_payload())
        self.assertEqual(mock_post.call_count, 1)

    @patch("sales_app.utils.prefi.client.time.sleep")
    @patch("sales_app.utils.prefi.client.config")
    @patch("sales_app.utils.prefi.client.requests.post")
    def test_500_retries_three_times_then_raises(
        self, mock_post, mock_config, mock_sleep
    ):
        mock_config.side_effect = lambda key, **kw: "x"
        mock_post.return_value = self._mock_response(status_code=500, body={})

        with self.assertRaises(PreFiError):
            prequalify(**_payload())
        self.assertEqual(mock_post.call_count, 3)

    @patch("sales_app.utils.prefi.client.config")
    @patch("sales_app.utils.prefi.client.requests.post")
    def test_vendor_failure_status_raises_with_message(self, mock_post, mock_config):
        mock_config.side_effect = lambda key, **kw: "x"
        mock_post.return_value = self._mock_response(
            body={
                "Status": "Failure",
                "Code": "200",
                "Errors": ["No credit file found"],
            }
        )

        with self.assertRaises(PreFiError) as ctx:
            prequalify(**_payload())
        self.assertIn("No credit file found", str(ctx.exception))

    @patch("sales_app.utils.prefi.client.config")
    @patch("sales_app.utils.prefi.client.requests.post")
    def test_optional_fields_are_forwarded_when_given(self, mock_post, mock_config):
        mock_config.side_effect = lambda key, **kw: "x"
        mock_post.return_value = self._mock_response()

        prequalify(
            **_payload(),
            address="14 Union St.",
            city="San Diego",
            state="CA",
            zip_code="92101",
        )

        sent = mock_post.call_args[1]["json"]
        self.assertEqual(sent["Address"], "14 Union St.")
        self.assertEqual(sent["Zip"], "92101")

    @patch("sales_app.utils.prefi.client.config")
    @patch("sales_app.utils.prefi.client.requests.post")
    def test_over_cap_optional_fields_are_left_out_not_cut(
        self, mock_post, mock_config
    ):
        # Production: 7 Failure rows "City can not exceed 15 characters." and
        # 3.4% of clients have a city over 15 (e.g. COLORADO SPRINGS).
        mock_config.side_effect = lambda key, **kw: "x"
        mock_post.return_value = self._mock_response()

        prequalify(
            **_payload(),
            address="1" * 39,
            city="COLORADO SPRINGS",
            state="Colorado",
            zip_code="80903-1234",  # format_zip_code's ZIP+4 shape
        )

        sent = mock_post.call_args[1]["json"]
        for key in ("Address", "City", "State", "Zip"):
            self.assertNotIn(key, sent)

        prequalify(
            **_payload(),
            address="1" * 38,
            city="HUNTINGTON BCH",
            state="CO",
            zip_code="80903",
        )

        sent = mock_post.call_args[1]["json"]
        self.assertEqual(
            [sent["Address"], sent["City"], sent["State"], sent["Zip"]],
            ["1" * 38, "HUNTINGTON BCH", "CO", "80903"],
        )
