"""Revoke printed sign-in links (ISA-10).

    python manage.py revoke_portal_links --user-id 12345
    python manage.py revoke_portal_links --batch run_mailer_clients-2026-10-19

A revoked link stops resolving at once; the client can still sign in from the
login page with their phone. Revoking is not reversible: mint a new link
instead.
"""

from django.core.management.base import BaseCommand, CommandError

from sales_app import portal_links


class Command(BaseCommand):
    help = "Revoke every active sign-in link for one client or one mail run."

    def add_arguments(self, parser):
        parser.add_argument("--user-id", type=int, help="Client user_id.")
        parser.add_argument(
            "--batch", type=str, help="Mail-run label the links were minted under."
        )

    def handle(self, *args, **options):
        user_id = options.get("user_id")
        batch = options.get("batch")
        if user_id is None and not batch:
            raise CommandError("Give --user-id, --batch, or both.")
        count = portal_links.revoke(user_id=user_id, batch=batch)
        self.stdout.write(self.style.SUCCESS(f"Revoked {count} link(s)."))
