"""Import a closed-loan tape for a broker company (BR-2, EXSTNGIMPL-517).

    python manage.py import_closed_loans tape.xlsx --company "OM Mortgage LLC" \\
        --mapping "OM tracker" [--map amount="Loan Amount" ...] [--save-mapping]

Borrower PII columns (name, SSN, DOB, street address, phone, email) are
dropped before anything is stored; the command prints which. Re-running the
same file, or next month's refresh, replaces the rows in its date window.
"""

from django.core.management.base import BaseCommand, CommandError

from sales_app.models import BrokerCompany, LoanImportMapping
from sales_app.routing.importer import (
    TapeError,
    import_tape,
    prepare,
    read_table,
)


class Command(BaseCommand):
    help = (
        "Import a CSV or XLSX closed-loan tape, de-identified. Idempotent per window."
    )

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--company", required=True, help="BrokerCompany name.")
        parser.add_argument("--mapping", help="Saved LoanImportMapping name.")
        parser.add_argument(
            "--map",
            action="append",
            default=[],
            help='field="Header" pairs; override or extend the saved mapping.',
        )
        parser.add_argument(
            "--save-mapping",
            action="store_true",
            help="Save the combined mapping under --mapping's name.",
        )

    def handle(self, *args, **opts):
        company = BrokerCompany.objects.filter(name=opts["company"]).first()
        if company is None:
            raise CommandError(f"No broker company named {opts['company']!r}.")
        saved = None
        columns = {}
        if opts.get("mapping"):
            saved = LoanImportMapping.objects.filter(name=opts["mapping"]).first()
            if saved is None and not opts["save_mapping"]:
                raise CommandError(f"No saved mapping named {opts['mapping']!r}.")
            columns = dict(saved.columns) if saved else {}
        for pair in opts["map"]:
            name, sep, header = pair.partition("=")
            if not sep:
                raise CommandError(f"--map needs field=Header, got {pair!r}.")
            columns[name.strip()] = header.strip().strip('"')
        if opts["save_mapping"]:
            if not opts.get("mapping"):
                raise CommandError("--save-mapping needs --mapping NAME.")
            saved, _ = LoanImportMapping.objects.update_or_create(
                name=opts["mapping"],
                defaults={"columns": columns, "broker_company": company},
            )

        with open(opts["path"], "rb") as fh:
            data = fh.read()
        try:
            header, rows = read_table(data, opts["path"])
            prepared = prepare(header, rows, columns)
        except TapeError as exc:
            raise CommandError(str(exc)) from exc

        result = import_tape(
            prepared, company, file_name=opts["path"].rsplit("/", 1)[-1], mapping=saved
        )
        report = result.report
        if prepared.dropped:
            self.stdout.write(
                self.style.WARNING(
                    "Dropped PII columns before storage: " + ", ".join(prepared.dropped)
                )
            )
        self.stdout.write(
            f"{company.name}: {report['rows_accepted']} accepted, "
            f"{report['rows_rejected']} rejected, {report['rows_unmatched']} "
            f"unmatched (review queue), match rate "
            f"{(report['match_rate'] or 0) * 100:.1f}%, window "
            f"{result.window_start} to {result.window_end}."
        )
        for item in report["rejected"][:20]:
            self.stdout.write(f"  line {item['line']}: {'; '.join(item['reasons'])}")
        if report["unknown_loan_officers"]:
            self.stdout.write(
                "Unknown loan officer NMLS IDs: "
                + ", ".join(report["unknown_loan_officers"])
            )
