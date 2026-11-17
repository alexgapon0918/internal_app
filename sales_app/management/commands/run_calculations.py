import csv
import logging
from django.core.management.base import BaseCommand
from sales_app.models import Users
from sales_app.views import get_user_financial_data

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Export first name, last name, phone number, and monthly savings for all users"
    )

    def handle(self, *args, **options):
        users = Users.objects.all()
        total_users = users.count()
        processed_users = 0
        clients_with_no_savings = 0
        errors = []

        logger.info(f"Starting export for {total_users} users.")

        with open("monthly_savings.csv", mode="w", newline="") as csv_file:
            fieldnames = ["First Name", "Last Name", "Phone Number", "Monthly Savings"]
            writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
            writer.writeheader()

            for user in users:
                user_id = user.user_id
                try:
                    context = get_user_financial_data(user_id)
                    calculated_data = context.get("calculated_data", {})
                    if not calculated_data:
                        logger.warning(
                            f"No calculated data for user {user_id}. Skipping."
                        )
                        continue

                    monthly_savings = calculated_data.get("calculatedData", {}).get(
                        "totalMonthlySavingsWithTaxes", 0.0
                    )
                    if monthly_savings:
                        if float(monthly_savings) <= 0:
                            clients_with_no_savings += 1

                    writer.writerow(
                        {
                            "First Name": user.first_name,
                            "Last Name": user.last_name,
                            "Phone Number": user.phone_number or "",
                            "Monthly Savings": round(monthly_savings, 2)
                            if monthly_savings
                            else 0.0,
                        }
                    )

                    processed_users += 1

                except Exception as e:
                    logger.error(f"Error processing user {user_id}: {e}")
                    errors.append((user_id, str(e)))
                    continue

        logger.info("Export completed.")
        logger.info(f"Total users: {total_users}")
        logger.info(f"Processed users: {processed_users}")
        logger.info(f"Clients with no savings: {clients_with_no_savings}")
        logger.info(f"Errors encountered: {len(errors)}")

        if errors:
            logger.info("List of users with errors:")
            for user_id, error_message in errors:
                logger.info(f"User ID {user_id}: {error_message}")
