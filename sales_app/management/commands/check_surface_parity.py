"""Check that every surface prints the engine's figures, for real clients.

    python manage.py check_surface_parity --sample 50 --output parity.csv
    python manage.py check_surface_parity --user-ids 365707 246839

The same checker test_surface_parity runs on its fixtures
(sales_app/surface_parity.py), read-only: every write a view makes is rolled
back, no vendor is called. One CSV row per printed figure that disagrees
(add --all for the ones that agree too). The CSV and the log carry user ids
and figures only -- no names, addresses or page text.

A remote database is refused unless ALLOW_PROD=1, as manage.py's ISA-17 guard
(sales_app/prod_guard.py) does; checked here too so call_command cannot skip
it.
"""

import csv
import os
import random
from collections import Counter

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from sales_app import prod_guard, surface_parity
from sales_app.models import FinancialStatus

COLUMNS = [
    "user_id",
    "level",
    "surface",
    "figure",
    "printed",
    "expected",
    "classification",
    "label",
]


class Command(BaseCommand):
    help = "Cross-surface parity: every printed figure against the engine (read-only)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--sample", type=int, default=0, help="Random clients to check."
        )
        parser.add_argument("--user-ids", nargs="+", type=int, default=[])
        parser.add_argument("--seed", type=int, default=0, help="Sample seed.")
        parser.add_argument("--surfaces", nargs="+", default=None)
        parser.add_argument("--output", default="surface_parity.csv")
        parser.add_argument(
            "--all", action="store_true", help="Write matching figures too."
        )

    def handle(self, *args, **options):
        hosts = prod_guard.remote_hosts(settings.DATABASES)
        if hosts and os.environ.get("ALLOW_PROD") != "1":
            raise CommandError(
                f"Refusing a remote database ({', '.join(hosts)}) without "
                "ALLOW_PROD=1 (ISA-17, sales_app/prod_guard.py)."
            )
        unknown = set(options["surfaces"] or []) - set(surface_parity.SURFACES)
        if unknown:
            raise CommandError(f"Unknown surfaces: {', '.join(sorted(unknown))}")

        user_ids = list(options["user_ids"])
        if options["sample"]:
            population = sorted(
                set(FinancialStatus.objects.values_list("user_id", flat=True))
            )
            rng = random.Random(options["seed"])
            user_ids += rng.sample(population, min(options["sample"], len(population)))
        if not user_ids:
            raise CommandError("Give --sample N and/or --user-ids.")

        tally = Counter()
        with open(options["output"], "w", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(COLUMNS)
            for user_id in user_ids:
                try:
                    level, results = surface_parity.check_client(
                        user_id, options["surfaces"], record_errors=True
                    )
                except Exception as exc:  # the engine itself failed
                    writer.writerow(
                        [
                            user_id,
                            "",
                            "*",
                            "*",
                            "",
                            "",
                            f"error:{type(exc).__name__}",
                            "",
                        ]
                    )
                    tally["client error"] += 1
                    continue
                for surface, findings in results.items():
                    if isinstance(findings, surface_parity.Refused):
                        kind = (
                            "error"
                            if isinstance(findings, surface_parity.SurfaceError)
                            else "refused"
                        )
                        writer.writerow(
                            [
                                user_id,
                                level,
                                surface,
                                "*",
                                "",
                                "",
                                f"{kind}:{findings}",
                                "",
                            ]
                        )
                        tally[kind] += 1
                        continue
                    for f in findings:
                        tally[f.classification] += 1
                        if f.ok and not options["all"]:
                            continue
                        writer.writerow(
                            [
                                user_id,
                                level,
                                surface,
                                f.figure,
                                f.printed,
                                f.expected,
                                f.classification,
                                f.label,
                            ]
                        )
        summary = ", ".join(f"{k} {v}" for k, v in sorted(tally.items()))
        self.stdout.write(
            f"{len(user_ids)} clients: {summary}. Report: {options['output']}"
        )
        if tally["real"]:
            raise CommandError(
                f"{tally['real']} printed figures disagree with the engine."
            )
