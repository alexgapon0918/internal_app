"""
ISA-19: give every financial_status row with no level the evidence-based
default -- VA cash-out when the client has VA evidence, FHA cash-out when not
(sales_app/default_level.py).

About 10,904 clients carried a NULL level in the 2026-10-09 export: rows the
pipeline loaded from purchased files with a blank LEVEL column. The app filled
one on the next edit (as Conventional, before ISA-19) and quoted the rest at
DEFAULT_BASE_RATE in the meantime.

Writes nothing unless --apply is given, so a bare run is a safe preview:

    python manage.py apply_default_level                        # counts + sample
    python manage.py apply_default_level --apply --operator salvador \\
        --audit-file default_level_2026-10-21.jsonl --write-user-csv ids.csv
    python manage.py precompute_savings --input-csv ids.csv

Every level written gets a ClientFieldEdit row (screen "default_level", the
evidence in the note) and a line in the JSONL audit file. A row that gained a
level since the preview -- a rep chose one -- is skipped, never overwritten.

    python manage.py apply_default_level --revert default_level_2026-10-21.jsonl --apply --operator salvador

puts NULL back on every row the audit file names whose level is still the one
this command wrote, and appends a ClientFieldEdit row saying so (that table is
append-only; the original rows stay as history).
"""

import csv
import datetime
import json
import logging
from collections import Counter

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from sales_app.client_types import LEVEL_TO_DISPLAY
from sales_app.default_level import (
    VA_SOFT_PULL_SUBCATEGORY_PREFIX,
    decide_default_level,
    valid_va_loan_date,
)
from sales_app.models import (
    ClientFieldEdit,
    FinancialStatus,
    PropertyRecord,
    SoftPullEntry,
)

logger = logging.getLogger(__name__)

SCREEN = "default_level"
FIELD_KEY = "level"
SAMPLE_SIZE = 20


def _chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def evidence_for(user_ids, batch_size=1000):
    """(title payload by user, users with a VA soft-pull mortgage) for these users."""
    payloads, soft_pull_va = {}, set()
    for chunk in _chunks(sorted(set(user_ids)), batch_size):
        payloads.update(
            PropertyRecord.objects.filter(
                user_id__in=chunk, outcome=PropertyRecord.Outcome.HIT
            ).values_list("user_id", "payload")
        )
        soft_pull_va.update(
            SoftPullEntry.objects.filter(
                user_id__in=chunk,
                category=SoftPullEntry.Category.MORTGAGE,
                subcategory__istartswith=VA_SOFT_PULL_SUBCATEGORY_PREFIX,
            ).values_list("user_id", flat=True)
        )
    return payloads, soft_pull_va


def plan_defaults(rows, payloads, soft_pull_va, today=None):
    """[(financial_status_id, user_id, DefaultLevel)] for (fs_id, user_id, va_loan_date) rows."""
    return [
        (
            fs_id,
            user_id,
            decide_default_level(
                va_loan_date=va_loan_date,
                title_payload=payloads.get(user_id),
                soft_pull_va=user_id in soft_pull_va,
                today=today,
            ),
        )
        for fs_id, user_id, va_loan_date in rows
    ]


class Command(BaseCommand):
    help = (
        "Fill a NULL financial_status.level with VA cash-out (VA evidence) or FHA "
        "cash-out (none). Previews unless --apply. ISA-19."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually write. Without this the command only reports.",
        )
        parser.add_argument(
            "--operator",
            type=str,
            default="",
            help="Who is running it; recorded on every edit. Required with --apply.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Only the first N rows (by financial_status_id).",
        )
        parser.add_argument(
            "--user-ids",
            type=str,
            default="",
            help="Comma-separated user ids to limit the run to.",
        )
        parser.add_argument(
            "--audit-file",
            type=str,
            default=None,
            help="JSONL audit path (default: apply_default_level_<timestamp>.jsonl).",
        )
        parser.add_argument(
            "--write-user-csv",
            type=str,
            default=None,
            help="Write the affected user ids here, for precompute_savings.",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=500,
            help="Rows per transaction (default: 500).",
        )
        parser.add_argument(
            "--revert",
            type=str,
            default=None,
            help="Undo a run from its JSONL audit file.",
        )

    def handle(self, *args, **options):
        if options["batch_size"] < 1:
            raise CommandError("--batch-size must be at least 1")
        if options["apply"] and not options["operator"].strip():
            raise CommandError("--operator is required with --apply")
        if options["revert"]:
            return self._revert(options)

        queryset = FinancialStatus.objects.filter(level__isnull=True)
        if options["user_ids"]:
            try:
                ids = [int(x) for x in options["user_ids"].split(",") if x.strip()]
            except ValueError as exc:
                raise CommandError(f"--user-ids: {exc}")
            queryset = queryset.filter(user_id__in=ids)
        rows = list(
            queryset.order_by("financial_status_id").values_list(
                "financial_status_id", "user_id", "va_loan_date"
            )
        )
        if options["limit"] is not None:
            rows = rows[: options["limit"]]

        need_lookup = [
            uid
            for _, uid, va in rows
            if uid is not None and valid_va_loan_date(va) is None
        ]
        payloads, soft_pull_va = evidence_for(need_lookup)
        plan = plan_defaults(rows, payloads, soft_pull_va)

        by_evidence = Counter((d.evidence, d.level) for _, _, d in plan)
        user_ids = [uid for _, uid, _ in plan if uid is not None]
        self.stdout.write(
            f"rows with no level: {len(plan):,} ({len(set(user_ids)):,} clients)"
        )
        for (evidence, level), count in sorted(
            by_evidence.items(), key=lambda kv: -kv[1]
        ):
            self.stdout.write(
                f"  {evidence:13s} -> {level} {LEVEL_TO_DISPLAY.get(level, level)}: {count:,}"
            )
        for fs_id, uid, d in plan[:SAMPLE_SIZE]:
            self.stdout.write(
                f"    user {uid} row {fs_id}: {LEVEL_TO_DISPLAY.get(d.level)} ({d.detail})"
            )

        if options["write_user_csv"]:
            self._write_user_csv(options["write_user_csv"], user_ids)

        if not options["apply"]:
            self.stdout.write(
                self.style.WARNING(
                    "preview only -- pass --apply (and --operator) to write"
                )
            )
            return

        audit_path = (
            options["audit_file"]
            or f"apply_default_level_{datetime.datetime.now():%Y%m%d_%H%M%S}.jsonl"
        )
        edited_by = f"system:default-level ({options['operator'].strip()})"
        written = skipped = 0
        with open(audit_path, "a", encoding="utf-8") as audit:
            for chunk in _chunks(plan, options["batch_size"]):
                with transaction.atomic():
                    for fs_id, uid, d in chunk:
                        # update(), not save(): skips the cached-savings signal
                        # (precompute_savings runs once afterwards) and, with the
                        # level__isnull guard, never overwrites a level a rep set
                        # after the preview.
                        if not FinancialStatus.objects.filter(
                            financial_status_id=fs_id, level__isnull=True
                        ).update(level=d.level):
                            skipped += 1
                            continue
                        edit = ClientFieldEdit.objects.create(
                            user_id=uid,
                            financial_status_id=fs_id,
                            field_key=FIELD_KEY,
                            old_value="",
                            new_value=str(d.level),
                            note=f"ISA-19 default program: {LEVEL_TO_DISPLAY.get(d.level)}; evidence: {d.detail}",
                            screen=SCREEN,
                            edited_by=edited_by,
                        )
                        audit.write(
                            json.dumps(
                                dict(
                                    financial_status_id=fs_id,
                                    user_id=uid,
                                    old_level=None,
                                    new_level=d.level,
                                    evidence=d.evidence,
                                    detail=d.detail,
                                    client_field_edit_id=edit.id,
                                )
                            )
                            + "\n"
                        )
                        written += 1
                self.stdout.write(f"  written {written:,}/{len(plan):,}")
        self.stdout.write(
            self.style.SUCCESS(
                f"wrote {written:,} levels, skipped {skipped:,} that gained a level meanwhile; audit: {audit_path}"
            )
        )
        self.stdout.write(
            "next: python manage.py precompute_savings --input-csv <the --write-user-csv file>"
        )
        logger.info(
            "apply_default_level: wrote %s, skipped %s, audit %s",
            written,
            skipped,
            audit_path,
        )

    def _write_user_csv(self, path, user_ids):
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["user_id"])
            for uid in dict.fromkeys(user_ids):
                writer.writerow([uid])
        self.stdout.write(f"wrote {len(set(user_ids)):,} user ids to {path}")

    def _revert(self, options):
        try:
            with open(options["revert"], encoding="utf-8") as handle:
                entries = [json.loads(line) for line in handle if line.strip()]
        except (OSError, ValueError) as exc:
            raise CommandError(f"--revert: cannot read {options['revert']}: {exc}")
        self.stdout.write(f"audit entries: {len(entries):,}")
        if not options["apply"]:
            still = sum(
                FinancialStatus.objects.filter(
                    financial_status_id=e["financial_status_id"], level=e["new_level"]
                ).exists()
                for e in entries
            )
            self.stdout.write(f"  still at the level this command wrote: {still:,}")
            self.stdout.write(
                self.style.WARNING(
                    "preview only -- pass --apply (and --operator) to revert"
                )
            )
            return
        edited_by = f"system:default-level revert ({options['operator'].strip()})"
        reverted = kept = 0
        for chunk in _chunks(entries, options["batch_size"]):
            with transaction.atomic():
                for e in chunk:
                    # Only a level this command wrote and nobody changed since.
                    if not FinancialStatus.objects.filter(
                        financial_status_id=e["financial_status_id"],
                        level=e["new_level"],
                    ).update(level=None):
                        kept += 1
                        continue
                    ClientFieldEdit.objects.create(
                        user_id=e["user_id"],
                        financial_status_id=e["financial_status_id"],
                        field_key=FIELD_KEY,
                        old_value=str(e["new_level"]),
                        new_value="",
                        note=f"ISA-19 default reverted (edit {e.get('client_field_edit_id')})",
                        screen=SCREEN,
                        edited_by=edited_by,
                    )
                    reverted += 1
        self.stdout.write(
            self.style.SUCCESS(
                f"reverted {reverted:,}; left {kept:,} whose level changed since"
            )
        )
