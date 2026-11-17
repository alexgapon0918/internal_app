"""Bulk-seed the DNC blacklist from a CSV (EXSTNGIMPL-265).

For the historical requests we handled by hand before the table existed.

Dry-run by default. Every destructive path in this codebase makes the caller ask
for it -- `a5_remove --execute` in the pipeline, `--execute` on the backfills
here -- and a bad seed file is expensive in the one direction nobody notices: a
wrongly blacklisted person is a lead we can never call again, and the symptom is
silence.

CSV columns (header required): first_name, last_name, phone, email, zip_code,
notes. Extra columns are ignored, and any column may be blank as long as the row
still yields one usable key -- a phone, an email, or first AND last AND zip.

A row with only a name is SKIPPED, not guessed at. Production holds a SCOTT
Barrington who is a different person from the JOSHUA Barrington jane asked us to
suppress, so a bare surname-and-forename is not enough to act on.
"""

import csv

from django.core.management.base import BaseCommand, CommandError

from sales_app.dnc import (
    find_blacklist_row,
    name_zip_key,
    normalize_email,
    normalize_phone,
)
from sales_app.models import DncBlacklist

REQUIRED_COLUMNS = ("first_name", "last_name", "phone", "email", "zip_code")


class Command(BaseCommand):
    help = "Seed dnc_blacklist from a CSV of historical DNC requests."

    def add_arguments(self, parser):
        parser.add_argument("csv_path")
        parser.add_argument(
            "--execute",
            action="store_true",
            help="Write the rows. Without this flag, report only.",
        )
        parser.add_argument(
            "--added-by",
            default="bulk_import",
            help="Who is recorded as having added these rows.",
        )

    def handle(self, *args, **options):
        path = options["csv_path"]
        execute = options["execute"]
        added_by = options["added_by"]

        try:
            with open(path, newline="") as f:
                reader = csv.DictReader(f)
                missing = [
                    c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])
                ]
                if missing:
                    raise CommandError(
                        f"{path} is missing columns: {', '.join(missing)}"
                    )
                rows = list(reader)
        except FileNotFoundError:
            raise CommandError(f"No such file: {path}")

        added = 0
        skipped = 0
        already = 0

        for row in rows:
            phone = normalize_phone(row.get("phone"))
            email = normalize_email(row.get("email"))
            first = (row.get("first_name") or "").strip()
            last = (row.get("last_name") or "").strip()
            zip_code = (row.get("zip_code") or "").strip()

            if not (phone or email or name_zip_key(first, last, zip_code)):
                skipped += 1
                self.stdout.write(
                    f"  skip (no usable key -- needs a phone, an email, or "
                    f"first+last+zip): {first} {last}".rstrip()
                )
                continue

            # Re-running the same file must not duplicate. Match on whichever
            # key the row actually has, in the same priority order the pipeline
            # filter uses, so "already on the list" means the same thing in
            # both places.
            #
            # Shared with the GHL DND webhook via find_blacklist_row rather
            # than repeated here: two copies of this rule could drift, and
            # then a person could be "already on the list" to the importer and
            # absent to the sync.
            existing = find_blacklist_row(
                phone=phone,
                email=email,
                first_name=first,
                last_name=last,
                zip_code=zip_code,
            )

            if existing is not None:
                already += 1
                continue

            added += 1
            if execute:
                DncBlacklist.objects.create(
                    first_name=first,
                    last_name=last,
                    phone_normalized=phone,
                    phone_raw=(row.get("phone") or "")[:32],
                    email=email,
                    zip_code=zip_code,
                    reason=DncBlacklist.Reason.BULK_IMPORT,
                    notes=(row.get("notes") or ""),
                    added_by=added_by,
                )

        mode = "EXECUTE" if execute else "DRY-RUN"
        verb = "added" if execute else "would add"
        self.stdout.write(
            f"{mode}: read {len(rows)} rows, {verb} {added}, "
            f"already on the list {already}, skipped {skipped}."
        )
