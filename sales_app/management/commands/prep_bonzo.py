"""python3.12 manage.py prep_bonzo \
  --input-csv="ids_.csv" \
  --output=selected_users.csv
"""

import csv
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from time import perf_counter

from django.core.management.base import BaseCommand
from django.db import connection, transaction
from sales_app.models import Users
from sales_app.input_requirements import report_for_context
from sales_app.services import irrrl_ntb_failure
from sales_app.suppression import (
    TEXT,
    SuppressionIndex,
    is_contactable,
    log_suppression,
)
from sales_app.views import get_user_financial_data, generate_credentials

logger = logging.getLogger(__name__)

# The only keys of generate_credentials() that reach the Bonzo CSV.
BONZO_CREDENTIAL_KEYS = ("username_database", "has_cognito_account")


def flatten_dict(d, parent_key="", sep="_"):
    items = {}
    for k, v in d.items():
        new_key = f"{parent_key}{sep}{k}" if parent_key else k
        if isinstance(v, dict):
            items.update(flatten_dict(v, new_key, sep=sep))
        else:
            items[new_key] = v
    return items


def _raw_number(text):
    """ "2.5%" -> 0.025; anything that is not a formatted figure, unchanged."""
    stripped = text.strip()
    if stripped.endswith("%"):
        try:
            return float(stripped[:-1].replace(",", "")) / 100
        except ValueError:
            return text
    return text


def process_one_user(user_id: str):
    try:
        # format_rates=False: the CRM gets the raw effective rate (a fraction,
        # like every other rate here) and formats it itself.
        data = get_user_financial_data(user_id, format_rates=False)
        if not data:
            return None
        ntb = irrrl_ntb_failure(data.get("calculated_data"))
        if ntb is not None:
            # ISA-07: an IRRRL that fails VA's net tangible benefit test is not
            # an offer, so the client stays out of the mailer file.
            logger.warning(
                "IRRRL fails VA's net tangible benefit test for user %s (%s); not exported.",
                user_id,
                ", ".join(ntb.get("failureCodes") or []),
            )
            return None
        calculated = (data.get("calculated_data") or {}).get("calculatedData") or {}
        if calculated.get("quoteAvailable") is False:
            # CALC-09: no offer figures to export for a quote missing an input
            # it needs (home value, FICO). Left out of the mailer file.
            logger.warning(
                "Quote unavailable for user %s (missing: %s); not exported.",
                user_id,
                ", ".join(calculated.get("quoteUnavailableReasons") or []),
            )
            return None
        blockers = report_for_context(
            data, dash_row=data.get("financial_status")
        ).blockers_for("mailer")
        if blockers:
            # Name or mailing address missing: the same list Data Validation
            # shows the rep (input_requirements). Left out of the mailer file.
            logger.warning(
                "Mailer inputs missing for user %s (%s); not exported.",
                user_id,
                ", ".join(item.label for item in blockers),
            )
            return None
        creds = generate_credentials(
            data["calculated_data"]["userData"],
            user_id=(
                int(user_id)
                if isinstance(user_id, str) and user_id.isdigit()
                else user_id
            ),
        )
        # Raw engine figures only: the CRM rounds them itself, so the
        # pre-rounded display copy (and its raw mirror) stays out of the file.
        calculated_data = data.get("calculated_data") or {}
        flat = flatten_dict(
            {
                **data,
                "calculated_data": {
                    k: v for k, v in calculated_data.items() if k != "display"
                },
            }
        )
        # Every figure leaves as a raw number: a rate the engine formats as
        # "2.5%" (the CPI inflation rates) goes as the fraction 0.025, like
        # every other rate here. The CRM formats.
        for key, value in flat.items():
            if key.startswith("calculated_data_") and isinstance(value, str):
                flat[key] = _raw_number(value)
        # ISA-10: the Bonzo CSV carries the portal username, never a password.
        # Allowlist rather than pop, so a key added to generate_credentials
        # later cannot ride into the CRM by default.
        flat.update({k: creds[k] for k in BONZO_CREDENTIAL_KEYS if k in creds})
        flat["user_id"] = user_id
        return flat
    except Exception as e:
        logger.error(f"Error processing user {user_id}: {e}")
        return None


class Command(BaseCommand):
    help = "Export flattened financial data for ALL users in the DB into a CSV file."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            type=str,
            default="all_user_financials.csv",
            help="Output CSV filename",
        )
        parser.add_argument(
            "--batch-size",
            type=int,
            default=1000,
            help="DB iterator chunk size (default 1000)",
        )
        parser.add_argument(
            "--workers",
            type=int,
            default=8,
            help="Number of threads (default 8)",
        )
        parser.add_argument(
            "--input-csv",
            type=str,
            help="Optional input CSV file containing user_id column to process only those users",
        )

    def handle(self, *args, **options):
        start = perf_counter()
        output_csv = options["output"]
        batch_size = options["batch_size"]
        workers = options["workers"]

        input_csv = options.get("input_csv")

        if input_csv:
            # Load user IDs from CSV
            user_ids = []
            with open(input_csv, newline="") as f:
                reader = csv.DictReader(f)
                if "user_id" not in reader.fieldnames:
                    raise ValueError("Input CSV must contain a 'user_id' column.")
                for row in reader:
                    uid = row["user_id"].strip()
                    if uid:
                        user_ids.append(uid)

            logger.info(f"Loaded {len(user_ids)} user IDs from {input_csv}")
            qs = Users.objects.filter(user_id__in=user_ids)
        else:
            # Default: all users
            qs = Users.objects.order_by("user_id")
        # ISA-12: the contact fields ride along so the DNC check needs no
        # extra query per client.
        qs = qs.only(
            "user_id",
            "first_name",
            "last_name",
            "phone_number",
            "email",
            "zip_code",
            "do_not_call",
        )

        total = qs.count()
        logger.info(f"Exporting {total} users…")

        writer = None
        header = None
        wrote = 0
        suppressed = 0
        dnc_index = SuppressionIndex.load()

        with open(output_csv, "w", newline="") as out:
            with transaction.atomic():
                iterator = qs.iterator(chunk_size=batch_size)

                with ThreadPoolExecutor(max_workers=workers) as pool:
                    pending = []

                    for user in iterator:
                        # ISA-12: Bonzo texts and emails these people.
                        ok, reason = is_contactable(user, TEXT, index=dnc_index)
                        if not ok:
                            log_suppression(
                                user, channel=TEXT, path="prep_bonzo", reason=reason
                            )
                            suppressed += 1
                            continue
                        pending.append(pool.submit(process_one_user, user.user_id))

                        if len(pending) >= workers * 10:
                            for fut in as_completed(pending):
                                rec = fut.result()
                                if rec is None:
                                    continue
                                if writer is None:
                                    header = sorted(rec.keys())
                                    writer = csv.DictWriter(
                                        out, fieldnames=header, extrasaction="ignore"
                                    )
                                    writer.writeheader()
                                for k in header:
                                    rec.setdefault(k, "")
                                writer.writerow(rec)
                                wrote += 1
                            pending.clear()

                    # Flush leftovers
                    for fut in as_completed(pending):
                        rec = fut.result()
                        if rec is None:
                            continue
                        if writer is None:
                            header = sorted(rec.keys())
                            writer = csv.DictWriter(
                                out, fieldnames=header, extrasaction="ignore"
                            )
                            writer.writeheader()
                        for k in header:
                            rec.setdefault(k, "")
                        writer.writerow(rec)
                        wrote += 1

        try:
            connection.close()
        except Exception:
            pass

        dur = perf_counter() - start
        logger.info(
            f"Done. Wrote {wrote} rows to {output_csv} in {dur:.1f}s "
            f"({wrote/dur if dur else 0:.1f} rows/sec)."
        )
        self.stdout.write(
            f"Wrote {wrote} rows to {output_csv}; {suppressed} suppressed (DNC)."
        )
