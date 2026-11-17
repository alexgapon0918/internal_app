"""
EXSTNGIMPL-323: audit / repair ZIP codes that lost leading zeros.

Truncated values (e.g. \"1720\" instead of \"01720\") are ambiguous, so this
command only auto-repairs when the zero-padded candidate exists in the Census
ZCTA map for the client's state. Everything else is reported for manual review.

    python manage.py backfill_truncated_zip_codes
    python manage.py backfill_truncated_zip_codes --apply
"""

from __future__ import annotations

import csv
import logging

from django.core.management.base import BaseCommand
from django.db import transaction

from sales_app.models import Users
from sales_app.utils.hud_fha_limits import get_zcta_county_map
from sales_app.utils.zip_code import (
    is_truncated_zip,
    resolve_padded_zip,
    zip_digits,
)

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Find users.zip_code values shorter than 5 digits and repair those "
        "whose zero-padded form matches Census ZCTA for the row's state. "
        "Previews unless --apply. Run --apply so idx_users_dedup_name_addr_zip "
        "can match newly ingested padded ZIPs against legacy truncated rows "
        "(the app layer also uses zip_dedup_keys until then)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write repaired ZIP codes. Without this, only report.",
        )
        parser.add_argument(
            "--write-csv",
            type=str,
            default=None,
            help="Write a CSV of truncated / repaired / unresolved rows.",
        )

    def handle(self, *args, **options):
        apply = options["apply"]
        csv_path = options["write_csv"]

        zcta_map = get_zcta_county_map()
        if not zcta_map:
            self.stderr.write(
                self.style.ERROR(
                    "Could not load ZCTA county map; refusing to repair "
                    "(cannot validate padded ZIPs against state)."
                )
            )
            return

        repaired = []
        unresolved = []

        qs = (
            Users.objects.exclude(zip_code__isnull=True)
            .exclude(zip_code="")
            .only("user_id", "zip_code", "city", "state")
        )

        for user in qs.iterator(chunk_size=500):
            digits = zip_digits(user.zip_code)
            if len(digits) == 5:
                continue
            if not is_truncated_zip(user.zip_code):
                unresolved.append(
                    {
                        "user_id": user.user_id,
                        "zip_code": user.zip_code,
                        "city": user.city,
                        "state": user.state,
                        "status": "invalid_shape",
                        "proposed": "",
                    }
                )
                continue

            proposed = resolve_padded_zip(user.zip_code, user.state, zcta_map)
            row = {
                "user_id": user.user_id,
                "zip_code": user.zip_code,
                "city": user.city,
                "state": user.state,
                "proposed": proposed or "",
                "status": "repaired" if proposed else "unresolved",
            }
            if proposed:
                repaired.append((user, proposed, row))
            else:
                unresolved.append(row)

        self.stdout.write(
            f"Truncated ZIPs: repairable={len(repaired)} unresolved={len(unresolved)}"
        )

        if csv_path:
            with open(csv_path, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(
                    fh,
                    fieldnames=[
                        "user_id",
                        "zip_code",
                        "city",
                        "state",
                        "proposed",
                        "status",
                    ],
                )
                writer.writeheader()
                for _, _, row in repaired:
                    writer.writerow(row)
                for row in unresolved:
                    writer.writerow(row)
            self.stdout.write(f"Wrote report to {csv_path}")

        if not apply:
            self.stdout.write(
                self.style.WARNING("Dry run only. Re-run with --apply to write.")
            )
            for user, proposed, _ in repaired[:20]:
                self.stdout.write(
                    f"  would repair user_id={user.user_id} "
                    f"{user.zip_code!r} -> {proposed!r} ({user.city}, {user.state})"
                )
            if len(repaired) > 20:
                self.stdout.write(f"  ... and {len(repaired) - 20} more")
            return

        with transaction.atomic():
            for user, proposed, _ in repaired:
                user.zip_code = proposed
                user.save(update_fields=["zip_code"])

        self.stdout.write(
            self.style.SUCCESS(f"Repaired {len(repaired)} ZIP code(s).")
        )
        if unresolved:
            self.stdout.write(
                self.style.WARNING(
                    f"{len(unresolved)} row(s) left unresolved "
                    f"(no ZCTA match for state, or invalid shape)."
                )
            )
