"""Put every contact already DND in GHL on our DNC list. EXSTNGIMPL-265 item 1.

DRY RUN BY DEFAULT: reads GHL and our database and prints what it would do.
Pass --apply to write. Idempotent: a second --apply run creates nothing.

    python manage.py ghl_dnd_backfill                 # dry run, counts only
    python manage.py ghl_dnd_backfill --apply         # write the missing rows

GHL is only read (GET /contacts/). See sales_app/ghl_dnd_sync.py for what is
and is not written, and why a row removed here is never reinstated.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from sales_app.ghl_api import GhlApiError, GhlReadOnlyClient
from sales_app.ghl_dnd_sync import SweepAlreadyRunning, sync_dnd_contacts


class Command(BaseCommand):
    help = (
        "List every DND contact in GHL and write the DNC rows we are missing. "
        "Dry run unless --apply."
    )
    added_by = "ghl-backfill"

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write the missing rows. Without it nothing is written.",
        )
        parser.add_argument(
            "--location-id",
            default="",
            help="GHL sub-account id; overrides settings.GHL_LOCATION_ID.",
        )
        parser.add_argument("--page-size", type=int, default=100)
        parser.add_argument(
            "--max-pages",
            type=int,
            default=None,
            help="Stop after this many pages (for a quick probe).",
        )

    def _client(self, options):
        location_id = options["location_id"] or settings.GHL_LOCATION_ID
        missing = [
            name
            for name, value in (
                ("GHL_API_TOKEN (or ghl_api)", settings.GHL_API_TOKEN),
                ("GHL_LOCATION_ID (or --location-id)", location_id),
            )
            if not value
        ]
        if missing:
            raise CommandError("not configured: " + ", ".join(missing))
        return GhlReadOnlyClient(
            settings.GHL_API_TOKEN, location_id, base_url=settings.GHL_API_BASE_URL
        )

    def run_sweep(self, options):
        client = self._client(options)
        try:
            report = sync_dnd_contacts(
                client.iter_contacts(
                    page_size=options["page_size"], max_pages=options["max_pages"]
                ),
                dnd_tags=settings.GHL_DND_TAGS,
                apply=options["apply"],
                added_by=self.added_by,
            )
        except GhlApiError as exc:
            # Nothing partial to worry about: each contact commits on its own,
            # and a re-run picks up where this one stopped.
            raise CommandError(f"GHL API: {exc}")
        except SweepAlreadyRunning as exc:
            raise CommandError(str(exc))
        report.api_requests = client.requests_made
        return report

    def handle(self, *args, **options):
        report = self.run_sweep(options)
        for line in report.lines():
            self.stdout.write(line)
