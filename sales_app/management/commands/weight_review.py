"""Quarterly weight review for broker routing (BR-12, EXSTNGIMPL-528).

    python manage.py weight_review --start 2026-07-01 --end 2026-09-30

Prints marks by dimension, results by rank decile against actual fundings,
and suggested weight changes with their evidence, as JSON. It changes
nothing: an admin applies weights through the API or apply_weights().
"""

import json
from datetime import date

from django.core.management.base import BaseCommand

from sales_app.routing.feedback import weight_review


class Command(BaseCommand):
    help = "Print the broker-routing weight review for a period (changes nothing)."

    def add_arguments(self, parser):
        parser.add_argument("--start", required=True, type=date.fromisoformat)
        parser.add_argument("--end", required=True, type=date.fromisoformat)

    def handle(self, *args, **opts):
        report = weight_review(opts["start"], opts["end"])
        self.stdout.write(json.dumps(report, indent=2, default=str))
