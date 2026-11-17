"""Seed the OM Mortgage pilot's org and roles (GV-02, EXSTNGIMPL-481).

Pilot, decided 2026-10-21: OM Mortgage LLC is the broker company, Jason is
its broker owner, its loan officers are reps, George is the AE, and Salvador
is the GoodLoan admin. GoodLoan is the platform, so it gets no BrokerCompany.
The lender is not named yet, so none is created unless --lender is given.

Usernames are looked up in auth_app at run time. A username that isn't found
is skipped with a warning; the command never stops on it. Safe to run again:
every row is get-or-create.

    python manage.py seed_pilot_org \\
        --broker-owner jason --ae george --admin salvador \\
        --reps alice:NMLS123:TX|FL,bob:NMLS456:GA [--lender "Lender Name"]

Each rep is username[:NMLS[:STATE|STATE...]] (OB-3 licensed states; there is
no NMLS Consumer Access backfill yet).
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from sales_app.models import (
    AccountExecutive,
    AEAssignment,
    BrokerCompany,
    BrokerRep,
    Lender,
    PlatformRole,
    US_STATE_CODES,
)

PILOT_COMPANY = "OM Mortgage LLC"


class Command(BaseCommand):
    help = (
        "Seed the OM Mortgage pilot org (company, broker owner, AE, reps). Idempotent."
    )

    def add_arguments(self, parser):
        parser.add_argument("--company", default=PILOT_COMPANY)
        parser.add_argument("--broker-owner", help="Username of the broker owner.")
        parser.add_argument("--ae", help="Username of the account executive.")
        parser.add_argument("--admin", help="Username of the GoodLoan admin.")
        parser.add_argument(
            "--reps",
            default="",
            help="Comma-separated username[:NMLS[:TX|FL]] entries for the loan officers.",
        )
        parser.add_argument("--lender", help="Lender name; omitted means no lender.")

    def handle(self, *args, **opts):
        users = get_user_model().objects

        def find(username):
            if not username:
                return None
            user = users.filter(username=username).first()
            if user is None:
                self.stderr.write(self.style.WARNING(f"No user '{username}'; skipped."))
            return user

        def full_name(user):
            return (f"{user.first_name} {user.last_name}").strip()

        with transaction.atomic():
            company, _ = BrokerCompany.objects.get_or_create(name=opts["company"])
            lender = None
            if opts.get("lender"):
                lender, _ = Lender.objects.get_or_create(name=opts["lender"])

            admin = find(opts.get("admin"))
            if admin:
                PlatformRole.objects.update_or_create(
                    user_id=admin.pk,
                    defaults={"username": admin.username, "role": PlatformRole.ADMIN},
                )

            owner = find(opts.get("broker_owner"))
            if owner:
                PlatformRole.objects.update_or_create(
                    user_id=owner.pk,
                    defaults={
                        "username": owner.username,
                        "role": PlatformRole.BROKER_OWNER,
                        "broker_company": company,
                    },
                )

            ae_user = find(opts.get("ae"))
            if ae_user:
                ae, _ = AccountExecutive.objects.update_or_create(
                    user_id=ae_user.pk,
                    defaults={
                        "username": ae_user.username,
                        "full_name": full_name(ae_user),
                        "lender": lender,
                    },
                )
                AEAssignment.objects.get_or_create(
                    account_executive=ae, broker_company=company
                )
                PlatformRole.objects.update_or_create(
                    user_id=ae_user.pk,
                    defaults={"username": ae_user.username, "role": PlatformRole.AE},
                )

            reps = 0
            for item in filter(None, (s.strip() for s in opts["reps"].split(","))):
                username, _, rest = item.partition(":")
                nmls, _, states = rest.partition(":")
                user = find(username)
                if user is None:
                    continue
                licensed = sorted(
                    {s.strip().upper() for s in states.split("|") if s.strip()}
                )
                unknown = [s for s in licensed if s not in US_STATE_CODES]
                if unknown:
                    self.stderr.write(
                        self.style.WARNING(
                            f"{username}: unknown state(s) {', '.join(unknown)} ignored."
                        )
                    )
                    licensed = [s for s in licensed if s in US_STATE_CODES]
                BrokerRep.objects.update_or_create(
                    user_id=user.pk,
                    defaults={
                        "username": user.username,
                        "full_name": full_name(user),
                        "nmls_id": nmls,
                        "licensed_states": licensed,
                        "broker_company": company,
                    },
                )
                PlatformRole.objects.update_or_create(
                    user_id=user.pk,
                    defaults={"username": user.username, "role": PlatformRole.REP},
                )
                reps += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"{company.name}: owner={'yes' if owner else 'no'}, "
                f"ae={'yes' if ae_user else 'no'}, reps={reps}, "
                f"lender={lender.name if lender else 'none'}"
            )
        )
