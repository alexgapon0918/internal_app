"""ISA-11: rotate_portal_passwords.

boto3 is replaced by a fake in every test: nothing here may reach Cognito.
"""

from io import StringIO
from unittest import mock

from botocore.exceptions import ClientError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from sales_app.management.commands import rotate_portal_passwords as rpp
from sales_app.models import Users

POOL = "us-east-1_TESTPOOL"


class FakeCognito:
    def __init__(self, clients):
        # clients: {client_id: ExplicitAuthFlows}
        self.clients = clients
        self.set_calls = []
        self.missing = set()

    def list_user_pool_clients(self, **kwargs):
        assert kwargs["UserPoolId"] == POOL
        return {"UserPoolClients": [{"ClientId": cid} for cid in self.clients]}

    def describe_user_pool_client(self, UserPoolId, ClientId):
        return {
            "UserPoolClient": {
                "ClientId": ClientId,
                "ClientName": f"name-{ClientId}",
                "ExplicitAuthFlows": self.clients[ClientId],
            }
        }

    def admin_set_user_password(self, **kwargs):
        if kwargs["Username"] in self.missing:
            raise ClientError(
                {"Error": {"Code": "UserNotFoundException", "Message": "x"}},
                "AdminSetUserPassword",
            )
        self.set_calls.append(kwargs)


OTP_ONLY = ["ALLOW_CUSTOM_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]


class RotatePortalPasswordsTests(TestCase):
    def setUp(self):
        for i, name in enumerate(["alice", "bob", "carol"]):
            Users.objects.create(first_name=name, last_name="x", cognito_username=name)
        Users.objects.create(first_name="nul", last_name="x", cognito_username=None)
        Users.objects.create(first_name="empty", last_name="x", cognito_username="")

    def run_cmd(self, fake, *args):
        out, err = StringIO(), StringIO()
        with mock.patch.object(rpp.Command, "_cognito", return_value=fake) as factory:
            call_command(
                "rotate_portal_passwords",
                "--user-pool-id",
                POOL,
                "--pause",
                "0",
                *args,
                stdout=out,
                stderr=err,
            )
        return out.getvalue(), err.getvalue(), factory

    def test_dry_run_is_the_default_and_makes_no_aws_call(self):
        fake = FakeCognito({"c1": OTP_ONLY})
        out, _, factory = self.run_cmd(fake)
        factory.assert_not_called()
        self.assertEqual(fake.set_calls, [])
        self.assertIn("DRY RUN", out)
        self.assertIn("in scope: 3", out)

    def test_check_clients_is_read_only(self):
        fake = FakeCognito(
            {"c1": OTP_ONLY, "c2": ["ALLOW_USER_SRP_AUTH", "ALLOW_CUSTOM_AUTH"]}
        )
        out, _, _ = self.run_cmd(fake, "--check-clients")
        self.assertEqual(fake.set_calls, [])
        self.assertIn("OPEN   name-c2 (c2): ALLOW_USER_SRP_AUTH", out)
        self.assertIn("--apply will refuse", out)

    def test_apply_refuses_while_any_client_allows_password_auth(self):
        for flows in (
            ["ALLOW_USER_PASSWORD_AUTH"],
            ["ALLOW_USER_SRP_AUTH"],
            ["ADMIN_NO_SRP_AUTH"],
            [],
        ):
            with self.subTest(flows=flows):
                fake = FakeCognito({"c1": OTP_ONLY, "c2": flows})
                with self.assertRaises(CommandError):
                    self.run_cmd(fake, "--apply")
                self.assertEqual(fake.set_calls, [])

    def test_apply_rotates_every_stored_username_with_random_passwords(self):
        fake = FakeCognito({"c1": OTP_ONLY})
        fake.missing.add("carol")
        out, err, _ = self.run_cmd(fake, "--apply")
        self.assertEqual([c["Username"] for c in fake.set_calls], ["alice", "bob"])
        passwords = [c["Password"] for c in fake.set_calls]
        self.assertEqual(len(set(passwords)), 2)
        for call in fake.set_calls:
            self.assertTrue(call["Permanent"])
            self.assertEqual(call["UserPoolId"], POOL)
            self.assertGreaterEqual(len(call["Password"]), 40)
            # Never printed anywhere.
            self.assertNotIn(call["Password"], out + err)
        self.assertIn("Rotated 2; not in the pool 1; failed 0.", out)

    def test_user_ids_csv_and_limit_narrow_the_run(self):
        import os
        import tempfile

        bob = Users.objects.get(cognito_username="bob")
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as f:
            f.write(f"user_id\n{bob.user_id}\n")
        self.addCleanup(os.unlink, f.name)
        fake = FakeCognito({"c1": OTP_ONLY})
        self.run_cmd(fake, "--apply", "--user-ids-csv", f.name)
        self.assertEqual([c["Username"] for c in fake.set_calls], ["bob"])

        fake = FakeCognito({"c1": OTP_ONLY})
        self.run_cmd(fake, "--apply", "--limit", "1")
        self.assertEqual([c["Username"] for c in fake.set_calls], ["alice"])

    def test_random_password_is_not_address_derived(self):
        a, b = rpp.random_password(), rpp.random_password()
        self.assertNotEqual(a, b)
        for pw in (a, b):
            self.assertTrue(any(c.isupper() for c in pw))
            self.assertTrue(any(c.islower() for c in pw))
            self.assertTrue(any(c.isdigit() for c in pw))
            self.assertTrue(any(not c.isalnum() for c in pw))
