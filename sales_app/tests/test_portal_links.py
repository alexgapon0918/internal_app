"""ISA-10: opaque per-client sign-in links.

The token printed on a mailer is 128 random bits, stored only as its sha256,
expires, can be revoked, and resolves to one client for one purpose: starting
OTP sign-in. resolve_signin_token is the reference for the sign-in side
(lambdas go_lander_auth), so its refusals are pinned here.
"""

import hashlib
from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from sales_app import portal_links
from sales_app.models import PortalLinkToken


class MintTests(TestCase):
    def test_token_is_128_bits_urlsafe_and_stored_hashed(self):
        token = portal_links.mint_signin_token(101, batch="b1", created_by="t")
        self.assertRegex(token, r"^[A-Za-z0-9_-]{22}$")
        row = PortalLinkToken.objects.get()
        self.assertEqual(row.token_hash, hashlib.sha256(token.encode()).hexdigest())
        self.assertNotIn(token, row.token_hash)
        self.assertEqual(row.user_id, 101)
        self.assertEqual(row.purpose, "signin")
        self.assertEqual(row.batch, "b1")
        self.assertIsNone(row.used_at)
        self.assertIsNone(row.revoked_at)

    def test_default_expiry(self):
        portal_links.mint_signin_token(101)
        row = PortalLinkToken.objects.get()
        self.assertAlmostEqual(
            (row.expires_at - row.created_at).total_seconds(),
            timedelta(days=portal_links.DEFAULT_TTL_DAYS).total_seconds(),
            delta=1,
        )

    def test_link_shape(self):
        link = portal_links.mint_signin_link(101)
        self.assertRegex(
            link, r"^https://www\.goodloan\.ai/signin\?t=[A-Za-z0-9_-]{22}$"
        )

    def test_tokens_are_unique(self):
        tokens = {portal_links.mint_signin_token(101) for _ in range(50)}
        self.assertEqual(len(tokens), 50)

    def test_rejects_non_positive_ttl(self):
        with self.assertRaises(ValueError):
            portal_links.mint_signin_token(101, ttl_days=0)

    def test_str_never_shows_the_hash(self):
        portal_links.mint_signin_token(101)
        row = PortalLinkToken.objects.get()
        self.assertNotIn(row.token_hash, str(row))


class ResolveTests(TestCase):
    def setUp(self):
        self.token = portal_links.mint_signin_token(202, batch="run-a")
        self.row = PortalLinkToken.objects.get()

    def test_active_token_resolves_to_its_client(self):
        self.assertEqual(portal_links.resolve_signin_token(self.token).user_id, 202)

    def test_expired_token_does_not_resolve(self):
        PortalLinkToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertIsNone(portal_links.resolve_signin_token(self.token))

    def test_revoked_token_does_not_resolve(self):
        portal_links.revoke(user_id=202)
        self.assertIsNone(portal_links.resolve_signin_token(self.token))

    def test_hash_itself_is_not_a_token(self):
        self.assertIsNone(portal_links.resolve_signin_token(self.row.token_hash))

    def test_malformed_input_never_reaches_the_db(self):
        for bad in (
            "",
            None,
            12345,
            self.token + "x",
            self.token[:-1],
            self.token[:-1] + "=",
            "../" + self.token[3:],
            "a" * 22 + "\n",
        ):
            with self.subTest(bad=bad):
                with self.assertNumQueries(0):
                    self.assertIsNone(portal_links.resolve_signin_token(bad))

    def test_wrong_purpose_does_not_resolve(self):
        PortalLinkToken.objects.update(purpose="other")
        self.assertIsNone(portal_links.resolve_signin_token(self.token))

    def test_use_is_recorded_once_and_does_not_end_the_link(self):
        link = portal_links.resolve_signin_token(self.token)
        portal_links.mark_used(link)
        first = PortalLinkToken.objects.get().used_at
        self.assertIsNotNone(first)
        portal_links.mark_used(link)
        self.assertEqual(PortalLinkToken.objects.get().used_at, first)
        self.assertIsNotNone(portal_links.resolve_signin_token(self.token))


class RevokeTests(TestCase):
    def test_revoke_by_batch_leaves_other_runs_alone(self):
        a = portal_links.mint_signin_token(1, batch="run-a")
        b = portal_links.mint_signin_token(1, batch="run-b")
        self.assertEqual(portal_links.revoke(batch="run-a"), 1)
        self.assertIsNone(portal_links.resolve_signin_token(a))
        self.assertIsNotNone(portal_links.resolve_signin_token(b))

    def test_revoke_by_user_leaves_other_clients_alone(self):
        a = portal_links.mint_signin_token(1)
        b = portal_links.mint_signin_token(2)
        self.assertEqual(portal_links.revoke(user_id=1), 1)
        self.assertIsNone(portal_links.resolve_signin_token(a))
        self.assertIsNotNone(portal_links.resolve_signin_token(b))

    def test_revoke_without_a_filter_refuses(self):
        portal_links.mint_signin_token(1)
        with self.assertRaises(ValueError):
            portal_links.revoke()
        self.assertEqual(
            PortalLinkToken.objects.filter(revoked_at__isnull=True).count(), 1
        )

    def test_command(self):
        token = portal_links.mint_signin_token(7, batch="run-z")
        out = StringIO()
        call_command("revoke_portal_links", batch="run-z", stdout=out)
        self.assertIn("Revoked 1 link(s).", out.getvalue())
        self.assertIsNone(portal_links.resolve_signin_token(token))

    def test_command_needs_a_filter(self):
        with self.assertRaises(CommandError):
            call_command("revoke_portal_links")
