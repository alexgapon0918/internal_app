"""Seed made-up God View prospects on the pilot org. STAGING ONLY.

Run sales_app's `seed_pilot_org` first: it creates OM Mortgage LLC, Jason's
broker-owner role, George's AE assignment, Salvador's admin role and the OM
loan officers (BrokerRep). This command adds no people and no org rows. It
creates demo prospects, their households and opportunities, assigns them
round-robin to the company's active loan officers, and records stage events
so every pipeline column has something in it.

    python manage.py seed_god_view_demo                      # dry run
    python manage.py seed_god_view_demo --commit [--lender "GoodLoan"]

With --lender, the files that reached a lender carry that Lender, so a lender
user sees them once submitted and the pre-submission file only as a count.

DRY RUN BY DEFAULT: nothing is written without --commit, and the target host
is printed first. Writing is refused unless the database is on this machine
or GOODLOAN_ENVIRONMENT=staging is set for the run. prod_guard (ISA-17)
refuses it on any remote host as well, since it is not in ALLOWED_ON_PROD.

No real client PII: prospects are "Demo Prospect NN", example.com addresses
(RFC 2606) and 555-01xx numbers (614-555-01NN), so a demo client that reaches
a dialer or mailer reaches nobody. Re-running is safe: clients are keyed on
email and stage events on fixed event ids.
"""

import os
from datetime import date, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import connections, transaction
from django.utils import timezone

from pipeline_core.backfill import apply_plan, build_plan
from pipeline_core.models import Opportunity, Person
from pipeline_core.services import record_stage_event
from pipeline_core.stages import Source, Stage, los_source
from sales_app.models import BrokerCompany, BrokerRep, Lender

LOCAL_HOSTS = {"", "127.0.0.1", "localhost", "::1", "0.0.0.0", "host.docker.internal"}
PILOT_COMPANY = "OM Mortgage LLC"

CREATED, DASH, CAM = Stage.OPPORTUNITY_CREATED, Stage.DASHBOARD_OPENED, Stage.CAM_OPENED
LOS = "los"  # replaced by the lender's own source at run time
# (number, level, state, reaches a lender?, [(stage, days ago, source, reason)])
PROSPECTS = [
    (
        1,
        3,
        "FL",
        False,
        [(CREATED, 10, Source.SEED, ""), (DASH, 8, Source.DASHBOARD_LOG, "")],
    ),
    (
        2,
        1,
        "GA",
        True,
        [
            (CREATED, 5, Source.SEED, ""),
            (DASH, 4, Source.DASHBOARD_LOG, ""),
            (CAM, 1, Source.CAM, ""),
        ],
    ),
    (
        3,
        3,
        "TX",
        True,
        [
            (CREATED, 20, Source.SEED, ""),
            (DASH, 18, Source.DASHBOARD_LOG, ""),
            (CAM, 15, Source.CAM, ""),
            (Stage.APPLICATION_SUBMITTED, 12, Source.MISMO_SEND, ""),
            (Stage.SUBMITTED_TO_LENDER, 10, LOS, ""),
            (Stage.CONDITIONALLY_APPROVED, 4, LOS, ""),
        ],
    ),
    (
        5,
        1,
        "TX",
        True,
        [
            (CREATED, 30, Source.SEED, ""),
            (DASH, 29, Source.DASHBOARD_LOG, ""),
            (CAM, 27, Source.CAM, ""),
            (Stage.APPLICATION_SUBMITTED, 25, Source.MISMO_SEND, ""),
            (Stage.SUBMITTED_TO_LENDER, 22, LOS, ""),
            (Stage.CONDITIONALLY_APPROVED, 15, LOS, ""),
            (Stage.CLEAR_TO_CLOSE, 5, LOS, ""),
            (Stage.CLOSED, 1, LOS, ""),
        ],
    ),
    (
        6,
        4,
        "TX",
        True,
        [
            (CREATED, 15, Source.SEED, ""),
            (DASH, 14, Source.DASHBOARD_LOG, ""),
            (Stage.APPLICATION_SUBMITTED, 9, Source.MISMO_SEND, ""),
            (Stage.SUBMITTED_TO_LENDER, 8, LOS, ""),
            (Stage.ENDED, 2, LOS, "withdrawn"),
        ],
    ),
    (
        7,
        7,
        "FL",
        False,
        [
            (CREATED, 6, Source.SEED, ""),
            (DASH, 5, Source.DASHBOARD_LOG, ""),
            (CAM, 4, Source.CAM, ""),
            (Stage.PRE_APPROVED, 2, Source.MANUAL_ADMIN, ""),
        ],
    ),
]
# Prospect 4 is prospect 3's spouse: one household, one opportunity.
SPOUSE_OF = {4: 3}


def demo_email(number):
    return f"god-view-demo-{number:02d}@example.com"


class Command(BaseCommand):
    help = "Seed made-up God View prospects on the pilot org, staging only (dry run unless --commit)."

    def add_arguments(self, parser):
        parser.add_argument("--commit", action="store_true")
        parser.add_argument("--company", default=PILOT_COMPANY)
        parser.add_argument(
            "--lender", help="Existing Lender name for files that reach a lender."
        )

    def handle(self, *args, **options):
        db = connections["default"].settings_dict
        host = (db.get("HOST") or "").strip()
        self.stdout.write(f"Target database: {db.get('NAME')} on {host or 'localhost'}")
        company = BrokerCompany.objects.filter(name=options["company"]).first()
        if company is None:
            raise CommandError(
                f"No broker company {options['company']!r}: run seed_pilot_org first."
            )
        reps = list(
            BrokerRep.objects.filter(broker_company=company, active=True).order_by("pk")
        )
        if not reps:
            raise CommandError(
                f"{company.name} has no active loan officers: run seed_pilot_org --reps first."
            )
        lender = None
        if options["lender"]:
            lender = Lender.objects.filter(name=options["lender"]).first()
            if lender is None:
                raise CommandError(f"No lender {options['lender']!r}.")
        self.stdout.write(
            f"  {len(PROSPECTS) + len(SPOUSE_OF)} demo prospects for {company.name}, "
            f"{len(reps)} loan officer(s), lender {lender.name if lender else 'none'}"
        )
        if not options["commit"]:
            self.stdout.write(
                self.style.WARNING("Dry run. Re-run with --commit to write.")
            )
            return
        if (
            host not in LOCAL_HOSTS
            and os.environ.get("GOODLOAN_ENVIRONMENT") != "staging"
        ):
            raise CommandError(
                "Refusing: not a local database and GOODLOAN_ENVIRONMENT is not 'staging'."
            )
        seed(company, reps, lender)
        self.stdout.write(self.style.SUCCESS("Seeded."))


@transaction.atomic
def seed(company, reps, lender=None, today=None):
    from sales_app.models import FinancialStatus, Users

    now = timezone.now()
    numbers = [p[0] for p in PROSPECTS] + list(SPOUSE_OF)
    level_of = {p[0]: p[1] for p in PROSPECTS}
    state_of = {p[0]: p[2] for p in PROSPECTS}
    user_ids = {}
    for n in numbers:
        base = SPOUSE_OF.get(n, n)
        client, _ = Users.objects.get_or_create(
            email=demo_email(n),
            defaults={
                "first_name": "Demo",
                "last_name": f"Prospect {n:02d}",
                "phone_number": f"614555{100 + n:04d}",
                "address": f"{100 + base} Demo St",
                "city": "Demo City",
                "state": state_of[base],
                "zip_code": "00000",
            },
        )
        user_ids[n] = client.user_id
        if not FinancialStatus.objects.filter(user_id=client.user_id).exists():
            FinancialStatus.objects.create(
                user_id=client.user_id,
                created_at=(today or date.today()) - timedelta(days=40),
                new_term_with_goodloan=360,
                level=level_of[base],
                mortgage_overall_balance=250000,
                mortgage_monthly_payment=1800,
                second_mortgage_balance=40000 if base == 6 else None,
            )
    _link_spouses(user_ids)
    apply_plan(build_plan(user_ids=list(user_ids.values())), now=now)

    los = los_source(lender) if lender else Source.MANUAL_ADMIN
    for i, (n, _, _, reaches_lender, events) in enumerate(PROSPECTS):
        opp = Opportunity.objects.get(primary_person__legacy_user_id=user_ids[n])
        owner = reps[i % len(reps)]
        Opportunity.objects.filter(pk=opp.pk).update(
            owner=owner,
            broker_company=company,
            lender=lender if reaches_lender else None,
        )
        opp.refresh_from_db()
        for stage, days_ago, source, reason in events:
            if stage == CREATED:
                continue
            record_stage_event(
                opportunity=opp,
                stage=stage,
                source=los if source == LOS else source,
                reason=reason,
                occurred_at=now - timedelta(days=days_ago),
                event_id=f"seed:{demo_email(n)}:{stage}",
                raw_ref="seed",
            )
    return user_ids


def _link_spouses(user_ids):
    from sales_app.models import Household, HouseholdMember

    for spouse, primary in SPOUSE_OF.items():
        if HouseholdMember.objects.filter(
            user_id=user_ids[primary], unlinked_at__isnull=True
        ).exists():
            continue
        if Person.objects.filter(legacy_user_id=user_ids[primary]).exists():
            continue  # already in the graph as a household of one; leave it
        household = Household.objects.create()
        HouseholdMember.objects.create(
            household=household,
            user_id=user_ids[primary],
            role="primary",
            link_source="manual",
            linked_by="seed",
        )
        HouseholdMember.objects.create(
            household=household,
            user_id=user_ids[spouse],
            role="spouse",
            link_source="manual",
            linked_by="seed",
        )
