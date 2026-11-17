"""Rep tokens (POST /internal/token) and the service token. Every view checks one."""

import os
import time
from unittest.mock import patch

from django.core.cache import cache
from django_otp.plugins.otp_totp.models import TOTPDevice

from internal_api import auth

from .helpers import REP_PASSWORD, InternalApiTestCase, current_code, make_rep


class TokenTests(InternalApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.rep = make_rep()

    def token(self, **body):
        return self.send("post", "/internal/token", body, {})

    def test_password_and_code_issue_a_bearer_token(self):
        response = self.token(
            username=self.rep.username,
            password=REP_PASSWORD,
            otp=current_code(self.rep),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["token"].startswith("glr_"))
        self.assertEqual(body["tokenType"], "Bearer")
        self.assertEqual(body["rep"]["username"], self.rep.username)
        self.assertLessEqual(body["expiresIn"], 3600)
        me = self.get(
            "/internal/me/", {"HTTP_AUTHORIZATION": f"Bearer {body['token']}"}
        )
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["id"], self.rep.pk)

    def test_email_signs_in_too(self):
        response = self.token(
            email=self.rep.email.upper(),
            password=REP_PASSWORD,
            otp=current_code(self.rep),
        )
        self.assertEqual(response.status_code, 200)

    def test_wrong_password_or_code_is_401_and_says_nothing_more(self):
        wrong_password = self.token(
            username=self.rep.username, password="nope", otp=current_code(self.rep)
        )
        wrong_code = self.token(
            username=self.rep.username, password=REP_PASSWORD, otp="000000"
        )
        for response in (wrong_password, wrong_code):
            self.assertEqual(response.status_code, 401)
            self.assertEqual(
                response.json()["error"], "Wrong username, password or code."
            )

    def test_every_field_is_required(self):
        response = self.token(username=self.rep.username, password=REP_PASSWORD)
        self.assertEqual(response.status_code, 400)

    def test_a_rep_without_an_authenticator_cannot_get_a_token(self):
        bare = make_rep("rep.bare", with_totp=False)
        response = self.token(
            username=bare.username, password=REP_PASSWORD, otp="123456"
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "totp_not_set_up")

    def test_an_inactive_rep_cannot_sign_in(self):
        self.rep.is_active = False
        self.rep.save()
        response = self.token(
            username=self.rep.username,
            password=REP_PASSWORD,
            otp=current_code(self.rep),
        )
        self.assertEqual(response.status_code, 401)

    def test_five_failures_lock_the_username_out(self):
        for _ in range(auth.MAX_FAILED_SIGN_INS):
            self.token(username=self.rep.username, password="nope", otp="000000")
        response = self.token(
            username=self.rep.username,
            password=REP_PASSWORD,
            otp=current_code(self.rep),
        )
        self.assertEqual(response.status_code, 429)

    def test_the_token_is_never_logged(self):
        with self.assertLogs("internal_api", level="WARNING") as logs:
            self.get("/internal/me/", {"HTTP_AUTHORIZATION": "Bearer glr_forged.value"})
        self.assertNotIn("glr_forged", "\n".join(logs.output))


class RepTokenLifetimeTests(InternalApiTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.rep = make_rep()
        self.token = self.sign_in(self.rep)
        self.headers = {"HTTP_AUTHORIZATION": f"Bearer {self.token}"}

    def me(self):
        return self.get("/internal/me/", self.headers)

    def test_an_expired_token_is_401(self):
        with patch.dict(os.environ, {"INTERNAL_API_REP_TOKEN_TTL_SECONDS": "1"}):
            with patch("django.core.signing.time.time", return_value=time.time() + 5):
                response = self.me()
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["code"], "token_invalid")

    def test_a_password_change_revokes_it(self):
        self.rep.set_password("a-different-password-2")
        self.rep.save()
        self.assertEqual(self.me().status_code, 401)

    def test_deactivating_the_rep_revokes_it(self):
        self.rep.is_active = False
        self.rep.save()
        self.assertEqual(self.me().status_code, 401)

    def test_removing_the_authenticator_revokes_it(self):
        TOTPDevice.objects.filter(user=self.rep).delete()
        self.assertEqual(self.me().status_code, 401)

    def test_a_tampered_token_is_401(self):
        response = self.get(
            "/internal/me/", {"HTTP_AUTHORIZATION": f"Bearer {self.token}x"}
        )
        self.assertEqual(response.status_code, 401)

    def test_refresh_keeps_the_original_sign_in_time(self):
        response = self.send("post", "/internal/token/refresh/", {}, self.headers)
        self.assertEqual(response.status_code, 200)
        fresh = response.json()["token"]
        _rep, signed_in = auth.rep_from_token(fresh)
        _rep, original = auth.rep_from_token(self.token)
        self.assertEqual(signed_in, original)

    def test_refresh_stops_at_the_session_cap(self):
        with patch.dict(os.environ, {"INTERNAL_API_REP_SESSION_MAX_SECONDS": "1"}):
            with patch("internal_api.auth.time.time", return_value=time.time() + 5):
                response = self.send(
                    "post", "/internal/token/refresh/", {}, self.headers
                )
        self.assertEqual(response.status_code, 401)


class ServiceTokenTests(InternalApiTestCase):
    def test_no_credentials_is_403(self):
        self.assertEqual(self.get("/internal/clients/?ids=1", {}).status_code, 403)

    def test_a_wrong_service_token_is_403(self):
        response = self.get("/internal/clients/?ids=1", self.service_headers("wrong"))
        self.assertEqual(response.status_code, 403)

    def test_an_unset_secret_fails_closed(self):
        with patch.dict(os.environ, {"INTERNAL_API_SECRET": ""}):
            response = self.get("/internal/clients/?ids=1", self.service_headers(""))
        self.assertEqual(response.status_code, 403)

    def test_the_right_service_token_reads(self):
        response = self.get("/internal/clients/?ids=1", self.service_headers())
        self.assertEqual(response.status_code, 200)

    def test_the_service_token_cannot_act_as_a_rep(self):
        response = self.get("/internal/me/", self.service_headers())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["code"], "rep_required")

    def test_the_schema_is_public(self):
        response = self.get("/internal/schema/", {})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["openapi"], "3.1.0")
