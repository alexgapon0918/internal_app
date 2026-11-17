import csv
import logging
from datetime import date

from django.core.management.base import BaseCommand
from sales_app.models import Users
from sales_app.services import irrrl_ntb_failure
from sales_app.suppression import (
    MAIL,
    SuppressionIndex,
    is_contactable,
    log_suppression,
)
from sales_app.utils.zip_code import format_zip_code
from sales_app.input_requirements import report_for_context
from sales_app.portal_links import DEFAULT_TTL_DAYS, mint_signin_link
from sales_app.views import get_user_financial_data

logger = logging.getLogger(__name__)


def blockers_for_mailer(context):
    """What keeps this client out of the mailer file (input_requirements)."""
    return report_for_context(
        context, dash_row=context.get("financial_status")
    ).blockers_for("mailer")


class Command(BaseCommand):
    help = "Export financial data for specified users, including calculated fields, username, an opaque sign-in link, full name, and full address. Never a password (ISA-10)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--user_ids_csv",
            type=str,
            required=True,
            help="Path to the CSV file containing user IDs (must have a 'user_id' column)",
        )

        parser.add_argument(
            "--batch",
            type=str,
            default="",
            help=(
                "Label for this mail run, stored on every sign-in token it "
                "mints so the whole run can be revoked at once "
                "(default: <command>-<today>)."
            ),
        )
        parser.add_argument(
            "--link-ttl-days",
            type=int,
            default=DEFAULT_TTL_DAYS,
            help=f"Days each printed sign-in link keeps working (default {DEFAULT_TTL_DAYS}).",
        )

    def handle(self, *args, **options):
        user_ids_csv_path = options["user_ids_csv"]
        batch = options.get("batch") or f"run_mailer_clients-{date.today().isoformat()}"
        ttl_days = options.get("link_ttl_days") or DEFAULT_TTL_DAYS
        created_by = "run_mailer_clients"

        # Read user_ids from the CSV file
        with open(user_ids_csv_path, mode="r", newline="") as csvfile:
            reader = csv.DictReader(csvfile)
            user_ids = [row["user_id"] for row in reader if "user_id" in row]

        # Fetch Users with the specified user_ids
        users = Users.objects.filter(user_id__in=user_ids)

        total_users = users.count()
        processed_users = 0
        suppressed_users = 0
        errors = []
        dnc_index = SuppressionIndex.load()

        logger.info(f"Starting export for {total_users} users.")

        # Open the output CSV file
        with open("user_financials2.csv", mode="w", newline="") as csv_file:
            fieldnames = [
                "First Name",
                "Last Name",
                "Full Name",
                "Phone Number",
                "Full Address",
                "Current Balance",
                "Effective Rate",
                "Blended Rate",
                "Monthly Payment Currently",
                "Monthly Payment with Goodloan",
                "Interest Paid with Goodloan",
                "Interest Paid Currently",
                "Monthly Savings",
                "Years Saved",
                "Tax Benefits",
                "Cash Available",
                "Username",
                "Link",
            ]
            writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
            writer.writeheader()

            for user in users:
                # ISA-12: this file becomes a mail drop.
                ok, reason = is_contactable(user, MAIL, index=dnc_index)
                if not ok:
                    log_suppression(
                        user, channel=MAIL, path="run_mailer_clients", reason=reason
                    )
                    suppressed_users += 1
                    continue

                user_id = user.user_id
                try:
                    # Get financial data
                    context = get_user_financial_data(user_id)
                    calculated_data = context.get("calculated_data", {})
                    if not calculated_data:
                        logger.warning(
                            f"No calculated data for user {user_id}. Skipping."
                        )
                        continue

                    # ISA-07: an IRRRL that fails VA's net tangible benefit
                    # test is not an offer; keep the client out of the mailer.
                    ntb = irrrl_ntb_failure(calculated_data)
                    if ntb is not None:
                        logger.warning(
                            "IRRRL fails VA's net tangible benefit test for user %s (%s). Skipping.",
                            user_id,
                            ", ".join(ntb.get("failureCodes") or []),
                        )
                        continue

                    # Get the required fields from calculated_data
                    calculated = calculated_data.get("calculatedData", {})
                    # CALC-09: a quote missing an input it needs (home value,
                    # FICO) has no figures to mail. Skip it rather than print
                    # blanks or the zeros they used to be.
                    if calculated.get("quoteAvailable") is False:
                        logger.warning(
                            "Quote unavailable for user %s (missing: %s). Skipping.",
                            user_id,
                            ", ".join(calculated.get("quoteUnavailableReasons") or []),
                        )
                        continue
                    # Every other input the mailer needs (name, full address):
                    # the same list Data Validation shows (input_requirements).
                    blockers = blockers_for_mailer(context)
                    if blockers:
                        logger.warning(
                            "Mailer inputs missing for user %s (%s). Skipping.",
                            user_id,
                            ", ".join(item.label for item in blockers),
                        )
                        continue

                    # The figures as every printed surface shows them: the
                    # display layer's, rounded once (sales_app/figures.py).
                    shown = calculated_data.get("display") or {}
                    current_balance = shown.get("totalCurrentBalance")
                    # Rates as raw fractions (0.10864): the CRM formats them
                    # (calculations step 11 multiplies by 100).
                    effective_rate = calculated.get("effectiveRateWithGoodLoanRaw")
                    blended_rate = calculated.get("currentBlendedRate")
                    monthly_payment_current = shown.get("totalMonthlyPayment")
                    # The new loan's payment plus every debt it leaves --
                    # including the accounts the rep left unticked, which
                    # totalMonthlyPayment counts -- so the pair stays
                    # like-for-like (views.get_user_financial_data).
                    monthly_payment_goodloan = shown.get("newTotalMonthlyPayment")
                    interest_paid_goodloan = shown.get(
                        "interestWithGoodLoanSavingsApplied"
                    )
                    interest_paid_current = shown.get("totalInterestToBePaid")
                    monthly_savings = shown.get("totalMonthlySavingsWithTaxes")
                    # Years sooner than today's payoff, as the letters print
                    # it -- not against a 30-year term.
                    years_saved = shown.get(
                        "termReductionWithSavingsAppliedToRemainingTerm"
                    )
                    tax_benefits = shown.get("potentialTaxBenefitsStartingFirstYear")
                    cash_available = shown.get("totalAvailableCashOut")

                    # Username (no password: ISA-10)
                    first_name = user.first_name
                    last_name = user.last_name
                    full_name = f"{first_name} {last_name}"
                    address = user.address
                    # EXSTNGIMPL-325 B8: format_zip_code, not the raw column.
                    # users.zip_code is an integer, so every ZIP beginning 0
                    # lost its leading digit -- 8,397 users. This string is a
                    # POSTAL address, so reading raw put a 4-digit ZIP on real
                    # mail. The sibling command export_users_from_phones.py
                    # already formatted it; this one never picked up the rule.
                    full_address = (
                        f"{address}, {user.city}, {user.state} "
                        f"{format_zip_code(user.zip_code)}"
                    )
                    username = generate_username(first_name, last_name)
                    # ISA-10: an opaque per-client token, never the
                    # credentials. It only starts OTP sign-in for this client.
                    link = mint_signin_link(
                        user.user_id,
                        batch=batch,
                        created_by=created_by,
                        ttl_days=ttl_days,
                    )

                    # Write the data to CSV
                    writer.writerow(
                        {
                            "First Name": first_name,
                            "Last Name": last_name,
                            "Full Name": full_name,
                            "Phone Number": user.phone_number or "",
                            "Full Address": full_address,
                            "Current Balance": current_balance,
                            "Effective Rate": effective_rate,
                            "Blended Rate": blended_rate,
                            "Monthly Payment Currently": monthly_payment_current,
                            "Monthly Payment with Goodloan": monthly_payment_goodloan,
                            "Interest Paid with Goodloan": interest_paid_goodloan,
                            "Interest Paid Currently": interest_paid_current,
                            "Monthly Savings": monthly_savings,
                            "Years Saved": years_saved,
                            "Tax Benefits": tax_benefits,
                            "Cash Available": cash_available,
                            "Username": username,
                            "Link": link,
                        }
                    )

                    processed_users += 1

                except Exception as e:
                    logger.error(f"Error processing user {user_id}: {e}")
                    errors.append((user_id, str(e)))
                    continue

        # Logging statements
        logger.info("Export completed.")
        logger.info(f"Total users: {total_users}")
        logger.info(f"Processed users: {processed_users}")
        logger.info(f"Suppressed users (DNC): {suppressed_users}")
        logger.info(f"Errors encountered: {len(errors)}")

        if errors:
            logger.info("List of users with errors:")
            for user_id, error_message in errors:
                logger.info(f"User ID {user_id}: {error_message}")

        self.stdout.write(
            f"Exported {processed_users} of {total_users} users; "
            f"{suppressed_users} suppressed (DNC)."
        )


def generate_username(first_name, last_name):
    username = f"{first_name}{last_name}".lower().replace(" ", ".")
    return username
