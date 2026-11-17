"""Classify a broker company's loan officers as DTC / relationship / hybrid (BR-6).

    python manage.py classify_channels --company "OM Mortgage LLC"

Rules first; Jev only for unclear cases and only when ROUTING_JEV_ENABLED is
on with a TYPESAFE_API_KEY. Overrides are never replaced.
"""

from django.core.management.base import BaseCommand, CommandError

from sales_app.models import BrokerCompany
from sales_app.routing.channel import classify_company


class Command(BaseCommand):
    help = "Classify each active loan officer's channel type (rules, then Jev)."

    def add_arguments(self, parser):
        parser.add_argument("--company", required=True)

    def handle(self, *args, **opts):
        company = BrokerCompany.objects.filter(name=opts["company"]).first()
        if company is None:
            raise CommandError(f"No broker company named {opts['company']!r}.")
        labels = classify_company(company)
        counts = {}
        for label in labels.values():
            counts[label] = counts.get(label, 0) + 1
        summary = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
        self.stdout.write(f"{company.name}: {len(labels)} loan officers ({summary}).")
