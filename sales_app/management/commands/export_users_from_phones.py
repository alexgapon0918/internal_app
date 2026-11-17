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
from sales_app.portal_links import DEFAULT_TTL_DAYS, mint_signin_link
from sales_app.views import get_user_financial_data

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Export financial data for specified users based on phone numbers, including calculated fields, username, an opaque sign-in link, full name, and full address. Never a password (ISA-10)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--phones_csv",
            type=str,
            required=True,
            help="Path to the CSV file containing phone numbers (must have a 'phone_number' column)",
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
        phones_csv_path = options["phones_csv"]
        batch = (
            options.get("batch")
            or f"export_users_from_phones-{date.today().isoformat()}"
        )
        ttl_days = options.get("link_ttl_days") or DEFAULT_TTL_DAYS
        created_by = "export_users_from_phones"

        # Read phone numbers from the CSV file
        with open(phones_csv_path, mode="r", newline="") as csvfile:
            reader = csv.DictReader(csvfile)
            phone_numbers = [
                row["phone_number"] for row in reader if "phone_number" in row
            ]

        # Fetch Users with the specified phone numbers
        users = Users.objects.filter(phone_number__in=phone_numbers)

        total_users = users.count()
        processed_users = 0
        suppressed_users = 0
        errors = []
        dnc_index = SuppressionIndex.load()

        logger.info(f"Starting export for {total_users} users.")

        # Open the output CSV file
        with open("user_financials_by_phone.csv", mode="w", newline="") as csv_file:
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
                        user,
                        channel=MAIL,
                        path="export_users_from_phones",
                        reason=reason,
                    )
                    suppressed_users += 1
                    continue

                try:
                    # Get financial data
                    context = get_user_financial_data(user.user_id)
                    calculated_data = context.get("calculated_data", {})
                    if not calculated_data:
                        logger.warning(
                            f"No calculated data for user {user.user_id}. Skipping."
                        )
                        continue

                    # ISA-07: an IRRRL that fails VA's net tangible benefit
                    # test is not an offer; keep the client out of the export.
                    ntb = irrrl_ntb_failure(calculated_data)
                    if ntb is not None:
                        logger.warning(
                            "IRRRL fails VA's net tangible benefit test for user %s (%s). Skipping.",
                            user.user_id,
                            ", ".join(ntb.get("failureCodes") or []),
                        )
                        continue

                    # Get the required fields from calculated_data
                    calculated = calculated_data.get("calculatedData", {})

                    # Extract the fields
                    current_balance = calculated.get("totalCurrentBalance", 0.0)
                    effective_rate = calculated.get("effectiveRateWithGoodLoan", 0.0)
                    blended_rate = calculated.get("currentBlendedRate", 0.0)
                    monthly_payment_current = calculated.get("totalMonthlyPayment", 0.0)
                    # The new loan's payment plus every debt it leaves --
                    # including the accounts the rep left unticked, which
                    # totalMonthlyPayment counts -- so the pair stays
                    # like-for-like (views.get_user_financial_data).
                    monthly_payment_goodloan = calculated.get("newTotalMonthlyPayment")
                    if monthly_payment_goodloan is None:
                        monthly_payment_goodloan = calculated.get(
                            "newTotalPaymentGoodLoan", 0.0
                        )
                    interest_paid_goodloan = calculated.get(
                        "interestWithGoodLoanSavingsApplied", 0.0
                    )
                    interest_paid_current = calculated.get("totalInterestToBePaid", 0.0)
                    monthly_savings = calculated.get(
                        "totalMonthlySavingsWithTaxes", 0.0
                    )
                    years_saved = calculated.get("termGoodLoanSavingsApplied", 0)
                    tax_benefits = calculated.get(
                        "potentialTaxBenefitsStartingFirstYear", 0.0
                    )
                    cash_available = calculated.get("availableCashOut", 0.0)

                    # Username (no password: ISA-10)
                    first_name = user.first_name
                    last_name = user.last_name
                    full_name = f"{first_name} {last_name}"
                    address = user.address
                    full_address = f"{address}, {user.city}, {user.state} {format_zip_code(user.zip_code)}"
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
                            "Monthly Payment Currently": round(
                                monthly_payment_current, 2
                            ),
                            "Monthly Payment with Goodloan": round(
                                monthly_payment_goodloan, 2
                            ),
                            "Interest Paid with Goodloan": round(
                                interest_paid_goodloan, 2
                            ),
                            "Interest Paid Currently": round(interest_paid_current, 2),
                            "Monthly Savings": round(monthly_savings, 2),
                            "Years Saved": years_saved,
                            "Tax Benefits": round(tax_benefits, 2),
                            "Cash Available": round(cash_available, 2),
                            "Username": username,
                            "Link": link,
                        }
                    )

                    processed_users += 1

                except Exception as e:
                    logger.error(f"Error processing user {user.user_id}: {e}")
                    errors.append((user.user_id, str(e)))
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
