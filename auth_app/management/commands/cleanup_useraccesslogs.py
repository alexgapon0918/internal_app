from django.core.management.base import BaseCommand
from auth_app.models import UserAccessLog
from django.utils import timezone
from datetime import timedelta


class Command(BaseCommand):
    help = "Deletes UserAccessLog entries older than a specified number of days. Default is 21 days."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days",
            type=int,
            default=21,
            help="Number of days to retain logs. Logs older than this will be deleted.",
        )

    def handle(self, *args, **options):
        days = options["days"]
        cutoff_date = timezone.now() - timedelta(days=days)
        old_logs = UserAccessLog.objects.filter(timestamp__lt=cutoff_date)
        count = old_logs.count()
        old_logs.delete()
        self.stdout.write(
            self.style.SUCCESS(
                f"Successfully deleted {count} UserAccessLog entries older than {days} days."
            )
        )
