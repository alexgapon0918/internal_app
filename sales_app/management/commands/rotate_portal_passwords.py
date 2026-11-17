"""Replace every client's address-derived Cognito password with a random one (ISA-11).

The calculations pipeline created each client's Cognito user with a PERMANENT
password made from their street address. Anyone with the mailing address could
reproduce it. Clients now sign in with a one-time code, so this command sets
each of those users to a long random password that is generated in memory,
sent to Cognito once, and never stored, printed or logged. Nobody can recover
it, which is the point.

DRY RUN BY DEFAULT. Three modes, from safest to live:

    # 1. Dry run: reads the local database only. No AWS call, no writes.
    python manage.py rotate_portal_passwords --user-pool-id us-east-1_XXXX

    # 2. Check the pool's app clients. Read-only AWS calls
    #    (ListUserPoolClients, DescribeUserPoolClient).
    python manage.py rotate_portal_passwords --user-pool-id us-east-1_XXXX --check-clients

    # 3. Rotate. Runs the client check first and refuses if any app client in
    #    the pool still allows password sign-in.
    python manage.py rotate_portal_passwords --user-pool-id us-east-1_XXXX --apply

Running --apply against production is Salvador's call (see the ISA-11 PR
checklist). The client check is a hard gate on purpose: while an app client
allows ALLOW_USER_PASSWORD_AUTH or SRP, a password is still a way in, so
OTP-only sign-in has to be confirmed before rotation is meaningful.

Which users: every distinct, non-empty ``users.cognito_username``. Those are the
accounts the pipeline created with an address password. Restrict with
``--user-ids-csv`` (a ``user_id`` column) or ``--limit`` for a pilot.
"""

import csv
import secrets
import time

from django.core.management.base import BaseCommand, CommandError

from sales_app.models import Users

# Explicit auth flows that accept a password. Legacy names included: an app
# client created before the ALLOW_ prefix may still report them.
PASSWORD_FLOWS = frozenset(
    {
        "ALLOW_USER_PASSWORD_AUTH",
        "ALLOW_USER_SRP_AUTH",
        "ALLOW_ADMIN_USER_PASSWORD_AUTH",
        "USER_PASSWORD_AUTH",
        "ADMIN_NO_SRP_AUTH",
    }
)


def random_password():
    """~256 random bits, plus one of each character class so any Cognito
    password policy accepts it. Never stored, never logged."""
    return "Gl1!" + secrets.token_urlsafe(32)


def password_flows_allowed(client_description):
    """The password flows an app client still allows.

    An app client with no ExplicitAuthFlows is NOT closed: Cognito then
    defaults to ALLOW_USER_SRP_AUTH, ALLOW_CUSTOM_AUTH and
    ALLOW_REFRESH_TOKEN_AUTH, so SRP password sign-in still works.
    """
    flows = client_description.get("ExplicitAuthFlows") or []
    if not flows:
        return {"ALLOW_USER_SRP_AUTH (Cognito default: ExplicitAuthFlows is empty)"}
    return set(flows) & PASSWORD_FLOWS


class Command(BaseCommand):
    help = (
        "Set a random, unrecoverable Cognito password for every client "
        "(ISA-11). Dry run unless --apply."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--user-pool-id", required=True, help="Cognito user pool id."
        )
        parser.add_argument("--region", default="us-east-1")
        parser.add_argument(
            "--check-clients",
            action="store_true",
            help="Read-only: report which app clients in the pool still allow password sign-in.",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually rotate. Without it nothing is written anywhere.",
        )
        parser.add_argument(
            "--user-ids-csv", help="Only these clients (CSV with a user_id column)."
        )
        parser.add_argument(
            "--limit", type=int, default=0, help="Stop after N users (0 = all)."
        )
        parser.add_argument(
            "--pause",
            type=float,
            default=0.05,
            help="Seconds between AdminSetUserPassword calls (default 0.05, about 20/s).",
        )

    # -- inputs ---------------------------------------------------------------

    def _usernames(self, options):
        qs = Users.objects.exclude(cognito_username__isnull=True).exclude(
            cognito_username=""
        )
        if options.get("user_ids_csv"):
            with open(options["user_ids_csv"], newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                if not reader.fieldnames or "user_id" not in reader.fieldnames:
                    raise CommandError("--user-ids-csv needs a 'user_id' column.")
                ids = [
                    int(r["user_id"])
                    for r in reader
                    if (r.get("user_id") or "").strip().isdigit()
                ]
            qs = qs.filter(user_id__in=ids)
        names = list(
            qs.order_by("cognito_username")
            .values_list("cognito_username", flat=True)
            .distinct()
        )
        if options.get("limit"):
            names = names[: options["limit"]]
        return names

    def _cognito(self, region):
        import boto3
        from botocore.config import Config

        return boto3.client(
            "cognito-idp",
            region_name=region,
            config=Config(retries={"mode": "adaptive", "max_attempts": 10}),
        )

    # -- steps ----------------------------------------------------------------

    def _check_clients(self, client, pool_id):
        """Return {client_name (id): allowed password flows} for open clients."""
        open_clients = {}
        token = None
        while True:
            kwargs = {"UserPoolId": pool_id, "MaxResults": 60}
            if token:
                kwargs["NextToken"] = token
            page = client.list_user_pool_clients(**kwargs)
            for summary in page.get("UserPoolClients", []):
                desc = client.describe_user_pool_client(
                    UserPoolId=pool_id, ClientId=summary["ClientId"]
                )["UserPoolClient"]
                allowed = password_flows_allowed(desc)
                label = f"{desc.get('ClientName', '?')} ({summary['ClientId']})"
                if allowed:
                    open_clients[label] = sorted(allowed)
                    self.stdout.write(
                        self.style.ERROR(
                            f"  OPEN   {label}: {', '.join(sorted(allowed))}"
                        )
                    )
                else:
                    self.stdout.write(
                        f"  closed {label}: {', '.join(desc.get('ExplicitAuthFlows', []))}"
                    )
            token = page.get("NextToken")
            if not token:
                return open_clients

    def handle(self, *args, **options):
        pool_id = options["user_pool_id"]
        names = self._usernames(options)
        self.stdout.write(f"User pool: {pool_id}")
        self.stdout.write(f"Clients with a cognito_username in scope: {len(names)}")

        if not options["apply"] and not options["check_clients"]:
            self.stdout.write(
                self.style.WARNING(
                    "DRY RUN: no AWS call made and nothing written. "
                    "Next: --check-clients, then --apply."
                )
            )
            for name in names[:5]:
                self.stdout.write(f"  would rotate {name}")
            if len(names) > 5:
                self.stdout.write(f"  ... and {len(names) - 5} more")
            return

        client = self._cognito(options["region"])
        self.stdout.write("App clients in the pool:")
        open_clients = self._check_clients(client, pool_id)

        if not options["apply"]:
            if open_clients:
                self.stdout.write(
                    self.style.ERROR(
                        f"{len(open_clients)} app client(s) still allow password sign-in. "
                        "--apply will refuse until they are closed."
                    )
                )
            else:
                self.stdout.write(
                    self.style.SUCCESS("No app client allows password sign-in.")
                )
            return

        if open_clients:
            raise CommandError(
                "Refusing to rotate: these app clients still allow password sign-in: "
                + "; ".join(f"{k}: {', '.join(v)}" for k, v in open_clients.items())
                + ". Close them first (OTP-only), then re-run."
            )

        from botocore.exceptions import ClientError

        rotated = missing = failed = 0
        for i, name in enumerate(names, 1):
            try:
                client.admin_set_user_password(
                    UserPoolId=pool_id,
                    Username=name,
                    Password=random_password(),
                    Permanent=True,
                )
                rotated += 1
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                if code == "UserNotFoundException":
                    missing += 1
                else:
                    failed += 1
                    # The code only: the message can echo request fields.
                    self.stderr.write(f"  failed {name}: {code}")
            if i % 500 == 0:
                self.stdout.write(f"  {i}/{len(names)}")
            if options["pause"]:
                time.sleep(options["pause"])

        self.stdout.write(
            self.style.SUCCESS(
                f"Rotated {rotated}; not in the pool {missing}; failed {failed}."
            )
        )
        if failed:
            raise CommandError(
                f"{failed} user(s) failed; re-run to retry (rotation is idempotent)."
            )
