"""Synthetic OM Mortgage routing data for local demos (EXSTNGIMPL-491).

    python manage.py seed_routing_demo [--as-of 2026-10-21]

Creates "OM Mortgage LLC" (if missing), 8 synthetic loan officers with NMLS
IDs and licensed states across TX, FL, GA, VA and NC, and about 600 closed
loans over 24 months: VA cash-out, FHA cash-out, VA IRRRL, conventional
cash-out and second lien, $150k-$900k, with FICO and LTV bands, county and
ZIP, submit / lock / fund dates and outcomes. Two LOs have thin history
("building"). Fixed random seed, so every run produces the same data; a
rerun replaces the demo loans instead of adding more.

No real person or borrower is involved. The loan officers use user_ids from
900001, which no real account has. Refuses to run against a database that
isn't on this machine.
"""

import random
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from sales_app.models import BrokerCompany, BrokerRep, ClosedLoan
from sales_app.routing.profiles import recompute_profiles

LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1"}
DEMO_USER_ID_BASE = 900000
COUNTIES = {
    "TX": [
        ("Harris", "77002"),
        ("Dallas", "75201"),
        ("Bexar", "78205"),
        ("Travis", "78701"),
    ],
    "FL": [
        ("Miami-Dade", "33101"),
        ("Orange", "32801"),
        ("Duval", "32202"),
        ("Hillsborough", "33602"),
    ],
    "GA": [("Fulton", "30303"), ("Cobb", "30060"), ("DeKalb", "30030")],
    "VA": [("Fairfax", "22030"), ("Virginia Beach", "23451"), ("Henrico", "23228")],
    "NC": [("Mecklenburg", "28202"), ("Wake", "27601"), ("Cumberland", "28301")],
}
# (name, NMLS, licensed states, specialty product, loans in 24 months)
LOS = [
    ("Ava Demo", "2900001", ["TX", "FL"], "fha_cash_out", 140),
    ("Ben Demo", "2900002", ["TX"], "va_cash_out", 110),
    ("Cara Demo", "2900003", ["FL", "GA"], "conventional_cash_out", 95),
    ("Dev Demo", "2900004", ["VA", "NC"], "va_irrrl", 90),
    ("Eli Demo", "2900005", ["TX", "FL", "GA", "VA", "NC"], "second_lien", 85),
    ("Fay Demo", "2900006", ["GA", "NC"], "fha_cash_out", 70),
    ("Gus Demo", "2900007", ["TX", "VA"], "va_cash_out", 6),
    ("Hal Demo", "2900008", ["FL"], "fha_cash_out", 4),
]
PRODUCTS = [
    "va_cash_out",
    "fha_cash_out",
    "va_irrrl",
    "conventional_cash_out",
    "second_lien",
]
PROGRAM = {
    "va_cash_out": "VA",
    "fha_cash_out": "FHA",
    "va_irrrl": "VA",
    "conventional_cash_out": "Conventional",
    "second_lien": "Second lien",
}
FICO_BANDS = ["580-619", "620-659", "660-699", "700-739", "740+"]
LTV_BANDS = ["<=60", "60.01-70", "70.01-80", "80.01-90", "90.01+"]


class Command(BaseCommand):
    help = "Seed synthetic OM routing data (8 LOs, ~600 closed loans). Local DB only."

    def add_arguments(self, parser):
        parser.add_argument("--as-of", default=None, help="YYYY-MM-DD; default today.")

    def handle(self, *args, **opts):
        host = (settings.DATABASES["default"].get("HOST") or "").strip()
        if host not in LOCAL_HOSTS:
            raise CommandError(
                f"Refusing to seed demo data on non-local database {host!r}."
            )
        as_of = date.fromisoformat(opts["as_of"]) if opts["as_of"] else date.today()
        rng = random.Random(491)

        with transaction.atomic():
            om, _ = BrokerCompany.objects.get_or_create(name="OM Mortgage LLC")
            reps = []
            for i, (name, nmls, states, _specialty, _count) in enumerate(LOS, start=1):
                rep, _ = BrokerRep.objects.update_or_create(
                    user_id=DEMO_USER_ID_BASE + i,
                    defaults={
                        "username": f"demo_lo{i}",
                        "full_name": name,
                        "nmls_id": nmls,
                        "licensed_states": sorted(states),
                        "broker_company": om,
                    },
                )
                reps.append(rep)
            ClosedLoan.objects.filter(
                broker_company=om, source_loan_id__startswith="DEMO-"
            ).delete()

            loans = []
            for rep, (_name, nmls, states, specialty, count) in zip(reps, LOS):
                for n in range(count):
                    product = specialty if rng.random() < 0.55 else rng.choice(PRODUCTS)
                    state = rng.choice(states)
                    county, zip_code = rng.choice(COUNTIES[state])
                    submitted = as_of - timedelta(days=rng.randint(20, 730))
                    roll = rng.random()
                    outcome = (
                        "funded"
                        if roll < 0.72
                        else (
                            "withdrawn"
                            if roll < 0.86
                            else "denied" if roll < 0.94 else "in_process"
                        )
                    )
                    locked = submitted + timedelta(days=rng.randint(2, 12))
                    funded = submitted + timedelta(days=rng.randint(21, 60))
                    if outcome == "funded" and funded > as_of:
                        outcome = "in_process"
                    amount = Decimal(rng.randrange(150_000, 900_001, 500)).quantize(
                        Decimal("0.01")
                    )
                    loans.append(
                        ClosedLoan(
                            broker_company=om,
                            broker_rep=rep,
                            rep_nmls_id=nmls,
                            source_loan_id=f"DEMO-{nmls}-{n:04d}",
                            product=product,
                            program=PROGRAM[product],
                            purpose=(
                                "rate_term" if product == "va_irrrl" else "cash_out"
                            ),
                            amount=amount,
                            fico_band=rng.choice(FICO_BANDS),
                            ltv_band=rng.choice(LTV_BANDS),
                            occupancy="Primary",
                            state=state,
                            county=county,
                            zip_code=zip_code,
                            submitted_on=submitted,
                            locked_on=locked if outcome != "withdrawn" else None,
                            funded_on=funded if outcome == "funded" else None,
                            outcome=outcome,
                        )
                    )
            ClosedLoan.objects.bulk_create(loans)
            profiles = recompute_profiles(om, as_of=as_of)

        self.stdout.write(
            self.style.SUCCESS(
                f"OM Mortgage LLC: {len(reps)} demo LOs, {len(loans)} closed loans, "
                f"{profiles} profiles as of {as_of}."
            )
        )
