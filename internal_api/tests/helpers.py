"""Shared fixtures for the internal API tests."""

import json
import os
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django_otp.oath import TOTP
from django_otp.plugins.otp_totp.models import TOTPDevice

from sales_app.tests.test_add_spouse_356 import make_fin, make_user  # noqa: F401

SERVICE_SECRET = "internal-api-test-secret"
REP_PASSWORD = "a-long-test-password-1"


def make_rep(username="rep.one", with_totp=True, **fields):
    rep = get_user_model().objects.create_user(
        username=username,
        email=fields.pop("email", f"{username}@goodloan.test"),
        password=REP_PASSWORD,
        **fields,
    )
    if with_totp:
        TOTPDevice.objects.create(user=rep, name="default", confirmed=True)
    return rep


def current_code(rep):
    device = TOTPDevice.objects.devices_for_user(rep, confirmed=True).first()
    totp = TOTP(device.bin_key, device.step, device.t0, device.digits, device.drift)
    return f"{totp.token():0{device.digits}d}"


@override_settings(SECURE_SSL_REDIRECT=False)
class InternalApiTestCase(TestCase):
    databases = ["default", "for_auth"]

    def setUp(self):
        env = patch.dict(os.environ, {"INTERNAL_API_SECRET": SERVICE_SECRET})
        env.start()
        self.addCleanup(env.stop)

    # -- credentials ---------------------------------------------------------
    def sign_in(self, rep):
        response = self.client.post(
            "/internal/token",
            data=json.dumps(
                {
                    "username": rep.username,
                    "password": REP_PASSWORD,
                    "otp": current_code(rep),
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["token"]

    def rep_headers(self, rep=None, token=None):
        if token is None:
            token = self.sign_in(rep or make_rep())
        return {"HTTP_AUTHORIZATION": f"Bearer {token}"}

    @staticmethod
    def service_headers(secret=SERVICE_SECRET):
        return {"HTTP_X_GOODLOAN_SERVICE_TOKEN": secret}

    # -- requests ------------------------------------------------------------
    def get(self, path, headers):
        return self.client.get(path, **headers)

    def send(self, method, path, body, headers):
        return getattr(self.client, method)(
            path, data=json.dumps(body), content_type="application/json", **headers
        )
