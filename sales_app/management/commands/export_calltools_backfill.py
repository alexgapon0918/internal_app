"""Emit the CSV that carries goodloan_user_id into CallTools contacts.

CallTools has no per-row bulk write -- bulk_partial_update sets one value
across every selected contact -- and 202,577 single PATCHes against a
1000/hour rate limit would take 8.4 days. So the link is established by
re-uploading a CSV and letting CallTools match on phone.

One row per distinct phone number. Numbers shared by two live clients are
emitted with a BLANK goodloan_user_id on purpose: the screen pop then falls
back to asking the agent which of the two answered, instead of silently
opening the wrong spouse's finances.

    python manage.py export_calltools_backfill --out calltools_backfill.csv

Prefer --out over `> file`: PowerShell 5.1 redirection writes UTF-8 *with a
BOM*, which makes the first column header "﻿phone" and stops CallTools
matching it, and rewrites the line endings csv has already written.

Reads only, but note it reads PRODUCTION: this repo's .env points DB_HOST at
the live RDS. The output is client PII -- do not commit it.
"""

import csv
from collections import defaultdict

from django.core.management.base import BaseCommand

# Deliberately importing the resolver's own definitions of "a live user" and
# "a phone number". If the exporter drifted from them it would write ids the
# screen pop then refuses to honour, which is invisible until an agent is on
# a call.
from sales_app.screen_pop import _PHONE_RE, _live_users
from sales_app.suppression import (
    CALL,
    SuppressionIndex,
    is_contactable,
    log_suppression,
)
from sales_app.utils.phone_utils import format_phone_for_storage

COLUMNS = ["phone", "first_name", "last_name", "goodloan_user_id"]


class Command(BaseCommand):
    help = "Export phone -> goodloan_user_id mapping for a CallTools CSV upload."

    def add_arguments(self, parser):
        parser.add_argument(
            "--out",
            help=(
                "Write the CSV to this path as UTF-8 with no BOM. Safer than "
                "shell redirection on Windows."
            ),
        )

    def handle(self, *args, **options):
        by_phone, suppressed = self._collect()

        if options["out"]:
            with open(options["out"], "w", encoding="utf-8", newline="") as fh:
                ambiguous = self._write(fh, by_phone)
        else:
            # Django's OutputWrapper appends a newline to every write. csv
            # already terminates each row, so leave the ending empty or the
            # file comes out double-spaced.
            self.stdout.ending = ""
            ambiguous = self._write(self.stdout, by_phone)

        self.stderr.write(
            f"{len(by_phone)} numbers, {ambiguous} left blank as shared, "
            f"{suppressed} suppressed (DNC)."
        )

    def _collect(self):
        """(phone -> people, how many numbers were dropped as DNC)."""
        by_phone = defaultdict(list)
        dnc_index = SuppressionIndex.load()
        suppressed_phones = set()

        # Ordered by user_id so a re-run produces a byte-identical file, and so
        # the row kept for a number is deterministic rather than whatever the
        # planner happened to return first.
        rows = (
            _live_users()
            .exclude(phone_number__isnull=True)
            .exclude(phone_number="")
            .order_by("user_id")
            .only(
                "user_id",
                "first_name",
                "last_name",
                "phone_number",
                "email",
                "zip_code",
                "do_not_call",
            )
            .iterator(chunk_size=2000)
        )

        for user in rows:
            normalised = format_phone_for_storage(user.phone_number)
            # format_phone_for_storage hands back its input UNCHANGED when it
            # cannot find 10 digits, so check the shape rather than trusting it
            # -- otherwise malformed rows ride into CallTools as real numbers.
            if not _PHONE_RE.fullmatch(normalised):
                continue
            ok, reason = is_contactable(user, CALL, index=dnc_index)
            if not ok:
                log_suppression(
                    user,
                    channel=CALL,
                    path="export_calltools_backfill",
                    reason=reason,
                )
                suppressed_phones.add(normalised)
                continue
            by_phone[normalised].append((user.user_id, user.first_name, user.last_name))

        # ISA-12: a CallTools row is a NUMBER, not a person. If anyone on a
        # shared number is suppressed, dialling it can reach them, so the
        # whole number goes -- including a spouse who is not on the list.
        for phone in suppressed_phones:
            by_phone.pop(phone, None)

        return by_phone, len(suppressed_phones)

    def _write(self, target, by_phone):
        """Write every row, returning how many were left deliberately blank."""
        writer = csv.DictWriter(target, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()

        ambiguous = 0
        for phone, people in by_phone.items():
            user_id, first, last = people[0]
            shared = len(people) > 1
            if shared:
                ambiguous += 1
            writer.writerow(
                {
                    "phone": phone,
                    "first_name": first,
                    "last_name": last,
                    "goodloan_user_id": "" if shared else user_id,
                }
            )

        return ambiguous
